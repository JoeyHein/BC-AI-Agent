"""Store supplier confirmations and queue Business Central changes.

The mailbox poll stores the supplier order number, the promised date,
and the status (acknowledged, queued for picking, ready for pickup,
shipped) on the purchase-order tracker, with a link to the source email.
It does not patch Business Central. Each expected receipt date and each
Vendor Order No. is a row in ``supplier_bc_changes`` until Joey approves
that one row. Nothing in this module sends email. A date that pushes a
sales order past the customer's requested date becomes a customer-update
draft on the existing approval queue.
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Dict, List, Optional, Sequence

from sqlalchemy import inspect
from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import (
    OpsActionItem,
    OpsOutboundMessage,
    SupplierBcChange,
    SupplierConfirmation,
    SupplierConfirmationSource,
    SupplierDateChange,
)
from app.integrations.bc.client import bc_client
from app.integrations.email.client import graph_client
from app.services.alberta_business_days import add_business_days, business_days_between
from app.services.late_orders import (
    commitment_date,
    is_open_unshipped,
    normalize_so,
    parse_date,
    placeholder_dates,
    po_expected_dates,
    po_outstanding_qty,
    po_sent_on,
    po_was_sent,
)
from app.services.supplier_confirmation_parser import (
    MAIL_STATUS_LABELS,
    MAIL_STATUS_RANK,
    ParsedSupplierConfirmation,
    detect_mail_status,
    freight_is_booked,
    is_supplier_confirmation_email,
    known_supplier_sender,
    message_body,
    parse_supplier_message,
)
from app.services.vendor_ack_intake_service import configured_mailboxes, pdf_bytes_to_text
from app.services.vendor_ack_parser import po_base, po_suffix

logger = logging.getLogger(__name__)

CONFIRM_WAIT_BUSINESS_DAYS = 3
FREIGHT_WAIT_BUSINESS_DAYS = 2
OREGAN_DEDUPE = "customer:SO-001295:2026-12-04:supplier-seed"
OREGAN_EXPECTED = date(2026, 12, 4)
_BODY_ATTACHMENT = "(body)"


def bc_write_enabled(explicit: Optional[bool] = None) -> bool:
    """Whether an unattended caller may PATCH Business Central.

    The mailbox poll does not. Approval is the only write. The flag stays
    a hard off for anything that still consults it: ``write_bc=true`` cannot
    turn a poll into a write.
    """
    if not settings.SUPPLIER_CONFIRM_BC_WRITE:
        return False
    if explicit is not None:
        return bool(explicit)
    return True


def _tables(db: Session) -> set:
    """Tables visible on this session's connection.

    Inspecting the engine instead checks out a second connection. On SQLite
    that second checkout can end the session transaction and drop an
    uncommitted insert.
    """
    try:
        return set(inspect(db.connection()).get_table_names())
    except Exception:
        return set()


def _dedupe(vendor: str, supplier_no: Optional[str], po_number: Optional[str]) -> str:
    return "|".join([
        (vendor or "supplier").lower(),
        (supplier_no or "").upper(),
        po_base(po_number) or (po_number or "").upper(),
    ])


def _previous_date(db: Session, po_number: str, po: Optional[dict], placeholders: set) -> Optional[date]:
    if po is not None:
        real = [day for day in po_expected_dates(po) if day not in placeholders]
        if real:
            return max(real)
    last = (
        db.query(SupplierDateChange)
        .filter(SupplierDateChange.po_number == po_number)
        .filter(SupplierDateChange.bc_status.in_(["written", "held", "unchanged"]))
        .order_by(SupplierDateChange.id.desc())
        .first()
    )
    return last.new_date if last else None


def _log_change(
    db: Session,
    *,
    po_number: str,
    supplier_order_no: Optional[str],
    previous: Optional[date],
    new_date: Optional[date],
    bc_status: str,
    bc_error: Optional[str] = None,
    detail: Optional[str] = None,
) -> SupplierDateChange:
    if bc_status in {"held", "written", "unchanged", "pending"}:
        last = (
            db.query(SupplierDateChange)
            .filter(SupplierDateChange.po_number == po_number)
            .filter(SupplierDateChange.bc_status == bc_status)
            .order_by(SupplierDateChange.id.desc())
            .first()
        )
        if last is not None and last.new_date == new_date and (last.bc_error or None) == (bc_error or None):
            return last
    row = SupplierDateChange(
        po_number=po_number,
        supplier_order_no=supplier_order_no,
        previous_date=previous,
        new_date=new_date,
        bc_status=bc_status,
        bc_error=(bc_error or None),
        detail=detail,
        created_at=datetime.utcnow(),
    )
    db.add(row)
    logger.info(
        "[SupplierConfirm] %s %s -> %s (%s)%s",
        po_number,
        previous.isoformat() if previous else "none",
        new_date.isoformat() if new_date else "none",
        bc_status,
        f" {bc_error}" if bc_error else "",
    )
    return row


def _write_expected_date(po_number: str, new_date: date) -> dict:
    """PATCH expectedReceiptDate on outstanding item lines. No other field."""
    po = bc_client.get_purchase_order_by_number(po_number)
    if not po:
        raise LookupError(f"BC has no purchase order {po_number}")
    updated = []
    unchanged = 0
    for line in po.get("purchaseOrderLines") or []:
        if (line.get("lineType") or "") != "Item":
            continue
        try:
            qty = float(line.get("quantity") or 0)
            received = float(line.get("receivedQuantity") or 0)
        except (TypeError, ValueError):
            continue
        if qty - received <= 0:
            continue
        current = parse_date(line.get("expectedReceiptDate"))
        if current == new_date:
            unchanged += 1
            continue
        line_id = line.get("id")
        if not line_id:
            continue
        bc_client.update_purchase_order_line(
            po["id"], line_id, {"expectedReceiptDate": new_date.isoformat()},
        )
        updated.append(line_id)
    return {
        "bc_po_id": po.get("id"),
        "updated": updated,
        "unchanged": unchanged,
    }


def _upsert_confirmation(
    db: Session,
    parsed: ParsedSupplierConfirmation,
    po_number: Optional[str],
    *,
    source_email_id: str,
    sender_email: str,
    subject: str,
    web_link: str = "",
) -> SupplierConfirmation:
    key = _dedupe(parsed.vendor_key, parsed.supplier_order_no, po_number)
    row = db.query(SupplierConfirmation).filter_by(dedupe_key=key).one_or_none()
    now = datetime.utcnow()
    if row is None:
        row = SupplierConfirmation(
            dedupe_key=key,
            vendor_key=parsed.vendor_key,
            created_at=now,
        )
        db.add(row)
    row.supplier_order_no = parsed.supplier_order_no or row.supplier_order_no
    row.our_po_number = po_base(po_number) if po_number else row.our_po_number
    row.our_so_numbers = parsed.our_so_numbers or row.our_so_numbers
    if parsed.expected_date:
        row.expected_receipt_date = parsed.expected_date
    row.source = parsed.source
    row.source_email_id = source_email_id or row.source_email_id
    row.sender_email = sender_email or row.sender_email
    row.subject = (subject or "")[:300] or row.subject
    row.status = "stored" if row.our_po_number else "pending"
    _apply_mail_status(row, parsed.mail_status or "acknowledged", web_link, now)
    row.updated_at = now
    db.flush()
    if str(row.mail_status or "").lower() == "ready_for_pickup" and row.our_po_number:
        try:
            from app.db.models import OrderBoardPoLink
            ready_on = (row.status_at.date() if row.status_at else datetime.utcnow().date())
            for link in db.query(OrderBoardPoLink).filter(OrderBoardPoLink.po_number == row.our_po_number).all():
                if link.vendor_ready_on is None:
                    link.vendor_ready_on = ready_on
        except Exception:
            pass
    return row


def _apply_mail_status(row, incoming: str, web_link: str, now: datetime) -> None:
    """Advance status. A later acknowledgement does not wipe ready-for-pickup."""
    status = incoming if incoming in MAIL_STATUS_RANK else "acknowledged"
    current = getattr(row, "mail_status", None) or ""
    if MAIL_STATUS_RANK.get(status, 0) < MAIL_STATUS_RANK.get(current, 0):
        return
    if status != current:
        row.status_at = now
    elif getattr(row, "status_at", None) is None:
        row.status_at = now
    row.mail_status = status
    if web_link:
        row.source_web_link = web_link[:500]


def _match_po_by_supplier(db: Session, supplier_no: Optional[str]) -> Optional[str]:
    if not supplier_no:
        return None
    row = (
        db.query(SupplierConfirmation)
        .filter(SupplierConfirmation.supplier_order_no == supplier_no)
        .filter(SupplierConfirmation.our_po_number.isnot(None))
        .order_by(SupplierConfirmation.id.desc())
        .first()
    )
    if row:
        return row.our_po_number
    try:
        from app.db.models import VendorOrderAck
        ack = (
            db.query(VendorOrderAck)
            .filter(VendorOrderAck.vendor_order_no == supplier_no)
            .filter(VendorOrderAck.our_po_number.isnot(None))
            .order_by(VendorOrderAck.id.desc())
            .first()
        )
    except Exception:
        return None
    if ack is None:
        return None
    return po_base(ack.our_po_number)


def _po_index(purchase_orders: Sequence[dict]) -> Dict[str, dict]:
    indexed = {}
    for po in purchase_orders or []:
        number = po_base(po.get("number") or "")
        if number:
            indexed[number] = po
    return indexed


def _queue_customer_draft(
    db: Session,
    *,
    so_number: str,
    customer_name: str,
    to_email: Optional[str],
    requested: date,
    supplier_date: date,
    arrival: date,
    po_numbers: Sequence[str],
) -> Optional[int]:
    if "ops_outbound_messages" not in _tables(db):
        return None
    told = arrival
    dedupe = f"customer:{so_number}:{told.isoformat()}:supplier:{','.join(po_numbers)}"
    existing = (
        db.query(OpsOutboundMessage)
        .filter(OpsOutboundMessage.dedupe_key == dedupe)
        .one_or_none()
    )
    if existing is not None:
        return existing.id
    handled = (
        db.query(OpsOutboundMessage)
        .filter(OpsOutboundMessage.so_number == so_number)
        .filter(OpsOutboundMessage.kind == "customer_update")
        .filter(OpsOutboundMessage.status.in_(["sent", "rejected"]))
        .all()
    )
    for row in handled:
        if (row.context_json or {}).get("new_date") == told.isoformat():
            return None
    who = customer_name or "there"
    po_text = " and ".join(po_numbers) if po_numbers else "the supplier order"
    body = (
        f"Hello {who},\n\n"
        f"Update on sales order {so_number}. We now expect {told.isoformat()}. "
        f"{po_text} is confirmed for {supplier_date.isoformat()}, which is past "
        f"the {requested.isoformat()} date you asked for. Sorry for the change.\n\n"
        f"Joey\nOpen Distribution\n"
    )
    now = datetime.utcnow()
    message = OpsOutboundMessage(
        kind="customer_update",
        status="pending",
        dedupe_key=dedupe,
        to_email=to_email or None,
        subject=f"Update on {so_number}",
        body_text=body,
        so_number=so_number,
        po_number=po_numbers[0] if po_numbers else None,
        context_json={
            "trigger": "supplier_date",
            "old_date": requested.isoformat(),
            "new_date": told.isoformat(),
            "supplier_date": supplier_date.isoformat(),
            "customer_name": customer_name,
            "po_numbers": list(po_numbers),
            "reason": (
                f"Supplier date {supplier_date.isoformat()} on {po_text} "
                f"lands {told.isoformat()}, after requested {requested.isoformat()}"
            ),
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
        action.title = f"Customer update needed: {so_number} now expected {told.isoformat()}"
        action.detail = message.context_json["reason"]
        action.so_number = so_number
        action.po_number = message.po_number
        action.status = "open"
    logger.info(
        "[SupplierConfirm] queued customer update draft for %s expected %s (not sent)",
        so_number, told.isoformat(),
    )
    return message.id


def ensure_oregan_seed(db: Session) -> Optional[int]:
    """O'Regan SO-001295, expected 4 Dec 2026, waiting for approval. Never sent."""
    if "ops_outbound_messages" not in _tables(db):
        return None
    existing = (
        db.query(OpsOutboundMessage)
        .filter(OpsOutboundMessage.dedupe_key == OREGAN_DEDUPE)
        .one_or_none()
    )
    if existing is not None:
        return existing.id
    now = datetime.utcnow()
    body = (
        "Hello O'Regan,\n\n"
        "Update on sales order SO-001295. We now expect 2026-12-04. "
        "PO-000959 and PO-001049 moved the date past the date you asked for. "
        "Sorry for the change.\n\n"
        "Joey\nOpen Distribution\n"
    )
    message = OpsOutboundMessage(
        kind="customer_update",
        status="pending",
        dedupe_key=OREGAN_DEDUPE,
        to_email=None,
        subject="Update on SO-001295",
        body_text=body,
        so_number="SO-001295",
        po_number="PO-000959",
        context_json={
            "trigger": "supplier_date",
            "new_date": OREGAN_EXPECTED.isoformat(),
            "customer_name": "O'Regan",
            "po_numbers": ["PO-000959", "PO-001049"],
            "reason": "Supplier date now 2026-12-04 on PO-000959 and PO-001049",
            "seed": True,
            "auto_send": False,
        },
        created_at=now,
        updated_at=now,
    )
    db.add(message)
    db.flush()
    if "ops_action_items" in _tables(db):
        key = f"customer_update:{OREGAN_DEDUPE}"
        if db.query(OpsActionItem).filter_by(auto_key=key).one_or_none() is None:
            db.add(OpsActionItem(
                auto_key=key,
                auto_managed=True,
                kind="customer_update",
                status="open",
                title="Customer update needed: SO-001295 now expected 2026-12-04",
                detail="O'Regan. PO-000959 and PO-001049. Waiting for approval. Not sent.",
                so_number="SO-001295",
                po_number="PO-000959",
                created_at=now,
            ))
    return message.id


def _maybe_customer_updates(
    db: Session,
    *,
    po_number: str,
    supplier_date: date,
    sales_orders: Sequence[dict],
    extra_sos: Sequence[str],
    lead_days: int,
    changed: bool,
) -> List[str]:
    if not changed:
        return []
    linked = []
    for order in sales_orders or []:
        if not is_open_unshipped(order):
            continue
        so_number = normalize_so(order.get("number") or "")
        if so_number not in extra_sos and so_number not in _sos_for_po_text(order, po_number):
            continue
        requested = commitment_date(order)
        if requested is None:
            continue
        arrival = add_business_days(supplier_date, lead_days) if lead_days else supplier_date
        if supplier_date > requested:
            told = supplier_date
        elif arrival > requested:
            told = arrival
        else:
            continue
        queued = _queue_customer_draft(
            db,
            so_number=so_number,
            customer_name=order.get("customerName") or order.get("customer_name") or "",
            to_email=order.get("email") or order.get("customerEmail"),
            requested=requested,
            supplier_date=supplier_date,
            arrival=told,
            po_numbers=[po_number],
        )
        if queued:
            linked.append(so_number)
    return linked


def _sos_for_po_text(order: dict, po_number: str) -> set:
    """Sales orders in the feed whose lines or external doc name this PO, plus the order number itself when the PO text names it."""
    blob = " ".join([
        order.get("externalDocumentNumber") or "",
        order.get("number") or "",
    ])
    for line in order.get("salesOrderLines") or []:
        blob += " " + (line.get("description") or "")
    if po_number and po_number in blob.upper():
        so = normalize_so(order.get("number") or "")
        return {so} if so else set()
    return set()


def apply_confirmations(
    db: Session,
    parsed_rows: Sequence[ParsedSupplierConfirmation],
    *,
    purchase_orders: Optional[Sequence[dict]] = None,
    sales_orders: Optional[Sequence[dict]] = None,
    write_bc: Optional[bool] = None,
    source_email_id: str = "",
    sender_email: str = "",
    subject: str = "",
    web_link: str = "",
    lead_days: Optional[int] = None,
) -> dict:
    """Store rows and queue Business Central changes. Does not patch Business Central.

    ``write_bc`` is accepted so older callers keep working. It does not
    write. Approving a queued change is the only write. Customer drafts
    are queued and not sent.
    """
    from app.services.late_orders import internal_lead_days, sales_orders_on_po

    if write_bc:
        logger.info(
            "[SupplierConfirm] write_bc was requested. The date is queued for approval instead."
        )
    lead = internal_lead_days(lead_days)
    placeholders = placeholder_dates(purchase_orders or [])
    indexed = _po_index(purchase_orders or [])
    summary = {
        "stored": 0,
        "pending": 0,
        "bc_written": 0,
        "bc_held": 0,
        "bc_failed": 0,
        "bc_unchanged": 0,
        "bc_suggested": 0,
        "customer_drafts": 0,
        "write_bc": False,
    }
    so_by_po: Dict[str, List[str]] = {}
    for po in purchase_orders or []:
        number = po_base(po.get("number") or "")
        if number:
            so_by_po[number] = sales_orders_on_po(po)

    for parsed in parsed_rows:
        targets = [po_base(po) for po in (parsed.po_numbers or []) if po_base(po)]
        if not targets and parsed.supplier_order_no:
            matched = _match_po_by_supplier(db, parsed.supplier_order_no)
            if matched:
                targets = [matched]
        if not targets:
            _upsert_confirmation(
                db, parsed, None,
                source_email_id=source_email_id,
                sender_email=sender_email,
                subject=subject,
                web_link=web_link,
            )
            summary["pending"] += 1
            continue
        skip_vendor_order = any(po_suffix(number) for number in (parsed.po_numbers or []))
        for po_number in targets:
            tracked = _tracked_po(db, po_number)
            before_vendor = (tracked.vendor_order_no or "") if tracked else ""
            po = indexed.get(po_number)
            previous = _previous_date(db, po_number, po, placeholders)
            _upsert_confirmation(
                db, parsed, po_number,
                source_email_id=source_email_id,
                sender_email=sender_email,
                subject=subject,
                web_link=web_link,
            )
            summary["stored"] += 1
            summary["bc_suggested"] += _queue_field_suggestions(
                db,
                po_number=po_number,
                parsed=parsed,
                before_vendor=before_vendor,
                before_date=previous,
                source_email_id=source_email_id,
                web_link=web_link,
                subject=subject,
                skip_vendor_order=skip_vendor_order,
            )
            _mirror_confirmation_to_tracker(
                db, po_number, parsed.supplier_order_no, parsed.expected_date,
                mail_status=parsed.mail_status,
                web_link=web_link,
                freight_booked=parsed.freight_booked,
                message_id=source_email_id,
                subject=subject,
                sender_email=sender_email,
            )
            if not parsed.expected_date:
                continue
            if previous == parsed.expected_date:
                _log_change(
                    db,
                    po_number=po_number,
                    supplier_order_no=parsed.supplier_order_no,
                    previous=previous,
                    new_date=parsed.expected_date,
                    bc_status="unchanged",
                    detail="Expected receipt date already matches the confirmation",
                )
                summary["bc_unchanged"] += 1
                continue
            _log_change(
                db,
                po_number=po_number,
                supplier_order_no=parsed.supplier_order_no,
                previous=previous,
                new_date=parsed.expected_date,
                bc_status="held",
                detail="Date stored. Business Central is updated only after this change is approved.",
            )
            summary["bc_held"] += 1
            changed = True
            sos = list(parsed.our_so_numbers or [])
            for so in so_by_po.get(po_number, []):
                if so not in sos:
                    sos.append(so)
            drafted = _maybe_customer_updates(
                db,
                po_number=po_number,
                supplier_date=parsed.expected_date,
                sales_orders=sales_orders or [],
                extra_sos=sos,
                lead_days=lead,
                changed=changed,
            )
            summary["customer_drafts"] += len(drafted)
    db.flush()
    return summary


def record_source(
    db: Session,
    *,
    source_email_id: str,
    filename: str,
    mailbox: str,
    outcome: str,
    detail: str = "",
) -> bool:
    """Return False when this email attachment was already processed."""
    filename = filename or _BODY_ATTACHMENT
    existing = (
        db.query(SupplierConfirmationSource)
        .filter_by(source_email_id=source_email_id, attachment_filename=filename)
        .one_or_none()
    )
    if existing is not None:
        return False
    db.add(SupplierConfirmationSource(
        source_email_id=source_email_id,
        attachment_filename=filename[:255],
        mailbox=mailbox,
        outcome=outcome,
        detail=(detail or "")[:2000] or None,
        created_at=datetime.utcnow(),
    ))
    db.flush()
    return True


def confirmation_links(db: Session) -> tuple:
    """(extra PO→SO links, confirmed PO→date) from stored rows."""
    if "supplier_confirmations" not in _tables(db):
        return {}, {}
    links: Dict[str, List[str]] = {}
    dates: Dict[str, date] = {}
    rows = (
        db.query(SupplierConfirmation)
        .filter(SupplierConfirmation.our_po_number.isnot(None))
        .all()
    )
    for row in rows:
        po = po_base(row.our_po_number)
        if not po:
            continue
        for so in row.our_so_numbers or []:
            normalized = normalize_so(so)
            if normalized and normalized not in links.setdefault(po, []):
                links[po].append(normalized)
        if row.expected_receipt_date:
            current = dates.get(po)
            if current is None or row.expected_receipt_date > current:
                dates[po] = row.expected_receipt_date
    return links, dates


def _cached_on_hand(db: Optional[Session]) -> Optional[Dict[str, float]]:
    """Item number → on-hand from the local catalog cache. None when we have no cache."""
    if db is None or "bc_staging" not in _tables(db):
        return None
    from app.db.models import BCStagingItem
    rows = db.query(BCStagingItem).all()
    if not rows:
        return None
    hand: Dict[str, float] = {}
    for row in rows:
        number = (row.bc_item_number or "").strip().upper()
        if not number:
            continue
        try:
            hand[number] = float(row.bc_inventory or 0)
        except (TypeError, ValueError):
            hand[number] = 0.0
    return hand or None


def portal_sent_dates(db: Optional[Session]) -> Dict[str, date]:
    """PO number → the day we emailed it, from portal records.

    Business Central status stays Draft after a send. The send is recorded
    on the order tracker, the activity log, or the purchasing log.
    """
    if db is None:
        return {}
    tables = _tables(db)
    sent: Dict[str, date] = {}

    def keep(number: Optional[str], when: Optional[date]) -> None:
        key = po_base(number or "")
        if not key or when is None:
            return
        current = sent.get(key)
        if current is None or when < current:
            sent[key] = when

    if "ops_tracked_pos" in tables:
        from app.db.models import OpsTrackedPo
        for row in db.query(OpsTrackedPo).filter(OpsTrackedPo.sent_at.isnot(None)).all():
            keep(row.po_number, row.sent_at.date() if row.sent_at else None)
    if "ops_activity" in tables:
        from app.db.models import OpsActivity
        for row in db.query(OpsActivity).filter(OpsActivity.event_type == "po_emailed").all():
            keep(row.po_number, row.created_at.date() if row.created_at else None)
    if "po_agent_log" in tables:
        from app.db.models import POAgentLog
        for row in db.query(POAgentLog).filter(POAgentLog.emailed_at.isnot(None)).all():
            keep(row.bc_po_number, row.emailed_at.date() if row.emailed_at else None)
    return sent


def apply_portal_sent_dates(db: Optional[Session], purchase_orders: Sequence[dict]) -> List[dict]:
    """Copy portal send dates onto PO dicts that do not already carry one."""
    marks = portal_sent_dates(db)
    if not marks:
        return list(purchase_orders or [])
    stamped = []
    for po in purchase_orders or []:
        number = po_base(po.get("number") or "")
        if number in marks and not po.get("sent_at") and not po.get("emailed_at"):
            po = dict(po)
            po["sent_at"] = marks[number].isoformat()
        stamped.append(po)
    return stamped


def _tracked_po(db: Session, po_number: str):
    if "ops_tracked_pos" not in _tables(db):
        return None
    from app.db.models import OpsTrackedPo
    return (
        db.query(OpsTrackedPo)
        .filter(OpsTrackedPo.po_number == po_number)
        .one_or_none()
    )


def _mirror_confirmation_to_tracker(
    db: Session,
    po_number: str,
    supplier_order_no: Optional[str],
    expected: Optional[date],
    *,
    mail_status: str = "acknowledged",
    web_link: str = "",
    freight_booked: bool = False,
    message_id: str = "",
    subject: str = "",
    sender_email: str = "",
) -> None:
    """Record the supplier mail on the order tracker. Does not call Business Central."""
    row = _tracked_po(db, po_number)
    if row is None:
        return
    if not supplier_order_no and not expected and not mail_status and not web_link:
        return
    now = datetime.utcnow()
    if supplier_order_no and not (row.vendor_order_no or "").strip():
        row.vendor_order_no = supplier_order_no[:40]
    if expected:
        row.supplier_promised_date = expected
        if row.expected_date != expected:
            row.expected_date = expected
    status = mail_status if mail_status in MAIL_STATUS_RANK else "acknowledged"
    current = row.supplier_status or ""
    if MAIL_STATUS_RANK.get(status, 0) >= MAIL_STATUS_RANK.get(current, 0):
        if status != current:
            row.supplier_status_at = now
        elif row.supplier_status_at is None:
            row.supplier_status_at = now
        row.supplier_status = status
        if web_link:
            row.source_email_url = web_link[:500]
        if row.ack_status not in {"revised", "cancelled", "not_required"}:
            row.ack_status = "acknowledged"
        if row.ack_received_at is None:
            row.ack_received_at = now
        row.ack_snooze_until = None
        if not row.lifecycle_locked:
            if status == "shipped":
                row.lifecycle = "shipped"
            elif row.lifecycle in {None, "", "drafted", "waiting_ack"}:
                row.lifecycle = "acknowledged"
    if freight_booked and row.freight_booked_at is None:
        row.freight_booked_at = now
    row.updated_at = now
    _note_supplier_status(
        db, row,
        mail_status=status,
        supplier_order_no=supplier_order_no,
        expected=expected,
        web_link=web_link,
        message_id=message_id,
        subject=subject,
        sender_email=sender_email,
    )


def _note_supplier_status(
    db: Session,
    po,
    *,
    mail_status: str,
    supplier_order_no: Optional[str],
    expected: Optional[date],
    web_link: str,
    message_id: str,
    subject: str,
    sender_email: str,
) -> None:
    if "ops_activity" not in _tables(db):
        return
    from app.services.ops_tracker_service import Actor, record_activity

    label = MAIL_STATUS_LABELS.get(mail_status, mail_status or "Acknowledged")
    bits = [f"{po.vendor_name or 'Supplier'} {label.lower()} {po.po_number}."]
    if supplier_order_no:
        bits.append(f"Confirmation {supplier_order_no}.")
    if expected:
        bits.append(f"Promised {expected.isoformat()}.")
    record_activity(
        db,
        event_type="supplier_status",
        direction="inbound",
        body=" ".join(bits),
        so_number=(po.so_numbers_json or [None])[0],
        po_number=po.po_number,
        vendor_number=po.vendor_number,
        vendor_name=po.vendor_name,
        actor=Actor(email=sender_email or po.vendor_name, source="graph"),
        dedupe_key=f"supplier-status:{po.po_number}:{message_id or (subject or '')[:80]}:{mail_status}",
        web_link=web_link or None,
        message_id=message_id or None,
    )


def _ensure_bc_suggestion(
    db: Session,
    *,
    po_number: str,
    field_name: str,
    current: Optional[str],
    proposed: Optional[str],
    supplier_order_no: Optional[str],
    source_email_id: str,
    web_link: str,
    subject: str,
) -> bool:
    """Queue one field. The same proposal is not inserted again."""
    if "supplier_bc_changes" not in _tables(db):
        return False
    proposed_text = (proposed or "").strip()
    current_text = (current or "").strip()
    if not proposed_text or proposed_text == current_text:
        return False
    key = f"{po_number}|{field_name}|{proposed_text}"
    existing = db.query(SupplierBcChange).filter_by(dedupe_key=key).one_or_none()
    now = datetime.utcnow()
    if existing is not None:
        if existing.status == "pending" and web_link and not existing.source_web_link:
            existing.source_web_link = web_link[:500]
            existing.updated_at = now
        return False
    db.add(SupplierBcChange(
        dedupe_key=key,
        po_number=po_number,
        field_name=field_name,
        current_value=current_text or None,
        proposed_value=proposed_text[:80],
        supplier_order_no=(supplier_order_no or None),
        source_email_id=source_email_id or None,
        source_web_link=(web_link or "")[:500] or None,
        subject=(subject or "")[:300] or None,
        status="pending",
        created_at=now,
        updated_at=now,
    ))
    db.flush()
    return True


def _queue_field_suggestions(
    db: Session,
    *,
    po_number: str,
    parsed: ParsedSupplierConfirmation,
    before_vendor: str,
    before_date: Optional[date],
    source_email_id: str,
    web_link: str,
    subject: str,
    skip_vendor_order: bool = False,
) -> int:
    queued = 0
    if parsed.supplier_order_no and not skip_vendor_order:
        if _ensure_bc_suggestion(
            db,
            po_number=po_number,
            field_name="vendor_order_no",
            current=before_vendor,
            proposed=parsed.supplier_order_no,
            supplier_order_no=parsed.supplier_order_no,
            source_email_id=source_email_id,
            web_link=web_link,
            subject=subject,
        ):
            queued += 1
    if parsed.expected_date and parsed.expected_date != before_date:
        if _ensure_bc_suggestion(
            db,
            po_number=po_number,
            field_name="expected_receipt_date",
            current=before_date.isoformat() if before_date else "",
            proposed=parsed.expected_date.isoformat(),
            supplier_order_no=parsed.supplier_order_no,
            source_email_id=source_email_id,
            web_link=web_link,
            subject=subject,
        ):
            queued += 1
    return queued


def store_mail_acknowledgement(
    db: Session,
    *,
    po_number: str,
    vendor_name: str = "",
    supplier_order_no: Optional[str] = None,
    expected_date: Optional[date] = None,
    sender_email: str = "",
    subject: str = "",
    source_email_id: str = "",
    web_link: str = "",
    body: str = "",
) -> Optional[int]:
    """Store a promised date and acknowledgement number read from email.

    Portal only. Does not patch Business Central and does not send mail.
    A new date or vendor order number is queued for approval.
    """
    if "supplier_confirmations" not in _tables(db):
        return None
    if not po_number and not supplier_order_no and not expected_date:
        return None
    vendor = (vendor_name or "supplier").strip().lower()[:40] or "supplier"
    status = detect_mail_status(subject, body)
    parsed = ParsedSupplierConfirmation(
        vendor_key=vendor,
        supplier_order_no=supplier_order_no,
        po_numbers=[po_number] if po_number else [],
        expected_date=expected_date,
        source="acknowledgement",
        mail_status=status,
        freight_booked=freight_is_booked(subject, body),
    )
    number = po_base(po_number) if po_number else None
    tracked = _tracked_po(db, number) if number else None
    before_vendor = (tracked.vendor_order_no or "") if tracked else ""
    before_date = tracked.expected_date if tracked and tracked.expected_date else (
        _previous_date(db, number, None, set()) if number else None
    )
    row = _upsert_confirmation(
        db,
        parsed,
        number,
        source_email_id=source_email_id,
        sender_email=sender_email,
        subject=subject,
        web_link=web_link,
    )
    if number:
        _mirror_confirmation_to_tracker(
            db, number, supplier_order_no, expected_date,
            mail_status=status,
            web_link=web_link,
            freight_booked=parsed.freight_booked,
            message_id=source_email_id,
            subject=subject,
            sender_email=sender_email,
        )
        _queue_field_suggestions(
            db,
            po_number=number,
            parsed=parsed,
            before_vendor=before_vendor,
            before_date=before_date,
            source_email_id=source_email_id,
            web_link=web_link,
            subject=subject,
            skip_vendor_order=bool(po_suffix(po_number)),
        )
        if expected_date and expected_date != before_date:
            _log_change(
                db,
                po_number=number,
                supplier_order_no=supplier_order_no,
                previous=before_date,
                new_date=expected_date,
                bc_status="held",
                detail="Date stored. Business Central is updated only after this change is approved.",
            )
    db.flush()
    return row.id


def po_flags(
    purchase_orders: Sequence[dict],
    *,
    today: Optional[date] = None,
    confirmed_po_numbers: Optional[Sequence[str]] = None,
    confirmed_dates: Optional[Dict[str, date]] = None,
) -> List[dict]:
    """Open POs sent 3 Alberta business days ago with no confirmation or no real date."""
    today = today or date.today()
    confirmed = {po_base(n) for n in (confirmed_po_numbers or []) if po_base(n)}
    placeholders = placeholder_dates(purchase_orders or [])
    flags = []
    for po in purchase_orders or []:
        if not po_was_sent(po) or po_outstanding_qty(po) <= 0:
            continue
        number = po_base(po.get("number") or "") or (po.get("number") or "")
        sent = po_sent_on(po)
        if sent is None or business_days_between(sent, today) < CONFIRM_WAIT_BUSINESS_DAYS:
            continue
        has_confirmation = number in confirmed
        real_dates = [day for day in po_expected_dates(po) if day not in placeholders]
        confirmed_date = (confirmed_dates or {}).get(number)
        if confirmed_date and confirmed_date not in placeholders:
            real_dates.append(confirmed_date)
        reasons = []
        if not has_confirmation:
            reasons.append("no supplier confirmation")
        if not real_dates:
            shared = [day for day in po_expected_dates(po) if day in placeholders]
            if shared:
                reasons.append(
                    f"expected date {shared[0].isoformat()} is a shared placeholder, counted as no date"
                )
            else:
                reasons.append("no real expected receipt date")
        if not reasons:
            continue
        flags.append({
            "po_number": number,
            "vendor": po.get("vendorName") or po.get("vendor_name") or "",
            "sent_on": sent.isoformat(),
            "business_days": business_days_between(sent, today),
            "reason": "; ".join(reasons),
        })
    flags.sort(key=lambda row: (row["sent_on"], row["po_number"]))
    return flags


def flags_for_purchase_orders(db: Optional[Session], purchase_orders: Sequence[dict], today: Optional[date] = None) -> List[dict]:
    confirmed: List[str] = []
    dates: Dict[str, date] = {}
    if db is not None and "supplier_confirmations" in _tables(db):
        for row in db.query(SupplierConfirmation).filter(SupplierConfirmation.our_po_number.isnot(None)).all():
            if row.supplier_order_no or row.expected_receipt_date:
                confirmed.append(row.our_po_number)
            if row.expected_receipt_date:
                dates[po_base(row.our_po_number) or row.our_po_number] = row.expected_receipt_date
    stamped = apply_portal_sent_dates(db, purchase_orders)
    return po_flags(
        stamped,
        today=today,
        confirmed_po_numbers=confirmed,
        confirmed_dates=dates,
    )


def email_flags_section(flags: Sequence[dict]) -> str:
    import html as html_lib

    if not flags:
        return "<p>No open purchase order is past 3 business days without a confirmation or a real expected date.</p>"
    body = [
        f"<p><b>{len(flags)}</b> open purchase order(s) were sent at least "
        f"{CONFIRM_WAIT_BUSINESS_DAYS} business days ago and have no supplier "
        "confirmation or no real expected receipt date.</p>",
        "<table cellpadding='6' cellspacing='0' border='1' style='border-collapse:collapse;font-size:14px'>",
        "<tr><th align='left'>PO</th><th align='left'>Vendor</th><th align='left'>Sent</th><th align='left'>Why</th></tr>",
    ]
    for row in flags:
        body.append(
            "<tr>"
            f"<td>{html_lib.escape(row['po_number'])}</td>"
            f"<td>{html_lib.escape(row.get('vendor') or '')}</td>"
            f"<td>{html_lib.escape(row.get('sent_on') or '')}</td>"
            f"<td>{html_lib.escape(row.get('reason') or '')}</td>"
            "</tr>"
        )
    body.append("</table>")
    return "\n".join(body)


def _attachment_bytes(att: dict) -> bytes:
    import base64
    raw = att.get("contentBytes") or ""
    if not raw:
        return b""
    try:
        return base64.b64decode(raw)
    except Exception:
        return b""


def ingest_messages(
    db: Session,
    messages: Sequence[dict],
    *,
    purchase_orders: Optional[Sequence[dict]] = None,
    sales_orders: Optional[Sequence[dict]] = None,
    write_bc: Optional[bool] = None,
    mailbox: str = "",
    lead_days: Optional[int] = None,
) -> dict:
    """Parse already-fetched messages. Attachments may include ``contentBytes``.

    ``write_bc`` is ignored. Suggestions stay pending until someone approves one.
    """
    if write_bc:
        logger.info("[SupplierConfirm] ingest write_bc ignored; approval is required")
    summary = {
        "seen": 0,
        "parsed": 0,
        "skipped": 0,
        "stored": 0,
        "pending": 0,
        "bc_written": 0,
        "bc_held": 0,
        "bc_failed": 0,
        "bc_suggested": 0,
        "customer_drafts": 0,
        "write_bc": False,
    }
    for email in messages or []:
        message_id = email.get("id") or ""
        subject = email.get("subject") or ""
        sender = ((email.get("from") or {}).get("emailAddress") or {}).get("address") or email.get("sender") or ""
        web_link = email.get("webLink") or email.get("web_link") or ""
        body = message_body(email)
        attachments = email.get("attachments") or []
        interesting_files = []
        for att in attachments:
            filename = att.get("name") or ""
            if is_supplier_confirmation_email(subject, body, sender, filename):
                interesting_files.append(att)
        if not interesting_files and not is_supplier_confirmation_email(subject, body, sender):
            continue
        summary["seen"] += 1
        pieces = [
            att for att in interesting_files
            if (att.get("name") or "").lower().endswith((".pdf", ".xlsx", ".xlsm", ".csv"))
        ]
        if not pieces:
            pieces = [{"name": _BODY_ATTACHMENT, "contentBytes": ""}]
        for att in pieces:
            filename = att.get("name") or _BODY_ATTACHMENT
            if not record_source(
                db,
                source_email_id=message_id or f"inline:{subject[:80]}",
                filename=filename,
                mailbox=mailbox,
                outcome="parsed",
            ):
                summary["skipped"] += 1
                continue
            raw = _attachment_bytes(att)
            pdf_text = ""
            if filename.lower().endswith(".pdf") and raw:
                pdf_text = pdf_bytes_to_text(raw)
            try:
                parsed = parse_supplier_message(
                    subject=subject,
                    body=body,
                    sender=sender,
                    filename=filename,
                    pdf_text=pdf_text,
                    attachment_bytes=raw or None,
                )
            except ValueError as exc:
                summary["skipped"] += 1
                logger.warning("[SupplierConfirm] parse skipped for %s: %s", filename, exc)
                continue
            if not parsed:
                summary["skipped"] += 1
                continue
            summary["parsed"] += len(parsed)
            applied = apply_confirmations(
                db,
                parsed,
                purchase_orders=purchase_orders,
                sales_orders=sales_orders,
                write_bc=False,
                source_email_id=message_id,
                sender_email=sender,
                subject=subject,
                web_link=web_link,
                lead_days=lead_days,
            )
            for key in ("stored", "pending", "bc_written", "bc_held", "bc_failed", "bc_suggested", "customer_drafts"):
                summary[key] += applied.get(key, 0)
    db.commit()
    return summary


def process_inbox(db: Session, *, write_bc: Optional[bool] = None) -> dict:
    """Poll the vendor-ack mailboxes and open purchase orders. Does not send mail."""
    try:
        purchase_orders = bc_client.get_open_purchase_orders_with_lines()
    except Exception as exc:
        logger.error("[SupplierConfirm] open purchase orders failed: %s", exc)
        purchase_orders = []
    try:
        sales_orders = bc_client.get_open_sales_orders_with_lines()
    except Exception as exc:
        logger.error("[SupplierConfirm] open sales orders failed: %s", exc)
        sales_orders = []
    lookback = int(getattr(settings, "SUPPLIER_CONFIRM_LOOKBACK_HOURS", 72) or 72)
    since = datetime.utcnow().replace(microsecond=0)
    from datetime import timedelta
    since = since - timedelta(hours=lookback)
    filt = f"receivedDateTime ge {since.strftime('%Y-%m-%dT%H:%M:%SZ')}"
    totals = {
        "mailboxes": [],
        "stored": 0,
        "parsed": 0,
        "bc_written": 0,
        "bc_held": 0,
        "bc_suggested": 0,
        "customer_drafts": 0,
        "write_bc": False,
    }
    for mailbox in configured_mailboxes():
        try:
            messages = graph_client.get_inbox_emails(mailbox, max_count=50, filter_query=filt)
        except Exception as exc:
            logger.error("[SupplierConfirm] inbox %s failed: %s", mailbox, exc)
            continue
        hydrated = []
        for message in messages or []:
            message_id = message.get("id")
            subject = message.get("subject") or ""
            body = message_body(message)
            sender = ((message.get("from") or {}).get("emailAddress") or {}).get("address") or ""
            interesting = is_supplier_confirmation_email(subject, body, sender)
            if not interesting and not known_supplier_sender(sender):
                continue
            try:
                atts = graph_client.get_message_attachments(mailbox, message_id) if message_id else []
            except Exception as exc:
                logger.warning("[SupplierConfirm] attachments failed: %s", exc)
                atts = []
            if not interesting:
                names = " ".join((att.get("name") or "") for att in (atts or []))
                if not is_supplier_confirmation_email(subject, body, sender, names):
                    continue
            message = dict(message)
            message["attachments"] = atts or []
            hydrated.append(message)
        result = ingest_messages(
            db,
            hydrated,
            purchase_orders=purchase_orders,
            sales_orders=sales_orders,
            write_bc=write_bc,
            mailbox=mailbox,
        )
        totals["mailboxes"].append(mailbox)
        for key in ("stored", "parsed", "bc_written", "bc_held", "bc_suggested", "customer_drafts"):
            totals[key] += result.get(key, 0)
    return totals


def list_changes(db: Session, limit: int = 100) -> List[dict]:
    rows = (
        db.query(SupplierDateChange)
        .order_by(SupplierDateChange.id.desc())
        .limit(limit)
        .all()
    )
    return [_change_dict(row) for row in rows]


def _change_dict(row: SupplierDateChange) -> dict:
    return {
        "id": row.id,
        "po_number": row.po_number,
        "supplier_order_no": row.supplier_order_no,
        "previous_date": row.previous_date.isoformat() if row.previous_date else None,
        "new_date": row.new_date.isoformat() if row.new_date else None,
        "bc_status": row.bc_status,
        "bc_error": row.bc_error,
        "detail": row.detail,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def list_confirmations(db: Session, limit: int = 200) -> List[dict]:
    rows = (
        db.query(SupplierConfirmation)
        .order_by(SupplierConfirmation.id.desc())
        .limit(limit)
        .all()
    )
    return [
        {
            "id": row.id,
            "vendor_key": row.vendor_key,
            "supplier_order_no": row.supplier_order_no,
            "our_po_number": row.our_po_number,
            "our_so_numbers": row.our_so_numbers or [],
            "expected_receipt_date": row.expected_receipt_date.isoformat() if row.expected_receipt_date else None,
            "source": row.source,
            "sender_email": row.sender_email,
            "subject": row.subject,
            "status": row.status,
            "mail_status": row.mail_status,
            "mail_status_label": MAIL_STATUS_LABELS.get(row.mail_status or "", ""),
            "source_web_link": row.source_web_link,
            "status_at": row.status_at.isoformat() if row.status_at else None,
        }
        for row in rows
    ]


def _bc_change_dict(row: SupplierBcChange) -> dict:
    labels = {
        "expected_receipt_date": "Expected receipt date",
        "vendor_order_no": "Vendor Order No.",
    }
    return {
        "id": row.id,
        "po_number": row.po_number,
        "field_name": row.field_name,
        "field_label": labels.get(row.field_name, row.field_name),
        "current_value": row.current_value,
        "proposed_value": row.proposed_value,
        "supplier_order_no": row.supplier_order_no,
        "source_email_id": row.source_email_id,
        "source_web_link": row.source_web_link,
        "subject": row.subject,
        "status": row.status,
        "bc_error": row.bc_error,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "approved_at": row.approved_at.isoformat() if row.approved_at else None,
    }


def list_bc_changes(db: Session, *, include_closed: bool = False, limit: int = 200) -> List[dict]:
    if "supplier_bc_changes" not in _tables(db):
        return []
    query = db.query(SupplierBcChange)
    if not include_closed:
        query = query.filter(SupplierBcChange.status.in_(["pending", "failed"]))
    rows = query.order_by(SupplierBcChange.id.desc()).limit(limit).all()
    return [_bc_change_dict(row) for row in rows]


def approve_bc_change(db: Session, change_id: int, user_id: Optional[int] = None) -> dict:
    """Write one queued field to Business Central. This is the only write."""
    if "supplier_bc_changes" not in _tables(db):
        raise LookupError("Supplier changes are not available")
    row = db.query(SupplierBcChange).filter_by(id=change_id).one_or_none()
    if row is None:
        raise LookupError("That change was not found")
    if row.status == "written":
        return _bc_change_dict(row)
    if row.status == "rejected":
        raise ValueError("That change was rejected")
    if row.status not in {"pending", "failed"}:
        raise ValueError("That change is not waiting for approval")
    try:
        if row.field_name == "expected_receipt_date":
            new_date = parse_date(row.proposed_value)
            if new_date is None:
                raise ValueError("The proposed receipt date is not a date")
            result = _write_expected_date(row.po_number, new_date)
            wrote = bool(result["updated"])
            _log_change(
                db,
                po_number=row.po_number,
                supplier_order_no=row.supplier_order_no,
                previous=parse_date(row.current_value),
                new_date=new_date,
                bc_status="written" if wrote else "unchanged",
                detail=(
                    f"Approved. Patched expectedReceiptDate on {len(result['updated'])} line(s)."
                    if wrote else "Approved. No outstanding line needed a new date."
                ),
            )
            tracked = _tracked_po(db, row.po_number)
            if tracked is not None:
                tracked.expected_date = new_date
                tracked.supplier_promised_date = new_date
                tracked.updated_at = datetime.utcnow()
        elif row.field_name == "vendor_order_no":
            bc_client.set_purchase_order_vendor_order_no(row.po_number, row.proposed_value)
            tracked = _tracked_po(db, row.po_number)
            if tracked is not None:
                tracked.vendor_order_no = row.proposed_value[:40]
                tracked.updated_at = datetime.utcnow()
        else:
            raise ValueError(f"Unknown Business Central field {row.field_name}")
    except Exception as exc:
        row.status = "failed"
        row.bc_error = str(exc)[:2000]
        row.updated_at = datetime.utcnow()
        db.flush()
        raise
    row.status = "written"
    row.bc_error = None
    row.approved_at = datetime.utcnow()
    row.approved_by_user_id = user_id
    row.updated_at = datetime.utcnow()
    db.flush()
    return _bc_change_dict(row)


def reject_bc_change(db: Session, change_id: int, user_id: Optional[int] = None) -> dict:
    """Drop one queued change. Does not call Business Central."""
    if "supplier_bc_changes" not in _tables(db):
        raise LookupError("Supplier changes are not available")
    row = db.query(SupplierBcChange).filter_by(id=change_id).one_or_none()
    if row is None:
        raise LookupError("That change was not found")
    if row.status == "written":
        raise ValueError("That change is already in Business Central")
    if row.status != "rejected":
        row.status = "rejected"
        row.approved_at = datetime.utcnow()
        row.approved_by_user_id = user_id
        row.updated_at = datetime.utcnow()
        db.flush()
    return _bc_change_dict(row)


def freight_pickup_flags(db: Session, today: Optional[date] = None) -> List[dict]:
    """Ready-for-pickup purchase orders with no freight booked after 2 business days."""
    today = today or date.today()
    if "supplier_confirmations" not in _tables(db):
        return []
    tracker = {}
    if "ops_tracked_pos" in _tables(db):
        for tracked in db.query(_tracked_model()).all():
            key = po_base(tracked.po_number) or tracked.po_number
            tracker[key] = tracked
    flags = []
    seen = set()
    rows = (
        db.query(SupplierConfirmation)
        .filter(SupplierConfirmation.mail_status == "ready_for_pickup")
        .filter(SupplierConfirmation.our_po_number.isnot(None))
        .all()
    )
    for row in rows:
        number = po_base(row.our_po_number) or row.our_po_number
        if not number or number in seen:
            continue
        tracked = tracker.get(number)
        if tracked is not None:
            if not tracked.bc_open or tracked.fully_received or tracked.freight_booked_at:
                continue
            if tracked.supplier_status and tracked.supplier_status != "ready_for_pickup":
                continue
            anchor = tracked.supplier_status_at or row.status_at or row.updated_at
            vendor = tracked.vendor_name or row.vendor_key
            link = tracked.source_email_url or row.source_web_link
        else:
            anchor = row.status_at or row.updated_at
            vendor = row.vendor_key
            link = row.source_web_link
        if anchor is None:
            continue
        anchor_day = anchor.date() if isinstance(anchor, datetime) else anchor
        days = business_days_between(anchor_day, today)
        if days < FREIGHT_WAIT_BUSINESS_DAYS:
            continue
        seen.add(number)
        flags.append({
            "po_number": number,
            "vendor": vendor or "",
            "supplier_order_no": row.supplier_order_no,
            "ready_on": anchor_day.isoformat(),
            "business_days": days,
            "source_email_url": link,
            "reason": f"Ready for pickup for {days} business days and freight is not booked",
        })
    flags.sort(key=lambda item: (item["ready_on"], item["po_number"]))
    return flags


def _tracked_model():
    from app.db.models import OpsTrackedPo
    return OpsTrackedPo


def mark_freight_booked(db: Session, po_number: str, actor=None) -> dict:
    """Record that freight is booked. A second call keeps the original time."""
    number = po_base(po_number) or (po_number or "").strip().upper()
    row = _tracked_po(db, number)
    if row is None:
        raise LookupError(f"No tracked purchase order {number}")
    if row.freight_booked_at is None:
        row.freight_booked_at = datetime.utcnow()
        row.updated_at = datetime.utcnow()
        if "ops_activity" in _tables(db):
            from app.services.ops_tracker_service import Actor, record_activity
            record_activity(
                db,
                event_type="freight_booked",
                body=f"Freight booked for {number}.",
                po_number=number,
                vendor_name=row.vendor_name,
                actor=actor or Actor(email="portal", source="portal"),
                dedupe_key=f"freight-booked:{number}:{row.freight_booked_at.isoformat()}",
            )
    db.flush()
    return {
        "po_number": number,
        "freight_booked_at": row.freight_booked_at.isoformat() if row.freight_booked_at else None,
    }


def pending_customer_updates(db: Session) -> List[dict]:
    if "ops_outbound_messages" not in _tables(db):
        return []
    rows = (
        db.query(OpsOutboundMessage)
        .filter(OpsOutboundMessage.kind == "customer_update")
        .filter(OpsOutboundMessage.status == "pending")
        .order_by(OpsOutboundMessage.id.desc())
        .all()
    )
    out = []
    for row in rows:
        ctx = row.context_json or {}
        out.append({
            "id": row.id,
            "so_number": row.so_number,
            "customer_name": ctx.get("customer_name"),
            "po_number": row.po_number,
            "po_numbers": ctx.get("po_numbers") or [],
            "new_date": ctx.get("new_date"),
            "subject": row.subject,
            "body_text": row.body_text,
            "to_email": row.to_email,
            "status": row.status,
            "reason": ctx.get("reason"),
        })
    return out


def dispatch_summary(
    db: Session,
    *,
    sales_orders: Optional[Sequence[dict]] = None,
    purchase_orders: Optional[Sequence[dict]] = None,
    today: Optional[date] = None,
) -> dict:
    """Portal payload. Business Central failures come back as an error string."""
    bc_error = None
    if purchase_orders is None:
        try:
            purchase_orders = bc_client.get_open_purchase_orders_with_lines()
        except Exception as exc:
            purchase_orders = []
            bc_error = str(exc)[:500]
    if sales_orders is None:
        try:
            sales_orders = bc_client.get_open_sales_orders_with_lines()
        except Exception as exc:
            sales_orders = []
            bc_error = bc_error or str(exc)[:500]
    ensure_oregan_seed(db)
    try:
        from app.services.customer_update_drafts import sync_past_due_customer_drafts

        def _customer_card(number: str):
            try:
                row = bc_client.get_customer_by_number(number)
            except Exception:
                return None
            if not row:
                return None
            return {"email": row.get("email"), "name": row.get("displayName") or ""}

        sync_past_due_customer_drafts(
            db,
            sales_orders or [],
            today=today,
            customer_lookup=_customer_card,
        )
    except Exception as exc:
        logger.warning("[SupplierConfirm] customer drafts skipped: %s", exc)
    db.commit()
    links, dates = confirmation_links(db)
    from app.services.late_orders import classify_late_sales_orders
    late = classify_late_sales_orders(
        sales_orders or [],
        purchase_orders or [],
        today=today,
        extra_links=links,
        confirmed_po_dates=dates,
    )
    review = {
        "threads": [],
        "overdue_receipts": [],
        "unlinked_orders": [],
        "stock_checked": False,
    }
    try:
        from app.services.ops_daily_review import build_daily_review
        on_hand = _cached_on_hand(db)
        review = build_daily_review(
            db,
            sales_orders or [],
            apply_portal_sent_dates(db, purchase_orders or []),
            today=today,
            on_hand=on_hand,
            stock_checked=on_hand is not None,
            read_mail=False,
            confirmed_dates=dates,
        )
    except Exception as exc:
        logger.warning("[SupplierConfirm] daily review skipped: %s", exc)
    return {
        "late": late,
        "flags": flags_for_purchase_orders(db, purchase_orders or [], today=today),
        "follow_ups": review.get("threads") or [],
        "overdue_receipts": review.get("overdue_receipts") or [],
        "unlinked_orders": review.get("unlinked_orders") or [],
        "stock_checked": bool(review.get("stock_checked")),
        "confirmations": list_confirmations(db),
        "date_changes": list_changes(db),
        "bc_changes": list_bc_changes(db),
        "freight_flags": freight_pickup_flags(db, today=today),
        "customer_updates": pending_customer_updates(db),
        "bc_error": bc_error,
        "flags_enabled": {
            "supplier_confirm_intake": bool(settings.SUPPLIER_CONFIRM_INTAKE_ENABLED),
            "supplier_confirm_bc_write": bool(settings.SUPPLIER_CONFIRM_BC_WRITE),
            "packing_slip_enabled": bool(settings.PACKING_SLIP_ENABLED),
            "packing_slip_auto_send": bool(settings.PACKING_SLIP_AUTO_SEND),
        },
    }
