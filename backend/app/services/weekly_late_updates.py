"""Monday drafts: one late-order email per customer, never sent from here.

An open sales order is included when quantity is still to ship and the
customer's requested delivery date is already past. Promised dates, fully
shipped orders, and freight-only leftovers are left out.

The draft uses the order tracker where it already has a better date than
Business Central: supplier confirmations, linked purchase orders, and
expected dates stored on the tracker. A date stamped across the open
purchase-order book is a placeholder and is not told to the customer.

Drafts sit on ``ops_outbound_messages`` (``kind=weekly_late_update``,
``status=pending``) until someone approves one. This module does not send
mail and does not write to Business Central.
"""

from __future__ import annotations

import logging
import re
from collections import Counter, defaultdict
from datetime import date, datetime
from typing import Dict, List, Optional, Sequence
from zoneinfo import ZoneInfo

from sqlalchemy import inspect
from sqlalchemy.orm import Session

from app.db.models import OpsOutboundMessage
from app.services.customer_update_drafts import (
    load_customer_directory,
    recipient_for_order,
    sales_order_email,
)
from app.services.late_orders import (
    _NON_STOCK,
    is_open_unshipped,
    normalize_so,
    parse_date,
    placeholder_dates,
    po_expected_dates,
    sales_orders_on_po,
)

logger = logging.getLogger(__name__)

KIND = "weekly_late_update"
FROM_EMAIL = "joey@opendc.ca"
EDMONTON = ZoneInfo("America/Edmonton")
_MAX_CARD_LOOKUPS = 40
_CONFIRMED_ACK = {"acknowledged", "revised"}
_PO_TOKEN = re.compile(r"PO-\d+", re.IGNORECASE)


def edmonton_today() -> date:
    return datetime.now(EDMONTON).date()


def week_start(day: date) -> date:
    """Monday of the Alberta week that contains ``day``."""
    return day.fromordinal(day.toordinal() - day.weekday())


def spoken(day: date) -> str:
    return f"{day.strftime('%B')} {day.day}, {day.year}"


class ReadOnlyBC:
    """Allows the three Business Central reads this job needs. Anything else raises."""

    _ALLOWED = frozenset({
        "get_open_sales_orders_with_lines",
        "get_open_purchase_orders_with_lines",
        "get_customer_by_number",
    })

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        if name not in self._ALLOWED:
            raise RuntimeError(
                "Weekly late-order updates are read-only against Business Central. "
                f"Refusing {name}."
            )
        return getattr(self._inner, name)


def _tables(db: Session) -> set:
    try:
        return set(inspect(db.connection()).get_table_names())
    except Exception:
        return set()


def _iso(value) -> Optional[str]:
    parsed = parse_date(value)
    return parsed.isoformat() if parsed else None


def _customer_name(order: dict, tracked: Optional[dict]) -> str:
    for source in (order, tracked or {}):
        for key in ("customerName", "customer_name", "sellToCustomerName"):
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def _customer_number(order: dict, tracked: Optional[dict]) -> str:
    for source in (order, tracked or {}):
        for key in ("customerNumber", "customer_number"):
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip().upper()
    return ""


def customer_key(number: str, name: str) -> str:
    if number:
        return number[:40]
    slug = re.sub(r"[^a-z0-9]+", "-", (name or "unknown").lower()).strip("-") or "unknown"
    return slug[:60]


def _customer_reference(order: dict, tracked: Optional[dict]) -> str:
    for key in (
        "externalDocumentNumber",
        "external_document_number",
        "yourReference",
        "your_reference",
    ):
        value = order.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    if tracked:
        value = tracked.get("external_document_number") or ""
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _outstanding_descriptions(order: dict) -> List[str]:
    seen: List[str] = []
    for line in order.get("salesOrderLines") or []:
        if (line.get("lineType") or "Item") != "Item":
            continue
        item = (line.get("lineObjectNumber") or "").strip().upper()
        if not item or item in _NON_STOCK:
            continue
        try:
            qty = float(line.get("quantity") or 0)
            shipped = float(line.get("shippedQuantity") or 0)
        except (TypeError, ValueError):
            continue
        if qty - shipped <= 0:
            continue
        desc = (line.get("description") or item).strip()
        if desc and desc not in seen:
            seen.append(desc)
    return seen


def _what(descriptions: Sequence[str]) -> str:
    if not descriptions:
        return ""
    shown = list(descriptions[:3])
    extra = len(descriptions) - len(shown)
    text = "; ".join(shown)
    if extra:
        text += f"; and {extra} more"
    return text


def _po_numbers_in(value) -> List[str]:
    if not value:
        return []
    if isinstance(value, (list, tuple)):
        found: List[str] = []
        for item in value:
            found.extend(_po_numbers_in(item))
        return found
    return [match.group(0).upper() for match in _PO_TOKEN.finditer(str(value))]


def _add_po(found: List[str], value) -> None:
    for number in _po_numbers_in(value):
        if number not in found:
            found.append(number)


def linked_po_numbers(
    so_number: str,
    tracked_order: Optional[dict],
    tracked_lines: Sequence[dict],
    tracked_pos: Sequence[dict],
    purchase_orders: Sequence[dict],
    confirmations: Sequence[dict],
) -> List[str]:
    found: List[str] = []
    if tracked_order:
        for link in tracked_order.get("purchase_orders") or []:
            if isinstance(link, dict):
                _add_po(found, link.get("po_number"))
            else:
                _add_po(found, link)
        _add_po(found, tracked_order.get("upwardor_po_number"))
    for line in tracked_lines:
        if normalize_so(line.get("so_number") or "") == so_number and line.get("active", True):
            _add_po(found, line.get("linked_po_number"))
    for po in tracked_pos:
        numbers = [normalize_so(item) for item in (po.get("so_numbers") or [])]
        if so_number in numbers:
            _add_po(found, po.get("po_number"))
    for po in purchase_orders or []:
        if so_number in sales_orders_on_po(po):
            _add_po(found, po.get("number"))
    for row in confirmations or []:
        numbers = [normalize_so(item) for item in (row.get("our_so_numbers") or [])]
        if so_number in numbers:
            _add_po(found, row.get("our_po_number"))
    return found


def _vendor_label(name: str) -> str:
    text = (name or "").strip()
    if not text:
        return "The supplier"
    if text.lower() in {"upw", "upwardor"}:
        return "Upwardor"
    return text


def _tracker_as_po(po: dict) -> dict:
    """Shape a tracker purchase order so placeholder detection can see its date."""
    expected = _iso(po.get("expected_date") or po.get("expected_receipt_date"))
    if not expected:
        return {}
    return {
        "purchaseOrderLines": [{
            "lineType": "Item",
            "lineObjectNumber": "ITEM",
            "quantity": 1,
            "receivedQuantity": 0,
            "expectedReceiptDate": expected,
        }],
    }


def _placeholders(purchase_orders: Sequence[dict], tracked_pos: Sequence[dict]) -> set:
    """Placeholder dates in each book, kept separate so a tracker copy does not double-count."""
    found = set(placeholder_dates(purchase_orders or []))
    shaped = [row for row in (_tracker_as_po(po) for po in tracked_pos or []) if row]
    found |= set(placeholder_dates(shaped))
    return found


def _confirmed(po: Optional[dict]) -> bool:
    if not po:
        return False
    if (po.get("vendor_order_no") or "").strip():
        return True
    return (po.get("ack_status") or "").strip().lower() in _CONFIRMED_ACK


def _po_fact(
    po_number: str,
    *,
    confirmations_by_po: Dict[str, dict],
    tracked_by_po: Dict[str, dict],
    bc_by_po: Dict[str, dict],
    line_dates: Sequence[date],
    placeholders: set,
) -> dict:
    confirmation = confirmations_by_po.get(po_number) or {}
    tracked = tracked_by_po.get(po_number) or {}
    bc_po = bc_by_po.get(po_number) or {}
    vendor = _vendor_label(
        confirmation.get("vendor_name")
        or tracked.get("vendor_name")
        or bc_po.get("vendorName")
        or bc_po.get("vendor_name")
        or confirmation.get("vendor_key")
        or ""
    )
    confirmed_on = parse_date(confirmation.get("expected_receipt_date") or confirmation.get("expected_date"))
    if confirmed_on:
        return {
            "po_number": po_number,
            "vendor": vendor,
            "date": confirmed_on,
            "source": "confirmation",
        }
    tracker_date = parse_date(tracked.get("expected_date") or tracked.get("expected_receipt_date"))
    if tracker_date and (tracker_date not in placeholders or _confirmed(tracked)):
        return {
            "po_number": po_number,
            "vendor": vendor,
            "date": tracker_date,
            "source": "confirmation" if _confirmed(tracked) else "tracker",
        }
    real_lines = [day for day in line_dates if day not in placeholders]
    if real_lines:
        return {
            "po_number": po_number,
            "vendor": vendor,
            "date": max(real_lines),
            "source": "tracker",
        }
    bc_dates = [day for day in po_expected_dates(bc_po) if day not in placeholders] if bc_po else []
    if bc_dates:
        return {
            "po_number": po_number,
            "vendor": vendor,
            "date": max(bc_dates),
            "source": "purchase_order",
        }
    return {"po_number": po_number, "vendor": vendor, "date": None, "source": "none"}


def _sentence_for_known(facts: Sequence[dict]) -> str:
    dated = [fact for fact in facts if fact.get("date")]
    latest = max(fact["date"] for fact in dated)
    bits = []
    seen = set()
    for fact in sorted(dated, key=lambda row: (row["date"], row["vendor"], row["po_number"])):
        key = (fact["vendor"], fact["date"], fact["source"] == "confirmation")
        if key in seen:
            continue
        seen.add(key)
        when = spoken(fact["date"])
        if fact["source"] == "confirmation":
            bits.append(f"{fact['vendor']} confirmed {when}")
        else:
            bits.append(f"{fact['vendor']}'s expected date is {when}")
    if len(bits) == 1:
        return bits[0] + "."
    detail = ". ".join(bits) + "."
    return f"The latest date we have is {spoken(latest)}. {detail}"


def explain_expectation(facts: Sequence[dict], order_date: Optional[date]) -> dict:
    """Customer-facing sentence. Unknown stays unknown when any linked PO has no date."""
    if facts:
        missing = [fact for fact in facts if not fact.get("date")]
        known = [fact for fact in facts if fact.get("date")]
        if missing and known:
            partial = _sentence_for_known(known).rstrip(".")
            sentence = (
                f"{partial} for part of this order. "
                "The rest has no date yet, so I cannot give you a date for the whole order."
            )
            return {"expected_date": None, "sentence": sentence, "facts": list(facts)}
        if missing or not known:
            return {
                "expected_date": None,
                "sentence": "We do not have a new date yet.",
                "facts": list(facts),
            }
        latest = max(fact["date"] for fact in known)
        return {
            "expected_date": latest,
            "sentence": _sentence_for_known(known),
            "facts": list(facts),
        }
    if order_date:
        return {
            "expected_date": order_date,
            "sentence": f"The date we have for this order is {spoken(order_date)}.",
            "facts": [],
        }
    return {
        "expected_date": None,
        "sentence": "We do not have a new date yet.",
        "facts": [],
    }


def _internal(facts: Sequence[dict], expectation: dict) -> str:
    if not facts:
        if expectation.get("expected_date"):
            return f"Order tracker date {expectation['expected_date'].isoformat()}."
        return "No linked purchase order, and no expected date on file."
    parts = []
    for fact in facts:
        if fact.get("date"):
            parts.append(
                f"{fact['po_number']} {fact['vendor']} {fact['source']} {fact['date'].isoformat()}"
            )
        else:
            parts.append(f"{fact['po_number']} {fact['vendor']} no date")
    return "; ".join(parts)


def _headline(so_number: str, reference: str, what: str) -> str:
    line = so_number
    if reference:
        line = f"{so_number}, your reference {reference}"
    if what:
        line = f"{line}. {what}"
    return line + "."


def render_email(customer_name: str, orders: Sequence[dict]) -> tuple:
    who = (customer_name or "").strip()
    greeting = f"Hello {who}," if who else "Hello,"
    lines = [greeting, "", "These orders are past the date you asked for.", ""]
    for order in orders:
        lines.append(_headline(order["so_number"], order["customer_reference"], order["what"]))
        lines.append(f"You asked for {order['requested_spoken']}. {order['expectation']}")
        lines.append("")
    lines.extend([
        "Sorry for the delay. I will write again when a date changes.",
        "",
        "Joey",
        "Open Distribution",
    ])
    body = "\n".join(lines).rstrip() + "\n"
    if len(orders) == 1:
        subject = f"Update on {orders[0]['so_number']}"
    else:
        subject = "Update on your open orders"
    return subject, body


def _most_common(values: Sequence[str]) -> Optional[str]:
    cleaned = [value for value in values if value]
    if not cleaned:
        return None
    return Counter(cleaned).most_common(1)[0][0]


def build_groups(
    sales_orders: Sequence[dict],
    *,
    today: date,
    tracked_orders: Optional[Sequence[dict]] = None,
    tracked_lines: Optional[Sequence[dict]] = None,
    tracked_pos: Optional[Sequence[dict]] = None,
    confirmations: Optional[Sequence[dict]] = None,
    purchase_orders: Optional[Sequence[dict]] = None,
    directory: Optional[Dict[str, dict]] = None,
    customer_lookup=None,
) -> List[dict]:
    """One group per customer. Each group is one unsent email."""
    tracked_orders = list(tracked_orders or [])
    tracked_lines = list(tracked_lines or [])
    tracked_pos = list(tracked_pos or [])
    confirmations = list(confirmations or [])
    purchase_orders = list(purchase_orders or [])
    directory = directory or {}

    orders_by_so = {row.get("so_number"): row for row in tracked_orders if row.get("so_number")}
    lines_by_so: Dict[str, List[dict]] = defaultdict(list)
    for line in tracked_lines:
        so_number = normalize_so(line.get("so_number") or "")
        if so_number:
            lines_by_so[so_number].append(line)
    tracked_by_po = {}
    for po in tracked_pos:
        number = (po.get("po_number") or "").strip().upper()
        if number:
            tracked_by_po[number] = po
    bc_by_po = {}
    for po in purchase_orders:
        number = (po.get("number") or "").strip().upper()
        if number:
            bc_by_po[number] = po
    confirmations_by_po: Dict[str, dict] = {}
    for row in confirmations:
        number = (row.get("our_po_number") or "").strip().upper()
        when = parse_date(row.get("expected_receipt_date") or row.get("expected_date"))
        if number and when:
            current = confirmations_by_po.get(number)
            if current is None or when >= parse_date(current.get("expected_receipt_date")):
                confirmations_by_po[number] = row
    placeholders = _placeholders(purchase_orders, tracked_pos)
    lookups_left = _MAX_CARD_LOOKUPS

    def lookup(number: str):
        nonlocal lookups_left
        if customer_lookup is None or lookups_left <= 0:
            return None
        lookups_left -= 1
        try:
            return customer_lookup(number)
        except Exception:
            logger.warning("Customer lookup failed for %s", number, exc_info=True)
            return None

    late_rows = []
    for order in sales_orders or []:
        if not is_open_unshipped(order):
            continue
        status = (order.get("status") or "").strip().lower()
        if "draft" in status:
            continue
        requested = parse_date(order.get("requestedDeliveryDate") or order.get("requested_date"))
        if requested is None or requested >= today:
            continue
        so_number = normalize_so(order.get("number") or "") or (order.get("number") or "")
        if not so_number:
            continue
        tracked = orders_by_so.get(so_number) or {}
        po_numbers = linked_po_numbers(
            so_number, tracked, lines_by_so.get(so_number) or [], tracked_pos, purchase_orders, confirmations,
        )
        line_dates_by_po: Dict[str, List[date]] = defaultdict(list)
        for line in lines_by_so.get(so_number) or []:
            po_number = (line.get("linked_po_number") or "").strip().upper()
            for key in ("supplier_expected", "expected_date"):
                parsed = parse_date(line.get(key))
                if po_number and parsed:
                    line_dates_by_po[po_number].append(parsed)
                    break
        facts = [
            _po_fact(
                po_number,
                confirmations_by_po=confirmations_by_po,
                tracked_by_po=tracked_by_po,
                bc_by_po=bc_by_po,
                line_dates=line_dates_by_po.get(po_number) or [],
                placeholders=placeholders,
            )
            for po_number in po_numbers
        ]
        order_date = None
        if not facts:
            order_locked = bool(tracked.get("expected_receipt_locked"))
            order_date = parse_date(tracked.get("supplier_expected")) or parse_date(tracked.get("expected_receipt"))
            if order_date and order_date in placeholders and not order_locked:
                order_date = None
        expectation = explain_expectation(facts, order_date)
        on_order_email = sales_order_email(order)
        name = _customer_name(order, tracked)
        number = _customer_number(order, tracked)
        descriptions = _outstanding_descriptions(order)
        late_rows.append({
            "so_number": so_number,
            "customer_number": number,
            "customer_name": name,
            "customer_key": customer_key(number, name),
            "customer_reference": _customer_reference(order, tracked),
            "what": _what(descriptions),
            "requested_date": requested.isoformat(),
            "requested_spoken": spoken(requested),
            "expectation": expectation["sentence"],
            "expected_date": expectation["expected_date"].isoformat() if expectation["expected_date"] else None,
            "missing_order_email": on_order_email is None,
            "on_order_email": on_order_email,
            "internal": _internal(facts, expectation),
            "order": order,
            "tracked": tracked,
        })

    grouped: Dict[str, List[dict]] = defaultdict(list)
    for row in late_rows:
        grouped[row["customer_key"]].append(row)

    groups = []
    for key, rows in grouped.items():
        rows.sort(key=lambda row: (row["requested_date"], row["so_number"]))
        name = next((row["customer_name"] for row in rows if row["customer_name"]), "")
        number = next((row["customer_number"] for row in rows if row["customer_number"]), "")
        on_order = [row["on_order_email"] for row in rows if row["on_order_email"]]
        distinct = sorted(set(on_order))
        recipient = _most_common(on_order)
        if recipient is None:
            for row in rows:
                found = recipient_for_order(row["order"], directory, lookup if number else None)
                if not found and row["tracked"].get("customer_email"):
                    found = row["tracked"].get("customer_email")
                if found:
                    recipient = found
                    break
        subject, body = render_email(name, rows)
        public_orders = []
        for row in rows:
            public_orders.append({
                "so_number": row["so_number"],
                "customer_reference": row["customer_reference"],
                "what": row["what"],
                "requested_date": row["requested_date"],
                "requested_spoken": row["requested_spoken"],
                "expectation": row["expectation"],
                "expected_date": row["expected_date"],
                "missing_order_email": row["missing_order_email"],
                "internal": row["internal"],
            })
        groups.append({
            "customer_key": key,
            "customer_number": number,
            "customer_name": name,
            "to_email": recipient,
            "missing_customer_email": recipient is None,
            "email_conflict": distinct if len(distinct) > 1 else [],
            "orders": public_orders,
            "subject": subject,
            "body_text": body,
        })
    groups.sort(key=lambda row: ((row["customer_name"] or "").lower(), row["customer_key"]))
    return groups


def _load_tracker(db: Session) -> dict:
    tables = _tables(db)
    empty = {"tracked_orders": [], "tracked_lines": [], "tracked_pos": [], "confirmations": []}
    if db is None:
        return empty
    if "ops_tracked_orders" in tables:
        from app.db.models import OpsTrackedOrder
        empty["tracked_orders"] = [
            {
                "so_number": row.so_number,
                "customer_number": row.customer_number,
                "customer_name": row.customer_name,
                "customer_email": row.customer_email,
                "external_document_number": row.external_document_number,
                "expected_receipt": row.expected_receipt,
                "expected_receipt_locked": row.expected_receipt_locked,
                "supplier_expected": row.supplier_expected,
                "purchase_orders": row.po_links_json or [],
                "upwardor_po_number": row.upwardor_po_number,
            }
            for row in db.query(OpsTrackedOrder).all()
        ]
    if "ops_tracked_lines" in tables:
        from app.db.models import OpsTrackedLine
        empty["tracked_lines"] = [
            {
                "so_number": row.so_number,
                "linked_po_number": row.linked_po_number,
                "expected_date": row.expected_date,
                "supplier_expected": row.supplier_expected,
                "description": row.description,
                "active": row.active,
            }
            for row in db.query(OpsTrackedLine).all()
        ]
    if "ops_tracked_pos" in tables:
        from app.db.models import OpsTrackedPo
        empty["tracked_pos"] = [
            {
                "po_number": row.po_number,
                "vendor_name": row.vendor_name,
                "expected_date": row.expected_date,
                "vendor_order_no": row.vendor_order_no,
                "ack_status": row.ack_status,
                "so_numbers": row.so_numbers_json or [],
            }
            for row in db.query(OpsTrackedPo).all()
        ]
    if "supplier_confirmations" in tables:
        from app.db.models import SupplierConfirmation
        empty["confirmations"] = [
            {
                "our_po_number": row.our_po_number,
                "expected_receipt_date": row.expected_receipt_date,
                "supplier_order_no": row.supplier_order_no,
                "vendor_key": row.vendor_key,
                "our_so_numbers": row.our_so_numbers or [],
            }
            for row in db.query(SupplierConfirmation).all()
        ]
    return empty


def _context(group: dict, week: str) -> dict:
    return {
        "trigger": "weekly_late",
        "week_start": week,
        "customer_name": group["customer_name"],
        "customer_number": group["customer_number"],
        "customer_key": group["customer_key"],
        "from_email": FROM_EMAIL,
        "mailbox": FROM_EMAIL,
        "auto_send": False,
        "missing_customer_email": group["missing_customer_email"],
        "email_conflict": group["email_conflict"],
        "orders": group["orders"],
        "so_numbers": [order["so_number"] for order in group["orders"]],
    }


def _apply(row: OpsOutboundMessage, group: dict, week: str, now: datetime) -> None:
    row.status = "pending"
    row.to_email = group["to_email"]
    row.subject = group["subject"]
    row.body_text = group["body_text"]
    row.so_number = group["orders"][0]["so_number"] if len(group["orders"]) == 1 else None
    row.context_json = _context(group, week)
    row.updated_at = now
    row.send_error = None


def queue_weekly_drafts(db: Session, groups: Sequence[dict], *, today: date) -> dict:
    """Insert or refresh this week's drafts. Sent and skipped drafts stay put.

    A pending draft someone has edited is not overwritten. Pending drafts from
    an earlier week, or for a customer who is no longer late, are withdrawn
    when nobody has edited them. Nothing is sent.
    """
    summary = {
        "week_start": week_start(today).isoformat(),
        "created": 0,
        "updated": 0,
        "left_edited": 0,
        "already_settled": 0,
        "withdrawn": 0,
        "drafts": 0,
        "missing_customer_email": 0,
        "orders_missing_contact": 0,
        "sent": 0,
        "bc_writes": 0,
    }
    if "ops_outbound_messages" not in _tables(db):
        return summary
    week = summary["week_start"]
    now = datetime.utcnow()
    seen = set()
    for group in groups:
        dedupe = f"weekly-late:{week}:{group['customer_key']}"
        if len(dedupe) > 160:
            dedupe = dedupe[:160]
        seen.add(dedupe)
        summary["orders_missing_contact"] += sum(
            1 for order in group["orders"] if order.get("missing_order_email")
        )
        if group["missing_customer_email"]:
            summary["missing_customer_email"] += 1
        existing = (
            db.query(OpsOutboundMessage)
            .filter(OpsOutboundMessage.dedupe_key == dedupe)
            .one_or_none()
        )
        if existing is not None and existing.status in {"sent", "rejected"}:
            summary["already_settled"] += 1
            continue
        if existing is not None and existing.status == "pending" and (existing.context_json or {}).get("edited"):
            summary["left_edited"] += 1
            continue
        if existing is None:
            existing = OpsOutboundMessage(
                kind=KIND,
                status="pending",
                dedupe_key=dedupe,
                to_email=group["to_email"],
                subject=group["subject"],
                body_text=group["body_text"],
                created_at=now,
                updated_at=now,
            )
            db.add(existing)
            summary["created"] += 1
        else:
            summary["updated"] += 1
        _apply(existing, group, week, now)
        logger.info(
            "[WeeklyLate] queued draft for %s (%s orders, not sent)",
            group["customer_name"] or group["customer_key"],
            len(group["orders"]),
        )
    pending = (
        db.query(OpsOutboundMessage)
        .filter(OpsOutboundMessage.kind == KIND)
        .filter(OpsOutboundMessage.status == "pending")
        .all()
    )
    for row in pending:
        if row.dedupe_key in seen:
            continue
        if (row.context_json or {}).get("edited"):
            continue
        row.status = "withdrawn"
        row.updated_at = now
        summary["withdrawn"] += 1
    db.flush()
    summary["drafts"] = (
        db.query(OpsOutboundMessage)
        .filter(OpsOutboundMessage.kind == KIND)
        .filter(OpsOutboundMessage.status == "pending")
        .count()
    )
    return summary


def run_weekly_late_updates(
    db: Session,
    *,
    today: Optional[date] = None,
    bc=None,
    sales_orders: Optional[Sequence[dict]] = None,
    purchase_orders: Optional[Sequence[dict]] = None,
    directory: Optional[Dict[str, dict]] = None,
) -> dict:
    """Build this week's drafts from Business Central reads and the order tracker.

    ``bc`` is wrapped so only open-order reads and a customer lookup are
    possible. Pass ``sales_orders`` to skip the live read (tests, and a rerun
    against a snapshot). This function does not send email.
    """
    today = today or edmonton_today()
    client = ReadOnlyBC(bc) if bc is not None else None
    if sales_orders is None:
        sales_orders = client.get_open_sales_orders_with_lines() or [] if client is not None else []
    if purchase_orders is None:
        purchase_orders = client.get_open_purchase_orders_with_lines() or [] if client is not None else []
    tracker = _load_tracker(db)
    cards = directory if directory is not None else load_customer_directory(db)

    def lookup(number: str):
        if client is None:
            return None
        row = client.get_customer_by_number(number) or {}
        if not isinstance(row, dict):
            return None
        return {"email": row.get("email"), "contacts": row.get("contacts") or []}

    groups = build_groups(
        sales_orders,
        today=today,
        purchase_orders=purchase_orders,
        directory=cards,
        customer_lookup=lookup if client is not None else None,
        **tracker,
    )
    summary = queue_weekly_drafts(db, groups, today=today)
    summary["customers"] = len(groups)
    summary["late_orders"] = sum(len(group["orders"]) for group in groups)
    return summary


def missing_contacts(messages: Sequence[OpsOutboundMessage]) -> List[dict]:
    """Orders and customers that still need an email on the Business Central document."""
    rows = []
    seen = set()
    for message in messages:
        ctx = message.context_json or {}
        customer = ctx.get("customer_name") or ""
        number = ctx.get("customer_number") or ""
        for order in ctx.get("orders") or []:
            if not order.get("missing_order_email") and not ctx.get("missing_customer_email"):
                continue
            key = (order.get("so_number"), customer)
            if key in seen:
                continue
            seen.add(key)
            if ctx.get("missing_customer_email"):
                reason = "No contact email on the sales order or the customer."
            else:
                reason = "No contact email on the sales order."
            rows.append({
                "so_number": order.get("so_number"),
                "customer_name": customer,
                "customer_number": number,
                "customer_reference": order.get("customer_reference") or "",
                "reason": reason,
                "draft_to_email": message.to_email,
                "message_id": message.id,
            })
    rows.sort(key=lambda row: ((row["customer_name"] or "").lower(), row["so_number"] or ""))
    return rows


def list_weekly_drafts(db: Session, *, today: Optional[date] = None) -> dict:
    today = today or edmonton_today()
    if "ops_outbound_messages" not in _tables(db):
        messages = []
    else:
        messages = (
            db.query(OpsOutboundMessage)
            .filter(OpsOutboundMessage.kind == KIND)
            .filter(OpsOutboundMessage.status == "pending")
            .order_by(OpsOutboundMessage.id.asc())
            .all()
        )
    from app.services.ops_tracker_service import _message_dict

    drafts = [_message_dict(row) for row in messages]
    missing = missing_contacts(messages)
    return {
        "week_start": week_start(today).isoformat(),
        "from_email": FROM_EMAIL,
        "sends_automatically": False,
        "schedule": "Monday 07:30 America/Edmonton",
        "drafts": drafts,
        "missing_contacts": missing,
        "counts": {
            "drafts": len(drafts),
            "missing_customer_email": sum(1 for row in drafts if (row.get("context") or {}).get("missing_customer_email")),
            "orders_missing_contact": len(missing),
        },
    }
