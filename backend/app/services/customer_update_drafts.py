"""Queue a customer delay note when an open sales order is past the date they asked for.

The note lands on the order-tracker approval queue (``ops_outbound_messages``,
``kind=customer_update``, ``status=pending``). Nothing in this module sends
email. Approving the draft in the portal is still the only way it goes out.

The recipient is the sales order contact email, then the email on the sales
order, then the customer card (cached Business Central customer, profile
contacts, or a lookup the caller supplies).
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Dict, List, Optional, Sequence

from sqlalchemy import inspect
from sqlalchemy.orm import Session

from app.db.models import OpsActionItem, OpsOutboundMessage
from app.services.late_orders import is_open_unshipped, normalize_so, parse_date

logger = logging.getLogger(__name__)

_ORDER_EMAIL_KEYS = (
    "email",
    "sellToEmail",
    "sellToContactEmail",
    "customerEmail",
    "customer_email",
    "contactEmail",
    "billToEmail",
)
_CONTACT_KEYS = ("contact", "sellToContact", "sell_to_contact")
_MAX_CARD_LOOKUPS = 40


def _tables(db: Session) -> set:
    try:
        return set(inspect(db.connection()).get_table_names())
    except Exception:
        return set()


def _clean_email(value) -> Optional[str]:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if "@" not in text or " " in text:
        return None
    return text


def _contact_name(order: dict) -> str:
    for key in _CONTACT_KEYS:
        value = order.get(key)
        if isinstance(value, str) and value.strip() and "@" not in value:
            return value.strip()
        if isinstance(value, dict):
            name = value.get("name") or value.get("displayName") or ""
            if isinstance(name, str) and name.strip():
                return name.strip()
    return ""


def _email_from_contact_value(value) -> Optional[str]:
    if isinstance(value, str):
        return _clean_email(value)
    if isinstance(value, dict):
        return _clean_email(value.get("email") or value.get("emailAddress") or value.get("address"))
    return None


def sales_order_email(order: dict) -> Optional[str]:
    """Email written on the sales order itself, contact first."""
    for key in _CONTACT_KEYS:
        found = _email_from_contact_value(order.get(key))
        if found:
            return found
    for key in _ORDER_EMAIL_KEYS:
        found = _clean_email(order.get(key))
        if found:
            return found
    return None


def customer_commitment(order: dict) -> Optional[date]:
    """The date the customer asked for. Promised date is used only when requested is blank."""
    for key in ("requestedDeliveryDate", "requested_date", "requested_delivery_date"):
        if order.get(key) not in (None, "", False):
            return parse_date(order.get(key))
    return parse_date(order.get("promisedDeliveryDate") or order.get("promised_date"))


def load_customer_directory(db: Optional[Session]) -> Dict[str, dict]:
    """Customer number → ``{email, contacts}`` from the local customer card cache."""
    if db is None:
        return {}
    tables = _tables(db)
    directory: Dict[str, dict] = {}
    if "bc_customers" in tables:
        from app.db.models import BCCustomer
        for row in db.query(BCCustomer).all():
            meta = row.customer_metadata or {}
            number = str(meta.get("number") or "").strip().upper()
            if not number:
                continue
            slot = directory.setdefault(number, {"email": None, "contacts": []})
            if row.email and not slot.get("email"):
                slot["email"] = row.email
    if "customer_profiles" in tables:
        from app.db.models import CustomerProfile
        for row in db.query(CustomerProfile).all():
            number = str(row.customer_number or "").strip().upper()
            if not number:
                continue
            slot = directory.setdefault(number, {"email": None, "contacts": []})
            for person in row.contacts or []:
                if isinstance(person, dict) and person.get("email"):
                    slot["contacts"].append(person)
    return directory


def _directory_email(card: dict, contact_name: str) -> Optional[str]:
    if not card:
        return None
    wanted = (contact_name or "").strip().lower()
    if wanted:
        for person in card.get("contacts") or []:
            name = str((person or {}).get("name") or "").strip().lower()
            if name and name == wanted:
                found = _clean_email((person or {}).get("email"))
                if found:
                    return found
    found = _clean_email(card.get("email"))
    if found:
        return found
    for person in card.get("contacts") or []:
        found = _clean_email((person or {}).get("email"))
        if found:
            return found
    return None


def recipient_for_order(
    order: dict,
    directory: Optional[Dict[str, dict]] = None,
    lookup=None,
) -> Optional[str]:
    """Contact or customer email on the order, then the customer card."""
    on_order = sales_order_email(order)
    if on_order:
        return on_order
    number = str(order.get("customerNumber") or order.get("customer_number") or "").strip().upper()
    if not number:
        return None
    card = (directory or {}).get(number) or {}
    found = _directory_email(card, _contact_name(order))
    if found:
        return found
    if lookup is None:
        return None
    try:
        live = lookup(number) or {}
    except Exception:
        return None
    if not isinstance(live, dict):
        return None
    return _directory_email(
        {"email": live.get("email"), "contacts": live.get("contacts") or []},
        _contact_name(order),
    )


def _pending_for(db: Session, so_number: str) -> List[OpsOutboundMessage]:
    return (
        db.query(OpsOutboundMessage)
        .filter(OpsOutboundMessage.kind == "customer_update")
        .filter(OpsOutboundMessage.so_number == so_number)
        .filter(OpsOutboundMessage.status == "pending")
        .all()
    )


def _already_handled(db: Session, so_number: str, commitment: date) -> bool:
    rows = (
        db.query(OpsOutboundMessage)
        .filter(OpsOutboundMessage.kind == "customer_update")
        .filter(OpsOutboundMessage.so_number == so_number)
        .filter(OpsOutboundMessage.status.in_(["sent", "rejected"]))
        .all()
    )
    token = commitment.isoformat()
    for row in rows:
        ctx = row.context_json or {}
        if ctx.get("old_date") == token or ctx.get("new_date") == token or ctx.get("requested_date") == token:
            return True
    return False


def _draft_body(customer_name: str, so_number: str, requested: date) -> str:
    who = customer_name or "there"
    return (
        f"Hello {who},\n\n"
        f"Update on sales order {so_number}. The {requested.isoformat()} date you asked for "
        f"has passed and the order is still open. I will send a new date as soon as I have one. "
        f"Sorry for the delay.\n\n"
        f"Joey\nOpen Distribution\n"
    )


def _remember_email(db: Session, so_number: str, email: Optional[str]) -> None:
    if not email or "ops_tracked_orders" not in _tables(db):
        return
    from app.db.models import OpsTrackedOrder
    order = db.query(OpsTrackedOrder).filter(OpsTrackedOrder.so_number == so_number).one_or_none()
    if order is not None and not order.customer_email:
        order.customer_email = email


def _queue(
    db: Session,
    *,
    so_number: str,
    customer_name: str,
    to_email: Optional[str],
    requested: date,
) -> Optional[int]:
    dedupe = f"customer:{so_number}:requested:{requested.isoformat()}"
    existing = db.query(OpsOutboundMessage).filter(OpsOutboundMessage.dedupe_key == dedupe).one_or_none()
    if existing is not None:
        if existing.status == "pending":
            if not existing.to_email and to_email:
                existing.to_email = to_email
                existing.updated_at = datetime.utcnow()
            return existing.id
        if existing.status != "withdrawn":
            return None
        existing.status = "pending"
        existing.to_email = to_email or existing.to_email
        existing.updated_at = datetime.utcnow()
        return existing.id
    if _already_handled(db, so_number, requested):
        return None
    now = datetime.utcnow()
    message = OpsOutboundMessage(
        kind="customer_update",
        status="pending",
        dedupe_key=dedupe,
        to_email=to_email or None,
        subject=f"Update on {so_number}",
        body_text=_draft_body(customer_name, so_number, requested),
        so_number=so_number,
        context_json={
            "trigger": "requested_past",
            "old_date": requested.isoformat(),
            "requested_date": requested.isoformat(),
            "customer_name": customer_name,
            "reason": f"Requested date {requested.isoformat()} has passed and the order is still open",
            "auto_send": False,
        },
        created_at=now,
        updated_at=now,
    )
    db.add(message)
    db.flush()
    if "ops_action_items" in _tables(db):
        key = f"customer_update:{dedupe}"
        action = db.query(OpsActionItem).filter_by(auto_key=key).one_or_none()
        if action is None:
            action = OpsActionItem(
                auto_key=key,
                auto_managed=True,
                status="open",
                created_at=now,
            )
            db.add(action)
        action.kind = "customer_update"
        action.title = f"Customer update needed: {so_number} is past {requested.isoformat()}"
        action.detail = message.context_json["reason"]
        action.so_number = so_number
        action.status = "open"
    logger.info(
        "[CustomerDraft] queued update for %s past %s (not sent)",
        so_number, requested.isoformat(),
    )
    return message.id


def sync_past_due_customer_drafts(
    db: Session,
    sales_orders: Sequence[dict],
    *,
    today: Optional[date] = None,
    directory: Optional[Dict[str, dict]] = None,
    customer_lookup=None,
) -> dict:
    """Draft a customer update for every open order past its requested date.

    Existing pending drafts are kept. A blank recipient is filled when we
    can find one. Sent and rejected drafts for the same date are not reopened.
    This function does not send email.
    """
    summary = {"created": 0, "recipients_filled": 0, "open_past_due": 0}
    if "ops_outbound_messages" not in _tables(db):
        return summary
    today = today or date.today()
    cards = directory if directory is not None else load_customer_directory(db)
    lookups_left = _MAX_CARD_LOOKUPS

    def lookup(number: str):
        nonlocal lookups_left
        if customer_lookup is None or lookups_left <= 0:
            return None
        lookups_left -= 1
        return customer_lookup(number)

    orders_by_so: Dict[str, dict] = {}
    for order in sales_orders or []:
        so_number = normalize_so(order.get("number") or "") or (order.get("number") or "")
        if so_number:
            orders_by_so[so_number] = order

    for row in (
        db.query(OpsOutboundMessage)
        .filter(OpsOutboundMessage.kind == "customer_update")
        .filter(OpsOutboundMessage.status == "pending")
        .filter(OpsOutboundMessage.to_email.is_(None))
        .all()
    ):
        order = orders_by_so.get(row.so_number or "")
        if order is None:
            continue
        email = recipient_for_order(order, cards, lookup)
        if not email:
            continue
        row.to_email = email
        row.updated_at = datetime.utcnow()
        _remember_email(db, row.so_number, email)
        summary["recipients_filled"] += 1

    for order in sales_orders or []:
        if not is_open_unshipped(order):
            continue
        requested = customer_commitment(order)
        if requested is None or requested >= today:
            continue
        so_number = normalize_so(order.get("number") or "") or (order.get("number") or "")
        if not so_number:
            continue
        summary["open_past_due"] += 1
        email = recipient_for_order(order, cards, lookup)
        pending = _pending_for(db, so_number)
        if pending:
            if email:
                for row in pending:
                    if not row.to_email:
                        row.to_email = email
                        row.updated_at = datetime.utcnow()
                        summary["recipients_filled"] += 1
                _remember_email(db, so_number, email)
            continue
        queued = _queue(
            db,
            so_number=so_number,
            customer_name=order.get("customerName") or order.get("customer_name") or "",
            to_email=email,
            requested=requested,
        )
        if queued:
            summary["created"] += 1
            _remember_email(db, so_number, email)
    db.flush()
    return summary
