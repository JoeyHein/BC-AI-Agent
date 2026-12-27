"""Customer-facing sales-order stage.

This module computes a stage from the order board, linked purchase orders,
supplier confirmations, production tasks, and packing slips. It does not
call Business Central and it does not send mail.

Customer labels never include a vendor name or a purchase-order number.
Staff delay flags are stored for review. Nothing here emails a customer.
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Optional

from sqlalchemy import inspect
from sqlalchemy.orm import Session

from app.services.late_orders import normalize_so, parse_date

logger = logging.getLogger(__name__)

FLOW_SUPPLIER = "supplier"
FLOW_IN_HOUSE = "in_house"
FLOW_STOCK = "stock"

STAGE_PENDING = "pending"
STAGE_PROCESSED = "processed"
STAGE_PRODUCTION = "production"
STAGE_COMPLETED_AWAITING = "completed_awaiting_warehouse"
STAGE_SHIPPED_WAREHOUSE = "shipped_to_warehouse"
STAGE_PARTIAL = "partially_received"
STAGE_RECEIVED = "received_at_warehouse"
STAGE_MATERIALS = "materials_ordered"
STAGE_IN_PRODUCTION = "in_production"
STAGE_BUILT = "built_ready_to_ship"
STAGE_SHIPPED_CUSTOMER = "shipped_to_customer"

SUPPLIER_STAGES = (
    STAGE_PENDING,
    STAGE_PROCESSED,
    STAGE_PRODUCTION,
    STAGE_COMPLETED_AWAITING,
    STAGE_SHIPPED_WAREHOUSE,
    STAGE_PARTIAL,
    STAGE_RECEIVED,
    STAGE_SHIPPED_CUSTOMER,
)
IN_HOUSE_STAGES = (
    STAGE_PENDING,
    STAGE_MATERIALS,
    STAGE_IN_PRODUCTION,
    STAGE_BUILT,
    STAGE_SHIPPED_CUSTOMER,
)
STOCK_STAGES = (
    STAGE_PENDING,
    STAGE_RECEIVED,
    STAGE_SHIPPED_CUSTOMER,
)

STAGE_LABELS = {
    STAGE_PENDING: "Pending",
    STAGE_PROCESSED: "Processed",
    STAGE_PRODUCTION: "Production",
    STAGE_COMPLETED_AWAITING: "Completed – awaiting shipping to warehouse",
    STAGE_SHIPPED_WAREHOUSE: "Shipped to warehouse",
    STAGE_PARTIAL: "Partially received",
    STAGE_RECEIVED: "Received at warehouse – pending shipping to customer",
    STAGE_MATERIALS: "Materials ordered",
    STAGE_IN_PRODUCTION: "In production – Open DC shop",
    STAGE_BUILT: "Built – ready to ship",
    STAGE_SHIPPED_CUSTOMER: "Shipped / ready for pickup",
}

STAGE_DETAILS = {
    STAGE_PENDING: "We have your order and are preparing it.",
    STAGE_PROCESSED: "Your order has been placed with the manufacturer.",
    STAGE_PRODUCTION: "The manufacturer has confirmed your order and production is underway.",
    STAGE_COMPLETED_AWAITING: "Manufacturing is complete. The order is waiting to ship to our warehouse.",
    STAGE_SHIPPED_WAREHOUSE: "Your order has shipped to our warehouse.",
    STAGE_PARTIAL: "Part of your order has arrived at our warehouse.",
    STAGE_RECEIVED: "Your order is at our warehouse and waiting to ship to you.",
    STAGE_MATERIALS: "Materials for your order have been ordered for our shop.",
    STAGE_IN_PRODUCTION: "Your order is being built in our shop.",
    STAGE_BUILT: "Your order is built and ready to ship.",
    STAGE_SHIPPED_CUSTOMER: "Your order has shipped or is ready for pickup.",
}

# Days from the current stage date to the next customer-visible milestone.
# Upwardor acknowledgement to warehouse ship is 3 weeks.
LEAD_DAYS = {
    FLOW_SUPPLIER: {
        STAGE_PENDING: 5,
        STAGE_PROCESSED: 24,
        STAGE_PRODUCTION: 21,
        STAGE_COMPLETED_AWAITING: 7,
        STAGE_SHIPPED_WAREHOUSE: 5,
        STAGE_PARTIAL: 4,
        STAGE_RECEIVED: 2,
        STAGE_SHIPPED_CUSTOMER: 0,
    },
    FLOW_IN_HOUSE: {
        STAGE_PENDING: 7,
        STAGE_MATERIALS: 10,
        STAGE_IN_PRODUCTION: 7,
        STAGE_BUILT: 2,
        STAGE_SHIPPED_CUSTOMER: 0,
    },
    FLOW_STOCK: {
        STAGE_PENDING: 2,
        STAGE_RECEIVED: 2,
        STAGE_SHIPPED_CUSTOMER: 0,
    },
}

UPWARDOR_DELAY_DAYS = 35

_VENDOR_BITS = (
    "upwardor",
    "upward",
    "elton",
    "nice",
    "cardinal",
    "ultra-lite",
    "ultralite",
    "ultra lite",
    "guardian",
    "amarr",
    "clopay",
    "wayne dalton",
    "haas",
)
_PO_RE = re.compile(r"\bPO-?\s*\d{3,8}\b", re.IGNORECASE)
_IN_HOUSE_RE = re.compile(
    r"\b(alumin(?:um|ium)|full[\s-]?view|shop[\s-]?built|in[\s-]?house|glazing)\b",
    re.IGNORECASE,
)
_MATERIAL_RE = re.compile(
    r"\b(glass|extrusion|aluminum|aluminium|glazing)\b",
    re.IGNORECASE,
)


def stage_label(stage: str) -> str:
    return STAGE_LABELS.get(stage, "Pending")


def stages_for_flow(flow: str, *, include_materials: bool = True) -> tuple[str, ...]:
    if flow == FLOW_IN_HOUSE:
        if include_materials:
            return IN_HOUSE_STAGES
        return tuple(stage for stage in IN_HOUSE_STAGES if stage != STAGE_MATERIALS)
    if flow == FLOW_STOCK:
        return STOCK_STAGES
    return SUPPLIER_STAGES


def redact_customer_text(value: Any) -> str:
    """Strip vendor names and purchase-order numbers from customer-facing text."""
    text = str(value or "")
    if not text:
        return ""
    text = _PO_RE.sub("manufacturer order", text)
    for bit in _VENDOR_BITS:
        text = re.sub(re.escape(bit), "manufacturer", text, flags=re.IGNORECASE)
    text = re.sub(r"\s{2,}", " ", text).strip()
    return text


def _as_date(value) -> Optional[date]:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return parse_date(value)


def _as_datetime(value) -> Optional[datetime]:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None) if value.tzinfo else value
    day = _as_date(value)
    if day is None:
        return None
    return datetime(day.year, day.month, day.day)


def _truthy(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y"}
    return bool(value)


def _link_ack(link: dict) -> str:
    return str(link.get("ack_override") or link.get("vendor_ack") or "").strip()


def _link_ack_on(link: dict) -> Optional[date]:
    return _as_date(link.get("ack_on_override") or link.get("vendor_ack_on"))


def _link_sent(link: dict) -> bool:
    return _truthy(link.get("po_sent")) or bool(link.get("email_sent_at"))


def _active_links(links: Iterable[dict]) -> list[dict]:
    return [link for link in (links or []) if not _truthy(link.get("ignored"))]


def _confirmation_ready(confirmations: Iterable[dict], po_number: str) -> Optional[date]:
    wanted = str(po_number or "").strip().upper()
    for row in confirmations or []:
        status = str(row.get("mail_status") or "").strip().lower()
        if status not in {"ready_for_pickup", "ready for pickup"}:
            continue
        ours = str(row.get("our_po_number") or row.get("po_number") or "").strip().upper()
        if wanted and ours and ours != wanted and ours.replace("PO-", "") != wanted.replace("PO-", ""):
            continue
        return _as_date(row.get("status_at") or row.get("expected_receipt_date")) or date.today()
    return None


def _po_stage(link: dict, confirmations: Iterable[dict]) -> tuple[str, Optional[date], str]:
    received = str(link.get("received_status") or "").strip()
    if received == "Received":
        return STAGE_RECEIVED, _as_date(link.get("shipped_on") or link.get("vendor_ready_on")), "receipt"
    if received == "Partial":
        return STAGE_PARTIAL, _as_date(link.get("shipped_on") or link.get("vendor_ready_on")), "partial_receipt"
    if _truthy(link.get("packing_slip_in")):
        return STAGE_SHIPPED_WAREHOUSE, _as_date(link.get("shipped_on")), "packing_slip"
    ready_on = _as_date(link.get("vendor_ready_on")) or _confirmation_ready(confirmations, link.get("po_number"))
    if ready_on:
        return STAGE_COMPLETED_AWAITING, ready_on, "vendor_ready"
    if _link_ack(link) or _link_ack_on(link):
        return STAGE_PRODUCTION, _link_ack_on(link) or _as_date(link.get("po_sent_on")), "acknowledgement"
    if _link_sent(link):
        sent_on = _as_date(link.get("po_sent_on") or link.get("email_sent_at") or link.get("po_order_date"))
        return STAGE_PROCESSED, sent_on, "po_sent"
    return STAGE_PENDING, _as_date(link.get("po_order_date")), "po_unsent"


def _rank(flow: str, stage: str) -> int:
    order = stages_for_flow(flow)
    try:
        return order.index(stage)
    except ValueError:
        return 0


def _worst(flow: str, stages: list[str]) -> str:
    if not stages:
        return STAGE_PENDING
    return min(stages, key=lambda stage: _rank(flow, stage))


def _looks_in_house(order: dict, production: Optional[dict]) -> bool:
    if production and (production.get("orders") or production.get("tasks") or production.get("mapped")):
        return True
    blob = " ".join(
        str(order.get(key) or "")
        for key in ("work_description", "item_summary", "note")
    )
    return bool(_IN_HOUSE_RE.search(blob))


def _has_material_po(links: list[dict]) -> bool:
    for link in links:
        blob = " ".join(
            str(link.get(key) or "")
            for key in ("item_summary", "note", "vendor_name")
        )
        if _MATERIAL_RE.search(blob) or _link_sent(link):
            return True
    return bool(links)


def _production_stage(production: Optional[dict]) -> tuple[Optional[str], Optional[date], str]:
    if not production:
        return None, None, ""
    tasks = list(production.get("tasks") or [])
    orders = list(production.get("orders") or [])
    if not tasks and not orders and not production.get("mapped"):
        return None, None, ""
    if tasks:
        statuses = [str(task.get("status") or "").strip().lower() for task in tasks]
        if statuses and all(status == "completed" for status in statuses):
            done = [_as_date(task.get("completed_at")) for task in tasks]
            done = [day for day in done if day]
            return STAGE_BUILT, max(done) if done else None, "production_complete"
        if any(status in {"in_progress", "completed", "blocked"} for status in statuses):
            started = [_as_date(task.get("scheduled_date") or task.get("updated_at")) for task in tasks]
            started = [day for day in started if day]
            return STAGE_IN_PRODUCTION, min(started) if started else None, "production_tasks"
        return STAGE_PENDING, None, "production_pending"
    released = False
    finished = False
    when = None
    for order in orders:
        status = str(order.get("status") or "").strip().lower()
        if status in {"finished", "completed"}:
            finished = True
        if status in {"released", "in_progress", "firm planned", "firm_planned"}:
            released = True
        when = when or _as_date(order.get("start_date") or order.get("due_date"))
    if finished:
        return STAGE_BUILT, when, "production_order"
    if released or production.get("mapped"):
        return STAGE_IN_PRODUCTION, when, "production_order"
    return STAGE_PENDING, when, "production_planned"


def _shipped_to_customer(order: dict, packing_slips: Iterable[dict], shipments: Iterable[dict]) -> tuple[bool, Optional[date], str]:
    shipped_status = str(order.get("shipped_status") or "").strip()
    slip_dates = []
    for slip in packing_slips or []:
        so = normalize_so(str(slip.get("so_number") or ""))
        if so and so != normalize_so(str(order.get("so_number") or order.get("number") or "")):
            continue
        slip_dates.append(_as_date(slip.get("posting_date") or slip.get("created_at")))
    ship_dates = [_as_date(row.get("shipment_date") or row.get("shipmentDate")) for row in (shipments or [])]
    ship_dates = [day for day in ship_dates if day]
    slip_dates = [day for day in slip_dates if day]
    if shipped_status == "Shipped" or slip_dates or ship_dates:
        when = None
        for day in slip_dates + ship_dates:
            when = day if when is None else max(when, day)
        source = "packing_slip" if slip_dates else "sales_shipment"
        return True, when, source
    return False, None, ""


def _eta(flow: str, stage: str, stage_at: Optional[date], today: date) -> Optional[date]:
    lead = LEAD_DAYS.get(flow, LEAD_DAYS[FLOW_SUPPLIER]).get(stage, 0)
    if lead <= 0:
        return stage_at or today
    start = stage_at or today
    return start + timedelta(days=lead)


def _delay_flag(links: list[dict], today: date, shipped_customer: bool) -> tuple[bool, Optional[str]]:
    if shipped_customer:
        return False, None
    for link in links:
        if not _truthy(link.get("upwardor")):
            continue
        received = str(link.get("received_status") or "")
        if received in {"Received", "Partial"} or _truthy(link.get("packing_slip_in")):
            continue
        start = _link_ack_on(link) or _as_date(link.get("po_sent_on") or link.get("po_order_date") or link.get("email_sent_at"))
        if start is None:
            continue
        if (today - start).days >= UPWARDOR_DELAY_DAYS:
            return True, (
                "Manufacturer order has not shipped within 5 weeks of acknowledgement. "
                "Staff review required before any customer update."
            )
    return False, None


def compute_customer_status(
    order: dict,
    links: Optional[list] = None,
    *,
    confirmations: Optional[list] = None,
    production: Optional[dict] = None,
    packing_slips: Optional[list] = None,
    shipments: Optional[list] = None,
    today: Optional[date] = None,
) -> dict:
    """Return the customer-facing status for one sales order.

    ``order`` is an order-board row (or equivalent dict). ``links`` are
    ``order_board_po_links`` rows. Ignored links are left out of the
    top-level stage. The result is safe to show a customer except for
    ``delay_flagged`` / ``delay_reason``, which stay on the staff side.
    """
    today = today or date.today()
    order = order or {}
    so = normalize_so(str(order.get("so_number") or order.get("number") or order.get("sales_order") or ""))
    active = _active_links(links or [])
    confirmations = confirmations or []
    stock = str(order.get("stock") or "none").strip().lower()
    shipped, shipped_on, ship_source = _shipped_to_customer(order, packing_slips or [], shipments or [])

    in_house = _looks_in_house(order, production)
    if stock == "full" and not in_house:
        flow = FLOW_STOCK
    elif in_house:
        flow = FLOW_IN_HOUSE
    else:
        flow = FLOW_SUPPLIER

    groups = []
    stage = STAGE_PENDING
    stage_at = _as_date(order.get("order_date"))
    source = "order_board"
    include_materials = True

    if shipped:
        stage = STAGE_SHIPPED_CUSTOMER
        stage_at = shipped_on or stage_at
        source = ship_source
    elif flow == FLOW_STOCK:
        stage = STAGE_RECEIVED
        source = "stock"
    elif flow == FLOW_IN_HOUSE:
        prod_stage, prod_on, prod_source = _production_stage(production)
        materials = _has_material_po(active)
        include_materials = materials
        if prod_stage == STAGE_BUILT:
            stage, stage_at, source = STAGE_BUILT, prod_on or stage_at, prod_source
        elif prod_stage == STAGE_IN_PRODUCTION:
            stage, stage_at, source = STAGE_IN_PRODUCTION, prod_on or stage_at, prod_source
        elif materials:
            sent_dates = [
                _as_date(link.get("po_sent_on") or link.get("email_sent_at") or link.get("po_order_date"))
                for link in active
            ]
            sent_dates = [day for day in sent_dates if day]
            stage = STAGE_MATERIALS
            stage_at = min(sent_dates) if sent_dates else stage_at
            source = "material_po"
        else:
            stage = STAGE_PENDING
            source = "in_house"
        if active:
            for index, link in enumerate(active, start=1):
                po_stage, po_on, po_source = _po_stage(link, confirmations)
                groups.append({
                    "label": f"Materials {index}" if len(active) > 1 else "Materials",
                    "stage": po_stage,
                    "stage_label": stage_label(po_stage) if po_stage in STAGE_LABELS else stage_label(stage),
                    "stage_at": po_on.isoformat() if po_on else None,
                    "source": po_source,
                })
    else:
        if not active:
            stage = STAGE_PENDING
            source = "no_po"
        else:
            po_stages = []
            dates = []
            for index, link in enumerate(active, start=1):
                po_stage, po_on, po_source = _po_stage(link, confirmations)
                po_stages.append(po_stage)
                if po_on:
                    dates.append(po_on)
                groups.append({
                    "label": f"Item group {index}" if len(active) > 1 else "Order",
                    "stage": po_stage,
                    "stage_label": stage_label(po_stage),
                    "stage_at": po_on.isoformat() if po_on else None,
                    "source": po_source,
                })
            stage = _worst(FLOW_SUPPLIER, po_stages)
            matching = [group for group in groups if group["stage"] == stage and group.get("stage_at")]
            if matching:
                stage_at = _as_date(matching[0]["stage_at"])
            elif dates:
                stage_at = min(dates)
            source = next((group["source"] for group in groups if group["stage"] == stage), "po_link")

    delay_flagged, delay_reason = _delay_flag(active, today, shipped)
    eta = _eta(flow, stage, stage_at, today)
    steps = list(stages_for_flow(flow, include_materials=include_materials))
    stage_dates = {STAGE_PENDING: _as_date(order.get("order_date"))}
    if flow == FLOW_SUPPLIER:
        sent_dates = [
            _as_date(link.get("po_sent_on") or link.get("email_sent_at") or link.get("po_order_date"))
            for link in active if _link_sent(link)
        ]
        ack_dates = [_link_ack_on(link) for link in active if _link_ack(link) or _link_ack_on(link)]
        ready_dates = [_as_date(link.get("vendor_ready_on")) for link in active]
        ship_dates = [_as_date(link.get("shipped_on")) for link in active if _truthy(link.get("packing_slip_in"))]
        stage_dates[STAGE_PROCESSED] = min((day for day in sent_dates if day), default=None)
        stage_dates[STAGE_PRODUCTION] = min((day for day in ack_dates if day), default=None)
        stage_dates[STAGE_COMPLETED_AWAITING] = min((day for day in ready_dates if day), default=None)
        stage_dates[STAGE_SHIPPED_WAREHOUSE] = min((day for day in ship_dates if day), default=None)
        if any(str(link.get("received_status") or "") == "Partial" for link in active):
            stage_dates[STAGE_PARTIAL] = stage_dates.get(STAGE_SHIPPED_WAREHOUSE) or stage_at
        if active and all(str(link.get("received_status") or "") == "Received" for link in active):
            stage_dates[STAGE_RECEIVED] = stage_at
    elif flow == FLOW_IN_HOUSE:
        if include_materials:
            stage_dates[STAGE_MATERIALS] = stage_at if stage == STAGE_MATERIALS else None
        if stage in {STAGE_IN_PRODUCTION, STAGE_BUILT, STAGE_SHIPPED_CUSTOMER}:
            stage_dates[STAGE_IN_PRODUCTION] = stage_at if stage == STAGE_IN_PRODUCTION else stage_dates.get(STAGE_IN_PRODUCTION)
        if stage in {STAGE_BUILT, STAGE_SHIPPED_CUSTOMER}:
            stage_dates[STAGE_BUILT] = stage_at if stage == STAGE_BUILT else None
    elif flow == FLOW_STOCK:
        stage_dates[STAGE_RECEIVED] = _as_date(order.get("order_date"))
    if shipped:
        stage_dates[STAGE_SHIPPED_CUSTOMER] = shipped_on or stage_at
    stage_dates[stage] = stage_at or stage_dates.get(stage)
    detail = {
        "label": stage_label(stage),
        "summary": STAGE_DETAILS.get(stage, STAGE_DETAILS[STAGE_PENDING]),
        "groups": groups if len(groups) > 1 else [],
        "flow": flow,
    }
    return {
        "so_number": so,
        "customer_number": str(order.get("customer_number") or "").strip() or None,
        "flow": flow,
        "stage": stage,
        "stage_label": stage_label(stage),
        "stage_at": stage_at,
        "eta": eta,
        "detail": detail,
        "delay_flagged": delay_flagged,
        "delay_reason": delay_reason,
        "source": source,
        "include_materials": include_materials,
        "stages": steps,
        "stage_dates": {key: value for key, value in stage_dates.items() if value},
    }


def customer_timeline(status: dict, events: Optional[list] = None) -> list[dict]:
    """Build a customer timeline from a computed or stored status plus events."""
    flow = status.get("flow") or FLOW_SUPPLIER
    include_materials = True
    detail = status.get("detail") or {}
    if flow == FLOW_IN_HOUSE and not detail.get("groups") and status.get("stage") != STAGE_MATERIALS:
        include_materials = status.get("stage") == STAGE_MATERIALS or bool(status.get("include_materials"))
        if status.get("include_materials") is False:
            include_materials = False
    steps = list(status.get("stages") or stages_for_flow(flow, include_materials=include_materials))
    current = status.get("stage") or STAGE_PENDING
    if current not in steps:
        steps.append(current)
    event_at = {}
    for event in events or []:
        stage = event.get("stage") if isinstance(event, dict) else getattr(event, "stage", None)
        occurred = event.get("occurred_at") if isinstance(event, dict) else getattr(event, "occurred_at", None)
        if stage:
            event_at[stage] = occurred
    current_idx = steps.index(current) if current in steps else 0
    timeline = []
    for index, stage in enumerate(steps):
        if index < current_idx:
            step_status = "completed"
        elif index == current_idx:
            step_status = "current" if stage != STAGE_SHIPPED_CUSTOMER else "completed"
        else:
            step_status = "pending"
        occurred = event_at.get(stage)
        if occurred is None and stage == current:
            occurred = status.get("stage_at")
        timestamp = None
        if isinstance(occurred, datetime):
            timestamp = occurred.isoformat()
        elif isinstance(occurred, date):
            timestamp = occurred.isoformat()
        elif occurred:
            timestamp = str(occurred)
        timeline.append({
            "event_type": stage,
            "description": stage_label(stage),
            "detail": STAGE_DETAILS.get(stage, ""),
            "timestamp": timestamp,
            "status": step_status,
        })
    return timeline


def estimated_lead_times() -> dict:
    """Lead-time table that replaces the generic 1/3/10/2/1 defaults."""
    transitions = []
    for flow, stages in (
        (FLOW_SUPPLIER, SUPPLIER_STAGES),
        (FLOW_IN_HOUSE, IN_HOUSE_STAGES),
        (FLOW_STOCK, STOCK_STAGES),
    ):
        for index, stage in enumerate(stages[:-1]):
            nxt = stages[index + 1]
            transitions.append({
                "flow": flow,
                "from_step": stage,
                "to_step": nxt,
                "avg_days": LEAD_DAYS[flow].get(stage, 1),
                "from_label": stage_label(stage),
                "to_label": stage_label(nxt),
            })
    return {
        "transitions": transitions,
        "data_source": "lead_times",
        "upwardor_ack_to_ship_days": 21,
        "delay_review_days": UPWARDOR_DELAY_DAYS,
    }


def _tables_ready(db: Session) -> bool:
    bind = db.get_bind()
    if bind is None:
        return False
    inspector = inspect(bind)
    names = set(inspector.get_table_names())
    return {"customer_order_status", "customer_order_events", "order_board_orders"}.issubset(names)


def _row_dict(row) -> dict:
    data = {}
    for column in row.__table__.columns:
        data[column.name] = getattr(row, column.name)
    return data


def _load_production(db: Session, prod_so_map: Optional[dict] = None) -> dict[str, dict]:
    by_so: dict[str, dict] = {}
    so_by_prod = {}
    for prod_no, so in (prod_so_map or {}).items():
        so_key = normalize_so(str(so or ""))
        if not so_key:
            continue
        so_by_prod[str(prod_no)] = so_key
        slot = by_so.setdefault(so_key, {"orders": [], "tasks": [], "mapped": True})
        slot["mapped"] = True
        slot["orders"].append({"bc_prod_order_number": str(prod_no), "status": "released"})

    try:
        from app.db.models import ProductionOrder, ProductionTask, SalesOrder
    except Exception:
        return by_so

    inspector = inspect(db.get_bind())
    tables = set(inspector.get_table_names())
    sales_by_id = {}
    if "sales_orders" in tables:
        for row in db.query(SalesOrder).all():
            number = normalize_so(str(row.bc_order_number or ""))
            if number:
                sales_by_id[row.id] = number
    if "production_orders" in tables:
        for row in db.query(ProductionOrder).all():
            so_key = sales_by_id.get(row.sales_order_id) or so_by_prod.get(str(row.bc_prod_order_number or ""))
            if not so_key:
                continue
            slot = by_so.setdefault(so_key, {"orders": [], "tasks": [], "mapped": False})
            status = row.status.value if hasattr(row.status, "value") else str(row.status or "")
            slot["orders"].append({
                "bc_prod_order_number": row.bc_prod_order_number,
                "status": status,
                "start_date": row.start_date,
                "due_date": row.due_date,
            })
            if row.bc_prod_order_number:
                so_by_prod[str(row.bc_prod_order_number)] = so_key
    if "production_tasks" in tables:
        for row in db.query(ProductionTask).all():
            so_key = so_by_prod.get(str(row.bc_prod_order_no or ""))
            if not so_key:
                continue
            slot = by_so.setdefault(so_key, {"orders": [], "tasks": [], "mapped": False})
            status = row.status.value if hasattr(row.status, "value") else str(row.status or "")
            slot["tasks"].append({
                "status": status,
                "scheduled_date": row.scheduled_date,
                "completed_at": row.completed_at,
                "updated_at": row.updated_at,
            })
    return by_so


def populate_customer_numbers(db: Session) -> int:
    """Copy BC customer numbers onto bc_customers from metadata and the board."""
    from app.db.models import BCCustomer, OrderBoardOrder

    inspector = inspect(db.get_bind())
    tables = set(inspector.get_table_names())
    if "bc_customers" not in tables:
        return 0
    updated = 0
    customers = db.query(BCCustomer).all()
    by_number = {}
    for customer in customers:
        meta = customer.customer_metadata or {}
        number = str(customer.customer_number or meta.get("number") or "").strip()
        if number and customer.customer_number != number:
            customer.customer_number = number
            updated += 1
        if customer.customer_number:
            by_number[customer.customer_number] = customer
    if "order_board_orders" in tables:
        for order in db.query(OrderBoardOrder).all():
            number = str(order.customer_number or "").strip()
            if not number:
                continue
            match = by_number.get(number)
            if match is None:
                for customer in customers:
                    meta = customer.customer_metadata or {}
                    if str(meta.get("number") or "").strip() == number:
                        match = customer
                        break
            if match is not None and not match.customer_number:
                match.customer_number = number
                by_number[number] = match
                updated += 1
    return updated


def apply_vendor_ready(db: Session, *, today: Optional[date] = None) -> int:
    """Set vendor_ready_on from supplier confirmations that are ready for pickup."""
    from app.db.models import OrderBoardPoLink, SupplierConfirmation

    inspector = inspect(db.get_bind())
    tables = set(inspector.get_table_names())
    if "order_board_po_links" not in tables or "supplier_confirmations" not in tables:
        return 0
    today = today or date.today()
    ready = {}
    for row in db.query(SupplierConfirmation).all():
        if str(row.mail_status or "").strip().lower() != "ready_for_pickup":
            continue
        po = str(row.our_po_number or "").strip()
        if not po:
            continue
        ready[po.upper()] = _as_date(row.status_at) or today
        ready[po.upper().replace("PO-", "")] = ready[po.upper()]
    changed = 0
    for link in db.query(OrderBoardPoLink).all():
        key = str(link.po_number or "").strip().upper()
        when = ready.get(key) or ready.get(key.replace("PO-", ""))
        if when and link.vendor_ready_on is None:
            link.vendor_ready_on = when
            changed += 1
    return changed


def persist_status(db: Session, computed: dict, *, bc_customer_id: Optional[str] = None, now: Optional[datetime] = None) -> None:
    from app.db.models import CustomerOrderEvent, CustomerOrderStatus

    now = now or datetime.utcnow()
    so = computed["so_number"]
    row = db.query(CustomerOrderStatus).filter(CustomerOrderStatus.so_number == so).one_or_none()
    stage_at = _as_datetime(computed.get("stage_at")) or now
    if row is None:
        row = CustomerOrderStatus(so_number=so)
        db.add(row)
    row.bc_customer_id = bc_customer_id or row.bc_customer_id
    row.customer_number = computed.get("customer_number") or row.customer_number
    row.flow = computed["flow"]
    row.stage = computed["stage"]
    row.stage_at = stage_at
    row.eta = computed.get("eta")
    row.detail = computed.get("detail")
    row.delay_flagged = bool(computed.get("delay_flagged"))
    row.delay_reason = computed.get("delay_reason")
    row.updated_at = now

    reached = []
    for stage in computed.get("stages") or []:
        reached.append(stage)
        if stage == computed["stage"]:
            break
    evidence = {
        "source": computed.get("source"),
        "flow": computed.get("flow"),
    }
    stage_dates = computed.get("stage_dates") or {}
    order_day = _as_datetime(stage_dates.get("pending")) or stage_at
    existing_rows = {
        event.stage: event
        for event in db.query(CustomerOrderEvent).filter(CustomerOrderEvent.so_number == so).all()
    }
    for stage in reached:
        occurred = _as_datetime(stage_dates.get(stage)) or (stage_at if stage == computed["stage"] else order_day)
        if occurred and stage_at and occurred > stage_at and stage != computed["stage"]:
            occurred = order_day or stage_at
        current = existing_rows.get(stage)
        if current is not None:
            if occurred and current.occurred_at != occurred:
                current.occurred_at = occurred
            continue
        db.add(CustomerOrderEvent(
            so_number=so,
            stage=stage,
            occurred_at=occurred or now,
            source=computed.get("source") or "sync",
            evidence=evidence,
        ))


def refresh_customer_order_status(
    db: Session,
    *,
    now: Optional[datetime] = None,
    prod_so_map: Optional[dict] = None,
    messages: Optional[list] = None,
) -> dict:
    """Recompute every in-BC board order. Does not send email."""
    from app.db.models import (
        BCCustomer,
        CustomerOrderStatus,
        OrderBoardOrder,
        OrderBoardOverride,
        OrderBoardPoLink,
        PackingSlip,
        SupplierConfirmation,
    )
    from app.services.michael_weekly_parser import apply_michael_weekly_ready

    if not _tables_ready(db):
        return {"updated": 0, "skipped": "tables_missing"}

    delay_tables_ready = False
    delay_directory = None
    try:
        delay_tables_ready = inspect(db.get_bind()).has_table("customer_delay_alerts")
        if delay_tables_ready:
            from app.services.customer_update_drafts import load_customer_directory
            delay_directory = load_customer_directory(db)
    except Exception:
        delay_tables_ready = False
        delay_directory = None

    now = now or datetime.utcnow()
    today = now.date()
    populate_customer_numbers(db)
    ready_from_confirmations = apply_vendor_ready(db, today=today)
    ready_from_mail = apply_michael_weekly_ready(db, messages or [], today=today)

    customers = {}
    if inspect(db.get_bind()).has_table("bc_customers"):
        for customer in db.query(BCCustomer).all():
            if customer.customer_number:
                customers[customer.customer_number] = customer.bc_customer_id

    overrides = {
        normalize_so(row.so_number): row.stock or "none"
        for row in db.query(OrderBoardOverride).all()
    } if inspect(db.get_bind()).has_table("order_board_overrides") else {}

    links_by_so: dict[str, list] = {}
    for link in db.query(OrderBoardPoLink).all():
        links_by_so.setdefault(link.so_number, []).append(_row_dict(link))

    confirmations = []
    if inspect(db.get_bind()).has_table("supplier_confirmations"):
        confirmations = [_row_dict(row) for row in db.query(SupplierConfirmation).all()]

    slips = []
    if inspect(db.get_bind()).has_table("packing_slips"):
        slips = [_row_dict(row) for row in db.query(PackingSlip).all()]

    production = _load_production(db, prod_so_map)
    updated = 0
    delayed = 0
    for order in db.query(OrderBoardOrder).filter(OrderBoardOrder.in_bc.is_(True)).all():
        payload = _row_dict(order)
        payload["stock"] = overrides.get(order.so_number) or "none"
        computed = compute_customer_status(
            payload,
            links_by_so.get(order.so_number) or [],
            confirmations=confirmations,
            production=production.get(order.so_number),
            packing_slips=slips,
            today=today,
        )
        persist_status(
            db,
            computed,
            bc_customer_id=customers.get(order.customer_number or ""),
            now=now,
        )
        updated += 1
        if computed.get("delay_flagged"):
            delayed += 1

    live = {order.so_number for order in db.query(OrderBoardOrder).filter(OrderBoardOrder.in_bc.is_(True)).all()}
    for row in db.query(CustomerOrderStatus).all():
        if row.so_number not in live:
            db.delete(row)

    db.flush()
    delay_alerts = {"created": 0, "emails_sent": 0}
    try:
        from app.services.delay_alert_service import sync_delay_alerts
        if delay_tables_ready:
            delay_alerts = sync_delay_alerts(
                db,
                today=today,
                now=now,
                skip_table_check=True,
                directory=delay_directory,
            )
        else:
            delay_alerts = {"created": 0, "skipped": "tables_missing", "emails_sent": 0}
    except Exception as exc:
        logger.warning("Delay-alert drafts were not refreshed: %s", exc)
        delay_alerts = {"created": 0, "error": str(exc)[:300], "emails_sent": 0}
    return {
        "updated": updated,
        "delayed": delayed,
        "vendor_ready_confirmations": ready_from_confirmations,
        "vendor_ready_mail": ready_from_mail,
        "emails_sent": 0,
        "delay_alerts": delay_alerts,
        "routine_stage_emails": 0,
    }


def load_status_for_customer(db: Session, customer_number: Optional[str], bc_customer_id: Optional[str]) -> dict[str, Any]:
    from app.db.models import CustomerOrderStatus

    if not _tables_ready(db):
        return {}
    query = db.query(CustomerOrderStatus)
    rows = []
    if customer_number:
        rows = query.filter(CustomerOrderStatus.customer_number == customer_number).all()
    if not rows and bc_customer_id:
        rows = db.query(CustomerOrderStatus).filter(CustomerOrderStatus.bc_customer_id == bc_customer_id).all()
    return {row.so_number: row for row in rows}


def public_status_fields(row) -> dict:
    if row is None:
        return {
            "stage": None,
            "stage_label": None,
            "stage_at": None,
            "eta": None,
            "flow": None,
        }
    stage_at = row.stage_at.isoformat() if row.stage_at else None
    eta = row.eta.isoformat() if row.eta else None
    return {
        "stage": row.stage,
        "stage_label": stage_label(row.stage),
        "stage_at": stage_at,
        "eta": eta,
        "flow": row.flow,
        "detail": redact_detail(row.detail),
    }


def redact_detail(detail: Any) -> Any:
    if not isinstance(detail, dict):
        return detail
    cleaned = dict(detail)
    cleaned["label"] = redact_customer_text(cleaned.get("label"))
    cleaned["summary"] = redact_customer_text(cleaned.get("summary"))
    groups = []
    for group in cleaned.get("groups") or []:
        if not isinstance(group, dict):
            continue
        item = dict(group)
        item["label"] = redact_customer_text(item.get("label"))
        item["stage_label"] = redact_customer_text(item.get("stage_label") or stage_label(item.get("stage") or ""))
        item.pop("po_number", None)
        item.pop("vendor_name", None)
        groups.append(item)
    cleaned["groups"] = groups
    return cleaned
