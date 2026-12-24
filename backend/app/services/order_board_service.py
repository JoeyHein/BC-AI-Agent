"""Order board assembly. Read-only against Business Central.

Business Central documents are cached for a short time so the office TV
can refresh without a new API call on every paint. Stock marks and notes
are read from the portal database on every request, so a save shows up
on the next refresh without waiting for the cache.

Nothing in this module creates or updates a Business Central document.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import (
    IncomingShipmentNotice,
    OpsTrackedLine,
    OpsTrackedPo,
    OrderBoardAckReminder,
    OrderBoardOrder,
    OrderBoardOverride,
    OrderBoardPoLink,
    POAgentLog,
    PackingSlip,
    SupplierConfirmation,
    SupplierOrderMap,
    VendorOrderAck,
)
from app.services.late_orders import normalize_so
from app.services.order_board_status import (
    SEED_FULL_STOCK,
    STOCK_FULL,
    STOCK_VALUES,
    build_board,
    po_key,
)
logger = logging.getLogger(__name__)

# Same dead purchasing-log statuses as PoSoLinkService. Those allocations do not count.
_DEAD_ALLOCATION = {"rejected", "failed", "cancelled", "canceled"}

_LOCK = threading.Lock()
_CACHE = {"at": 0.0, "payload": None}

_NOTE_LIMIT = 500


def clear_order_board_cache() -> None:
    with _LOCK:
        _CACHE["at"] = 0.0
        _CACHE["payload"] = None


def _ttl() -> int:
    try:
        return max(0, int(settings.ORDER_BOARD_CACHE_SECONDS))
    except (TypeError, ValueError):
        return 180


def fetch_bc(client) -> dict:
    """The only Business Central calls the board makes. All three are GET."""
    sales_orders = client.list_all_sales_orders()
    purchase_orders = client.list_all_purchase_orders()
    try:
        work = client.list_sales_order_work_descriptions() or {}
    except Exception as exc:
        logger.warning("Order board Work Description read failed: %s", exc)
        work = {}
    return {
        "sales_orders": list(sales_orders or []),
        "purchase_orders": list(purchase_orders or []),
        "work_descriptions": dict(work),
    }


def get_snapshot(client) -> tuple:
    """Return ``(payload, cache_meta)``. Serves the last good payload on a later failure."""
    ttl = _ttl()
    now = time.monotonic()
    with _LOCK:
        cached = _CACHE["payload"]
        age = now - _CACHE["at"] if cached is not None else None
        if cached is not None and age is not None and age < ttl:
            return cached, {
                "hit": True,
                "ttl_seconds": ttl,
                "age_seconds": int(age),
                "stale": False,
            }
    try:
        payload = fetch_bc(client)
    except Exception:
        with _LOCK:
            if _CACHE["payload"] is not None:
                age = time.monotonic() - _CACHE["at"]
                logger.warning("Order board is serving a stale Business Central snapshot")
                return _CACHE["payload"], {
                    "hit": True,
                    "ttl_seconds": ttl,
                    "age_seconds": int(age),
                    "stale": True,
                }
        raise
    with _LOCK:
        _CACHE["payload"] = payload
        _CACHE["at"] = time.monotonic()
    return payload, {"hit": False, "ttl_seconds": ttl, "age_seconds": 0, "stale": False}


def _quiet(db: Session, fn, default):
    try:
        return fn()
    except Exception as exc:
        logger.warning("Order board portal read skipped: %s", exc)
        db.rollback()
        return default


def _add_link(extra_so_by_po: dict, extra_po_by_so: dict, po_number: str, so_numbers) -> None:
    key = po_key(po_number)
    if not key:
        return
    for raw in so_numbers or []:
        if isinstance(raw, dict):
            raw = raw.get("number") or raw.get("sales_order")
        so = normalize_so(str(raw or ""))
        if not so:
            continue
        extra_so_by_po.setdefault(key, [])
        if so not in extra_so_by_po[key]:
            extra_so_by_po[key].append(so)
        extra_po_by_so.setdefault(so, [])
        if po_number not in extra_po_by_so[so]:
            extra_po_by_so[so].append(po_number)


def _touch(portal_by_po: dict, po_number: str) -> Optional[dict]:
    key = po_key(po_number)
    if not key:
        return None
    return portal_by_po.setdefault(key, {})


def ensure_seed_overrides(db: Session) -> None:
    """Insert the Excel full-stock orders once. Do not overwrite a later edit."""
    existing = {
        normalize_so(row.so_number)
        for row in db.query(OrderBoardOverride).all()
        if row.so_number
    }
    added = False
    for so in SEED_FULL_STOCK:
        if so in existing:
            continue
        db.add(OrderBoardOverride(
            so_number=so,
            stock=STOCK_FULL,
            note="Pulled from stock.",
        ))
        added = True
    if added:
        db.commit()


def load_portal(db: Session) -> dict:
    """Stock marks and the links the portal already stores. No Business Central calls."""
    ensure_seed_overrides(db)
    overrides = {}
    for row in db.query(OrderBoardOverride).all():
        so = normalize_so(row.so_number or "")
        if not so:
            continue
        overrides[so] = {"stock": row.stock or "none", "note": row.note or ""}

    slips: dict = {}

    def _slips():
        for row in db.query(PackingSlip).all():
            if str(row.status or "").lower() == "rejected" or not row.so_number:
                continue
            so = normalize_so(row.so_number)
            if not so:
                continue
            slips.setdefault(so, []).append({
                "status": row.status,
                "shipment_number": row.shipment_number,
            })

    _quiet(db, _slips, None)

    extra_so_by_po: dict = {}
    extra_po_by_so: dict = {}
    portal_by_po: dict = {}

    def _allocations():
        rows = (
            db.query(POAgentLog)
            .filter(POAgentLog.so_allocations.isnot(None))
            .all()
        )
        for row in rows:
            if str(row.status or "").lower() in _DEAD_ALLOCATION:
                continue
            alloc = row.so_allocations or {}
            _add_link(extra_so_by_po, extra_po_by_so, row.bc_po_number or "", list(alloc.keys()))
            info = _touch(portal_by_po, row.bc_po_number or "")
            if info is not None and row.emailed_at:
                info["emailed_at"] = row.emailed_at.isoformat()

    def _tracked_pos():
        for row in db.query(OpsTrackedPo).all():
            _add_link(extra_so_by_po, extra_po_by_so, row.po_number or "", row.so_numbers_json or [])
            info = _touch(portal_by_po, row.po_number or "")
            if info is None:
                continue
            if row.sent_at:
                info["sent_at"] = row.sent_at.isoformat()
            if row.vendor_order_no:
                info["vendor_order_no"] = row.vendor_order_no
                info["has_acknowledgement"] = True
            if str(row.lifecycle or "").lower() == "shipped" or str(row.supplier_status or "").lower() == "shipped":
                info["mail_status"] = "shipped"

    def _tracked_lines():
        rows = (
            db.query(OpsTrackedLine)
            .filter(OpsTrackedLine.linked_po_number.isnot(None))
            .all()
        )
        for row in rows:
            _add_link(extra_so_by_po, extra_po_by_so, row.linked_po_number or "", [row.so_number])

    def _acks():
        for row in db.query(VendorOrderAck).all():
            if str(row.status or "").lower() == "cancelled":
                continue
            _add_link(extra_so_by_po, extra_po_by_so, row.our_po_number or "", row.our_so_numbers or [])
            if not row.our_po_number:
                continue
            info = _touch(portal_by_po, row.our_po_number)
            if info is None:
                continue
            if row.vendor_order_no and not info.get("vendor_order_no"):
                info["vendor_order_no"] = row.vendor_order_no
            if row.vendor_order_no:
                info["has_acknowledgement"] = True
            if row.received_at and not info.get("ack_received_at"):
                info["ack_received_at"] = row.received_at.isoformat()

    def _confirmations():
        for row in db.query(SupplierConfirmation).all():
            if str(row.status or "").lower() == "cancelled":
                continue
            _add_link(extra_so_by_po, extra_po_by_so, row.our_po_number or "", row.our_so_numbers or [])
            if not row.our_po_number:
                continue
            info = _touch(portal_by_po, row.our_po_number)
            if info is None:
                continue
            if row.supplier_order_no and not info.get("vendor_order_no"):
                info["vendor_order_no"] = row.supplier_order_no
                info["has_acknowledgement"] = True
            if str(row.mail_status or "").lower() == "shipped":
                info["mail_status"] = "shipped"

    def _notices():
        for row in db.query(IncomingShipmentNotice).all():
            info = _touch(portal_by_po, row.our_po_number or "")
            if info is None:
                continue
            if str(row.status or "").lower() == "shipped":
                info["ship_notice_status"] = "shipped"
            if row.supplier_order_no and not info.get("vendor_order_no"):
                info["vendor_order_no"] = row.supplier_order_no
                info["has_acknowledgement"] = True

    def _maps():
        for row in db.query(SupplierOrderMap).all():
            _add_link(
                extra_so_by_po,
                extra_po_by_so,
                row.our_po_number or "",
                row.sales_orders_json or [],
            )

    for loader in (_allocations, _tracked_pos, _tracked_lines, _acks, _confirmations, _notices, _maps):
        _quiet(db, loader, None)

    return {
        "overrides": overrides,
        "packing_slips": slips,
        "extra_so_by_po": extra_so_by_po,
        "extra_po_by_so": extra_po_by_so,
        "portal_by_po": portal_by_po,
    }


def _annotate(po: dict, info: dict) -> dict:
    merged = dict(po)
    for field in (
        "sent_at",
        "emailed_at",
        "vendor_order_no",
        "has_acknowledgement",
        "ship_notice_status",
        "mail_status",
        "ack_received_at",
    ):
        if info.get(field) and not merged.get(field):
            merged[field] = info[field]
    return merged


def assemble(db: Session, client=None, now: Optional[datetime] = None) -> dict:
    """The board from the portal database. Does not call Business Central."""
    from app.services.order_board_status import board_from_records
    from app.services.order_board_sync import sync_status

    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc).replace(tzinfo=None)
    ensure_seed_overrides(db)
    overrides = {
        normalize_so(row.so_number): {"stock": row.stock or "none", "note": row.note or ""}
        for row in db.query(OrderBoardOverride).all()
        if row.so_number
    }
    orders = []
    for row in db.query(OrderBoardOrder).filter(OrderBoardOrder.in_bc.is_(True)).all():
        mark = overrides.get(row.so_number) or {}
        orders.append({
            "so_number": row.so_number,
            "bc_id": row.bc_id,
            "order_date": row.order_date,
            "customer_name": row.customer_name,
            "customer_number": row.customer_number,
            "customer_po": row.customer_po,
            "amount": row.amount,
            "requested_date": row.requested_date,
            "promised_date": row.promised_date,
            "shipped_status": row.shipped_status,
            "credit": row.credit,
            "work_description": row.work_description,
            "ack_override": row.ack_override,
            "ack_on_override": row.ack_on_override,
            "expected_override": row.expected_override,
            "stock": mark.get("stock") or "none",
            "note": mark.get("note") or "",
        })
    last_reminder = {}
    for reminder in db.query(OrderBoardAckReminder).filter(OrderBoardAckReminder.dry_run.is_(False)).all():
        current = last_reminder.get(reminder.po_number)
        if current is None or (reminder.sent_at and reminder.sent_at > current):
            last_reminder[reminder.po_number] = reminder.sent_at
    links = []
    for row in db.query(OrderBoardPoLink).all():
        links.append({
            "so_number": row.so_number,
            "po_number": row.po_number,
            "vendor_name": row.vendor_name,
            "vendor_number": row.vendor_number,
            "origin": row.origin,
            "ignored": row.ignored,
            "po_status": row.po_status,
            "po_order_date": row.po_order_date,
            "po_sent": row.po_sent,
            "po_sent_on": row.po_sent_on,
            "vendor_ack": row.vendor_ack,
            "vendor_ack_on": row.vendor_ack_on,
            "ack_override": row.ack_override,
            "ack_on_override": row.ack_on_override,
            "expected_on": row.expected_on,
            "expected_override": row.expected_override,
            "packing_slip": row.packing_slip,
            "packing_slip_in": row.packing_slip_in,
            "received_status": row.received_status,
            "upwardor": row.upwardor,
            "note": row.note,
            "ack_hold": row.ack_hold,
            "ack_source": row.ack_source,
            "tpl_stock": row.tpl_stock,
            "item_summary": row.item_summary,
            "shipped_on": row.shipped_on,
            "vendor_ready_on": row.vendor_ready_on,
            "ack_reminder_on": last_reminder.get(row.po_number),
        })
    board = board_from_records(orders, links, generated_at=now or datetime.now(timezone.utc))
    board["sync"] = sync_status(db, moment)
    board["read_only_business_central"] = True
    board["source"] = "portal"
    _attach_customer_delay_flags(db, board)
    return board


def _attach_customer_delay_flags(db: Session, board: dict) -> None:
    """Show staff which orders need a customer delay review. Never sends mail."""
    try:
        from sqlalchemy import inspect
        from app.db.models import CustomerOrderStatus

        bind = db.get_bind()
        if bind is None or not inspect(bind).has_table("customer_order_status"):
            return
        flags = {
            row.so_number: row
            for row in db.query(CustomerOrderStatus).filter(CustomerOrderStatus.delay_flagged.is_(True)).all()
        }
    except Exception:
        return
    delayed = []
    for row in board.get("rows") or board.get("orders") or []:
        so = row.get("sales_order") or row.get("so_number")
        flag = flags.get(so)
        row["delay_flagged"] = bool(flag)
        row["delay_reason"] = flag.delay_reason if flag else None
        row["customer_stage"] = flag.stage if flag else None
        if flag:
            delayed.append({
                "sales_order": so,
                "customer_name": row.get("customer_name"),
                "delay_reason": flag.delay_reason,
                "stage": flag.stage,
            })
    board["customer_delay_reviews"] = delayed
    board["customer_delay_count"] = len({item["sales_order"] for item in delayed})


def save_override(
    db: Session,
    so_number: str,
    *,
    stock: str,
    note: str,
    user_id: Optional[int],
) -> OrderBoardOverride:
    so = normalize_so(so_number or "")
    if not so:
        raise ValueError("Sales order number is required")
    cleaned = (stock or "").strip().lower()
    if cleaned not in STOCK_VALUES:
        raise ValueError("Stock must be none, partial, or full")
    text = (note or "").strip()
    if len(text) > _NOTE_LIMIT:
        raise ValueError(f"Note is limited to {_NOTE_LIMIT} characters")
    row = (
        db.query(OrderBoardOverride)
        .filter(OrderBoardOverride.so_number == so)
        .one_or_none()
    )
    if row is None:
        row = OrderBoardOverride(so_number=so)
        db.add(row)
    row.stock = cleaned
    row.note = text
    row.updated_at = datetime.utcnow()
    row.updated_by_user_id = user_id
    db.commit()
    db.refresh(row)
    return row


def public_override(row: OrderBoardOverride) -> dict:
    return {
        "sales_order": row.so_number,
        "stock": row.stock,
        "note": row.note or "",
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }
