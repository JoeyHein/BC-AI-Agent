"""Six-month customer quote history, live reprice, and PO-gated conversion.

The portal reads ``customer_quote_history`` rather than calling Business
Central on every page load. Hourly and nightly jobs keep that mirror
current. Repricing a historical quote creates a new BC sales quote and
leaves the original intact. Conversion requires a customer PO or job tag.
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.db.models import (
    BCCustomer,
    CustomerQuoteHistory,
    QuoteRepriceRun,
    QuoteSnapshot,
    SalesOrder,
    SavedQuoteConfig,
    User,
)
from app.integrations.bc.client import BCClientError, bc_client
from app.services.customer_order_status import (
    STAGE_DETAILS,
    STAGE_PENDING,
    persist_status,
)
from app.services.customer_quote_presentation import collapse_customer_line_pricing
from app.services.freight_service import calculate_freight, customer_freight_policy
from app.services.part_number_service import (
    PERFORATED_ANGLE_HEAVY,
    PERFORATED_ANGLE_LIGHT,
)
from app.services.pricing_service import (
    calculate_selling_price,
    calculate_selling_price_at_margin,
    warm_bc_cost_cache,
)

logger = logging.getLogger(__name__)

HISTORY_MONTHS = 6
REPRICE_VALID_DAYS = 30
PUNCHED_ANGLE_MARGIN = 25.0
REPLACEMENT_PANEL_MARGIN = 50.0
LOW_E_SURCHARGE_PER_SQFT = 4.0
BC_BUSY_MESSAGE = "Business Central is busy — retry"
PO_REQUIRED_MESSAGE = (
    "Enter a customer PO or job tag before placing the order. "
    "Examples: PO 4471 or Smith garage."
)
PO_PORTAL_MESSAGE = (
    "PORTAL references cannot be used as a customer PO. "
    "Enter your PO number or a job tag, for example PO 4471 or Smith garage."
)

_INTERNAL_KEYS = frozenset({
    "unitCost",
    "unit_cost",
    "cost",
    "margin",
    "margin_pct",
    "marginPercent",
    "gross_margin",
    "cost_adjustment",
    "pricing_flag",
    "price_note",
    "PRICE NOTE",
})
_INTERNAL_TEXT = re.compile(
    r"(unit\s*cost|gross\s*margin|margin\s*%|price\s*note|cost\s*adj)",
    re.IGNORECASE,
)
_LOW_E = re.compile(r"\blow[\s\-]?e\b", re.IGNORECASE)
_KIT = re.compile(r"\bkit\b", re.IGNORECASE)
_REPLACEMENT_PANEL = re.compile(
    r"replacement\s+(panel|section)|standalone\s+(panel|section)|panel\s+only",
    re.IGNORECASE,
)
_SQFT = re.compile(r"(\d+(?:\.\d+)?)\s*(?:sq\.?\s*ft|sqft|sf)\b", re.IGNORECASE)
_PUNCHED_PARTS = {PERFORATED_ANGLE_LIGHT[0], PERFORATED_ANGLE_HEAVY[0]}


class QuoteHistoryError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        self.status_code = status_code
        super().__init__(message)


def history_cutoff(today: Optional[date] = None, months: int = HISTORY_MONTHS) -> date:
    day = today or date.today()
    month = day.month - months
    year = day.year
    while month <= 0:
        month += 12
        year -= 1
    last_day = [31, 29 if year % 4 == 0 and (year % 100 != 0 or year % 400 == 0) else 28,
                31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1]
    return date(year, month, min(day.day, last_day))


def require_customer_po(value: Any) -> str:
    text = "" if value is None else str(value).strip()
    if not text:
        raise QuoteHistoryError(PO_REQUIRED_MESSAGE, 400)
    if text.upper().startswith("PORTAL-"):
        raise QuoteHistoryError(PO_PORTAL_MESSAGE, 400)
    return text[:80]


def _as_date(value: Any) -> Optional[date]:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value)[:10]
    if text in {"0001-01-01", "0000-00-00"}:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _money(value: Any) -> float:
    if value is None or isinstance(value, bool):
        return 0.0
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return 0.0


def _customer_number(db: Session, bc_customer_id: Optional[str]) -> Optional[str]:
    if not bc_customer_id:
        return None
    row = db.query(BCCustomer).filter(BCCustomer.bc_customer_id == bc_customer_id).first()
    if row and row.customer_number:
        return row.customer_number
    meta = (row.customer_metadata or {}) if row else {}
    number = meta.get("number") if isinstance(meta, dict) else None
    return str(number) if number else None


def _portal_quote_ids(db: Session) -> set[str]:
    ids = {
        row[0]
        for row in db.query(SavedQuoteConfig.bc_quote_id).filter(
            SavedQuoteConfig.bc_quote_id.isnot(None)
        ).all()
        if row[0]
    }
    ids.update(
        row[0]
        for row in db.query(QuoteSnapshot.bc_quote_id).filter(
            QuoteSnapshot.source == "customer"
        ).all()
        if row[0]
    )
    return ids


def _quote_source(bc_quote_id: str, portal_ids: set[str]) -> str:
    return "portal" if bc_quote_id in portal_ids else "staff"


def _status_for_quote(quote: dict, converted_so: Optional[str], today: date) -> str:
    if converted_so:
        return "converted"
    due = _as_date(quote.get("dueDate") or quote.get("due_date"))
    if due and due < today:
        return "expired"
    raw = str(quote.get("status") or "open").strip().lower()
    if raw in {"converted", "expired", "open"}:
        return raw
    return "open"


def _safe_line(line: dict) -> dict:
    cleaned = {}
    for key, value in (line or {}).items():
        if key in _INTERNAL_KEYS or str(key).startswith("@"):
            continue
        if isinstance(value, str) and _INTERNAL_TEXT.search(value):
            continue
        cleaned[key] = value
    return cleaned


def _line_pricing_rows(lines: list[dict]) -> list[dict]:
    rows = []
    for line in lines or []:
        if not isinstance(line, dict):
            continue
        line_type = line.get("lineType") or line.get("line_type") or "Item"
        qty = line.get("quantity") if line.get("quantity") is not None else 1
        unit = line.get("unitPrice") if line.get("unitPrice") is not None else line.get("unit_price")
        total = line.get("netAmount")
        if total is None:
            total = line.get("line_total")
        if total is None and unit is not None:
            total = _money(unit) * _money(qty or 1)
        rows.append({
            "line_type": line_type,
            "lineType": line_type,
            "description": line.get("description") or "",
            "part_number": line.get("lineObjectNumber") or line.get("part_number") or "",
            "quantity": qty,
            "unit_price": None if str(line_type).lower() == "comment" else _money(unit),
            "line_total": None if str(line_type).lower() == "comment" else _money(total),
            "sequence": line.get("sequence"),
        })
    return rows


def customer_visible_lines(lines: list[dict]) -> list[dict]:
    collapsed = collapse_customer_line_pricing(_line_pricing_rows(lines))
    visible = []
    for row in collapsed:
        visible.append({
            "description": row.get("description"),
            "quantity": row.get("quantity"),
            "line_total": _money(row.get("line_total")),
            "line_type": row.get("line_type"),
        })
    return visible


def _contains_internal_leak(payload: Any) -> bool:
    blob = str(payload).lower()
    return any(token in blob for token in (
        "unitcost", "unit_cost", "gross margin", "margin_pct", "price note", "cost_adj",
    ))


def upsert_history_row(
    db: Session,
    quote: dict,
    *,
    lines: Optional[list] = None,
    source: Optional[str] = None,
    converted_so: Optional[str] = None,
    now: Optional[datetime] = None,
    today: Optional[date] = None,
) -> CustomerQuoteHistory:
    now = now or datetime.utcnow()
    today = today or date.today()
    bc_quote_id = quote.get("id") or quote.get("bc_quote_id")
    if not bc_quote_id:
        raise QuoteHistoryError("Quote is missing a Business Central id", 500)
    row = db.query(CustomerQuoteHistory).filter(
        CustomerQuoteHistory.bc_quote_id == bc_quote_id
    ).one_or_none()
    if row is None:
        row = CustomerQuoteHistory(bc_quote_id=bc_quote_id)
        db.add(row)
    bc_customer_id = quote.get("customerId") or quote.get("bc_customer_id") or row.bc_customer_id
    row.number = quote.get("number") or row.number
    row.bc_customer_id = bc_customer_id
    row.customer_number = (
        quote.get("customerNumber")
        or quote.get("customer_number")
        or _customer_number(db, bc_customer_id)
        or row.customer_number
    )
    row.document_date = _as_date(quote.get("documentDate") or quote.get("document_date")) or row.document_date
    row.due_date = _as_date(quote.get("dueDate") or quote.get("due_date") or quote.get("validUntilDate")) or row.due_date
    row.total = _money(
        quote.get("totalAmountIncludingTax")
        if quote.get("totalAmountIncludingTax") is not None
        else quote.get("total")
    )
    row.external_doc_no = quote.get("externalDocumentNumber") or quote.get("external_doc_no") or row.external_doc_no
    if converted_so:
        row.converted_so = converted_so
    row.status = _status_for_quote(quote, row.converted_so, today)
    if source:
        row.source = source
    elif not row.source:
        row.source = "staff"
    if lines is not None:
        row.lines_json = [_safe_line(line) for line in lines]
    row.synced_at = now
    return row


def _converted_so_map(db: Session) -> dict[str, str]:
    mapping = {}
    for order in db.query(SalesOrder).filter(SalesOrder.bc_quote_number.isnot(None)).all():
        if order.bc_quote_number and order.bc_order_number:
            mapping[order.bc_quote_number] = order.bc_order_number
    return mapping


def _fetch_quote_lines(bc_quote_id: str) -> list[dict]:
    try:
        if hasattr(bc_client, "get_document_lines"):
            return bc_client.get_document_lines(f"salesQuotes({bc_quote_id})/salesQuoteLines") or []
        return bc_client.get_quote_lines(bc_quote_id) or []
    except Exception as exc:
        raise BCClientError(f"Business Central quote lines failed: {exc}") from exc


def sync_customer_quote_history(
    db: Session,
    *,
    months: int = HISTORY_MONTHS,
    today: Optional[date] = None,
    now: Optional[datetime] = None,
    fetch_lines: bool = True,
) -> dict:
    """Mirror recent BC sales quotes into ``customer_quote_history``."""
    today = today or date.today()
    now = now or datetime.utcnow()
    cutoff = history_cutoff(today, months)
    quotes = bc_client.list_all_sales_quotes(document_date_from=cutoff.isoformat())
    portal_ids = _portal_quote_ids(db)
    converted = _converted_so_map(db)
    seen_ids = set()
    upserted = 0
    for quote in quotes or []:
        bc_quote_id = quote.get("id")
        if not bc_quote_id:
            continue
        document_date = _as_date(quote.get("documentDate"))
        if document_date and document_date < cutoff:
            continue
        seen_ids.add(bc_quote_id)
        lines = _fetch_quote_lines(bc_quote_id) if fetch_lines else None
        upsert_history_row(
            db,
            quote,
            lines=lines,
            source=_quote_source(bc_quote_id, portal_ids),
            converted_so=converted.get(quote.get("number")),
            now=now,
            today=today,
        )
        upserted += 1

    linked = 0
    open_rows = db.query(CustomerQuoteHistory).filter(
        CustomerQuoteHistory.document_date >= cutoff
    ).all()
    for row in open_rows:
        so_number = converted.get(row.number or "")
        if so_number and row.converted_so != so_number:
            row.converted_so = so_number
            row.status = "converted"
            row.synced_at = now
            linked += 1
        elif row.bc_quote_id not in seen_ids and row.status == "open":
            # Converted quotes leave the salesQuotes entity. Keep the row
            # and mark it converted when a matching sales order exists.
            if so_number:
                row.converted_so = so_number
                row.status = "converted"
                linked += 1
    db.commit()
    return {"upserted": upserted, "linked": linked, "cutoff": cutoff.isoformat()}


def refresh_customer_quotes(
    db: Session,
    bc_customer_id: str,
    *,
    months: int = HISTORY_MONTHS,
    today: Optional[date] = None,
) -> None:
    today = today or date.today()
    cutoff = history_cutoff(today, months)
    quotes = bc_client.get_customer_quotes(bc_customer_id)
    portal_ids = _portal_quote_ids(db)
    converted = _converted_so_map(db)
    now = datetime.utcnow()
    for quote in quotes or []:
        document_date = _as_date(quote.get("documentDate"))
        if document_date and document_date < cutoff:
            continue
        lines = None
        try:
            lines = _fetch_quote_lines(quote.get("id"))
        except BCClientError:
            logger.warning("Quote lines unavailable for %s", quote.get("number"))
        upsert_history_row(
            db,
            quote,
            lines=lines,
            source=_quote_source(quote.get("id"), portal_ids),
            converted_so=converted.get(quote.get("number")),
            now=now,
            today=today,
        )
    db.commit()


def list_quote_history(
    db: Session,
    user: User,
    *,
    months: int = HISTORY_MONTHS,
    today: Optional[date] = None,
    refresh: bool = True,
) -> dict:
    if not user.bc_customer_id or str(user.bc_customer_id).startswith("TEMP-"):
        raise QuoteHistoryError(
            "Your account is not yet linked to our business system.",
            400,
        )
    today = today or date.today()
    months = max(1, min(int(months or HISTORY_MONTHS), HISTORY_MONTHS))
    cutoff = history_cutoff(today, months)
    bc_error = None
    if refresh:
        try:
            refresh_customer_quotes(db, user.bc_customer_id, months=months, today=today)
        except Exception as exc:
            bc_error = exc
            logger.warning("Quote history refresh failed: %s", exc)

    rows = (
        db.query(CustomerQuoteHistory)
        .filter(CustomerQuoteHistory.bc_customer_id == user.bc_customer_id)
        .order_by(CustomerQuoteHistory.document_date.desc())
        .all()
    )
    visible = []
    for row in rows:
        if row.document_date and row.document_date < cutoff:
            continue
        visible.append(_history_payload(row))

    if bc_error and not visible:
        raise QuoteHistoryError(BC_BUSY_MESSAGE, 503)
    return {
        "quotes": visible,
        "months": months,
        "cutoff": cutoff.isoformat(),
        "bc_available": bc_error is None,
    }


def _history_payload(row: CustomerQuoteHistory) -> dict:
    lines = customer_visible_lines(row.lines_json or [])
    payload = {
        "id": row.bc_quote_id,
        "bc_quote_id": row.bc_quote_id,
        "number": row.number,
        "document_date": row.document_date.isoformat() if row.document_date else None,
        "due_date": row.due_date.isoformat() if row.due_date else None,
        "status": row.status,
        "total": _money(row.total),
        "external_doc_no": row.external_doc_no,
        "converted_so": row.converted_so,
        "source": row.source,
        "past_due": bool(row.due_date and row.due_date < date.today() and row.status != "converted"),
        "lines": lines,
    }
    if _contains_internal_leak(payload):
        payload["lines"] = [
            {k: v for k, v in line.items() if k in {"description", "quantity", "line_total", "line_type"}}
            for line in lines
        ]
    return payload


def _history_for_user(db: Session, user: User, quote_id: str, today: Optional[date] = None) -> CustomerQuoteHistory:
    today = today or date.today()
    cutoff = history_cutoff(today)
    row = db.query(CustomerQuoteHistory).filter(
        CustomerQuoteHistory.bc_quote_id == quote_id
    ).one_or_none()
    if row is None:
        row = db.query(CustomerQuoteHistory).filter(
            CustomerQuoteHistory.number == quote_id
        ).one_or_none()
    if row is None or row.bc_customer_id != user.bc_customer_id:
        raise QuoteHistoryError("Quote not found", 404)
    if row.document_date and row.document_date < cutoff:
        raise QuoteHistoryError("Quote not found", 404)
    return row


def _saved_config_for_quote(db: Session, user: User, bc_quote_id: str) -> Optional[SavedQuoteConfig]:
    company_ids = [user.id]
    if user.bc_customer_id:
        company_ids = [
            row.id for row in db.query(User).filter(User.bc_customer_id == user.bc_customer_id).all()
        ] or [user.id]
    return db.query(SavedQuoteConfig).filter(
        SavedQuoteConfig.bc_quote_id == bc_quote_id,
        SavedQuoteConfig.user_id.in_(company_ids),
    ).first()


def _customer_tier(db: Session, bc_customer_id: str) -> str:
    row = db.query(BCCustomer).filter(BCCustomer.bc_customer_id == bc_customer_id).first()
    tier = (row.pricing_tier or "retail").lower().strip() if row else "retail"
    if tier not in {"platinum", "unlisted", "gold", "silver", "bronze", "retail"}:
        return "retail"
    return tier


def _customer_province(db: Session, bc_customer_id: str) -> Optional[str]:
    row = db.query(BCCustomer).filter(BCCustomer.bc_customer_id == bc_customer_id).first()
    address = row.address if row else None
    if isinstance(address, dict):
        return address.get("province")
    return None


def _is_punched_angle(part: str, description: str) -> bool:
    if (part or "").upper() in _PUNCHED_PARTS:
        return True
    text = f"{part} {description}".upper()
    return "PUNCHED ANGLE" in text or "PERFORATED" in text and "ANGLE" in text


def _is_replacement_panel(part: str, description: str, in_door_package: bool) -> bool:
    if in_door_package:
        return False
    text = f"{part} {description}"
    if _REPLACEMENT_PANEL.search(text):
        return True
    return (part or "").upper().startswith("PN") and "REPLACEMENT" in text.upper()


def _is_low_e_without_kit(part: str, description: str) -> bool:
    text = f"{part} {description}"
    return bool(_LOW_E.search(text)) and not _KIT.search(text)


def _sqft_for_line(line: dict) -> float:
    description = str(line.get("description") or "")
    match = _SQFT.search(description)
    if match:
        return float(match.group(1))
    qty = _money(line.get("quantity") or 1)
    uom = str(line.get("unitOfMeasureCode") or line.get("unit_of_measure") or "").upper()
    if uom in {"SQFT", "SF", "SQ.FT", "SQ FT"}:
        return qty
    return qty if qty > 1 else 1.0


def _floor_price(part: str, margin: float, db: Session, fallback: float) -> float:
    priced = calculate_selling_price_at_margin(part, margin, db) if part else None
    if priced is None:
        return fallback
    return max(_money(priced), _money(fallback) if fallback and priced < fallback else _money(priced))


def _tier_price(part: str, tier: str, db: Session, fallback: float) -> float:
    priced = calculate_selling_price(part, "commercial", tier, db) if part else None
    if priced is None:
        return _money(fallback)
    return _money(priced)


def _tempered_equivalent_price(line: dict, tier: str, db: Session) -> Optional[float]:
    description = str(line.get("description") or "")
    tempered_desc = _LOW_E.sub("TEMPERED", description)
    # Prefer a live tempered item if the Low-E part number has a known twin.
    part = str(line.get("lineObjectNumber") or line.get("part_number") or "")
    candidates = []
    if part:
        candidates.append(part.replace("LOWE", "TMP").replace("LOW-E", "TMP"))
    for candidate in candidates:
        priced = calculate_selling_price(candidate, "glazing", tier, db)
        if priced:
            return _money(priced)
    return None


def reprice_staff_lines(
    lines: list[dict],
    *,
    db: Session,
    bc_customer_id: str,
    delivery_type: str = "delivery",
) -> list[dict]:
    """Reprice staff/email quote lines at the customer's current tier and floors."""
    tier = _customer_tier(db, bc_customer_id)
    parts = [
        str(line.get("lineObjectNumber") or line.get("part_number") or "")
        for line in lines or []
        if (line.get("lineType") or line.get("line_type") or "Item") != "Comment"
    ]
    warm_bc_cost_cache([p for p in parts if p])

    in_package = False
    replacement_indexes = []
    priced = []
    for index, raw in enumerate(lines or []):
        line = dict(raw)
        line_type = str(line.get("lineType") or line.get("line_type") or "Item")
        description = str(line.get("description") or "")
        part = str(line.get("lineObjectNumber") or line.get("part_number") or "")
        if re.match(r"^\(\s*\d+\s*\)", description):
            in_package = True
        if line_type.lower() == "comment" or not part:
            priced.append(line)
            continue
        if part.upper() == "FREIGHT" or description.lower().startswith("freight"):
            priced.append(line)
            continue

        fallback = _money(line.get("unitPrice") if line.get("unitPrice") is not None else line.get("unit_price"))
        unit = _tier_price(part, tier, db, fallback)

        if _is_punched_angle(part, description):
            floor = calculate_selling_price_at_margin(part, PUNCHED_ANGLE_MARGIN, db)
            if floor is not None:
                unit = max(unit, _money(floor))
        if _is_replacement_panel(part, description, in_package):
            floor = calculate_selling_price_at_margin(part, REPLACEMENT_PANEL_MARGIN, db)
            if floor is not None:
                unit = max(unit, _money(floor))
            replacement_indexes.append(len(priced))
        if _is_low_e_without_kit(part, description):
            tempered = _tempered_equivalent_price(line, tier, db)
            base = tempered if tempered is not None else unit
            qty = max(_money(line.get("quantity") or 1), 1)
            unit = round(base + (LOW_E_SURCHARGE_PER_SQFT * _sqft_for_line(line) / qty), 2)

        qty = _money(line.get("quantity") or 1)
        line["unitPrice"] = unit
        line["unit_price"] = unit
        line["netAmount"] = round(unit * qty, 2)
        line["line_total"] = line["netAmount"]
        priced.append(line)

    if replacement_indexes:
        priced = _group_replacement_panels(priced, replacement_indexes)

    priced = _apply_single_freight_line(priced, db=db, bc_customer_id=bc_customer_id, delivery_type=delivery_type)
    return priced


def _group_replacement_panels(lines: list[dict], indexes: list[int]) -> list[dict]:
    """Keep standalone replacement panels under one header, with WRAP."""
    if not indexes:
        return lines
    header = {
        "lineType": "Comment",
        "line_type": "Comment",
        "description": "(1) Replacement panels",
        "quantity": 1,
    }
    grouped = []
    panel_lines = []
    wrap_line = None
    skip = set(indexes)
    for index, line in enumerate(lines):
        part = str(line.get("lineObjectNumber") or line.get("part_number") or "").upper()
        if index in skip:
            panel_lines.append(line)
            continue
        if part == "WRAP" and wrap_line is None:
            wrap_line = line
            continue
        grouped.append(line)
    insert_at = min(indexes) if indexes else len(grouped)
    block = [header, *panel_lines]
    if wrap_line is None:
        wrap_line = {
            "lineType": "Item",
            "line_type": "Item",
            "lineObjectNumber": "WRAP",
            "part_number": "WRAP",
            "description": "Door wrapping",
            "quantity": 1,
            "unitPrice": 0.95,
            "unit_price": 0.95,
            "netAmount": 0.95,
            "line_total": 0.95,
        }
    block.append(wrap_line)
    return grouped[:insert_at] + block + grouped[insert_at:]


def _apply_single_freight_line(
    lines: list[dict],
    *,
    db: Session,
    bc_customer_id: str,
    delivery_type: str,
) -> list[dict]:
    kept = []
    for line in lines:
        part = str(line.get("lineObjectNumber") or line.get("part_number") or "").upper()
        description = str(line.get("description") or "")
        if part == "FREIGHT" or description.lower().startswith("freight"):
            continue
        kept.append(line)
    if (delivery_type or "delivery").lower() == "pickup":
        return kept
    product_total = 0.0
    for line in kept:
        line_type = str(line.get("lineType") or line.get("line_type") or "Item")
        if line_type.lower() == "comment":
            continue
        product_total += _money(line.get("netAmount") if line.get("netAmount") is not None else line.get("line_total"))
    customer = db.query(BCCustomer).filter(BCCustomer.bc_customer_id == bc_customer_id).first()
    freight = calculate_freight(
        product_total,
        _customer_province(db, bc_customer_id),
        delivery_type or "delivery",
        db,
        freight_policy=customer_freight_policy(customer),
    )
    if freight.get("skip"):
        return kept
    kept.append({
        "lineType": "Item",
        "line_type": "Item",
        "lineObjectNumber": "FREIGHT",
        "part_number": "FREIGHT",
        "description": freight.get("description") or "Freight",
        "quantity": 1,
        "unitPrice": _money(freight.get("amount")),
        "unit_price": _money(freight.get("amount")),
        "netAmount": _money(freight.get("amount")),
        "line_total": _money(freight.get("amount")),
    })
    note = {
        "lineType": "Comment",
        "line_type": "Comment",
        "description": "Freight noted as extra" if any(
            _is_replacement_panel(
                str(line.get("lineObjectNumber") or ""),
                str(line.get("description") or ""),
                False,
            )
            for line in lines
        ) else None,
    }
    if note["description"]:
        kept.append(note)
    return kept


def _portal_preview_lines(db: Session, config: SavedQuoteConfig, user: User) -> tuple[list[dict], float]:
    from app.api.customer_portal import _estimate_pricing_locally, _get_customer_pricing_tier, _validate_doors_config

    doors = _validate_doors_config(config.config_data or {})
    tier = _get_customer_pricing_tier(user.bc_customer_id, db)
    delivery_type = (config.config_data or {}).get("deliveryType", "delivery")
    result = _estimate_pricing_locally(
        doors=doors,
        pricing_tier=tier,
        config_id=config.id,
        db=db,
        delivery_type=delivery_type,
    )
    lines = result.get("line_pricing") or []
    total = _money((result.get("pricing") or {}).get("total") or result.get("total"))
    if not total:
        total = round(sum(_money(row.get("line_total")) for row in lines if row.get("line_total") is not None), 2)
    return lines, total


def _diff_packages(old_lines: list[dict], new_lines: list[dict]) -> list[dict]:
    old_visible = customer_visible_lines(old_lines)
    new_visible = customer_visible_lines(new_lines)
    diffs = []
    count = max(len(old_visible), len(new_visible))
    for index in range(count):
        old = old_visible[index] if index < len(old_visible) else {}
        new = new_visible[index] if index < len(new_visible) else {}
        diffs.append({
            "description": new.get("description") or old.get("description"),
            "quantity": new.get("quantity") if new.get("quantity") is not None else old.get("quantity"),
            "old_total": _money(old.get("line_total")),
            "new_total": _money(new.get("line_total")),
            "line_type": new.get("line_type") or old.get("line_type"),
        })
    return diffs


def preview_reprice(db: Session, user: User, quote_id: str, *, today: Optional[date] = None) -> dict:
    row = _history_for_user(db, user, quote_id, today=today)
    if row.status == "converted":
        raise QuoteHistoryError("This quote has already been converted to an order.", 400)

    old_lines = row.lines_json or []
    if not old_lines:
        try:
            old_lines = _fetch_quote_lines(row.bc_quote_id)
            row.lines_json = [_safe_line(line) for line in old_lines]
            db.commit()
        except Exception as exc:
            raise QuoteHistoryError(BC_BUSY_MESSAGE, 503) from exc

    snapshot = db.query(QuoteSnapshot).filter(QuoteSnapshot.bc_quote_id == row.bc_quote_id).first()
    if snapshot and snapshot.original_line_pricing:
        old_lines = snapshot.original_line_pricing

    config = _saved_config_for_quote(db, user, row.bc_quote_id)
    if row.source == "portal" and config is not None:
        new_lines, new_total = _portal_preview_lines(db, config, user)
    else:
        new_lines = reprice_staff_lines(
            old_lines if old_lines and isinstance(old_lines[0], dict) and (
                "lineObjectNumber" in old_lines[0] or "lineType" in old_lines[0]
            ) else (row.lines_json or []),
            db=db,
            bc_customer_id=user.bc_customer_id,
        )
        new_total = round(sum(
            _money(line.get("netAmount") if line.get("netAmount") is not None else line.get("line_total"))
            for line in new_lines
            if str(line.get("lineType") or line.get("line_type") or "Item").lower() != "comment"
        ), 2)

    old_total = _money(row.total)
    if snapshot and snapshot.original_pricing_totals:
        old_total = _money(
            snapshot.original_pricing_totals.get("total")
            or snapshot.original_pricing_totals.get("subtotal")
            or old_total
        )
    diffs = _diff_packages(old_lines, new_lines)
    payload = {
        "quote_id": row.bc_quote_id,
        "quote_number": row.number,
        "old_total": old_total,
        "new_total": new_total,
        "due_date": row.due_date.isoformat() if row.due_date else None,
        "past_due": bool(row.due_date and row.due_date < (today or date.today())),
        "valid_days": REPRICE_VALID_DAYS,
        "lines": diffs,
        "creates_new_quote": True,
    }
    if _contains_internal_leak(payload):
        raise QuoteHistoryError("Reprice preview could not be prepared.", 500)
    return payload


def _copy_lines_to_quote(bc_quote_id: str, lines: list[dict]) -> None:
    for line in lines:
        line_type = str(line.get("lineType") or line.get("line_type") or "Item")
        if line_type.lower() == "comment":
            description = str(line.get("description") or "").strip()
            if description:
                bc_client.add_quote_line(bc_quote_id, {"lineType": "Comment", "description": description[:100]})
            continue
        part = line.get("lineObjectNumber") or line.get("part_number")
        if not part:
            continue
        added = bc_client.add_quote_line(bc_quote_id, {
            "lineType": "Item",
            "lineObjectNumber": part,
            "description": str(line.get("description") or "")[:100],
            "quantity": line.get("quantity") or 1,
        })
        unit = line.get("unitPrice") if line.get("unitPrice") is not None else line.get("unit_price")
        patch = {}
        if line.get("description"):
            patch["description"] = str(line.get("description"))[:100]
        if unit is not None:
            patch["unitPrice"] = float(unit)
        if patch and added and added.get("id"):
            bc_client.update_quote_line(bc_quote_id, added["id"], added.get("@odata.etag", "*"), patch)


def _set_new_quote_validity(bc_quote_id: str, created_on: date) -> str:
    valid_until = (created_on + timedelta(days=REPRICE_VALID_DAYS)).isoformat()
    payload = {"dueDate": valid_until, "validUntilDate": valid_until}
    bc_client.update_sales_quote(bc_quote_id, payload)
    return valid_until


def accept_reprice(db: Session, user: User, quote_id: str, *, today: Optional[date] = None) -> dict:
    preview = preview_reprice(db, user, quote_id, today=today)
    row = _history_for_user(db, user, quote_id, today=today)
    created_on = today or date.today()

    original_id = row.bc_quote_id
    original_number = row.number
    try:
        original = bc_client.get_sales_quote(original_id)
    except Exception as exc:
        raise QuoteHistoryError(BC_BUSY_MESSAGE, 503) from exc

    quote_data = {"customerId": user.bc_customer_id}
    external = (original or {}).get("externalDocumentNumber") or row.external_doc_no
    if external and not str(external).upper().startswith("PORTAL-"):
        quote_data["externalDocumentNumber"] = str(external)[:35]
    try:
        created = bc_client.create_sales_quote(quote_data)
    except Exception as exc:
        raise QuoteHistoryError(BC_BUSY_MESSAGE, 503) from exc
    new_id = created.get("id")
    new_number = created.get("number")
    if not new_id:
        raise QuoteHistoryError(BC_BUSY_MESSAGE, 503)

    config = _saved_config_for_quote(db, user, original_id)
    if row.source == "portal" and config is not None:
        from app.api.customer_portal import (
            _generate_bc_quote_with_items,
            _get_customer_pricing_tier,
            _validate_doors_config,
            customer_quote_adjustments,
        )
        # The empty header is replaced by a full portal rebuild so the new
        # quote uses the saved door configuration at current pricing.
        try:
            bc_client.delete_sales_quote(new_id)
        except Exception:
            logger.warning("Could not drop placeholder reprice quote %s", new_number)
        doors = _validate_doors_config(config.config_data or {})
        result = _generate_bc_quote_with_items(
            doors=doors,
            bc_customer_id=user.bc_customer_id,
            config_id=config.id,
            pricing_tier=_get_customer_pricing_tier(user.bc_customer_id, db),
            db=db,
            po_number=(config.config_data or {}).get("poNumber") if not str((config.config_data or {}).get("poNumber") or "").upper().startswith("PORTAL-") else None,
            delivery_type=(config.config_data or {}).get("deliveryType", "delivery"),
            customer_user_id=user.id,
            line_price_overrides=customer_quote_adjustments(config)[0],
            freight_amount=customer_quote_adjustments(config)[1],
        )
        new_id = result["bc_quote_id"]
        new_number = result["bc_quote_number"]
        new_total = _money((result.get("pricing") or {}).get("total") or preview["new_total"])
        new_lines = result.get("line_pricing") or []
    else:
        source_lines = row.lines_json or _fetch_quote_lines(original_id)
        new_lines = reprice_staff_lines(source_lines, db=db, bc_customer_id=user.bc_customer_id)
        _copy_lines_to_quote(new_id, new_lines)
        new_total = preview["new_total"]

    valid_until = _set_new_quote_validity(new_id, created_on)

    # Original quote must still exist and keep its number.
    try:
        still_there = bc_client.get_sales_quote(original_id)
    except Exception as exc:
        raise QuoteHistoryError(BC_BUSY_MESSAGE, 503) from exc
    if not still_there or still_there.get("number") != original_number:
        raise QuoteHistoryError("The original quote could not be kept intact.", 500)

    upsert_history_row(
        db,
        {
            "id": new_id,
            "number": new_number,
            "customerId": user.bc_customer_id,
            "documentDate": created_on.isoformat(),
            "dueDate": valid_until,
            "totalAmountIncludingTax": new_total,
            "externalDocumentNumber": quote_data.get("externalDocumentNumber"),
            "status": "open",
        },
        lines=new_lines if isinstance(new_lines, list) else None,
        source=row.source,
        today=created_on,
    )
    run = QuoteRepriceRun(
        bc_quote_id=original_id,
        user_id=user.id,
        old_total=preview["old_total"],
        new_total=new_total,
        diff_json={"lines": preview["lines"], "old_total": preview["old_total"], "new_total": new_total},
        accepted_quote_id=new_id,
        accepted_quote_number=new_number,
    )
    db.add(run)
    db.commit()
    return {
        "success": True,
        "original_quote_id": original_id,
        "original_quote_number": original_number,
        "bc_quote_id": new_id,
        "bc_quote_number": new_number,
        "old_total": preview["old_total"],
        "new_total": new_total,
        "due_date": valid_until,
        "valid_until": valid_until,
        "lines": preview["lines"],
    }


def seed_pending_order(
    db: Session,
    *,
    so_number: str,
    bc_customer_id: Optional[str],
    customer_number: Optional[str],
    now: Optional[datetime] = None,
) -> None:
    now = now or datetime.utcnow()
    persist_status(
        db,
        {
            "so_number": so_number,
            "customer_number": customer_number,
            "flow": "supplier",
            "stage": STAGE_PENDING,
            "stage_at": now,
            "eta": None,
            "detail": {
                "label": "Pending",
                "summary": STAGE_DETAILS[STAGE_PENDING],
            },
            "delay_flagged": False,
            "stages": [STAGE_PENDING],
            "stage_dates": {"pending": now.date()},
            "source": "portal_convert",
        },
        bc_customer_id=bc_customer_id,
        now=now,
    )


def convert_quote_with_po(
    db: Session,
    user: User,
    quote_id: str,
    customer_po: Any,
    *,
    config: Optional[SavedQuoteConfig] = None,
) -> dict:
    po = require_customer_po(customer_po)
    if not user.bc_customer_id:
        raise QuoteHistoryError("Your account is not linked to a Business Central customer.", 400)

    row = None
    try:
        row = _history_for_user(db, user, quote_id)
        bc_quote_id = row.bc_quote_id
        bc_quote_number = row.number
    except QuoteHistoryError as exc:
        if exc.status_code != 404:
            raise
        bc_quote_id = quote_id
        bc_quote_number = config.bc_quote_number if config else None

    if config and config.bc_quote_id:
        bc_quote_id = config.bc_quote_id
        bc_quote_number = config.bc_quote_number

    existing = None
    if bc_quote_number:
        existing = db.query(SalesOrder).filter(SalesOrder.bc_quote_number == bc_quote_number).first()
    if existing:
        raise QuoteHistoryError(
            f"An order has already been placed for this quote (Order #{existing.bc_order_number})",
            400,
        )

    try:
        quote = bc_client.get_sales_quote(bc_quote_id)
    except Exception as exc:
        raise QuoteHistoryError(BC_BUSY_MESSAGE, 503) from exc
    if not quote:
        raise QuoteHistoryError("Quote not found", 404)
    if quote.get("customerId") and quote.get("customerId") != user.bc_customer_id:
        raise QuoteHistoryError("Quote not found", 404)

    try:
        bc_client.update_sales_quote(bc_quote_id, {"externalDocumentNumber": po[:35]})
        bc_order = bc_client.convert_quote_to_order(bc_quote_id)
    except Exception as exc:
        raise QuoteHistoryError(f"Failed to place order: {exc}", 400) from exc

    bc_order_id = bc_order.get("id")
    bc_order_number = bc_order.get("number")
    total_amount = bc_order.get("totalAmountIncludingTax", 0)
    sales_order = SalesOrder(
        quote_request_id=None,
        bc_order_id=bc_order_id,
        bc_order_number=bc_order_number,
        bc_quote_number=quote.get("number") or bc_quote_number,
        customer_id=user.bc_customer_id,
        bc_customer_id=user.bc_customer_id,
        customer_name=user.name,
        customer_email=user.email,
        status="confirmed",
        total_amount=total_amount,
        currency="CAD",
        order_date=datetime.utcnow(),
        confirmed_at=datetime.utcnow(),
    )
    # SalesOrder.status is an enum in the model; assign the enum when present.
    try:
        from app.db.models import OrderStatus
        sales_order.status = OrderStatus.CONFIRMED
    except Exception:
        pass
    db.add(sales_order)

    if row is None:
        row = db.query(CustomerQuoteHistory).filter(CustomerQuoteHistory.bc_quote_id == bc_quote_id).one_or_none()
    if row is None:
        row = upsert_history_row(db, quote, source="portal" if config else "staff")
    row.converted_so = bc_order_number
    row.status = "converted"
    row.external_doc_no = po
    row.synced_at = datetime.utcnow()

    if config is not None:
        config.is_submitted = True
        config.submitted_at = datetime.utcnow()
        data = dict(config.config_data or {})
        data["poNumber"] = po
        config.config_data = data

    seed_pending_order(
        db,
        so_number=bc_order_number,
        bc_customer_id=user.bc_customer_id,
        customer_number=_customer_number(db, user.bc_customer_id),
    )
    db.commit()
    db.refresh(sales_order)
    return {
        "success": True,
        "order_id": sales_order.id,
        "bc_order_number": bc_order_number,
        "total_amount": float(total_amount) if total_amount else None,
        "customer_po": po,
        "stage": STAGE_PENDING,
        "stage_label": "Pending",
        "message": f"Order {bc_order_number} placed successfully!",
    }
