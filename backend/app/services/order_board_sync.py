"""Persist the order board and refresh it from Business Central and Outlook.

The board reads ``order_board_orders`` and ``order_board_po_links``.
A sync upserts those rows. It does not write stock, notes, manual links,
or the ignored flag. Evidence only accumulates: a sent flag, an
acknowledgement, or a packing slip is not cleared because the latest
mail window did not mention it again.

The mailbox time is stored on ``email_sent_at`` and is not copied into
``po_sent_on``. A 9 December batch send is not the original send date.
``po_sent_on`` is the purchase-order date when Business Central status
is Open or Released.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import (
    OrderBoardIgnoredPo,
    OrderBoardOrder,
    OrderBoardOverride,
    OrderBoardPoLink,
    OrderBoardPoNote,
    OrderBoardSyncRun,
)
from app.services.late_orders import normalize_so, parse_date
from app.services.order_board_service import ensure_seed_overrides
from app.services.order_board_status import (
    STOCK_VALUES,
    ack_digits,
    ack_token,
    associated_ack,
    clean_work_description,
    is_credit,
    is_upwardor,
    po_expected_date,
    po_key,
    receipt_status,
    sent_signal,
    shipment_status,
    shipping_mentioned,
    so_numbers_on_purchase_order,
    work_description_on_order,
)

logger = logging.getLogger(__name__)

STALE_MINUTES = 30
MAILBOX = "joey@opendc.ca"
MAIL_LOOKBACK_HOURS = 48
GRAPH_NEEDED = (
    "GRAPH_TENANT_ID, GRAPH_CLIENT_ID, and GRAPH_CLIENT_SECRET, with application "
    "permission Mail.Read on joey@opendc.ca. The sync reads Sent Items and Inbox only."
)
SEED_PATH = Path(__file__).resolve().parents[2] / "data" / "order_board_stock_seed.json"

_PO_RE = re.compile(r"\bPO-?\s*(\d{3,8})\b", re.IGNORECASE)
_ACK_RE = re.compile(r"\bS-?\s*ORD\s*(\d{3,8})\b", re.IGNORECASE)
_EXPECT_RE = re.compile(
    r"(?:expected|promised|eta|ready(?:\s+by)?)[^0-9]{0,24}(\d{4}-\d{2}-\d{2})",
    re.IGNORECASE,
)
# "PO-001146 (Upwardor) Ack: S-ORD117322" and a bare PO-001146.
_WD_ENTRY_RE = re.compile(
    r"(PO-\d+)\s*\(([^)]*)\)\s*Ack:\s*([^|\r\n]+)",
    re.IGNORECASE,
)
_WD_BARE_RE = re.compile(r"\b(PO-\d+)\b", re.IGNORECASE)


def graph_configured() -> bool:
    return bool(settings.GRAPH_TENANT_ID and settings.GRAPH_CLIENT_ID and settings.GRAPH_CLIENT_SECRET)


def _iso_dt(value) -> Optional[datetime]:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    text = str(value).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        day = parse_date(value)
        if day is None:
            return None
        return datetime(day.year, day.month, day.day)
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def _message_blob(message: dict) -> str:
    subject = str(message.get("subject") or "")
    body = str(message.get("bodyPreview") or message.get("body") or "")
    if isinstance(message.get("body"), dict):
        body = str(message["body"].get("content") or "")
    names = []
    for item in message.get("attachments") or []:
        if isinstance(item, dict):
            names.append(str(item.get("name") or ""))
        elif item:
            names.append(str(item))
    return "\n".join(part for part in (subject, body, " ".join(names)) if part)


def _message_is_sent(message: dict, folder: str, sender: str) -> bool:
    return "sent" in folder or sender.endswith("@opendc.ca") or bool(message.get("sent_by_us"))


def scan_messages(messages: list) -> dict:
    """Fold Outlook messages into per-purchase-order evidence.

    Keys are ``po_key`` digits. Values never include a display send date.
    Each purchase order keeps the S-ORD acknowledgement associated with
    that purchase order, not the first S-ORD in the whole email.
    """
    found: dict = {}
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        folder = str(message.get("folder") or message.get("parentFolderId") or "").lower()
        blob = _message_blob(message)
        if _self_addressed(message):
            continue
        sent_at = _iso_dt(message.get("sentDateTime") or message.get("receivedDateTime"))
        sender = str(
            ((message.get("from") or {}).get("emailAddress") or {}).get("address")
            or message.get("from_address")
            or ""
        ).lower()
        is_sent = _message_is_sent(message, folder, sender)
        shipped = (not is_sent) and shipping_mentioned(blob)
        expected = _EXPECT_RE.search(blob)
        for match in _PO_RE.finditer(blob):
            key = po_key(f"PO-{match.group(1)}")
            if not key:
                continue
            slot = found.setdefault(key, {})
            if is_sent and sent_at and (slot.get("email_sent_at") is None or sent_at < slot["email_sent_at"]):
                slot["email_sent_at"] = sent_at
                slot["po_sent"] = True
            ack = associated_ack(blob, f"PO-{match.group(1)}")
            if ack and not is_sent:
                digits = ack_digits(ack)
                slot["vendor_ack"] = f"S-ORD {digits}" if digits else ack
                slot["vendor_ack_on"] = parse_date(sent_at)
                slot["ack_source"] = "email"
                slot["po_sent"] = True
            if shipped:
                slot["packing_slip_in"] = True
                slot["packing_slip"] = "Packing slip in"
                slot["shipped_on"] = parse_date(sent_at)
                slot["po_sent"] = True
            if expected and not is_sent and "expected_on" not in slot:
                slot["expected_on"] = parse_date(expected.group(1))
                slot["expected_source"] = "vendor"
    return found


def scan_ack_evidence(messages: list) -> dict:
    """Inbound S-ORD evidence, keyed by acknowledgement digits.

    Upwardor packing slips often name only ``S-ORD…``. The sync later
    maps those digits onto the purchase order that already carries that
    acknowledgement.
    """
    found: dict = {}
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        folder = str(message.get("folder") or message.get("parentFolderId") or "").lower()
        blob = _message_blob(message)
        if _self_addressed(message):
            continue
        sent_at = _iso_dt(message.get("sentDateTime") or message.get("receivedDateTime"))
        sender = str(
            ((message.get("from") or {}).get("emailAddress") or {}).get("address")
            or message.get("from_address")
            or ""
        ).lower()
        if _message_is_sent(message, folder, sender):
            continue
        shipped = shipping_mentioned(blob)
        for match in _ACK_RE.finditer(blob):
            key = match.group(1)
            if not key:
                continue
            slot = found.setdefault(key, {})
            slot["vendor_ack"] = f"S-ORD {match.group(1)}"
            slot["vendor_ack_on"] = parse_date(sent_at)
            slot["ack_source"] = "email"
            slot["po_sent"] = True
            if message.get("id") and not slot.get("ack_message_id"):
                slot["ack_message_id"] = str(message.get("id"))[:220]
            if shipped:
                slot["packing_slip_in"] = True
                slot["packing_slip"] = "Packing slip in"
                slot["shipped_on"] = parse_date(sent_at)
    return found


def _is_tpl_text(value: str) -> bool:
    """Guardian 3PL stock in Redcliff is not Open Distribution warehouse stock."""
    return bool(re.search(r"\b3\s*pl\b|redcliff", value or "", re.IGNORECASE))


def _po_number(raw: str) -> str:
    key = po_key(raw)
    if not key:
        return ""
    return f"PO-{int(key):06d}"


def _addresses(message: dict) -> tuple:
    sender = str(
        ((message.get("from") or {}).get("emailAddress") or {}).get("address")
        or message.get("from_address")
        or ""
    ).lower()
    recipients = []
    for item in message.get("toRecipients") or []:
        if isinstance(item, str):
            recipients.append(item.lower())
            continue
        address = ((item.get("emailAddress") or {}).get("address") or "")
        if address:
            recipients.append(address.lower())
    for key in ("to_addresses", "to"):
        raw = message.get(key)
        if isinstance(raw, str) and raw:
            recipients.append(raw.lower())
        elif isinstance(raw, list):
            recipients.extend(str(item).lower() for item in raw if item)
    return sender, recipients


def _self_addressed(message: dict) -> bool:
    """Joey mailing a digest to himself. Those quotes already name POs."""
    sender, recipients = _addresses(message)
    if sender != MAILBOX or not recipients:
        return False
    return all(address == MAILBOX for address in recipients)


def _outside_recipient(message: dict) -> bool:
    _sender, recipients = _addresses(message)
    return any(address and not address.endswith("@opendc.ca") for address in recipients)


def work_description_links(text: str) -> list:
    """``(po_number, ack, vendor_hint)`` from a Work Description.

    An entry with an acknowledgement is kept. A bare ``PO-####`` is kept
    with an empty acknowledgement. The first S-ORD in the whole text is
    not copied onto every purchase order.
    """
    found = []
    seen = set()
    for match in _WD_ENTRY_RE.finditer(text or ""):
        po = _po_number(match.group(1))
        if not po or po in seen:
            continue
        seen.add(po)
        ack = (match.group(3) or "").strip().strip("|").strip()
        token = ack_token(ack) or ack
        found.append((po, token, (match.group(2) or "").strip()))
    for match in _WD_BARE_RE.finditer(text or ""):
        po = _po_number(match.group(1))
        if not po or po in seen:
            continue
        seen.add(po)
        found.append((po, "", ""))
    return found


def _excel_orders(payload: dict) -> tuple:
    """Turn Joey's Excel file into per-sales-order rows plus PO notes.

    Stock sentences are full-stock marks. A green sales-order status that
    is not "needs PO" is also full stock. Nothing in po_status is dropped:
    the second value is keyed by purchase-order number.
    """
    orders: dict = {}

    def slot(raw) -> dict:
        so = normalize_so(str(raw))
        if not so:
            return {}
        return orders.setdefault(so, {"stock": "none", "links": [], "ignore_pos": []})

    for raw, text in (payload.get("stock") or {}).items():
        row = slot(raw)
        if not row:
            continue
        if isinstance(text, dict):
            note = str(text.get("note") or text.get("stock") or "").strip()
            supplied = str(text.get("stock") or "").strip().lower()
            row["note"] = note or supplied
            row["tpl_stock"] = bool(text.get("tpl_stock")) or _is_tpl_text(row["note"])
            if row["tpl_stock"]:
                row["stock"] = "none"
            elif supplied in ("full", "partial", "none"):
                row["stock"] = supplied
            else:
                row["stock"] = "full"
            continue
        note = str(text or "").strip()
        row["note"] = note
        if _is_tpl_text(note):
            row["stock"] = "none"
            row["tpl_stock"] = True
        else:
            row["stock"] = "full"
    for raw, body in (payload.get("so_status") or {}).items():
        row = slot(raw)
        if not row or not isinstance(body, dict):
            continue
        status = str(body.get("status") or "").strip()
        colour = str(body.get("colour") or "").strip()
        note = str(body.get("note") or "").strip()
        extra = " — ".join(part for part in (f"[{colour}] {status}".strip(), note) if part)
        row["note"] = " ".join(part for part in (row.get("note"), extra) if part).strip()
        if colour == "green" and "needs po" not in status.lower() and not _is_tpl_text(extra):
            row["stock"] = "full"
        if _is_tpl_text(extra):
            row["tpl_stock"] = True
            row["stock"] = "none"
    for raw, numbers in (payload.get("links") or {}).items():
        row = slot(raw)
        if not row:
            continue
        for number in numbers or []:
            row["links"].append({"po_number": number})
    for raw, numbers in (payload.get("ignore_pos") or {}).items():
        row = slot(raw)
        if not row:
            continue
        row["ignore_pos"].extend(list(numbers or []))
    return orders, dict(payload.get("po_status") or {})


def _is_excel_payload(payload: dict) -> bool:
    if isinstance(payload.get("orders"), dict):
        return False
    present = {
        key for key in ("stock", "links", "ignore_pos", "po_status", "so_status", "ignored_pos_global")
        if payload.get(key)
    }
    return bool(present)


def import_overrides(db: Session, payload: dict, *, overwrite: bool = False) -> dict:
    """Load stock, notes, manual links, and ignore flags.

    Existing stock, notes, and ignored flags are left alone unless
    ``overwrite`` is true. A sync calls this with overwrite false.
    """
    if not isinstance(payload, dict):
        raise ValueError("Expected an object of sales order numbers")
    po_notes: dict = {}
    if _is_excel_payload(payload):
        orders, po_notes = _excel_orders(payload)
    elif isinstance(payload.get("orders"), dict):
        orders = payload["orders"]
        po_notes = dict(payload.get("po_status") or {})
    else:
        orders = payload
    if not isinstance(orders, dict):
        raise ValueError("Expected an object of sales order numbers")
    added = 0
    kept = 0
    links = 0
    for raw_so, body in orders.items():
        so = normalize_so(str(raw_so))
        if not so:
            continue
        body = body or {}
        if isinstance(body, str):
            body = {"stock": body}
        row = db.query(OrderBoardOverride).filter(OrderBoardOverride.so_number == so).one_or_none()
        if row is None:
            supplied = body.get("stock")
            stock = str(supplied or "none").strip().lower()
            if stock not in STOCK_VALUES:
                stock = "none"
            db.add(OrderBoardOverride(so_number=so, stock=stock, note=str(body.get("note") or "")))
            added += 1
        else:
            kept += 1
            if overwrite:
                if body.get("stock"):
                    stock = str(body.get("stock")).strip().lower()
                    if stock in STOCK_VALUES:
                        row.stock = stock
                if "note" in body:
                    row.note = str(body.get("note") or "")
        for number in body.get("ignore_pos") or []:
            po = _po_number(str(number))
            if not po:
                continue
            _set_ignored(db, so, po, True)
        for link in body.get("links") or []:
            if isinstance(link, str):
                link = {"po_number": link}
            po = _po_number(str(link.get("po_number") or ""))
            if not po:
                continue
            _manual_link(db, so, po, link.get("vendor_name") or "", link.get("vendor_number") or "")
            if "ack_hold" in link or "tpl_stock" in link:
                from app.services.order_board_ack import normalize_ack_hold, set_po_flags
                db.flush()
                set_po_flags(
                    db,
                    po,
                    ack_hold_set="ack_hold" in link,
                    ack_hold=normalize_ack_hold(link.get("ack_hold")) if "ack_hold" in link else None,
                    tpl_stock_set="tpl_stock" in link,
                    tpl_stock=bool(link.get("tpl_stock")),
                )
            links += 1
        if body.get("tpl_stock"):
            db.flush()
            for link_row in db.query(OrderBoardPoLink).filter(OrderBoardPoLink.so_number == so).all():
                link_row.tpl_stock = True
                link_row.updated_at = datetime.utcnow()
    noted = _store_po_notes(db, po_notes)
    hidden = None
    if "ignored_pos_global" in payload:
        hidden = _store_global_ignored(db, payload.get("ignored_pos_global") or [])
    db.commit()
    result = {"added": added, "kept": kept, "manual_links": links, "po_notes": noted}
    if hidden is not None:
        result["ignored_pos_global"] = hidden
    return result


def load_seed_file(db: Session) -> dict:
    if not SEED_PATH.exists():
        ensure_seed_overrides(db)
        return {"source": "builtin", "added": 0}
    import json
    payload = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    result = import_overrides(db, payload, overwrite=False)
    result["source"] = str(SEED_PATH.name)
    return result


def _store_global_ignored(db: Session, numbers) -> int:
    """Replace the purchase orders that must not show on any sales order."""
    wanted = []
    seen = set()
    for raw in numbers or []:
        po = _po_number(str(raw))
        if not po or po in seen:
            continue
        seen.add(po)
        wanted.append(po)
    existing = {row.po_number: row for row in db.query(OrderBoardIgnoredPo).all()}
    for po in wanted:
        if po not in existing:
            db.add(OrderBoardIgnoredPo(po_number=po))
    for po, row in existing.items():
        if po not in seen:
            db.delete(row)
    for link in db.query(OrderBoardPoLink).filter(OrderBoardPoLink.po_number.in_(wanted or [""])).all():
        link.ignored = True
        link.updated_at = datetime.utcnow()
    return len(wanted)


def _global_ignored(db: Session) -> set:
    return {row.po_number for row in db.query(OrderBoardIgnoredPo).all()}


def _po_note_text(body: dict) -> str:
    status = str(body.get("status") or "").strip()
    colour = str(body.get("colour") or "").strip()
    note = str(body.get("note") or "").strip()
    head = " ".join(part for part in (f"[{colour}]".strip(" ") if colour else "", status) if part).strip()
    return " — ".join(part for part in (head, note) if part)


def _store_po_notes(db: Session, po_notes: dict) -> int:
    """Keep every Excel purchase-order note, then copy it onto matching links."""
    kept = 0
    for raw, body in (po_notes or {}).items():
        po = _po_number(str(raw))
        if not po or not isinstance(body, dict):
            continue
        row = db.query(OrderBoardPoNote).filter(OrderBoardPoNote.po_number == po).one_or_none()
        sent_on = parse_date(body.get("sent_date"))
        ack = str(body.get("ack") or "").strip() or None
        if row is None:
            row = OrderBoardPoNote(po_number=po)
            db.add(row)
        row.note = _po_note_text(body) or row.note
        row.sent = bool(body.get("sent")) or row.sent
        if sent_on:
            row.sent_on = sent_on
            row.sent = True
        if ack:
            row.ack = ack
        if body.get("colour"):
            row.colour = str(body.get("colour"))
        if body.get("status"):
            row.status = str(body.get("status"))
        row.updated_at = datetime.utcnow()
        kept += 1
        for link in db.query(OrderBoardPoLink).filter(OrderBoardPoLink.po_number == po).all():
            _apply_po_note(link, row)
    return kept


def _apply_po_note(link: OrderBoardPoLink, note: OrderBoardPoNote) -> None:
    """Staff Excel facts. Sync does not clear the note or a locked sent date."""
    if note.note and not link.note:
        link.note = note.note
    if note.sent:
        link.po_sent = True
    if note.sent_on and not link.sent_on_locked:
        link.po_sent_on = note.sent_on
        link.sent_on_locked = True
    if note.ack and not link.ack_override:
        link.ack_override = note.ack
    if note.colour == "purple" or "shipped" in str(note.status or "").lower():
        link.packing_slip_in = True
        if note.status and not link.packing_slip:
            link.packing_slip = note.status
    link.updated_at = datetime.utcnow()


def _set_ignored(db: Session, so: str, po: str, ignored: bool) -> OrderBoardPoLink:
    row = (
        db.query(OrderBoardPoLink)
        .filter(OrderBoardPoLink.so_number == so, OrderBoardPoLink.po_number == po)
        .one_or_none()
    )
    if row is None:
        row = OrderBoardPoLink(so_number=so, po_number=po, origin="manual", ignored=ignored)
        db.add(row)
    else:
        row.ignored = ignored
    row.updated_at = datetime.utcnow()
    return row


def _manual_link(db: Session, so: str, po: str, vendor_name: str, vendor_number: str) -> OrderBoardPoLink:
    row = (
        db.query(OrderBoardPoLink)
        .filter(OrderBoardPoLink.so_number == so, OrderBoardPoLink.po_number == po)
        .one_or_none()
    )
    if row is None:
        row = OrderBoardPoLink(
            so_number=so,
            po_number=po,
            origin="manual",
            vendor_name=vendor_name or None,
            vendor_number=vendor_number or None,
            upwardor=is_upwardor(vendor_number, vendor_name),
        )
        db.add(row)
    else:
        row.origin = "manual"
        if vendor_name:
            row.vendor_name = vendor_name
        if vendor_number:
            row.vendor_number = vendor_number
            row.upwardor = is_upwardor(vendor_number, vendor_name or row.vendor_name)
    if po in _global_ignored(db):
        row.ignored = True
    row.updated_at = datetime.utcnow()
    return row


def _ack_mail_for(po_or_ack: str, ack_mail: Optional[dict]) -> dict:
    digits = ack_digits(po_or_ack or "")
    if not digits or not ack_mail:
        return {}
    return ack_mail.get(digits) or {}


def _merge_mail(primary: dict, extra: dict) -> dict:
    merged = dict(primary or {})
    extra = extra or {}
    if extra.get("po_sent"):
        merged["po_sent"] = True
    if extra.get("vendor_ack") and not merged.get("vendor_ack"):
        merged["vendor_ack"] = extra["vendor_ack"]
        merged["vendor_ack_on"] = extra.get("vendor_ack_on")
        merged["ack_source"] = extra.get("ack_source") or merged.get("ack_source")
    elif extra.get("vendor_ack_on") and not merged.get("vendor_ack_on"):
        merged["vendor_ack_on"] = extra["vendor_ack_on"]
    if extra.get("packing_slip_in"):
        merged["packing_slip_in"] = True
        merged["packing_slip"] = extra.get("packing_slip") or merged.get("packing_slip") or "Packing slip in"
        if extra.get("shipped_on") and not merged.get("shipped_on"):
            merged["shipped_on"] = extra["shipped_on"]
        merged["po_sent"] = True
    return merged


def _link_facts(po: dict, mail: dict, ack_mail: Optional[dict] = None) -> dict:
    """Facts for an open purchase order.

    Line quantities decide received status. A posted receipt header does
    not mark an open purchase order fully received: partial receipts stay
    on ``purchaseOrders`` with some quantity still outstanding.
    """
    signal = sent_signal(po)
    key = po_key(po.get("number"))
    received = receipt_status(po)
    facts = {
        "po_number": po.get("number"),
        "vendor_name": po.get("vendorName") or po.get("vendor_name") or "",
        "vendor_number": po.get("vendorNumber") or po.get("vendor_number") or "",
        "po_status": po.get("status") or "",
        "po_order_date": parse_date(po.get("orderDate") or po.get("order_date")),
        "po_sent": bool(signal["sent"]),
        "po_sent_on": parse_date(signal["sent_on"]) if signal.get("sent_on") else None,
        "received_status": received,
        "upwardor": is_upwardor(
            po.get("vendorNumber") or po.get("vendor_number"),
            po.get("vendorName") or po.get("vendor_name"),
        ),
        "vendor_ack": str(po.get("vendor_order_no") or po.get("vendorOrderNo") or "").strip(),
        "item_summary": _item_summary(po),
    }
    expected = po_expected_date(po)
    if expected:
        facts["expected_on"] = expected
        facts["expected_source"] = "po"
    extra = _merge_mail(mail.get(key) or {}, _ack_mail_for(facts["vendor_ack"], ack_mail))
    if extra.get("vendor_ack"):
        extra = _merge_mail(extra, _ack_mail_for(extra.get("vendor_ack"), ack_mail))
    if extra.get("po_sent"):
        facts["po_sent"] = True
    if extra.get("email_sent_at"):
        facts["email_sent_at"] = extra["email_sent_at"]
    if extra.get("vendor_ack") and not facts["vendor_ack"]:
        facts["vendor_ack"] = extra["vendor_ack"]
        facts["vendor_ack_on"] = extra.get("vendor_ack_on")
        facts["ack_message_id"] = extra.get("ack_message_id")
        facts["po_sent"] = True
    elif extra.get("vendor_ack_on") and not facts.get("vendor_ack_on"):
        facts["vendor_ack_on"] = extra["vendor_ack_on"]
    if extra.get("expected_on"):
        facts["expected_on"] = extra["expected_on"]
        facts["expected_source"] = "vendor"
    if extra.get("packing_slip_in"):
        facts["packing_slip_in"] = True
        facts["packing_slip"] = extra.get("packing_slip") or "Packing slip in"
        facts["po_sent"] = True
        if extra.get("shipped_on"):
            facts["shipped_on"] = extra["shipped_on"]
    return facts


def _item_summary(po: dict) -> str:
    lines = po.get("purchaseOrderLines") or po.get("lines") or []
    for line in lines:
        text = " ".join(str(line.get("description") or "").split())
        if text:
            return text[:160]
    return ""


def _fill_link(row: OrderBoardPoLink, facts: dict, now: datetime) -> None:
    """Update BC and mail facts. Never changes origin or ignored."""
    row.vendor_name = facts.get("vendor_name") or row.vendor_name
    row.vendor_number = facts.get("vendor_number") or row.vendor_number
    row.po_status = facts.get("po_status") or row.po_status
    if facts.get("po_order_date"):
        row.po_order_date = facts["po_order_date"]
    if facts.get("po_sent"):
        row.po_sent = True
    if facts.get("po_sent_on") and not row.sent_on_locked:
        row.po_sent_on = facts["po_sent_on"]
    if facts.get("email_sent_at") and row.email_sent_at is None:
        row.email_sent_at = facts["email_sent_at"]
    if facts.get("item_summary"):
        row.item_summary = str(facts["item_summary"])[:160]
    if facts.get("vendor_ack") and not row.ack_override:
        # A Work Description acknowledgement is already on this link.
        # Do not replace it with a different vendor order number.
        incoming = ack_token(facts["vendor_ack"] or "")
        current = ack_token(row.vendor_ack or "")
        email_sourced = (row.ack_source or "") in {"", "email"}
        if not current:
            row.vendor_ack = facts["vendor_ack"]
            if row.ack_source != "audit":
                row.ack_source = facts.get("ack_source") or row.ack_source or "email"
        elif incoming and incoming != current and email_sourced:
            # Correct a previous email bleed where the first S-ORD in a
            # multi-PO message was copied onto every purchase order.
            row.vendor_ack = facts["vendor_ack"]
            row.ack_source = facts.get("ack_source") or "email"
    if facts.get("vendor_ack_on") and not row.ack_on_override:
        if row.vendor_ack_on is None or facts.get("vendor_ack"):
            row.vendor_ack_on = facts["vendor_ack_on"]
    if facts.get("ack_message_id") and not row.ack_message_id:
        row.ack_message_id = str(facts["ack_message_id"])[:220]
    if not row.expected_override and facts.get("expected_on"):
        source = facts.get("expected_source") or "po"
        if source == "vendor" or row.expected_source != "vendor":
            row.expected_on = facts["expected_on"]
            row.expected_source = source
    if facts.get("packing_slip_in"):
        row.packing_slip_in = True
        row.packing_slip = facts.get("packing_slip") or row.packing_slip or "Packing slip in"
        if row.shipped_on is None and facts.get("shipped_on"):
            row.shipped_on = facts["shipped_on"]
    if facts.get("received_status"):
        # Refresh from the current line quantities so a purchase order that
        # was wrongly marked Received can correct to Partial.
        row.received_status = facts["received_status"]
    row.upwardor = bool(facts.get("upwardor") or row.upwardor)
    row.updated_at = now


def _apply_ack_evidence(db: Session, ack_mail: dict, now: datetime) -> None:
    """Map S-ORD-only packing slips onto the purchase orders that carry those acks."""
    if not ack_mail:
        return
    for link in db.query(OrderBoardPoLink).all():
        if link.ignored:
            continue
        extra = _ack_mail_for(link.ack_override or link.vendor_ack or "", ack_mail)
        if not extra:
            continue
        if extra.get("vendor_ack") and not link.ack_override and not ack_token(link.vendor_ack or ""):
            link.vendor_ack = extra["vendor_ack"]
            if extra.get("vendor_ack_on") and not link.ack_on_override:
                link.vendor_ack_on = extra["vendor_ack_on"]
            if extra.get("ack_message_id") and not link.ack_message_id:
                link.ack_message_id = extra.get("ack_message_id")
            if link.ack_source != "audit":
                link.ack_source = extra.get("ack_source") or link.ack_source or "email"
        if extra.get("packing_slip_in"):
            link.packing_slip_in = True
            link.packing_slip = extra.get("packing_slip") or link.packing_slip or "Packing slip in"
            if link.shipped_on is None and extra.get("shipped_on"):
                link.shipped_on = extra["shipped_on"]
        if extra.get("po_sent"):
            link.po_sent = True
        link.updated_at = now


def merge_purchase_order_cards(purchase_orders: list, cards: Optional[list]) -> dict:
    """Copy Your Reference and Vendor Order No onto each open purchase order.

    Returns the cards keyed by ``po_key`` so a closed purchase order named
    in a Work Description can still pick up its vendor.
    """
    by_key = {}
    for card in cards or []:
        if not isinstance(card, dict):
            continue
        key = po_key(card.get("No") or card.get("number"))
        if key:
            by_key[key] = card
    for po in purchase_orders or []:
        card = by_key.get(po_key(po.get("number")))
        if not card:
            continue
        reference = card.get("Your_Reference") or card.get("yourReference")
        if reference and not (po.get("yourReference") or po.get("your_reference")):
            po["yourReference"] = reference
        vendor_order = card.get("Vendor_Order_No") or card.get("vendor_order_no")
        if vendor_order and not (po.get("vendor_order_no") or po.get("vendorOrderNo")):
            po["vendor_order_no"] = vendor_order
        if card.get("Expected_Receipt_Date") and not po.get("expectedReceiptDate"):
            po["expectedReceiptDate"] = card.get("Expected_Receipt_Date")
    return by_key


def apply_snapshot(
    db: Session,
    sales_orders: list,
    purchase_orders: list,
    receipts: Optional[list] = None,
    work_descriptions: Optional[dict] = None,
    messages: Optional[list] = None,
    *,
    now: Optional[datetime] = None,
    purchase_order_cards: Optional[list] = None,
) -> dict:
    """Upsert the stored board. Manual overrides survive a second run."""
    now = now or datetime.utcnow()
    load_seed_file(db)
    blocked = _global_ignored(db)
    cards_by_key = merge_purchase_order_cards(purchase_orders, purchase_order_cards)
    mail = scan_messages(messages or [])
    ack_mail = scan_ack_evidence(messages or [])
    work = {
        normalize_so(str(key)) or str(key): clean_work_description(value)
        for key, value in (work_descriptions or {}).items()
    }
    received_keys = set()
    receipt_vendor = {}
    for receipt in receipts or []:
        key = po_key(receipt.get("orderNumber") or receipt.get("order_number"))
        if not key:
            continue
        received_keys.add(key)
        name = receipt.get("vendorName") or receipt.get("vendor_name")
        if name:
            receipt_vendor[key] = str(name)

    id_to_so = {}
    seen_sos = set()
    for order in sales_orders or []:
        so = normalize_so(str(order.get("number") or ""))
        if not so:
            continue
        seen_sos.add(so)
        if order.get("id"):
            id_to_so[str(order["id"])] = so
        row = db.query(OrderBoardOrder).filter(OrderBoardOrder.so_number == so).one_or_none()
        if row is None:
            row = OrderBoardOrder(so_number=so)
            db.add(row)
        text = work_description_on_order(order) or work.get(so) or ""
        row.bc_id = str(order.get("id") or row.bc_id or "") or None
        row.in_bc = True
        row.order_date = parse_date(order.get("orderDate") or order.get("order_date"))
        row.customer_name = str(order.get("customerName") or order.get("customer_name") or "") or None
        row.customer_number = str(order.get("customerNumber") or "") or None
        row.customer_po = str(order.get("externalDocumentNumber") or "") or None
        amount = order.get("totalAmountExcludingTax")
        if amount is None:
            amount = order.get("amount")
        row.amount = float(amount) if amount is not None else None
        row.requested_date = parse_date(order.get("requestedDeliveryDate"))
        row.promised_date = parse_date(order.get("promisedDeliveryDate"))
        row.shipped_status = shipment_status(order)
        row.credit = is_credit(order)
        if text:
            row.work_description = text
        row.synced_at = now

    db.flush()
    for existing in db.query(OrderBoardOrder).all():
        if existing.so_number not in seen_sos:
            existing.in_bc = False

    wanted = set()
    for po in purchase_orders or []:
        if "cancel" in str(po.get("status") or "").lower():
            continue
        facts = _link_facts(po, mail, ack_mail)
        po_number = facts["po_number"]
        if not po_number or po_number in blocked:
            continue
        for so in so_numbers_on_purchase_order(po, id_to_so):
            if so not in seen_sos:
                continue
            wanted.add((so, po_number))
            current = (
                db.query(OrderBoardPoLink)
                .filter(OrderBoardPoLink.so_number == so, OrderBoardPoLink.po_number == po_number)
                .one_or_none()
            )
            if current is not None and current.ignored:
                continue
            if current is None:
                current = OrderBoardPoLink(so_number=so, po_number=po_number, origin="sync")
                db.add(current)
                db.flush()
            _fill_link(current, facts, now)

    open_by_key = {}
    for po in purchase_orders or []:
        key = po_key(po.get("number"))
        if key:
            open_by_key[key] = po

    for order_row in db.query(OrderBoardOrder).filter(OrderBoardOrder.in_bc.is_(True)).all():
        text = order_row.work_description or ""
        entries = work_description_links(text)
        for po_number, ack, vendor_hint in entries:
            if order_row.so_number not in seen_sos or po_number in blocked:
                continue
            wanted.add((order_row.so_number, po_number))
            current = (
                db.query(OrderBoardPoLink)
                .filter(
                    OrderBoardPoLink.so_number == order_row.so_number,
                    OrderBoardPoLink.po_number == po_number,
                )
                .one_or_none()
            )
            if current is not None and current.ignored:
                continue
            if current is None:
                current = OrderBoardPoLink(
                    so_number=order_row.so_number,
                    po_number=po_number,
                    origin="work_description",
                )
                db.add(current)
                db.flush()
            elif current.origin == "sync":
                current.origin = "work_description"
            if vendor_hint and not current.vendor_name:
                current.vendor_name = vendor_hint
                current.upwardor = is_upwardor(current.vendor_number, vendor_hint)
            if ack and not current.ack_override and not order_row.ack_override:
                current.vendor_ack = ack
                current.ack_source = current.ack_source or "work_description"
                current.po_sent = True
        if not entries:
            token = ack_token(text)
            only = [
                link for link in db.query(OrderBoardPoLink).filter(
                    OrderBoardPoLink.so_number == order_row.so_number
                ).all()
                if not link.ignored
            ]
            if token and len(only) == 1 and not only[0].ack_override and not order_row.ack_override:
                only[0].vendor_ack = token
                only[0].ack_source = only[0].ack_source or "work_description"
                only[0].po_sent = True

    for current in db.query(OrderBoardPoLink).all():
        if current.ignored or current.origin not in {"manual", "work_description"}:
            continue
        key = po_key(current.po_number)
        po = open_by_key.get(key)
        if po is not None:
            _fill_link(current, _link_facts(po, mail, ack_mail), now)
        elif key in received_keys:
            current.received_status = "Received"
            if not current.vendor_name and receipt_vendor.get(key):
                current.vendor_name = receipt_vendor[key]
                current.upwardor = is_upwardor(None, current.vendor_name)
        else:
            card = cards_by_key.get(key) or {}
            vendor_order = str(card.get("Vendor_Order_No") or "").strip()
            if vendor_order and not current.ack_override:
                current.vendor_ack = current.vendor_ack or vendor_order
                current.po_sent = True
        saved = db.query(OrderBoardPoNote).filter(OrderBoardPoNote.po_number == current.po_number).one_or_none()
        if saved is not None:
            _apply_po_note(current, saved)

    _apply_ack_evidence(db, ack_mail, now)

    if blocked:
        for current in db.query(OrderBoardPoLink).filter(OrderBoardPoLink.po_number.in_(blocked)).all():
            if not current.ignored:
                current.ignored = True
                current.updated_at = now

    for current in db.query(OrderBoardPoLink).all():
        if current.origin != "sync" or current.ignored:
            continue
        if current.so_number in seen_sos and (current.so_number, current.po_number) not in wanted:
            db.delete(current)

    communications = 0
    backfill = None
    try:
        from app.services.order_board_ack import apply_ack_backfill, record_communications
        db.flush()
        communications = record_communications(db, messages or [])
        backfill = apply_ack_backfill(db)
    except Exception as exc:
        logger.warning("Order board communications were not stored: %s", exc)
    db.commit()
    customer_status = {"updated": 0, "emails_sent": 0}
    try:
        from app.services.customer_order_status import refresh_customer_order_status
        customer_status = refresh_customer_order_status(db, now=now, messages=messages or [])
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.warning("Customer order status refresh failed: %s", exc)
        customer_status = {"updated": 0, "error": str(exc)[:300], "emails_sent": 0}
    return {
        "sales_orders": len(seen_sos),
        "links": len(wanted),
        "receipts": len(received_keys),
        "mail_purchase_orders": len(mail),
        "communications": communications,
        "ack_backfill": backfill,
        "customer_status": customer_status,
    }


def set_staff_fields(
    db: Session,
    so_number: str,
    *,
    po_number: str = "",
    vendor_ack: Optional[str] = None,
    vendor_ack_on=None,
    expected_on=None,
    set_ack: bool = False,
    set_ack_on: bool = False,
    set_expected: bool = False,
) -> None:
    """Staff corrections. Sync never writes these override columns."""
    so = normalize_so(so_number or "")
    if not so:
        raise ValueError("Sales order number is required")
    po = _po_number(po_number) if po_number else ""
    ack_on = parse_date(vendor_ack_on) if set_ack_on else None
    expected = parse_date(expected_on) if set_expected else None
    if po:
        row = (
            db.query(OrderBoardPoLink)
            .filter(OrderBoardPoLink.so_number == so, OrderBoardPoLink.po_number == po)
            .one_or_none()
        )
        if row is None:
            row = OrderBoardPoLink(so_number=so, po_number=po, origin="manual")
            db.add(row)
        if set_ack:
            row.ack_override = (vendor_ack or "").strip() or None
            row.ack_source = "staff"
        if set_ack_on:
            row.ack_on_override = ack_on
        if set_expected:
            row.expected_override = expected
        row.updated_at = datetime.utcnow()
    else:
        order = db.query(OrderBoardOrder).filter(OrderBoardOrder.so_number == so).one_or_none()
        if order is None:
            raise ValueError("That sales order is not on the board yet")
        if set_ack:
            order.ack_override = (vendor_ack or "").strip() or None
        if set_ack_on:
            order.ack_on_override = ack_on
        if set_expected:
            order.expected_override = expected
    db.commit()


def collect_mail(client, now: datetime) -> tuple:
    """Read Joey's Sent Items and Inbox, or explain why mail was skipped."""
    if client is None or not graph_configured():
        return {"status": "skipped", "detail": GRAPH_NEEDED}, []
    since = (now - timedelta(hours=MAIL_LOOKBACK_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    messages = []
    try:
        for folder, flag in (("sentitems", "sent"), ("inbox", "inbox")):
            batch = client.list_messages_since(MAILBOX, folder, since)
            for message in batch or []:
                message = dict(message)
                message["folder"] = flag
                messages.append(message)
        _attach_file_names(client, messages)
    except Exception as exc:
        logger.warning("Order board mail scan failed: %s", exc)
        return {"status": "failed", "detail": str(exc)[:500]}, []
    return {"status": "scanned", "detail": f"{len(messages)} messages", "count": len(messages)}, messages


def _attach_file_names(client, messages: list) -> None:
    """Names and Graph ids only. The bytes stay in the mailbox."""
    if client is None or not hasattr(client, "list_attachments"):
        return
    fetched = 0
    for message in messages:
        if fetched >= 40 or message.get("attachments") or not message.get("hasAttachments"):
            continue
        message_id = message.get("id")
        if not message_id:
            continue
        try:
            message["attachments"] = client.list_attachments(MAILBOX, message_id) or []
            fetched += 1
        except Exception as exc:
            logger.warning("Attachment names skipped for %s: %s", message_id, exc)


def _read_work_descriptions(bc) -> tuple:
    reader = getattr(bc, "read_order_board_work_descriptions", None)
    if reader is not None:
        try:
            found, error = reader()
            return found or {}, error
        except Exception as exc:
            logger.warning("Work Description skipped: %s", exc)
            return {}, str(exc)
    try:
        return (bc.list_sales_order_work_descriptions() or {}), None
    except Exception as exc:
        logger.warning("Work Description skipped: %s", exc)
        return {}, str(exc)


def _read_purchase_order_cards(bc) -> tuple:
    reader = getattr(bc, "list_purchase_order_cards", None)
    if reader is None:
        return [], None
    try:
        found, error = reader()
        return found or [], error
    except Exception as exc:
        logger.warning("PurchaseOrderCard skipped: %s", exc)
        return [], str(exc)


def backfill_sent_search(db: Session, client, now: datetime) -> int:
    """Search Sent Items with no lookback for purchase orders still marked unsent.

    A hit to someone outside opendc.ca sets ``po_sent``. A miss is cached
    on ``sent_search_at`` so the next sync does not search it again.
    Self-addressed digests do not count.
    """
    if client is None or not graph_configured() or not hasattr(client, "search_sent_items"):
        return 0
    checked = 0
    links = (
        db.query(OrderBoardPoLink)
        .filter(OrderBoardPoLink.po_sent.is_(False), OrderBoardPoLink.ignored.is_(False))
        .all()
    )
    seen = set()
    for link in links:
        if link.sent_search_at is not None or link.po_number in seen:
            if link.po_number in seen and link.sent_search_at is None:
                link.sent_search_at = now
            continue
        seen.add(link.po_number)
        try:
            messages = client.search_sent_items(MAILBOX, link.po_number) or []
        except Exception as exc:
            logger.warning("Sent Items search failed for %s: %s", link.po_number, exc)
            continue
        hit_at = None
        for message in messages:
            if _self_addressed(message) or not _outside_recipient(message):
                continue
            blob = f"{message.get('subject') or ''}\n{message.get('bodyPreview') or ''}"
            if link.po_number.lower() not in blob.lower() and po_key(link.po_number) not in blob:
                continue
            hit_at = _iso_dt(message.get("sentDateTime"))
            break
        for sibling in links:
            if sibling.po_number != link.po_number or sibling.ignored:
                continue
            sibling.sent_search_at = now
            if hit_at is not None:
                sibling.po_sent = True
                if sibling.email_sent_at is None:
                    sibling.email_sent_at = hit_at
        checked += 1
    db.commit()
    return checked


def run_sync(db: Session, bc, mail_client=None, *, now: Optional[datetime] = None) -> dict:
    """One sync. A failed pull leaves the stored board as it was."""
    now = now or datetime.utcnow()
    run = OrderBoardSyncRun(started_at=now, status="running")
    db.add(run)
    db.commit()
    db.refresh(run)
    try:
        sales = bc.list_all_sales_orders()
        purchase_orders = bc.list_all_purchase_orders()
        receipts = bc.list_purchase_receipt_headers()
        work, wd_error = _read_work_descriptions(bc)
        cards, card_error = _read_purchase_order_cards(bc)
        mail_meta, messages = collect_mail(mail_client, now)
        prod_so_map = {}
        try:
            from app.services.bc_production_service import bc_production_service
            prod_so_map = bc_production_service.get_prod_so_map() or {}
        except Exception as exc:
            logger.warning("Production map skipped: %s", exc)
        summary = apply_snapshot(
            db,
            sales,
            purchase_orders,
            receipts,
            work,
            messages,
            now=now,
            purchase_order_cards=cards,
        )
        try:
            from app.services.customer_order_status import refresh_customer_order_status
            summary["customer_status"] = refresh_customer_order_status(
                db, now=now, prod_so_map=prod_so_map, messages=messages,
            )
            db.commit()
        except Exception as exc:
            logger.warning("Customer order status refresh after sync failed: %s", exc)
        summary["mail"] = mail_meta
        summary["work_description"] = "failed" if wd_error else len(work)
        if wd_error:
            summary["work_description_error"] = wd_error[:300]
        summary["purchase_order_cards"] = "failed" if card_error else len(cards)
        try:
            summary["sent_search"] = backfill_sent_search(db, mail_client, now)
        except Exception as exc:
            logger.warning("Sent Items backfill failed: %s", exc)
            summary["sent_search"] = "failed"
            summary["sent_search_error"] = str(exc)[:300]
        run = db.query(OrderBoardSyncRun).filter(OrderBoardSyncRun.id == run.id).one()
        run.status = "success"
        run.finished_at = now
        run.summary_json = summary
        db.commit()
    except Exception as exc:
        db.rollback()
        run = db.query(OrderBoardSyncRun).filter(OrderBoardSyncRun.id == run.id).one()
        run.status = "failed"
        run.finished_at = now
        run.error = str(exc)[:2000]
        db.commit()
        logger.exception("Order board sync failed")
    db.refresh(run)
    return public_run(run)


def public_run(run: OrderBoardSyncRun) -> dict:
    return {
        "id": run.id,
        "status": run.status,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "error": run.error,
        "summary": run.summary_json,
    }


def sync_status(db: Session, now: Optional[datetime] = None) -> dict:
    now = now or datetime.utcnow()
    last = (
        db.query(OrderBoardSyncRun)
        .order_by(OrderBoardSyncRun.id.desc())
        .first()
    )
    success = (
        db.query(OrderBoardSyncRun)
        .filter(OrderBoardSyncRun.status == "success")
        .order_by(OrderBoardSyncRun.finished_at.desc())
        .first()
    )
    age = None
    if success and success.finished_at:
        age = int((now - success.finished_at).total_seconds() // 60)
    failed = bool(last and last.status == "failed")
    stale = success is None or failed or (age is not None and age > STALE_MINUTES)
    mail = None
    if success and isinstance(success.summary_json, dict):
        mail = success.summary_json.get("mail")
    if not graph_configured():
        mail = {"status": "skipped", "detail": GRAPH_NEEDED}
    return {
        "last_success_at": success.finished_at.isoformat() if success and success.finished_at else None,
        "last_status": last.status if last else None,
        "last_error": last.error if last and last.status == "failed" else None,
        "age_minutes": age,
        "stale": stale,
        "stale_after_minutes": STALE_MINUTES,
        "mail": mail,
    }
