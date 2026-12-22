"""Guardian 3PL inventory ledger for Redcliff.

On-hand on this ledger is Guardian-owned consignment stock sitting in
Open Distribution's facility. Open Distribution's purchased stock lives
in Business Central and is shown beside the ledger, never added to it.

``od_purchase_from_3pl`` is the ownership transfer: quantity leaves
Guardian's 3PL balance and is logged against the OD purchase order.
Business Central is not written by this module.
"""

from __future__ import annotations

import csv
import io
import logging
import re
from datetime import date, datetime
from typing import Any, Iterable, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.db.models import (
    GuardianCountLine,
    GuardianCountSession,
    GuardianLedgerEntry,
    GuardianSku,
    ItemVendorMap,
)

logger = logging.getLogger(__name__)

MOVEMENT_TYPES = (
    "opening_count",
    "container_receive",
    "3pl_ship_out",
    "od_purchase_from_3pl",
    "return_to_stock",
    "physical_count_adjustment",
    "damage_writeoff",
)

INBOUND_TYPES = {"opening_count", "container_receive", "return_to_stock"}
OUTBOUND_TYPES = {"3pl_ship_out", "od_purchase_from_3pl", "damage_writeoff"}
SIGNED_TYPES = {"physical_count_adjustment"}

OWNERSHIP_GUARDIAN = "guardian_3pl"
OWNERSHIP_OD = "od_bc"
OWNERSHIP_CUSTOMER = "customer"
OWNERSHIP_WRITEOFF = "writeoff"

OWNERSHIP_BY_TYPE = {
    "opening_count": (OWNERSHIP_GUARDIAN, OWNERSHIP_GUARDIAN),
    "container_receive": (OWNERSHIP_GUARDIAN, OWNERSHIP_GUARDIAN),
    "3pl_ship_out": (OWNERSHIP_GUARDIAN, OWNERSHIP_CUSTOMER),
    "od_purchase_from_3pl": (OWNERSHIP_GUARDIAN, OWNERSHIP_OD),
    "return_to_stock": (OWNERSHIP_CUSTOMER, OWNERSHIP_GUARDIAN),
    "physical_count_adjustment": (OWNERSHIP_GUARDIAN, OWNERSHIP_GUARDIAN),
    "damage_writeoff": (OWNERSHIP_GUARDIAN, OWNERSHIP_WRITEOFF),
}

CATEGORIES = ("Operator", "Rail", "Accessory", "Parts")
_SKU_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,78}$")
_GUARDIAN_VENDOR_TOKENS = ("guardian", "adh")


class GuardianInventoryError(ValueError):
    """A staff or automation request that cannot be posted."""


def _today() -> date:
    return date.today()


def _parse_date(value: Any, fallback: Optional[date] = None) -> date:
    if value in (None, ""):
        return fallback or _today()
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    text = str(value).strip()[:10]
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise GuardianInventoryError(f"Invalid date: {value}") from exc


def _clean(value: Any, limit: int = 255) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return text[:limit]


def normalize_sku(value: Any) -> str:
    sku = str(value or "").strip().upper()
    if not sku or not _SKU_RE.match(sku):
        raise GuardianInventoryError("Guardian SKU is required")
    return sku


def _serials(value: Any) -> Optional[list]:
    if value in (None, "", []):
        return None
    if isinstance(value, str):
        parts = [part.strip() for part in re.split(r"[,;\n]+", value) if part.strip()]
        return parts or None
    if isinstance(value, (list, tuple)):
        parts = [str(part).strip() for part in value if str(part).strip()]
        return parts or None
    raise GuardianInventoryError("Serial numbers must be a list or a comma-separated string")


def signed_delta(movement_type: str, quantity: Any = None, quantity_delta: Any = None) -> int:
    if movement_type not in MOVEMENT_TYPES:
        raise GuardianInventoryError(f"Unknown movement type: {movement_type}")
    if quantity_delta not in (None, ""):
        try:
            delta = int(quantity_delta)
        except (TypeError, ValueError) as exc:
            raise GuardianInventoryError("quantity_delta must be a whole number") from exc
    elif quantity not in (None, ""):
        try:
            qty = int(quantity)
        except (TypeError, ValueError) as exc:
            raise GuardianInventoryError("quantity must be a whole number") from exc
        if movement_type in SIGNED_TYPES:
            delta = qty
        elif movement_type in OUTBOUND_TYPES:
            if qty < 0:
                raise GuardianInventoryError("Outbound quantity must be positive")
            delta = -qty
        else:
            if qty < 0:
                raise GuardianInventoryError("Inbound quantity must be positive")
            delta = qty
    else:
        raise GuardianInventoryError("quantity or quantity_delta is required")
    if delta == 0:
        raise GuardianInventoryError("Quantity cannot be zero")
    if movement_type in INBOUND_TYPES and delta < 0:
        raise GuardianInventoryError(f"{movement_type} must increase Guardian-owned stock")
    if movement_type in OUTBOUND_TYPES and delta > 0:
        raise GuardianInventoryError(f"{movement_type} must decrease Guardian-owned stock")
    return delta


def public_sku(row: GuardianSku) -> dict:
    return {
        "id": row.id,
        "sku": row.sku,
        "bc_item_number": row.bc_item_number,
        "description": row.description,
        "category": row.category,
        "unit_of_measure": row.unit_of_measure,
        "track_serials": bool(row.track_serials),
        "reorder_threshold": int(row.reorder_threshold or 0),
        "active": bool(row.active) and not bool(row.archived),
        "archived": bool(row.archived),
        "source": row.source,
        "staff_edited": bool(row.staff_edited),
        "last_bc_sync_at": row.last_bc_sync_at.isoformat() if row.last_bc_sync_at else None,
    }


def public_entry(row: GuardianLedgerEntry) -> dict:
    sku = row.sku
    return {
        "id": row.id,
        "sku_id": row.sku_id,
        "sku": sku.sku if sku is not None else None,
        "description": sku.description if sku is not None else None,
        "movement_type": row.movement_type,
        "quantity_delta": row.quantity_delta,
        "event_date": row.event_date.isoformat() if row.event_date else None,
        "guardian_so": row.guardian_so,
        "od_po": row.od_po,
        "container_ref": row.container_ref,
        "tracking_or_bol": row.tracking_or_bol,
        "customer_name": row.customer_name,
        "serial_numbers": row.serial_numbers or [],
        "idempotency_key": row.idempotency_key,
        "notes": row.notes,
        "ownership_from": row.ownership_from,
        "ownership_to": row.ownership_to,
        "ownership_label": _ownership_label(row),
        "count_session_id": row.count_session_id,
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def _ownership_label(row: GuardianLedgerEntry) -> str:
    if row.movement_type == "od_purchase_from_3pl":
        return "Transfer: Guardian 3PL → OD / BC stock"
    if row.ownership_to == OWNERSHIP_OD:
        return "Moved to OD ownership"
    if row.ownership_from == OWNERSHIP_GUARDIAN and row.ownership_to == OWNERSHIP_GUARDIAN:
        return "Guardian-owned 3PL"
    if row.ownership_to == OWNERSHIP_CUSTOMER:
        return "Guardian 3PL shipped to customer"
    if row.ownership_to == OWNERSHIP_WRITEOFF:
        return "Guardian 3PL write-off"
    return "Guardian-owned 3PL"


def get_sku(db: Session, sku: str, *, include_archived: bool = False) -> GuardianSku:
    key = normalize_sku(sku)
    row = db.query(GuardianSku).filter(GuardianSku.sku == key).first()
    if row is None and sku:
        row = (
            db.query(GuardianSku)
            .filter(func.upper(GuardianSku.bc_item_number) == key)
            .first()
        )
    if row is None:
        raise GuardianInventoryError(f"Unknown Guardian SKU: {sku}")
    if row.archived and not include_archived:
        raise GuardianInventoryError(f"Guardian SKU {row.sku} is archived")
    return row


def list_skus(db: Session, *, include_archived: bool = False) -> list[GuardianSku]:
    query = db.query(GuardianSku)
    if not include_archived:
        query = query.filter(GuardianSku.archived.is_(False))
    return query.order_by(GuardianSku.sku.asc()).all()


def upsert_sku(db: Session, payload: dict, *, staff_edited: bool = True) -> GuardianSku:
    sku = normalize_sku(payload.get("sku"))
    row = db.query(GuardianSku).filter(GuardianSku.sku == sku).first()
    created = row is None
    if created:
        row = GuardianSku(sku=sku, source=payload.get("source") or "manual")
        db.add(row)
    if payload.get("bc_item_number") not in (None, "") or (created and "bc_item_number" in payload):
        row.bc_item_number = _clean(payload.get("bc_item_number"), 80)
        if row.bc_item_number:
            row.bc_item_number = row.bc_item_number.upper()
    if payload.get("description") not in (None, "") or created:
        row.description = _clean(payload.get("description"), 255) or row.description or sku
    if payload.get("category") not in (None, "") or created:
        category = _clean(payload.get("category"), 40) or row.category or "Accessory"
        row.category = category
    if payload.get("unit_of_measure") not in (None, "") or created:
        row.unit_of_measure = (_clean(payload.get("unit_of_measure"), 20) or row.unit_of_measure or "EA").upper()
    if payload.get("track_serials") is not None:
        row.track_serials = bool(payload.get("track_serials"))
    elif created and ("928V" in sku or sku == "V3" or sku.endswith("-V3")):
        row.track_serials = True
    if payload.get("reorder_threshold") is not None:
        try:
            row.reorder_threshold = max(0, int(payload.get("reorder_threshold") or 0))
        except (TypeError, ValueError) as exc:
            raise GuardianInventoryError("reorder_threshold must be a whole number") from exc
    if payload.get("active") is not None:
        row.active = bool(payload.get("active"))
        if row.active:
            row.archived = False
    elif created:
        row.active = True
        row.archived = False
    if payload.get("archived") is True:
        row.archived = True
        row.active = False
    if staff_edited:
        row.staff_edited = True
        if created:
            row.source = "manual"
    row.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(row)
    return row


def archive_sku(db: Session, sku: str) -> GuardianSku:
    row = get_sku(db, sku, include_archived=True)
    row.archived = True
    row.active = False
    row.staff_edited = True
    row.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(row)
    return row


def import_skus(db: Session, rows: Iterable[dict]) -> dict:
    created = 0
    updated = 0
    errors = []
    for index, raw in enumerate(rows, start=1):
        try:
            sku = normalize_sku(raw.get("sku") or raw.get("guardian_sku") or raw.get("item"))
            existing = db.query(GuardianSku).filter(GuardianSku.sku == sku).first()
            upsert_sku(db, {**raw, "sku": sku}, staff_edited=True)
            if existing is None:
                created += 1
            else:
                updated += 1
        except GuardianInventoryError as exc:
            errors.append({"row": index, "error": str(exc)})
    return {"created": created, "updated": updated, "errors": errors}


def parse_sku_csv(text: str) -> list[dict]:
    sample = (text or "").lstrip()
    if not sample:
        return []
    reader = csv.DictReader(io.StringIO(sample))
    rows = []
    for raw in reader:
        mapped = {(key or "").strip().lower().replace(" ", "_"): value for key, value in raw.items()}
        rows.append({
            "sku": mapped.get("sku") or mapped.get("guardian_sku") or mapped.get("item") or mapped.get("item_number"),
            "bc_item_number": mapped.get("bc_item_number") or mapped.get("bc_item") or mapped.get("bc"),
            "description": mapped.get("description") or mapped.get("name"),
            "category": mapped.get("category"),
            "unit_of_measure": mapped.get("unit_of_measure") or mapped.get("uom"),
            "track_serials": str(mapped.get("track_serials") or "").strip().lower() in {"1", "true", "yes", "y"},
            "reorder_threshold": mapped.get("reorder_threshold") or mapped.get("threshold") or 0,
            "active": str(mapped.get("active") or "true").strip().lower() not in {"0", "false", "no", "n"},
        })
    return rows


def _is_guardian_vendor(vendor_no: Optional[str], vendor_name: Optional[str]) -> bool:
    blob = f"{vendor_no or ''} {vendor_name or ''}".lower()
    return any(token in blob for token in _GUARDIAN_VENDOR_TOKENS)


def _is_guardian_item(item: dict) -> bool:
    blob = " ".join(
        str(item.get(key) or "")
        for key in ("number", "displayName", "itemCategoryCode", "displayName2")
    ).lower()
    return "guardian" in blob


def _category_for(item: dict) -> str:
    blob = f"{item.get('number') or ''} {item.get('displayName') or ''} {item.get('itemCategoryCode') or ''}".lower()
    if "rail" in blob:
        return "Rail"
    if "part" in blob:
        return "Parts"
    if "operator" in blob or "opener" in blob or "928" in blob:
        return "Operator"
    return "Accessory"


def _bc_client():
    from app.integrations.bc.client import bc_client
    return bc_client


def fetch_bc_guardian_items(db: Session, client=None) -> list[dict]:
    """Guardian items already in Business Central, plus vendor-mapped items."""
    client = client or _bc_client()
    found: dict[str, dict] = {}
    for term in ("Guardian", "GUARDIAN"):
        try:
            for item in client.search_items_for_read(term, top=200) or []:
                number = str(item.get("number") or "").strip()
                if number:
                    found[number.upper()] = item
        except Exception as exc:
            logger.warning("Guardian BC item search failed for %s: %s", term, exc)
    vendor_rows = db.query(ItemVendorMap).all()
    vendor_numbers = [
        row.bc_item_number
        for row in vendor_rows
        if row.bc_item_number and _is_guardian_vendor(row.vendor_no, row.vendor_name)
    ]
    if vendor_numbers:
        try:
            mapped = client.get_items_by_numbers(vendor_numbers) or {}
            for number, item in mapped.items():
                found[str(number).upper()] = item
        except Exception as exc:
            logger.warning("Guardian vendor-map item fetch failed: %s", exc)
    return list(found.values())


def sync_skus_from_bc(db: Session, client=None) -> dict:
    """Create or refresh Guardian SKUs from BC. Staff edits are kept."""
    items = fetch_bc_guardian_items(db, client=client)
    created = 0
    updated = 0
    skipped = 0
    now = datetime.utcnow()
    for item in items:
        number = str(item.get("number") or "").strip().upper()
        if not number:
            skipped += 1
            continue
        if not _is_guardian_item(item) and number not in {
            str(row.bc_item_number or "").upper()
            for row in db.query(ItemVendorMap).all()
            if _is_guardian_vendor(row.vendor_no, row.vendor_name)
        }:
            # search_items_for_read can return a loose contains match
            if "guardian" not in f"{item.get('displayName') or ''} {number}".lower():
                skipped += 1
                continue
        row = (
            db.query(GuardianSku)
            .filter((GuardianSku.sku == number) | (GuardianSku.bc_item_number == number))
            .first()
        )
        description = _clean(item.get("displayName"), 255) or number
        uom = (_clean(item.get("baseUnitOfMeasureCode"), 20) or "EA").upper()
        category = _category_for(item)
        if row is None:
            row = GuardianSku(
                sku=number,
                bc_item_number=number,
                description=description,
                category=category,
                unit_of_measure=uom,
                track_serials=("928V" in number or number == "V3"),
                source="bc",
                staff_edited=False,
                last_bc_sync_at=now,
            )
            db.add(row)
            created += 1
            continue
        row.bc_item_number = row.bc_item_number or number
        row.last_bc_sync_at = now
        if not row.staff_edited:
            row.description = description
            row.unit_of_measure = uom
            if not row.category or row.category == "Accessory":
                row.category = category
            row.source = row.source or "bc"
            updated += 1
        else:
            skipped += 1
        row.updated_at = now
    db.commit()
    return {
        "created": created,
        "updated": updated,
        "skipped": skipped,
        "bc_items": len(items),
        "synced_at": now.isoformat(),
    }


def on_hand_map(db: Session) -> dict[int, int]:
    rows = (
        db.query(GuardianLedgerEntry.sku_id, func.coalesce(func.sum(GuardianLedgerEntry.quantity_delta), 0))
        .group_by(GuardianLedgerEntry.sku_id)
        .all()
    )
    return {sku_id: int(total or 0) for sku_id, total in rows}


def last_movement_map(db: Session) -> dict[int, GuardianLedgerEntry]:
    latest = {}
    rows = (
        db.query(GuardianLedgerEntry)
        .order_by(GuardianLedgerEntry.event_date.desc(), GuardianLedgerEntry.id.desc())
        .all()
    )
    for row in rows:
        latest.setdefault(row.sku_id, row)
    return latest


def last_count_map(db: Session) -> dict[int, date]:
    rows = (
        db.query(GuardianLedgerEntry.sku_id, func.max(GuardianLedgerEntry.event_date))
        .filter(GuardianLedgerEntry.movement_type.in_(("physical_count_adjustment", "opening_count")))
        .group_by(GuardianLedgerEntry.sku_id)
        .all()
    )
    return {sku_id: event_date for sku_id, event_date in rows}


def bc_on_hand_map(skus: list[GuardianSku], client=None) -> tuple[dict[str, Optional[float]], Optional[str]]:
    numbers = []
    for sku in skus:
        number = (sku.bc_item_number or sku.sku or "").strip()
        if number:
            numbers.append(number)
    if not numbers:
        return {}, None
    try:
        client = client or _bc_client()
        items = client.get_items_by_numbers(numbers) or {}
    except Exception as exc:
        logger.warning("BC on-hand lookup failed: %s", exc)
        return {}, "Business Central on-hand is unavailable"
    out: dict[str, Optional[float]] = {}
    for number in numbers:
        item = items.get(number) or items.get(number.upper())
        if item is None:
            out[number.upper()] = None
        else:
            try:
                out[number.upper()] = float(item.get("inventory") or 0)
            except (TypeError, ValueError):
                out[number.upper()] = None
    return out, None


def on_hand_summary(
    db: Session,
    *,
    include_archived: bool = False,
    include_bc: bool = True,
    client=None,
) -> dict:
    skus = list_skus(db, include_archived=include_archived)
    qty = on_hand_map(db)
    last_moves = last_movement_map(db)
    last_counts = last_count_map(db)
    bc_qty, bc_error = bc_on_hand_map(skus, client=client) if include_bc else ({}, None)
    rows = []
    total_guardian = 0
    below = 0
    for sku in skus:
        guardian_qty = int(qty.get(sku.id, 0))
        total_guardian += guardian_qty
        threshold = int(sku.reorder_threshold or 0)
        if threshold and guardian_qty <= threshold:
            below += 1
        last = last_moves.get(sku.id)
        bc_key = (sku.bc_item_number or sku.sku or "").upper()
        rows.append({
            **public_sku(sku),
            "guardian_owned_3pl": guardian_qty,
            "od_owned_bc": bc_qty.get(bc_key) if include_bc else None,
            "on_hand": guardian_qty,
            "below_threshold": bool(threshold and guardian_qty <= threshold),
            "last_movement_at": last.created_at.isoformat() if last and last.created_at else None,
            "last_movement_type": last.movement_type if last else None,
            "last_physical_count_date": last_counts.get(sku.id).isoformat() if last_counts.get(sku.id) else None,
        })
    recent = (
        db.query(GuardianLedgerEntry)
        .order_by(GuardianLedgerEntry.created_at.desc(), GuardianLedgerEntry.id.desc())
        .limit(12)
        .all()
    )
    open_counts = (
        db.query(GuardianCountSession)
        .filter(GuardianCountSession.status == "open")
        .count()
    )
    transfers = (
        db.query(func.count(GuardianLedgerEntry.id))
        .filter(GuardianLedgerEntry.movement_type == "od_purchase_from_3pl")
        .scalar()
    )
    return {
        "ownership_note": (
            "Guardian Owned (3PL) is consignment stock Guardian still owns in Redcliff. "
            "OD Owned (BC) is stock Open Distribution already purchased into Business Central. "
            "These quantities are never combined."
        ),
        "kpis": {
            "active_skus": len([row for row in rows if row["active"]]),
            "guardian_owned_units": total_guardian,
            "recent_movements": len(recent),
            "open_variances": open_counts,
            "below_threshold": below,
            "transfers_to_od": int(transfers or 0),
        },
        "bc_error": bc_error,
        "items": rows,
        "recent_movements": [public_entry(row) for row in recent],
    }


def _existing_idempotent(db: Session, key: Optional[str]) -> Optional[GuardianLedgerEntry]:
    if not key:
        return None
    return (
        db.query(GuardianLedgerEntry)
        .filter(GuardianLedgerEntry.idempotency_key == key)
        .first()
    )


def post_movement(
    db: Session,
    payload: dict,
    *,
    created_by: Optional[str] = None,
    created_by_user_id: Optional[int] = None,
    commit: bool = True,
) -> tuple[GuardianLedgerEntry, bool]:
    key = _clean(payload.get("idempotency_key") or payload.get("external_reference"), 160)
    existing = _existing_idempotent(db, key)
    if existing is not None:
        return existing, True
    movement_type = str(payload.get("movement_type") or "").strip()
    sku = get_sku(db, payload.get("sku") or payload.get("guardian_sku") or "")
    delta = signed_delta(movement_type, payload.get("quantity"), payload.get("quantity_delta"))
    if movement_type == "od_purchase_from_3pl" and not _clean(payload.get("od_po"), 80):
        raise GuardianInventoryError("OD PO number is required when transferring Guardian stock to Open Distribution")
    ownership_from, ownership_to = OWNERSHIP_BY_TYPE[movement_type]
    row = GuardianLedgerEntry(
        sku_id=sku.id,
        movement_type=movement_type,
        quantity_delta=delta,
        event_date=_parse_date(payload.get("event_date")),
        guardian_so=_clean(payload.get("guardian_so"), 80),
        od_po=_clean(payload.get("od_po"), 80),
        container_ref=_clean(payload.get("container_ref"), 80),
        tracking_or_bol=_clean(payload.get("tracking_or_bol"), 120),
        customer_name=_clean(payload.get("customer_name"), 255),
        serial_numbers=_serials(payload.get("serial_numbers")),
        idempotency_key=key,
        notes=_clean(payload.get("notes"), 2000),
        ownership_from=ownership_from,
        ownership_to=ownership_to,
        count_session_id=payload.get("count_session_id"),
        created_by=created_by,
        created_by_user_id=created_by_user_id,
    )
    db.add(row)
    if commit:
        db.commit()
        db.refresh(row)
    else:
        db.flush()
    return row, False


def post_movements(
    db: Session,
    payloads: list[dict],
    *,
    created_by: Optional[str] = None,
    created_by_user_id: Optional[int] = None,
) -> dict:
    posted = []
    duplicates = []
    try:
        for payload in payloads:
            row, duplicate = post_movement(
                db,
                payload,
                created_by=created_by,
                created_by_user_id=created_by_user_id,
                commit=False,
            )
            if duplicate:
                duplicates.append(public_entry(row))
            else:
                posted.append(row)
        db.commit()
        for row in posted:
            db.refresh(row)
    except Exception:
        db.rollback()
        raise
    return {
        "posted": [public_entry(row) for row in posted],
        "duplicates": duplicates,
        "posted_count": len(posted),
        "duplicate_count": len(duplicates),
    }


def list_ledger(
    db: Session,
    *,
    sku: Optional[str] = None,
    movement_type: Optional[str] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
    reference: Optional[str] = None,
    transfers_only: bool = False,
    limit: int = 500,
) -> list[dict]:
    query = db.query(GuardianLedgerEntry).join(GuardianSku)
    if sku:
        query = query.filter(GuardianSku.sku == normalize_sku(sku))
    if transfers_only:
        query = query.filter(GuardianLedgerEntry.movement_type == "od_purchase_from_3pl")
    elif movement_type:
        query = query.filter(GuardianLedgerEntry.movement_type == movement_type)
    if start:
        query = query.filter(GuardianLedgerEntry.event_date >= _parse_date(start))
    if end:
        query = query.filter(GuardianLedgerEntry.event_date <= _parse_date(end))
    if reference:
        like = f"%{reference.strip()}%"
        query = query.filter(
            (GuardianLedgerEntry.guardian_so.ilike(like))
            | (GuardianLedgerEntry.od_po.ilike(like))
            | (GuardianLedgerEntry.container_ref.ilike(like))
            | (GuardianLedgerEntry.tracking_or_bol.ilike(like))
            | (GuardianLedgerEntry.customer_name.ilike(like))
        )
    rows = (
        query.order_by(GuardianLedgerEntry.event_date.desc(), GuardianLedgerEntry.id.desc())
        .limit(max(1, min(int(limit or 500), 2000)))
        .all()
    )
    return [public_entry(row) for row in rows]


def start_count(db: Session, *, notes: Optional[str], started_by: Optional[str], user_id: Optional[int]) -> GuardianCountSession:
    session = GuardianCountSession(
        status="open",
        notes=_clean(notes, 2000),
        started_by=started_by,
        started_by_user_id=user_id,
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    return session


def save_count_lines(db: Session, session_id: int, lines: list[dict]) -> GuardianCountSession:
    session = db.query(GuardianCountSession).filter(GuardianCountSession.id == session_id).first()
    if session is None:
        raise GuardianInventoryError("Count session not found")
    if session.status != "open":
        raise GuardianInventoryError("This count session is already posted")
    qty = on_hand_map(db)
    for raw in lines:
        sku = get_sku(db, raw.get("sku") or "")
        try:
            counted = int(raw.get("counted_qty"))
        except (TypeError, ValueError) as exc:
            raise GuardianInventoryError("counted_qty must be a whole number") from exc
        if counted < 0:
            raise GuardianInventoryError("counted_qty cannot be negative")
        line = (
            db.query(GuardianCountLine)
            .filter(GuardianCountLine.session_id == session.id, GuardianCountLine.sku_id == sku.id)
            .first()
        )
        if line is None:
            line = GuardianCountLine(session_id=session.id, sku_id=sku.id, counted_qty=counted)
            db.add(line)
        line.counted_qty = counted
        line.ledger_qty_at_save = int(qty.get(sku.id, 0))
        line.notes = _clean(raw.get("notes"), 500)
        line.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(session)
    return session


def preview_count(db: Session, session_id: int) -> dict:
    session = db.query(GuardianCountSession).filter(GuardianCountSession.id == session_id).first()
    if session is None:
        raise GuardianInventoryError("Count session not found")
    qty = on_hand_map(db)
    lines = []
    variance_units = 0
    for line in session.lines:
        current = int(qty.get(line.sku_id, 0))
        variance = int(line.counted_qty) - current
        variance_units += abs(variance)
        lines.append({
            "sku": line.sku.sku if line.sku else None,
            "description": line.sku.description if line.sku else None,
            "counted_qty": line.counted_qty,
            "guardian_owned_3pl": current,
            "ledger_qty_at_save": line.ledger_qty_at_save,
            "variance": variance,
            "notes": line.notes,
        })
    lines.sort(key=lambda row: row["sku"] or "")
    return {
        "id": session.id,
        "status": session.status,
        "notes": session.notes,
        "started_at": session.started_at.isoformat() if session.started_at else None,
        "posted_at": session.posted_at.isoformat() if session.posted_at else None,
        "variance_units": variance_units,
        "lines": lines,
    }


def post_count(
    db: Session,
    session_id: int,
    *,
    posted_by: Optional[str],
    user_id: Optional[int],
) -> dict:
    session = db.query(GuardianCountSession).filter(GuardianCountSession.id == session_id).first()
    if session is None:
        raise GuardianInventoryError("Count session not found")
    if session.status != "open":
        raise GuardianInventoryError("This count session is already posted")
    preview = preview_count(db, session_id)
    posted = []
    try:
        for line in preview["lines"]:
            if not line["variance"]:
                continue
            row, _dup = post_movement(
                db,
                {
                    "sku": line["sku"],
                    "movement_type": "physical_count_adjustment",
                    "quantity_delta": line["variance"],
                    "event_date": _today().isoformat(),
                    "notes": f"Physical count session {session.id}",
                    "count_session_id": session.id,
                    "idempotency_key": f"count-{session.id}-{line['sku']}",
                },
                created_by=posted_by,
                created_by_user_id=user_id,
                commit=False,
            )
            posted.append(row)
        session.status = "posted"
        session.posted_at = datetime.utcnow()
        session.posted_by = posted_by
        session.posted_by_user_id = user_id
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {
        "session": preview_count(db, session_id),
        "adjustments": [public_entry(row) for row in posted],
    }


def parse_guardian_on_hand(payload: Any) -> list[dict]:
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict) and isinstance(payload.get("items") or payload.get("rows"), list):
        rows = payload.get("items") or payload.get("rows")
    elif isinstance(payload, str) or (isinstance(payload, dict) and payload.get("csv")):
        text = payload if isinstance(payload, str) else payload.get("csv")
        reader = csv.DictReader(io.StringIO(str(text or "")))
        rows = []
        for raw in reader:
            mapped = {(key or "").strip().lower().replace(" ", "_"): value for key, value in raw.items()}
            rows.append(mapped)
    else:
        raise GuardianInventoryError("Upload a CSV or JSON list of Guardian GUAB on-hand rows")
    parsed = []
    for raw in rows:
        sku = raw.get("sku") or raw.get("guardian_sku") or raw.get("item") or raw.get("item_number") or raw.get("no")
        qty = raw.get("on_hand") or raw.get("quantity") or raw.get("qty") or raw.get("guab_on_hand") or raw.get("inventory")
        if sku in (None, ""):
            continue
        try:
            quantity = int(float(qty or 0))
        except (TypeError, ValueError) as exc:
            raise GuardianInventoryError(f"Invalid Guardian quantity for {sku}") from exc
        parsed.append({"sku": str(sku).strip(), "guardian_qty": quantity})
    return parsed


def reconcile(db: Session, payload: Any) -> dict:
    incoming = parse_guardian_on_hand(payload)
    summary = on_hand_summary(db, include_bc=False)
    ours = {row["sku"]: row for row in summary["items"]}
    seen = set()
    matches = []
    mismatches = []
    missing_from_ledger = []
    for row in incoming:
        try:
            sku = normalize_sku(row["sku"])
        except GuardianInventoryError:
            sku = str(row["sku"]).strip().upper()
        seen.add(sku)
        ours_row = ours.get(sku)
        guardian_qty = int(row["guardian_qty"])
        if ours_row is None:
            missing_from_ledger.append({
                "sku": sku,
                "guardian_guab_on_hand": guardian_qty,
                "guardian_owned_3pl": 0,
                "variance": -guardian_qty,
                "status": "missing_from_portal",
            })
            continue
        portal_qty = int(ours_row["guardian_owned_3pl"])
        item = {
            "sku": sku,
            "description": ours_row["description"],
            "guardian_guab_on_hand": guardian_qty,
            "guardian_owned_3pl": portal_qty,
            "od_owned_bc": ours_row.get("od_owned_bc"),
            "variance": portal_qty - guardian_qty,
        }
        if portal_qty == guardian_qty:
            item["status"] = "match"
            matches.append(item)
        else:
            item["status"] = "mismatch"
            mismatches.append(item)
    missing_from_guardian = []
    for sku, ours_row in ours.items():
        if sku not in seen and int(ours_row["guardian_owned_3pl"]) != 0:
            missing_from_guardian.append({
                "sku": sku,
                "description": ours_row["description"],
                "guardian_guab_on_hand": None,
                "guardian_owned_3pl": ours_row["guardian_owned_3pl"],
                "variance": ours_row["guardian_owned_3pl"],
                "status": "missing_from_guardian_report",
            })
    return {
        "matched": len(matches),
        "mismatched": len(mismatches) + len(missing_from_ledger) + len(missing_from_guardian),
        "matches": matches,
        "mismatches": mismatches + missing_from_ledger + missing_from_guardian,
        "ownership_note": summary["ownership_note"],
    }


def _bucket_for(movement_type: str) -> str:
    return {
        "opening_count": "receipts",
        "container_receive": "receipts",
        "3pl_ship_out": "shipments_3pl",
        "od_purchase_from_3pl": "od_purchases",
        "return_to_stock": "returns",
        "physical_count_adjustment": "adjustments",
        "damage_writeoff": "writeoffs",
    }.get(movement_type, "adjustments")


def inventory_report(db: Session, start: Any, end: Any) -> dict:
    start_date = _parse_date(start)
    end_date = _parse_date(end)
    if end_date < start_date:
        raise GuardianInventoryError("Report end date must be on or after the start date")
    skus = list_skus(db, include_archived=True)
    entries = db.query(GuardianLedgerEntry).all()
    by_sku: dict[int, list[GuardianLedgerEntry]] = {}
    for entry in entries:
        by_sku.setdefault(entry.sku_id, []).append(entry)
    rows = []
    totals = {
        "opening": 0,
        "receipts": 0,
        "shipments_3pl": 0,
        "od_purchases": 0,
        "returns": 0,
        "adjustments": 0,
        "writeoffs": 0,
        "closing": 0,
    }
    for sku in skus:
        opening = 0
        buckets = {key: 0 for key in totals if key not in {"opening", "closing"}}
        for entry in by_sku.get(sku.id, []):
            if entry.event_date < start_date:
                opening += int(entry.quantity_delta)
            elif start_date <= entry.event_date <= end_date:
                buckets[_bucket_for(entry.movement_type)] += int(entry.quantity_delta)
        closing = opening + sum(buckets.values())
        if opening == 0 and closing == 0 and all(value == 0 for value in buckets.values()) and sku.archived:
            continue
        row = {
            "sku": sku.sku,
            "description": sku.description,
            "opening": opening,
            "receipts": buckets["receipts"],
            "shipments_3pl": buckets["shipments_3pl"],
            "od_purchases": buckets["od_purchases"],
            "returns": buckets["returns"],
            "adjustments": buckets["adjustments"],
            "writeoffs": buckets["writeoffs"],
            "closing": closing,
            "guardian_owned_closing": closing,
        }
        rows.append(row)
        totals["opening"] += opening
        totals["receipts"] += row["receipts"]
        totals["shipments_3pl"] += row["shipments_3pl"]
        totals["od_purchases"] += row["od_purchases"]
        totals["returns"] += row["returns"]
        totals["adjustments"] += row["adjustments"]
        totals["writeoffs"] += row["writeoffs"]
        totals["closing"] += closing
    rows.sort(key=lambda row: row["sku"])
    transfers = [
        public_entry(entry)
        for entry in entries
        if entry.movement_type == "od_purchase_from_3pl" and start_date <= entry.event_date <= end_date
    ]
    transfers.sort(key=lambda row: (row["event_date"] or "", row["id"]))
    summary_text = (
        f"Guardian 3PL inventory (GUAB – Alberta) {start_date.isoformat()} to {end_date.isoformat()}\n"
        f"Guardian-owned opening: {totals['opening']}\n"
        f"Receipts: {totals['receipts']}\n"
        f"3PL shipments: {totals['shipments_3pl']}\n"
        f"Transfers to OD / BC stock: {totals['od_purchases']}\n"
        f"Returns: {totals['returns']}\n"
        f"Adjustments: {totals['adjustments']}\n"
        f"Write-offs: {totals['writeoffs']}\n"
        f"Guardian-owned closing: {totals['closing']}\n"
        "OD Owned (BC) stock is not included in these balances."
    )
    return {
        "start": start_date.isoformat(),
        "end": end_date.isoformat(),
        "site": "GUAB – Alberta",
        "ownership_note": (
            "Opening and closing balances are Guardian-owned 3PL stock only. "
            "od_purchases are transfers from Guardian ownership to Open Distribution / BC stock."
        ),
        "totals": totals,
        "items": rows,
        "transfers_to_od": transfers,
        "summary_text": summary_text,
    }


def report_csv(report: dict) -> str:
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "sku", "description", "opening_guardian_owned", "receipts", "shipments_3pl",
        "transfers_to_od", "returns", "adjustments", "writeoffs", "closing_guardian_owned",
    ])
    for row in report["items"]:
        writer.writerow([
            row["sku"], row["description"], row["opening"], row["receipts"], row["shipments_3pl"],
            row["od_purchases"], row["returns"], row["adjustments"], row["writeoffs"], row["closing"],
        ])
    totals = report["totals"]
    writer.writerow([
        "TOTAL", "", totals["opening"], totals["receipts"], totals["shipments_3pl"],
        totals["od_purchases"], totals["returns"], totals["adjustments"], totals["writeoffs"], totals["closing"],
    ])
    return output.getvalue()


def tv_summary(db: Session, client=None) -> dict:
    summary = on_hand_summary(db, include_bc=True, client=client)
    items = [row for row in summary["items"] if row["active"]]
    items.sort(key=lambda row: (-int(row["guardian_owned_3pl"] or 0), row["sku"]))
    recent = summary["recent_movements"][:8]
    transfers = [row for row in recent if row["movement_type"] == "od_purchase_from_3pl"]
    return {
        "site": "GUAB – Alberta",
        "ownership_note": summary["ownership_note"],
        "kpis": summary["kpis"],
        "bc_error": summary["bc_error"],
        "items": items[:16],
        "recent_movements": recent,
        "recent_transfers": transfers,
        "generated_at": datetime.utcnow().isoformat(),
    }
