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
    OrderBoardOrder,
    OrderBoardOverride,
    OrderBoardPoLink,
    OrderBoardSyncRun,
)
from app.services.late_orders import normalize_so, parse_date
from app.services.order_board_service import ensure_seed_overrides
from app.services.order_board_status import (
    STOCK_VALUES,
    clean_work_description,
    is_credit,
    ack_token,
    is_upwardor,
    po_expected_date,
    po_key,
    receipt_status,
    sent_signal,
    shipment_status,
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
_SHIP_RE = re.compile(r"packing\s*slip|pack(?:ing)?\s*list|\bshipped\b|on the truck", re.IGNORECASE)
_EXPECT_RE = re.compile(
    r"(?:expected|promised|eta|ready(?:\s+by)?)[^0-9]{0,24}(\d{4}-\d{2}-\d{2})",
    re.IGNORECASE,
)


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


def scan_messages(messages: list) -> dict:
    """Fold Outlook messages into per-purchase-order evidence.

    Keys are ``po_key`` digits. Values never include a display send date.
    """
    found: dict = {}
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        folder = str(message.get("folder") or message.get("parentFolderId") or "").lower()
        subject = str(message.get("subject") or "")
        body = str(message.get("bodyPreview") or message.get("body") or "")
        if isinstance(message.get("body"), dict):
            body = str(message["body"].get("content") or "")
        blob = f"{subject}\n{body}"
        sent_at = _iso_dt(message.get("sentDateTime") or message.get("receivedDateTime"))
        sender = str(
            ((message.get("from") or {}).get("emailAddress") or {}).get("address")
            or message.get("from_address")
            or ""
        ).lower()
        is_sent = "sent" in folder or sender.endswith("@opendc.ca") or bool(message.get("sent_by_us"))
        for match in _PO_RE.finditer(blob):
            key = po_key(f"PO-{match.group(1)}")
            if not key:
                continue
            slot = found.setdefault(key, {})
            if is_sent and sent_at and (slot.get("email_sent_at") is None or sent_at < slot["email_sent_at"]):
                slot["email_sent_at"] = sent_at
                slot["po_sent"] = True
            ack = _ACK_RE.search(blob)
            if ack and not is_sent:
                slot["vendor_ack"] = f"S-ORD {ack.group(1)}"
                slot["vendor_ack_on"] = parse_date(sent_at)
                slot["po_sent"] = True
            if not is_sent and _SHIP_RE.search(blob):
                slot["packing_slip_in"] = True
                slot["packing_slip"] = "Packing slip in"
                slot["po_sent"] = True
            expected = _EXPECT_RE.search(blob)
            if expected and not is_sent and "expected_on" not in slot:
                slot["expected_on"] = parse_date(expected.group(1))
                slot["expected_source"] = "vendor"
    return found


def _po_number(raw: str) -> str:
    key = po_key(raw)
    if not key:
        return ""
    return f"PO-{int(key):06d}"


def import_overrides(db: Session, payload: dict, *, overwrite: bool = False) -> dict:
    """Load stock, notes, manual links, and ignore flags.

    Existing stock, notes, and ignored flags are left alone unless
    ``overwrite`` is true. A sync calls this with overwrite false.
    """
    orders = payload.get("orders") if isinstance(payload, dict) and "orders" in payload else payload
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
            stock = str(body.get("stock") or "full").strip().lower()
            if stock not in STOCK_VALUES:
                stock = "full"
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
            links += 1
    db.commit()
    return {"added": added, "kept": kept, "manual_links": links}


def load_seed_file(db: Session) -> dict:
    if not SEED_PATH.exists():
        ensure_seed_overrides(db)
        return {"source": "builtin", "added": 0}
    import json
    payload = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    result = import_overrides(db, payload, overwrite=False)
    result["source"] = str(SEED_PATH.name)
    return result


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
    row.updated_at = datetime.utcnow()
    return row


def _link_facts(po: dict, mail: dict, received_keys: set) -> dict:
    signal = sent_signal(po)
    key = po_key(po.get("number"))
    received = "Received" if key in received_keys else receipt_status(po)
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
    }
    expected = po_expected_date(po)
    if expected:
        facts["expected_on"] = expected
        facts["expected_source"] = "po"
    extra = mail.get(key) or {}
    if extra.get("po_sent"):
        facts["po_sent"] = True
    if extra.get("email_sent_at"):
        facts["email_sent_at"] = extra["email_sent_at"]
    if extra.get("vendor_ack") and not facts["vendor_ack"]:
        facts["vendor_ack"] = extra["vendor_ack"]
        facts["vendor_ack_on"] = extra.get("vendor_ack_on")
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
    return facts


def _fill_link(row: OrderBoardPoLink, facts: dict, now: datetime) -> None:
    """Update BC and mail facts. Never changes origin or ignored."""
    row.vendor_name = facts.get("vendor_name") or row.vendor_name
    row.vendor_number = facts.get("vendor_number") or row.vendor_number
    row.po_status = facts.get("po_status") or row.po_status
    if facts.get("po_order_date"):
        row.po_order_date = facts["po_order_date"]
    if facts.get("po_sent"):
        row.po_sent = True
    if facts.get("po_sent_on"):
        row.po_sent_on = facts["po_sent_on"]
    if facts.get("email_sent_at") and row.email_sent_at is None:
        row.email_sent_at = facts["email_sent_at"]
    if facts.get("vendor_ack") and not row.ack_override:
        row.vendor_ack = facts["vendor_ack"]
    if facts.get("vendor_ack_on") and not row.ack_on_override:
        if row.vendor_ack_on is None or facts.get("vendor_ack"):
            row.vendor_ack_on = facts["vendor_ack_on"]
    if not row.expected_override and facts.get("expected_on"):
        source = facts.get("expected_source") or "po"
        if source == "vendor" or row.expected_source != "vendor":
            row.expected_on = facts["expected_on"]
            row.expected_source = source
    if facts.get("packing_slip_in"):
        row.packing_slip_in = True
        row.packing_slip = facts.get("packing_slip") or row.packing_slip or "Packing slip in"
    if facts.get("received_status") == "Received" or row.received_status != "Received":
        if facts.get("received_status"):
            row.received_status = facts["received_status"]
    row.upwardor = bool(facts.get("upwardor") or row.upwardor)
    row.updated_at = now


def apply_snapshot(
    db: Session,
    sales_orders: list,
    purchase_orders: list,
    receipts: Optional[list] = None,
    work_descriptions: Optional[dict] = None,
    messages: Optional[list] = None,
    *,
    now: Optional[datetime] = None,
) -> dict:
    """Upsert the stored board. Manual overrides survive a second run."""
    now = now or datetime.utcnow()
    load_seed_file(db)
    mail = scan_messages(messages or [])
    work = {
        normalize_so(str(key)) or str(key): clean_work_description(value)
        for key, value in (work_descriptions or {}).items()
    }
    received_keys = set()
    for receipt in receipts or []:
        key = po_key(receipt.get("orderNumber") or receipt.get("order_number"))
        if key:
            received_keys.add(key)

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

    for existing in db.query(OrderBoardOrder).all():
        if existing.so_number not in seen_sos:
            existing.in_bc = False

    wanted = set()
    for po in purchase_orders or []:
        if "cancel" in str(po.get("status") or "").lower():
            continue
        facts = _link_facts(po, mail, received_keys)
        po_number = facts["po_number"]
        if not po_number:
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

    for current in db.query(OrderBoardPoLink).all():
        if current.origin != "sync" or current.ignored:
            continue
        if current.so_number in seen_sos and (current.so_number, current.po_number) not in wanted:
            db.delete(current)

    for order_row in db.query(OrderBoardOrder).filter(OrderBoardOrder.in_bc.is_(True)).all():
        token = ack_token(order_row.work_description or "")
        if not token or order_row.ack_override:
            continue
        for link in db.query(OrderBoardPoLink).filter(OrderBoardPoLink.so_number == order_row.so_number).all():
            if link.ignored or link.ack_override:
                continue
            link.vendor_ack = token

    db.commit()
    return {
        "sales_orders": len(seen_sos),
        "links": len(wanted),
        "receipts": len(received_keys),
        "mail_purchase_orders": len(mail),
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
    except Exception as exc:
        logger.warning("Order board mail scan failed: %s", exc)
        return {"status": "failed", "detail": str(exc)[:500]}, []
    return {"status": "scanned", "detail": f"{len(messages)} messages", "count": len(messages)}, messages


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
        try:
            work = bc.list_sales_order_work_descriptions() or {}
        except Exception as exc:
            logger.warning("Work Description skipped: %s", exc)
            work = {}
        mail_meta, messages = collect_mail(mail_client, now)
        summary = apply_snapshot(
            db,
            sales,
            purchase_orders,
            receipts,
            work,
            messages,
            now=now,
        )
        summary["mail"] = mail_meta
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
