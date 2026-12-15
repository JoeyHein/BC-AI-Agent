"""Acknowledgement reminders and the vendor communications log.

The row stays blue when an acknowledgement is late. Only the ack cell
turns red. Emails stay off until ACK_REMINDER_EMAILS_ENABLED is true.
A dry run writes the same log with dry_run set, and does not send.

Vendor contacts live in backend/data/order_board_vendor_contacts.json.
Elton mail never goes to Erin. A vendor with no address gets the red
cell and no email. Guardian 3PL stock asks them to confirm, not to ship.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import (
    OrderBoardAckReminder,
    OrderBoardCommunication,
    OrderBoardOrder,
    OrderBoardOverride,
    OrderBoardPoLink,
)
from app.services.late_orders import parse_date
from app.services.order_board_status import ack_token, classify_row

logger = logging.getLogger(__name__)

EDMONTON = ZoneInfo("America/Edmonton")
MAILBOX = "joey@opendc.ca"
GRACE_DAYS = 3
REPEAT = timedelta(hours=48)
CONTACTS_PATH = Path(__file__).resolve().parents[2] / "data" / "order_board_vendor_contacts.json"
BACKFILL_PATH = Path(__file__).resolve().parents[2] / "data" / "order_board_ack_backfill.json"
GUARDIAN_3PL = (
    "Open Distribution purchase from your 3PL stock in Redcliff (no shipment needed). "
    "Please confirm with your SO number."
)
_HOLD = {
    "on_hold": "on_hold",
    "hold": "on_hold",
    "onhold": "on_hold",
    "no_ack": "no_ack",
    "no_ack_needed": "no_ack",
    "noack": "no_ack",
    "": None,
    "none": None,
    "clear": None,
}
_TPL = re.compile(r"\b3\s*pl\b|redcliff", re.IGNORECASE)
_PO_RE = re.compile(r"\bPO-?\s*(\d{3,8})\b", re.IGNORECASE)
_SLIP_RE = re.compile(r"packing\s*slip|pick\s*ticket", re.IGNORECASE)
_INVOICE_RE = re.compile(r"\binvoice\b", re.IGNORECASE)
_REVISION_RE = re.compile(r"\brevis", re.IGNORECASE)
_ETA_RE = re.compile(r"\beta\b|expected|ready date", re.IGNORECASE)
_ACK_RE = re.compile(r"acknowledge|acknowledgement|\back\b|s-?\s*ord", re.IGNORECASE)


def edmonton_today(now: Optional[datetime] = None) -> date:
    moment = now or datetime.now(EDMONTON)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(EDMONTON).date()


def _aware(now: Optional[datetime]) -> datetime:
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def normalize_ack_hold(value) -> Optional[str]:
    if value is True:
        return "on_hold"
    if value is False or value is None:
        return None
    text = str(value).strip().lower().replace("-", "_").replace(" ", "_")
    if text not in _HOLD:
        raise ValueError("ack_hold must be on_hold, no_ack, or empty")
    return _HOLD[text]


def ack_is_held(value) -> bool:
    try:
        return normalize_ack_hold(value) in {"on_hold", "no_ack"}
    except ValueError:
        return bool(str(value or "").strip())


def ack_overdue_days(link: dict, today: date) -> Optional[int]:
    """Days since the vendor was emailed, when a blue row still has no ack.

    Unsent purchase orders are not reminded. The three days start at
    ``sent_at`` (the email, or the date a person entered), not the PO date.
    """
    if link.get("ignored") or ack_is_held(link.get("ack_hold")) or not link.get("po_sent"):
        return None
    sent_on = _as_date(link.get("sent_at") or link.get("email_sent_at") or link.get("po_sent_on"))
    if sent_on is None or today <= sent_on + timedelta(days=GRACE_DAYS):
        return None
    if _has_ack(link):
        return None
    colour, _badges = classify_row(
        stock=str(link.get("stock") or "none"),
        has_po=True,
        sent=True,
        received=str(link.get("received_status") or "") == "Received",
        upwardor=bool(link.get("upwardor")),
        packing_slip_in=bool(link.get("packing_slip_in")),
        receiving=str(link.get("po_status") or "").strip().lower() == "released",
        partial=str(link.get("received_status") or "") == "Partial",
    )
    if colour != "blue":
        return None
    return (today - sent_on).days


_NOT_AN_ACK = {"pending", "—", "-", "none", "n/a", "na", "tbd", "no ack"}


def _ack_text(value) -> str:
    text = str(value or "").strip()
    if text.lower() in _NOT_AN_ACK:
        return ""
    return text


def _has_ack(link: dict) -> bool:
    return bool(_ack_text(link.get("ack_override")) or _ack_text(link.get("vendor_ack")))


def _as_date(value):
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return parse_date(value)


def load_contacts(path: Optional[Path] = None) -> list:
    raw = json.loads((path or CONTACTS_PATH).read_text(encoding="utf-8"))
    cleaned = []
    for row in raw:
        vendor = dict(row)
        vendor["to"] = _without_erin(vendor.get("to") or [])
        vendor["cc"] = _without_erin(vendor.get("cc") or [])
        cleaned.append(vendor)
    return cleaned


def _without_erin(addresses) -> list:
    kept = []
    for address in addresses or []:
        text = str(address or "").strip()
        local = text.split("@", 1)[0].lower()
        if not text or "erin" in local:
            continue
        kept.append(text)
    return kept


def match_vendor(name: str, number: str, contacts: Optional[list] = None) -> Optional[dict]:
    contacts = contacts if contacts is not None else load_contacts()
    number_u = str(number or "").strip().upper()
    blob = str(name or "").lower()
    for vendor in contacts:
        tokens = [str(token).strip() for token in vendor.get("match") or []]
        if number_u and number_u in {token.upper() for token in tokens}:
            return vendor
        for token in tokens:
            if len(token) < 3:
                continue
            if re.search(rf"\b{re.escape(token.lower())}\b", blob):
                return vendor
        for domain in vendor.get("domains") or []:
            if domain and domain.lower() in blob:
                return vendor
    return None


def is_tpl_stock(link: dict) -> bool:
    if link.get("tpl_stock"):
        return True
    blob = f"{link.get('item_summary') or ''} {link.get('note') or ''}"
    return bool(_TPL.search(blob))


def reminder_body(vendor: dict, purchase_orders: list) -> str:
    lines = [
        "Could you please send the acknowledgement / order number for the following POs:",
        "",
    ]
    for po in purchase_orders:
        summary = str(po.get("summary") or "").strip()
        line = "  ".join(part for part in (po.get("po_number"), po.get("po_date") or "", summary) if part)
        if vendor.get("key") == "guardian" and po.get("tpl_stock"):
            line = f"{line} — {GUARDIAN_3PL}"
        lines.append(line)
    lines.extend(["", "Thanks, Joey, Open Distribution Company Inc."])
    return "\n".join(lines)


def due_for_reminder(last_sent_at: Optional[datetime], now: datetime) -> bool:
    if last_sent_at is None:
        return True
    if last_sent_at.tzinfo is None:
        last_sent_at = last_sent_at.replace(tzinfo=timezone.utc)
    return _aware(now) - last_sent_at.astimezone(timezone.utc) >= REPEAT


def mail_path() -> str:
    if settings.GRAPH_TENANT_ID and settings.GRAPH_CLIENT_ID and settings.GRAPH_CLIENT_SECRET:
        return "graph"
    if getattr(settings, "NOTIFICATION_SENDER_EMAIL", None):
        return "notification"
    return "none"


def plan_reminders(db: Session, now: Optional[datetime] = None, contacts: Optional[list] = None) -> dict:
    moment = _aware(now)
    today = edmonton_today(moment)
    contacts = contacts if contacts is not None else load_contacts()
    stock = {
        row.so_number: (row.stock or "none")
        for row in db.query(OrderBoardOverride).all()
    }
    orders = {row.so_number: row for row in db.query(OrderBoardOrder).all()}
    last_sent = _last_real_reminder(db)
    grouped: dict = {}
    unmatched = []
    seen = set()
    for link in db.query(OrderBoardPoLink).all():
        if link.po_number in seen or link.ignored:
            continue
        siblings = [
            row for row in db.query(OrderBoardPoLink).filter(OrderBoardPoLink.po_number == link.po_number).all()
            if not row.ignored
        ]
        seen.add(link.po_number)
        if any(ack_is_held(row.ack_hold) for row in siblings):
            continue
        chosen = None
        days = None
        for row in siblings:
            order = orders.get(row.so_number)
            payload = _link_payload(row, order, stock.get(row.so_number, "none"))
            found = ack_overdue_days(payload, today)
            if found is None:
                continue
            chosen = row
            days = found
        if chosen is None:
            continue
        if not due_for_reminder(last_sent.get(chosen.po_number), moment):
            continue
        vendor = match_vendor(chosen.vendor_name or "", chosen.vendor_number or "", contacts)
        item = {
            "po_number": chosen.po_number,
            "po_date": chosen.po_order_date.isoformat() if chosen.po_order_date else "",
            "days": days,
            "summary": chosen.item_summary or "",
            "tpl_stock": any(is_tpl_stock(_link_payload(row, orders.get(row.so_number), stock.get(row.so_number, "none"))) for row in siblings),
            "sales_orders": sorted({row.so_number for row in siblings}),
            "vendor_name": chosen.vendor_name or "",
        }
        if vendor is None or not vendor.get("to"):
            item["vendor_key"] = (vendor or {}).get("key")
            unmatched.append(item)
            continue
        bucket = grouped.setdefault(vendor["key"], {"vendor": vendor, "purchase_orders": []})
        bucket["purchase_orders"].append(item)
    groups = []
    for key, bucket in grouped.items():
        vendor = bucket["vendor"]
        orders_out = bucket["purchase_orders"]
        groups.append({
            "vendor_key": key,
            "vendor_label": vendor.get("label") or key,
            "to": _without_erin(vendor.get("to") or []),
            "cc": _without_erin(vendor.get("cc") or []),
            "subject": f"Acknowledgement needed — {vendor.get('label') or key}",
            "body": reminder_body(vendor, orders_out),
            "would_send": True,
            "purchase_orders": orders_out,
        })
    return {
        "enabled": bool(settings.ACK_REMINDER_EMAILS_ENABLED),
        "mail_path": mail_path(),
        "today": today.isoformat(),
        "groups": groups,
        "unmatched": unmatched,
    }


def run_ack_reminders(
    db: Session,
    now: Optional[datetime] = None,
    *,
    sender=None,
    enabled: Optional[bool] = None,
    contacts: Optional[list] = None,
) -> dict:
    """Send one email per vendor, or log the dry run when the flag is off."""
    moment = _aware(now)
    plan = plan_reminders(db, moment, contacts)
    sending = bool(settings.ACK_REMINDER_EMAILS_ENABLED) if enabled is None else bool(enabled)
    plan["enabled"] = sending
    plan["dry_run"] = not sending
    plan["sent"] = 0
    if not sending:
        _log_groups(db, plan["groups"], moment, dry_run=True)
        db.commit()
        return plan
    sent = 0
    for group in plan["groups"]:
        try:
            path = sender(group) if sender is not None else deliver(group)
        except Exception as exc:
            logger.warning("Ack reminder to %s failed: %s", group.get("vendor_key"), exc)
            group["error"] = str(exc)[:300]
            continue
        group["mail_path"] = path or mail_path()
        _log_groups(db, [group], moment, dry_run=False)
        _log_reminder_communications(db, group, moment)
        sent += 1
    plan["sent"] = sent
    db.commit()
    return plan


def deliver(group: dict) -> str:
    path = mail_path()
    if path == "graph":
        _send_graph(group)
        return "graph"
    if path == "notification":
        _send_notification(group)
        return "notification"
    raise RuntimeError("No mail path is configured")


def _send_graph(group: dict) -> None:
    from app.integrations.email.client import graph_client
    message = {
        "subject": group["subject"],
        "body": {"contentType": "Text", "content": group["body"]},
        "toRecipients": [{"emailAddress": {"address": address}} for address in group["to"]],
        "replyTo": [{"emailAddress": {"address": MAILBOX}}],
    }
    if group.get("cc"):
        message["ccRecipients"] = [{"emailAddress": {"address": address}} for address in group["cc"]]
    graph_client._make_request(
        "POST",
        f"users/{MAILBOX}/sendMail",
        json={"message": message, "saveToSentItems": True},
    )


def _send_notification(group: dict) -> None:
    from app.services.notification_service import notification_service
    ok = notification_service.send_email(
        group["to"],
        group["subject"],
        group["body"],
        is_html=False,
        reply_to=MAILBOX,
        cc=group.get("cc") or None,
    )
    if not ok:
        raise RuntimeError("Notification mailer did not send")


def _last_real_reminder(db: Session) -> dict:
    found = {}
    rows = (
        db.query(OrderBoardAckReminder)
        .filter(OrderBoardAckReminder.dry_run.is_(False))
        .all()
    )
    for row in rows:
        current = found.get(row.po_number)
        if current is None or (row.sent_at and row.sent_at > current):
            found[row.po_number] = row.sent_at
    return found


def _log_groups(db: Session, groups: list, now: datetime, *, dry_run: bool) -> None:
    for group in groups:
        recipients = ", ".join([*(group.get("to") or []), *(group.get("cc") or [])])
        for po in group.get("purchase_orders") or []:
            db.add(OrderBoardAckReminder(
                po_number=po["po_number"],
                vendor_key=group.get("vendor_key"),
                vendor_name=group.get("vendor_label"),
                recipients=recipients,
                subject=group.get("subject"),
                sent_at=now.replace(tzinfo=None),
                dry_run=dry_run,
            ))


def _log_reminder_communications(db: Session, group: dict, now: datetime) -> None:
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    for po in group.get("purchase_orders") or []:
        for so in po.get("sales_orders") or [""]:
            record_communication(
                db,
                po_number=po["po_number"],
                so_number=so,
                direction="outbound",
                occurred_at=now.replace(tzinfo=None),
                from_address=MAILBOX,
                to_addresses=list(group.get("to") or []),
                subject=group.get("subject") or "",
                snippet=(group.get("body") or "")[:240],
                message_id=f"reminder:{group.get('vendor_key')}:{po['po_number']}:{stamp}",
                web_link="",
                attachments=[],
                kind="reminder",
                vendor_key=group.get("vendor_key") or "",
            )


def _link_payload(link: OrderBoardPoLink, order, stock: str) -> dict:
    return {
        "ignored": link.ignored,
        "ack_hold": link.ack_hold,
        "po_sent": link.po_sent,
        "received_status": link.received_status,
        "upwardor": link.upwardor,
        "packing_slip_in": link.packing_slip_in,
        "ack_override": link.ack_override,
        "vendor_ack": link.vendor_ack,
        "po_order_date": link.po_order_date,
        "po_sent_on": link.po_sent_on,
        "email_sent_at": link.email_sent_at,
        "po_status": link.po_status,
        "stock": stock,
        "tpl_stock": link.tpl_stock,
        "item_summary": link.item_summary,
        "note": link.note,
        "so_number": link.so_number if order is None or order.in_bc else link.so_number,
    }


def set_po_flags(
    db: Session,
    po_number: str,
    *,
    ack_hold_set: bool = False,
    ack_hold: Optional[str] = None,
    tpl_stock_set: bool = False,
    tpl_stock: bool = False,
) -> list:
    rows = db.query(OrderBoardPoLink).filter(OrderBoardPoLink.po_number == po_number).all()
    if not rows:
        raise ValueError("That purchase order is not on the board")
    for row in rows:
        if ack_hold_set:
            row.ack_hold = ack_hold
        if tpl_stock_set:
            row.tpl_stock = bool(tpl_stock)
        row.updated_at = datetime.utcnow()
    return rows


def po_numbers_in(text: str) -> list:
    found = []
    for match in _PO_RE.finditer(text or ""):
        number = f"PO-{int(match.group(1)):06d}"
        if number not in found:
            found.append(number)
    return found


def is_placeholder_ack(value) -> bool:
    text = str(value or "").strip().lower()
    return text in _NOT_AN_ACK or text in {"ack: pending", "ack pending"}


def is_ack_number(value) -> bool:
    """A vendor order number, not a sentence and not the word pending."""
    text = str(value or "").strip()
    if not text or is_placeholder_ack(text):
        return False
    if ack_token(text):
        return True
    if " by " in text.lower():
        return False
    return bool(re.search(r"\d{2,}", text)) and len(text) <= 40


def _attachment_names(message: dict) -> list:
    names = []
    for item in message.get("attachments") or []:
        if isinstance(item, str):
            names.append(item)
        else:
            names.append(str(item.get("name") or ""))
    return [name for name in names if name]


def _evidence_lines(message: dict) -> list:
    subject = str(message.get("subject") or "")
    body = message.get("bodyPreview") or ""
    if isinstance(message.get("body"), dict):
        body = message["body"].get("content") or body
    lines = [subject]
    lines.extend(str(body).splitlines())
    lines.extend(_attachment_names(message))
    return lines


def paired_ack(message: dict, po_number: str) -> Optional[str]:
    """The ack that belongs to this PO, or '' when the PO is named without one.

    None means this message does not name the purchase order. One S-ORD
    is not copied onto every PO in the message. It attaches when the PO
    is the only one named, or the PO and the ack share a line or a filename.
    """
    lines = _evidence_lines(message)
    whole = "\n".join(lines)
    numbers = po_numbers_in(whole)
    if po_number not in numbers:
        return None
    def tokens(text: str) -> list:
        found = []
        for match in re.finditer(r"\bS-?\s*ORD\s*(\d{3,8})\b", text or "", re.IGNORECASE):
            token = f"S-ORD{match.group(1)}"
            if token not in found:
                found.append(token)
        return found
    if len(numbers) == 1:
        found = tokens(whole)
        return found[0] if found else ""
    for line in lines:
        if po_number not in po_numbers_in(line):
            continue
        found = tokens(line)
        if len(po_numbers_in(line)) == 1 and found:
            return found[0]
    return ""


def slip_evidence(message: dict) -> bool:
    """A packing slip or pick ticket in the subject or an attachment name.

    The word shipped in the body is not a ship notice. 'not yet shipped'
    is not one either.
    """
    blob = "\n".join([str(message.get("subject") or ""), *_attachment_names(message)])
    return bool(_SLIP_RE.search(blob))


def _header_names_po(message: dict, po_number: str) -> bool:
    """Subject or attachment, including Business Central's Purchase Order PO-00xxxx."""
    blob = "\n".join([str(message.get("subject") or ""), *_attachment_names(message)])
    return po_number in po_numbers_in(blob)


def vendor_send(message: dict, po_number: str) -> Optional[dict]:
    """An opendc.ca Sent Items message that names this PO to the vendor.

    The PO has to be in the subject or an attachment name. That is how
    Business Central sends ``Purchase Order PO-00xxxx``. A copy that only
    went back to joey@opendc.ca does not count.
    """
    if not _header_names_po(message, po_number):
        return None
    sender = _sender(message)
    folder = str(message.get("folder") or "").lower()
    if sender and not sender.endswith("@opendc.ca") and not message.get("sent_by_us"):
        return None
    if not sender.endswith("@opendc.ca") and "sent" not in folder and not message.get("sent_by_us"):
        return None
    recipients = _recipients(message)
    external = [address for address in recipients if address and not address.endswith("@opendc.ca")]
    if recipients and not external:
        return None
    return {
        "sent_at": _message_time(message),
        "recipients": ", ".join(external),
        "web_link": str(message.get("webLink") or message.get("web_link") or ""),
        "source": "email",
    }


def vendor_reply(message: dict, po_number: str) -> Optional[dict]:
    """A vendor's own reply that names this purchase order."""
    if po_number not in po_numbers_in("\n".join(_evidence_lines(message))):
        return None
    sender = _sender(message)
    if not sender or sender.endswith("@opendc.ca") or "@" not in sender:
        return None
    if str(message.get("id") or message.get("message_id") or "").startswith("audit:"):
        return None
    return {
        "sent_at": _message_time(message),
        "recipients": sender,
        "web_link": str(message.get("webLink") or message.get("web_link") or ""),
        "source": "vendor_reply",
    }


def _self_only(sender: str, recipients: list) -> bool:
    if sender != MAILBOX or not recipients:
        return False
    return all(address == MAILBOX for address in recipients)


def message_kind(message: dict, text: str) -> str:
    folder = str(message.get("folder") or "").lower()
    outbound = "sent" in folder
    if outbound and _ACK_RE.search(text) and "could you please send the acknowledgement" in text.lower():
        return "reminder"
    if slip_evidence(message):
        return "packing_slip"
    if _INVOICE_RE.search(text):
        return "invoice"
    if _REVISION_RE.search(text):
        return "revision"
    if _ETA_RE.search(text):
        return "eta"
    if _ACK_RE.search(text) or ack_token(text):
        return "ack"
    if re.search(r"order confirmation|confirmed", text or "", re.IGNORECASE):
        return "confirmation"
    return "other"


def record_communications(db: Session, messages: list) -> int:
    """Store vendor mail that names a purchase order. Sent and inbox both count."""
    links = db.query(OrderBoardPoLink).all()
    by_po: dict = {}
    for link in links:
        by_po.setdefault(link.po_number, []).append(link)
    added = 0
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        text = _message_text(message)
        numbers = po_numbers_in(text)
        if not numbers:
            token = ack_token(text)
            if token:
                for link in links:
                    if ack_token(link.ack_override or "") == token or ack_token(link.vendor_ack or "") == token:
                        numbers = [link.po_number]
                        break
        for po_number in numbers:
            rows = by_po.get(po_number) or [None]
            for link in rows:
                so = link.so_number if link is not None else ""
                if record_communication(
                    db,
                    po_number=po_number,
                    so_number=so,
                    direction=_direction(message),
                    occurred_at=_message_time(message),
                    from_address=_sender(message),
                    to_addresses=_recipients(message),
                    subject=str(message.get("subject") or "")[:300],
                    snippet=_snippet(message),
                    message_id=_message_id(message),
                    web_link=str(message.get("webLink") or message.get("web_link") or ""),
                    attachments=_attachments(message),
                    kind=message_kind(message, text),
                    vendor_key=_vendor_key(message, link),
                ):
                    added += 1
                    if link is not None:
                        _apply_message_to_link(link, message, text)
    db.flush()
    return added


def record_communication(db: Session, **fields) -> bool:
    message_id = str(fields.get("message_id") or "").strip()
    po_number = str(fields.get("po_number") or "").strip()
    so_number = str(fields.get("so_number") or "")
    if not message_id or not po_number:
        return False
    existing = (
        db.query(OrderBoardCommunication)
        .filter(
            OrderBoardCommunication.message_id == message_id,
            OrderBoardCommunication.po_number == po_number,
            OrderBoardCommunication.so_number == so_number,
        )
        .one_or_none()
    )
    if existing is not None:
        return False
    names = []
    refs = []
    for attachment in fields.get("attachments") or []:
        if isinstance(attachment, str):
            names.append(attachment)
            refs.append({"name": attachment})
            continue
        name = str(attachment.get("name") or "")
        if name:
            names.append(name)
        refs.append({
            "name": name,
            "id": attachment.get("id") or "",
            "content_type": attachment.get("contentType") or attachment.get("content_type") or "",
            "size": attachment.get("size"),
            "reference": attachment.get("reference") or "",
        })
    db.add(OrderBoardCommunication(
        po_number=po_number,
        so_number=so_number,
        direction=fields.get("direction") or "inbound",
        occurred_at=fields.get("occurred_at"),
        from_address=fields.get("from_address") or "",
        to_addresses=", ".join(fields.get("to_addresses") or []),
        subject=fields.get("subject") or "",
        snippet=(fields.get("snippet") or "")[:500],
        message_id=message_id,
        web_link=fields.get("web_link") or "",
        attachment_names=", ".join(names),
        attachment_refs=json.dumps(refs),
        kind=fields.get("kind") or "other",
        vendor_key=fields.get("vendor_key") or "",
    ))
    return True


def public_communication(row: OrderBoardCommunication) -> dict:
    try:
        refs = json.loads(row.attachment_refs or "[]")
    except json.JSONDecodeError:
        refs = []
    return {
        "po_number": row.po_number,
        "so_number": row.so_number,
        "direction": row.direction,
        "occurred_at": row.occurred_at.isoformat() if row.occurred_at else None,
        "from": row.from_address or "",
        "to": row.to_addresses or "",
        "subject": row.subject or "",
        "snippet": row.snippet or "",
        "message_id": row.message_id,
        "web_link": row.web_link or "",
        "attachment_names": [name for name in (row.attachment_names or "").split(", ") if name],
        "attachments": refs,
        "kind": row.kind,
    }


def apply_ack_backfill(db: Session, path: Optional[Path] = None) -> dict:
    """Record the audit acks once. A later staff edit is left alone.

    Unconfirmed numbers are not written. An audit row marks the purchase
    order done so the next sync does not put a cleared hold back.
    """
    payload = json.loads((path or BACKFILL_PATH).read_text(encoding="utf-8"))
    applied = 0
    held = 0
    waiting = []
    for row in payload.get("acks") or []:
        if _apply_audit(db, row, kind="ack"):
            applied += 1
        else:
            waiting.append(row["po_number"])
    for row in payload.get("holds") or []:
        if _apply_audit(db, row, kind="hold"):
            held += 1
        else:
            waiting.append(row["po_number"])
    return {
        "acks": applied,
        "holds": held,
        "waiting": waiting,
        "unconfirmed": [row["po_number"] for row in payload.get("unconfirmed") or []],
    }


def _place_audit_number(link: OrderBoardPoLink, ack: str, ack_on) -> None:
    """Fill a missing or pending ack. Leave a real staff sentence in place."""
    if is_ack_number(link.ack_override) and not _same_or_empty_ack(link.ack_override, ack):
        return
    current = link.vendor_ack or ""
    if is_placeholder_ack(current) or not current.strip() or _same_or_empty_ack(current, ack):
        link.vendor_ack = ack
        if link.vendor_ack_on is None:
            link.vendor_ack_on = ack_on
        if not is_ack_number(link.ack_override):
            link.ack_source = "audit"
    elif link.vendor_ack_on is None and _same_or_empty_ack(current, ack):
        link.vendor_ack_on = ack_on
    link.updated_at = datetime.utcnow()


def _same_or_empty_ack(current: Optional[str], audit: str) -> bool:
    text = (current or "").strip()
    if not text or is_placeholder_ack(text):
        return True
    left = ack_token(text) or text.lower()
    right = ack_token(audit) or audit.strip().lower()
    return left == right


def _apply_audit(db: Session, row: dict, *, kind: str) -> bool:
    po_number = row["po_number"]
    message_id = f"audit:{po_number}"
    links = db.query(OrderBoardPoLink).filter(OrderBoardPoLink.po_number == po_number).all()
    if not links:
        return False
    already = (
        db.query(OrderBoardCommunication)
        .filter(OrderBoardCommunication.message_id == message_id)
        .first()
    )
    note = str(row.get("note") or "").strip()
    ack = str(row.get("ack") or "").strip()
    ack_on = parse_date(row.get("ack_on"))
    if already is not None:
        if kind == "ack":
            for link in links:
                _place_audit_number(link, ack, ack_on)
        return True
    for link in links:
        if kind == "ack":
            _place_audit_number(link, ack, ack_on)
        if kind == "hold" and not link.ack_hold:
            link.ack_hold = normalize_ack_hold(row.get("ack_hold"))
        if note and not link.note:
            link.note = note
        link.updated_at = datetime.utcnow()
        record_communication(
            db,
            po_number=po_number,
            so_number=link.so_number,
            direction="inbound",
            occurred_at=datetime.combine(ack_on, datetime.min.time()) if ack_on else datetime.utcnow(),
            from_address=row.get("vendor") or "",
            to_addresses=[MAILBOX],
            subject=ack or row.get("ack_hold") or "Audit",
            snippet=note or ack,
            message_id=message_id,
            web_link="",
            attachments=[],
            kind="ack" if kind == "ack" else "other",
            vendor_key=(match_vendor(row.get("vendor") or "", "") or {}).get("key") or "",
        )
    return True


def _apply_message_to_link(link: OrderBoardPoLink, message: dict, text: str) -> None:
    when = _message_time(message)
    if slip_evidence(message):
        link.packing_slip_in = True
        link.packing_slip = link.packing_slip or "Packing slip in"
        if link.shipped_on is None and when is not None:
            link.shipped_on = when.date()
    token = paired_ack(message, link.po_number)
    if token and not is_ack_number(link.ack_override) and not is_ack_number(link.vendor_ack):
        link.vendor_ack = token
        link.vendor_ack_on = when.date() if when else link.vendor_ack_on
        link.ack_source = "email"
    link.updated_at = datetime.utcnow()


def apply_send_state(db: Session, messages: Optional[list] = None) -> dict:
    """Sent means the vendor received the purchase order.

    That is an outbound email, an acknowledgement number, a vendor reply
    that names the PO, or a packing slip. ``sent_at`` is the earliest of
    those dates. Business Central Open is not a send. A staff mark wins.
    """
    from app.db.models import OrderBoardPoNote
    evidence: dict = {}
    slips = set()

    def add(po_number: str, when, source: str, extra: Optional[dict] = None) -> None:
        evidence.setdefault(po_number, []).append({
            "sent_at": when,
            "source": source,
            **(extra or {}),
        })

    def take(message: dict) -> None:
        for po_number in po_numbers_in("\n".join(_evidence_lines(message))):
            hit = vendor_send(message, po_number)
            if hit:
                add(po_number, hit.get("sent_at"), "email", hit)
            reply = vendor_reply(message, po_number)
            if reply:
                add(po_number, reply.get("sent_at"), "vendor_reply", reply)
            if slip_evidence(message):
                slips.add(po_number)
                add(po_number, _message_time(message), "packing_slip", {
                    "web_link": str(message.get("webLink") or message.get("web_link") or ""),
                })

    for message in messages or []:
        if isinstance(message, dict):
            take(message)
    for comm in db.query(OrderBoardCommunication).all():
        take({
            "id": comm.message_id,
            "folder": "sentitems" if comm.direction == "outbound" else "inbox",
            "subject": comm.subject or "",
            "bodyPreview": comm.snippet or "",
            "from_address": comm.from_address or "",
            "to": [part.strip() for part in (comm.to_addresses or "").split(",") if part.strip()],
            "sentDateTime": comm.occurred_at,
            "web_link": comm.web_link or "",
            "attachments": [{"name": name} for name in (comm.attachment_names or "").split(", ") if name],
        })
    noted = {}
    for note in db.query(OrderBoardPoNote).all():
        status = f"{note.status or ''} {note.colour or ''}".lower()
        if note.sent or "pack" in status or note.colour == "purple":
            noted[note.po_number] = note
    for link in db.query(OrderBoardPoLink).all():
        if is_ack_number(link.vendor_ack) or is_ack_number(link.ack_override):
            when = link.vendor_ack_on or link.ack_on_override
            add(link.po_number, datetime.combine(when, datetime.min.time()) if when else None, "vendor_ack", {})
        chosen = _earliest(evidence.get(link.po_number) or [])
        note = noted.get(link.po_number)
        if link.sent_on_locked or (note is not None and note.sent):
            link.po_sent = True
            link.sent_on_locked = True
            link.sent_source = "staff"
        elif chosen:
            link.po_sent = True
            link.sent_source = chosen["source"]
            if chosen.get("sent_at") is not None:
                link.email_sent_at = chosen["sent_at"]
                link.po_sent_on = chosen["sent_at"].date() if hasattr(chosen["sent_at"], "date") else chosen["sent_at"]
            if chosen.get("recipients"):
                link.sent_to = chosen["recipients"]
            if chosen.get("web_link"):
                link.sent_message_link = chosen["web_link"]
        else:
            link.po_sent = False
            link.sent_source = None
            link.email_sent_at = None
            link.po_sent_on = None
            link.sent_to = None
            link.sent_message_link = None
        slip_note = note is not None and note.colour == "purple"
        if link.po_number in slips or slip_note:
            link.packing_slip_in = True
            link.packing_slip = link.packing_slip or "Packing slip in"
        elif link.packing_slip in (None, "", "Packing slip in"):
            link.packing_slip_in = False
            if link.packing_slip == "Packing slip in":
                link.packing_slip = None
        link.updated_at = datetime.utcnow()
    return {"sent": len(evidence), "slips": len(slips)}


def _earliest(candidates: list) -> Optional[dict]:
    """The oldest dated evidence. A dateless hit is used only when nothing is dated."""
    dated = [item for item in candidates if item.get("sent_at") is not None]
    if dated:
        return min(dated, key=lambda item: item["sent_at"])
    return candidates[0] if candidates else None


def _earlier(left, right) -> bool:
    if left is None:
        return False
    if right is None:
        return True
    return left < right


def _message_text(message: dict) -> str:
    body = message.get("bodyPreview") or ""
    if isinstance(message.get("body"), dict):
        body = message["body"].get("content") or body
    names = " ".join(
        (item.get("name") if isinstance(item, dict) else str(item))
        for item in (message.get("attachments") or [])
    )
    return "\n".join(part for part in (message.get("subject") or "", str(body), names) if part)


def _direction(message: dict) -> str:
    folder = str(message.get("folder") or "").lower()
    if "sent" in folder:
        return "outbound"
    sender = _sender(message)
    if sender.endswith("@opendc.ca"):
        return "outbound"
    return "inbound"


def _sender(message: dict) -> str:
    if message.get("from_address"):
        return str(message["from_address"]).lower()
    return str((((message.get("from") or {}).get("emailAddress") or {}).get("address") or "")).lower()


def _recipients(message: dict) -> list:
    found = []
    for item in message.get("toRecipients") or message.get("to") or []:
        if isinstance(item, str):
            found.append(item.lower())
            continue
        address = ((item.get("emailAddress") or {}).get("address") or "")
        if address:
            found.append(address.lower())
    return found


def _message_time(message: dict):
    raw = message.get("sentDateTime") or message.get("receivedDateTime") or message.get("occurred_at")
    if isinstance(raw, datetime):
        return raw.replace(tzinfo=None)
    if not raw:
        return None
    text = str(raw).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def _snippet(message: dict) -> str:
    preview = message.get("bodyPreview") or ""
    if not preview and isinstance(message.get("body"), dict):
        preview = message["body"].get("content") or ""
    return " ".join(str(preview).split())[:240]


def _message_id(message: dict) -> str:
    for key in ("id", "message_id", "internetMessageId"):
        if message.get(key):
            return str(message[key])[:220]
    return ""


def _attachments(message: dict) -> list:
    refs = []
    message_id = _message_id(message)
    for item in message.get("attachments") or []:
        if isinstance(item, str):
            refs.append({"name": item})
            continue
        attachment_id = item.get("id") or ""
        reference = item.get("reference") or ""
        if not reference and message_id and attachment_id:
            reference = f"graph://{MAILBOX}/{message_id}/{attachment_id}"
        refs.append({
            "name": item.get("name") or "",
            "id": attachment_id,
            "contentType": item.get("contentType") or item.get("content_type") or "",
            "size": item.get("size"),
            "reference": reference,
        })
    return refs


def _vendor_key(message: dict, link) -> str:
    blob = " ".join([
        _sender(message),
        " ".join(_recipients(message)),
        (link.vendor_name if link is not None else "") or "",
        (link.vendor_number if link is not None else "") or "",
    ])
    vendor = match_vendor(blob, (link.vendor_number if link is not None else "") or "")
    return (vendor or {}).get("key") or ""
