"""Customer storefront: live catalog, replacement-panel packages, spring packages.

Dealers browse Business Central inventory (or the portal snapshot when BC is
not configured) in the storefront categories. Prices are the logged-in
customer's portal tier. Replacement panels sell at a 50% gross-margin floor
with WRAP, rolled into a package subtotal. Spring assemblies can include
winding and stationary cones. Customer payloads never include unit cost,
vendor names, or margin notes.
"""

from __future__ import annotations

import logging
import math
import re
import time
import uuid
from typing import Any, Iterable, Optional

from sqlalchemy.orm import Session

from app.db.models import BCCustomer, Part
from app.services.customer_quote_history import (
    BC_BUSY_MESSAGE,
    PUNCHED_ANGLE_MARGIN,
    REPLACEMENT_PANEL_MARGIN,
)
from app.services.freight_service import calculate_freight, customer_freight_policy
from app.services.part_number_service import (
    PERFORATED_ANGLE_HEAVY,
    PERFORATED_ANGLE_LIGHT,
    WRAP_DESCRIPTION,
    WRAP_ITEM_NUMBER,
    WRAP_UNIT_PRICE,
)
from app.services.pricing_service import (
    calculate_selling_price,
    calculate_selling_price_at_margin,
)
from app.services.weatherstrip_policy import is_weatherstrip_item

logger = logging.getLogger(__name__)

STOREFRONT_CATEGORIES = (
    {"id": "weather_stripping", "label": "Weather stripping"},
    {"id": "windows", "label": "Windows"},
    {"id": "operators", "label": "Operators"},
    {"id": "shafts", "label": "Shafts"},
    {"id": "struts", "label": "Struts"},
    {"id": "tracks", "label": "Tracks"},
    {"id": "replacement_panels", "label": "Replacement panels"},
)

CATEGORY_IDS = {row["id"] for row in STOREFRONT_CATEGORIES}

_PUNCHED_PARTS = {PERFORATED_ANGLE_LIGHT[0], PERFORATED_ANGLE_HEAVY[0]}
_INTERNAL_KEYS = frozenset({
    "unitCost",
    "unit_cost",
    "cost",
    "margin_pct",
    "marginPercent",
    "gross_margin",
    "cost_adjustment",
    "vendor_name",
    "vendor_id",
    "vendorName",
    "pricing_flag",
    "price_note",
    "retail_price",
})
# Shaft fitment uses "margin" for leftover inches. That is not a price margin.
_INTERNAL_TEXT = re.compile(
    r"(unit\s*cost|gross\s*margin|margin\s*%|price\s*note|cost\s*adj)",
    re.IGNORECASE,
)
_BOTTOM = re.compile(r"\b(BOTTOM|BOT\s*SEF|MUSKOKA\s+BOTTOM)\b", re.IGNORECASE)
_INTERMEDIATE = re.compile(r"\b(INTERMEDIATE|INT\s*SEF)\b", re.IGNORECASE)
_TOP = re.compile(r"\b(TOP\s*SEF|TOP\s+SECTION|TOP)\b", re.IGNORECASE)

_CACHE_TTL = 60.0
_live_cache: dict[str, tuple[float, list[dict]]] = {}
_inventory_override: Optional[list[dict]] = None
_snapshot_items: Optional[dict[str, dict]] = None


class StorefrontError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        self.status_code = status_code
        super().__init__(message)


def set_inventory_override(items: Optional[Iterable[dict]]) -> None:
    """Tests inject a fake inventory. Pass None to clear."""
    global _inventory_override
    _inventory_override = None if items is None else [dict(row) for row in items]
    _live_cache.clear()


def bc_is_configured() -> bool:
    from app.config import settings

    return bool(
        settings.BC_TENANT_ID
        and settings.BC_CLIENT_ID
        and settings.BC_CLIENT_SECRET
        and settings.BC_COMPANY_ID
    )


def _money(value: Any) -> float:
    if value is None or isinstance(value, bool):
        return 0.0
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return 0.0


def _item_number(row: dict) -> str:
    return str(row.get("number") or row.get("item_number") or row.get("bc_item_number") or "").strip()


def _description(row: dict) -> str:
    return str(
        row.get("displayName")
        or row.get("description")
        or row.get("bc_description")
        or ""
    ).strip()


def panel_position(description: str, item_number: str = "") -> Optional[str]:
    """Bottom / intermediate / top for a replacement panel, or None."""
    text = f"{item_number} {description}"
    if _BOTTOM.search(text):
        return "bottom"
    if _INTERMEDIATE.search(text):
        return "intermediate"
    if _TOP.search(text):
        return "top"
    return None


def classify_storefront_item(item_number: str, description: str = "") -> Optional[str]:
    number = (item_number or "").strip().upper()
    desc = description or ""
    if not number:
        return None
    if is_weatherstrip_item(number, desc):
        return "weather_stripping"
    if number.startswith("GK15") or number.startswith("GK16") or number.startswith("GK17"):
        return "windows"
    if number.startswith("OP"):
        return "operators"
    if number.startswith("SH"):
        return "shafts"
    if number.startswith("FH17"):
        return "struts"
    if number.startswith("TR"):
        return "tracks"
    if number.startswith("PN"):
        return "replacement_panels"
    return None


def _door_type_for(item_number: str, category: Optional[str]) -> str:
    number = (item_number or "").upper()
    if category == "windows" or number.startswith("GK") or number.startswith("PN10") or number.startswith("PN12"):
        return "glazing"
    if number.startswith("PN97") or number.startswith("AL"):
        return "aluminium"
    if category == "replacement_panels" and number.startswith("PN6"):
        return "residential"
    return "commercial"


def customer_tier(db: Session, bc_customer_id: Optional[str]) -> str:
    if not bc_customer_id:
        return "retail"
    try:
        row = db.query(BCCustomer).filter(BCCustomer.bc_customer_id == bc_customer_id).first()
    except Exception:
        return "retail"
    if row and row.pricing_tier:
        tier = row.pricing_tier.lower().strip()
        if tier in {"platinum", "unlisted", "gold", "silver", "bronze", "retail", "gnb"}:
            return tier
    return "retail"


def _customer_province(db: Session, bc_customer_id: Optional[str]) -> Optional[str]:
    if not bc_customer_id:
        return None
    try:
        row = db.query(BCCustomer).filter(BCCustomer.bc_customer_id == bc_customer_id).first()
    except Exception:
        return None
    address = row.address if row else None
    if isinstance(address, dict):
        return address.get("province")
    return None


def _load_snapshot() -> dict[str, dict]:
    global _snapshot_items
    if _snapshot_items is not None:
        return _snapshot_items
    try:
        from app.services.bc_part_number_mapper import get_bc_mapper

        mapper = get_bc_mapper()
        _snapshot_items = dict(mapper.bc_items or {})
    except Exception as exc:
        logger.warning("Storefront snapshot unavailable: %s", exc)
        _snapshot_items = {}
    return _snapshot_items


def _seed_price_cache(items: Iterable[dict]) -> None:
    from app.services import pricing_service

    now = time.time()
    for row in items:
        number = _item_number(row)
        if number:
            pricing_service._bc_cost_cache[number] = row
    pricing_service._cache_expiry = now + pricing_service._CACHE_TTL


def _prefixes_for(category: Optional[str]) -> list[str]:
    mapping = {
        "weather_stripping": ["PL10", "PL11", "PL12", "MI20"],
        "windows": ["GK15", "GK16", "GK17"],
        "operators": ["OP"],
        "shafts": ["SH"],
        "struts": ["FH17"],
        "tracks": ["TR"],
        "replacement_panels": ["PN"],
    }
    if category:
        return mapping.get(category, [])
    prefixes: list[str] = []
    for values in mapping.values():
        prefixes.extend(values)
    return prefixes


def _fetch_live_prefix(prefix: str) -> list[dict]:
    from app.integrations.bc.client import bc_client

    cached = _live_cache.get(prefix)
    if cached and cached[0] > time.time():
        return cached[1]

    cid = bc_client.company_id
    if not cid:
        raise StorefrontError(BC_BUSY_MESSAGE, 503)
    select = (
        "$select=number,displayName,type,unitCost,unitPrice,inventory,"
        "baseUnitOfMeasureCode,generalProductPostingGroupCode,blocked,itemCategoryCode"
    )
    items: list[dict] = []
    skip = 0
    page_size = 1000
    safe = prefix.replace("'", "''")
    try:
        while True:
            endpoint = (
                f"companies({cid})/items"
                f"?$filter=startswith(number,'{safe}')&{select}"
                f"&$top={page_size}&$skip={skip}"
            )
            result = bc_client._make_request("GET", endpoint)
            page = result.get("value", []) if isinstance(result, dict) else []
            items.extend(page)
            if len(page) < page_size:
                break
            skip += page_size
    except StorefrontError:
        raise
    except Exception as exc:
        logger.warning("Live storefront fetch failed for %s: %s", prefix, exc)
        raise StorefrontError(BC_BUSY_MESSAGE, 503) from exc

    _live_cache[prefix] = (time.time() + _CACHE_TTL, items)
    return items


def load_inventory(category: Optional[str] = None) -> list[dict]:
    """Live BC items for a category, or the portal snapshot when BC is offline.

    A configured BC tenant that cannot be reached raises StorefrontError so
    the catalog never looks empty just because Business Central is busy.
    """
    if _inventory_override is not None:
        rows = list(_inventory_override)
        _seed_price_cache(rows)
        return rows

    if bc_is_configured():
        collected: dict[str, dict] = {}
        for prefix in _prefixes_for(category):
            for row in _fetch_live_prefix(prefix):
                number = _item_number(row)
                if number:
                    collected[number] = row
        rows = list(collected.values())
        _seed_price_cache(rows)
        return rows

    snapshot = _load_snapshot()
    rows = list(snapshot.values())
    _seed_price_cache(rows)
    return rows


def _portal_parts(db: Session) -> list[dict]:
    parts = db.query(Part).filter(Part.catalog_status == "active").all()
    rows = []
    for part in parts:
        rows.append({
            "number": part.bc_item_number,
            "displayName": part.bc_description,
            "unitCost": float(part.unit_cost) if part.unit_cost else 0,
            "unitPrice": float(part.retail_price) if part.retail_price else 0,
            "inventory": None,
            "blocked": False,
            "id": part.id,
        })
    return rows


def _eligible(row: dict) -> bool:
    if row.get("blocked") is True:
        return False
    item_type = str(row.get("type") or "Inventory")
    if item_type and item_type.lower() not in {"inventory", "item", ""}:
        return False
    return bool(_item_number(row))


def price_for_customer(
    item_number: str,
    *,
    db: Session,
    tier: str,
    category: Optional[str] = None,
    description: str = "",
    fallback: float = 0.0,
) -> Optional[float]:
    door_type = _door_type_for(item_number, category)
    unit = calculate_selling_price(item_number, door_type, tier, db)
    if unit is None:
        unit = fallback if fallback and fallback > 0 else None
    if unit is None:
        return None
    unit = _money(unit)

    if item_number in _PUNCHED_PARTS or "PERFORATED" in (description or "").upper() or "PUNCHED ANGLE" in (description or "").upper():
        floor = calculate_selling_price_at_margin(item_number, PUNCHED_ANGLE_MARGIN, db)
        if floor is not None:
            unit = max(unit, _money(floor))

    if category == "replacement_panels" or (item_number or "").upper().startswith("PN"):
        floor = calculate_selling_price_at_margin(item_number, REPLACEMENT_PANEL_MARGIN, db)
        if floor is not None:
            unit = max(unit, _money(floor))
        else:
            # Snapshot/list fallback still honours the 50% floor when cost is known.
            pass
    return unit


def _public_item(row: dict, *, db: Session, tier: str, category: Optional[str] = None) -> Optional[dict]:
    number = _item_number(row)
    description = _description(row)
    cat = category or classify_storefront_item(number, description)
    if not cat:
        return None
    fallback = _money(row.get("unitPrice") or row.get("retail_price") or 0)
    unit = price_for_customer(
        number,
        db=db,
        tier=tier,
        category=cat,
        description=description,
        fallback=fallback,
    )
    inventory = row.get("inventory")
    payload = {
        "id": row.get("id") or number,
        "item_number": number,
        "description": description,
        "category": cat,
        "category_label": next((c["label"] for c in STOREFRONT_CATEGORIES if c["id"] == cat), cat),
        "unit_price": unit,
        "unit_of_measure": row.get("baseUnitOfMeasureCode") or row.get("unit_of_measure"),
        "in_stock": None if inventory is None else float(inventory) > 0,
        "inventory": None if inventory is None else float(inventory),
    }
    if cat == "replacement_panels":
        position = panel_position(description, number)
        payload["panel_position"] = position
        payload["is_bottom_panel"] = position == "bottom"
        payload["package_includes_wrap"] = True
    return redact_customer_payload(payload)


def redact_customer_payload(value: Any) -> Any:
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            if key in _INTERNAL_KEYS:
                continue
            if isinstance(item, str) and _INTERNAL_TEXT.search(item):
                continue
            cleaned[key] = redact_customer_payload(item)
        return cleaned
    if isinstance(value, list):
        return [redact_customer_payload(item) for item in value]
    return value


def list_categories() -> list[dict]:
    return [dict(row) for row in STOREFRONT_CATEGORIES]


def browse_catalog(
    db: Session,
    *,
    bc_customer_id: Optional[str],
    category: Optional[str] = None,
    search: Optional[str] = None,
    panel_position_filter: Optional[str] = None,
    skip: int = 0,
    limit: int = 50,
) -> dict:
    if category and category not in CATEGORY_IDS:
        raise StorefrontError(f"Unknown catalog category: {category}", 400)

    inventory = load_inventory(category)
    if not inventory:
        inventory = _portal_parts(db)

    tier = customer_tier(db, bc_customer_id)
    needle = (search or "").strip().lower()
    position = (panel_position_filter or "").strip().lower() or None

    matched = []
    for row in inventory:
        if not _eligible(row):
            continue
        number = _item_number(row)
        description = _description(row)
        cat = classify_storefront_item(number, description)
        if not cat:
            continue
        if category and cat != category:
            continue
        if needle and needle not in number.lower() and needle not in description.lower():
            continue
        if cat == "replacement_panels" and position:
            if panel_position(description, number) != position:
                continue
        matched.append((number, cat, row))

    matched.sort(key=lambda item: item[0])
    page = matched[skip: skip + limit]
    items = []
    for _number, cat, row in page:
        public = _public_item(row, db=db, tier=tier, category=cat)
        if public:
            items.append(public)
    return redact_customer_payload({
        "items": items,
        "count": len(matched),
        "pricing_tier": tier,
        "categories": list_categories(),
        "catalog_hidden": False,
        "source": "live_bc" if bc_is_configured() and _inventory_override is None else "portal_inventory",
    })


def lookup_inventory_item(item_number: str) -> Optional[dict]:
    number = (item_number or "").strip()
    if not number:
        return None
    if _inventory_override is not None:
        for row in _inventory_override:
            if _item_number(row) == number:
                return row
        return None
    if bc_is_configured():
        try:
            from app.integrations.bc.client import bc_client

            found = bc_client.get_items_by_numbers([number])
            if number in found:
                _seed_price_cache([found[number]])
                return found[number]
        except Exception as exc:
            raise StorefrontError(BC_BUSY_MESSAGE, 503) from exc
    snapshot = _load_snapshot()
    row = snapshot.get(number)
    if row:
        _seed_price_cache([row])
    return row


def item_in_inventory(item_number: str) -> bool:
    row = lookup_inventory_item(item_number)
    if not row:
        return False
    return _eligible(row)


def build_replacement_panel_package(
    db: Session,
    *,
    bc_customer_id: Optional[str],
    item_number: str,
    quantity: int = 1,
) -> dict:
    quantity = max(int(quantity or 1), 1)
    row = lookup_inventory_item(item_number)
    if not row or not _eligible(row):
        raise StorefrontError("That replacement panel is not in inventory.", 404)
    description = _description(row)
    category = classify_storefront_item(item_number, description)
    if category != "replacement_panels":
        raise StorefrontError("That item is not a replacement panel.", 400)

    tier = customer_tier(db, bc_customer_id)
    unit = price_for_customer(
        item_number,
        db=db,
        tier=tier,
        category="replacement_panels",
        description=description,
        fallback=_money(row.get("unitPrice") or 0),
    )
    if unit is None:
        raise StorefrontError("This panel does not have a portal price yet.", 422)

    position = panel_position(description, item_number)
    wrap_qty = quantity
    wrap_total = round(WRAP_UNIT_PRICE * wrap_qty, 2)
    panel_total = round(unit * quantity, 2)
    package_subtotal = round(panel_total + wrap_total, 2)
    position_label = {
        "bottom": "Bottom panel",
        "intermediate": "Intermediate panel",
        "top": "Top panel",
    }.get(position or "", "Replacement panel")

    package_id = f"panel-{item_number}-{uuid.uuid4().hex[:8]}"
    return redact_customer_payload({
        "package_id": package_id,
        "package_kind": "replacement_panel",
        "title": f"{position_label}: {description or item_number}",
        "item_number": item_number,
        "description": description,
        "panel_position": position,
        "is_bottom_panel": position == "bottom",
        "quantity": quantity,
        "pricing_tier": tier,
        "lines": [
            {
                "item_number": item_number,
                "description": description,
                "quantity": quantity,
                "unit_price": unit,
                "line_total": panel_total,
                "panel_position": position,
            },
            {
                "item_number": WRAP_ITEM_NUMBER,
                "description": WRAP_DESCRIPTION,
                "quantity": wrap_qty,
                "unit_price": WRAP_UNIT_PRICE,
                "line_total": wrap_total,
            },
        ],
        "package_subtotal": package_subtotal,
        "freight_note": "Freight extra",
        "cart_items": [
            {
                "item_number": item_number,
                "description": description,
                "quantity": quantity,
                "unit_price_estimate": unit,
                "source": "replacement-panel",
                "package_id": package_id,
                "package_kind": "replacement_panel",
                "package_title": f"{position_label} package",
                "panel_position": position,
            },
            {
                "item_number": WRAP_ITEM_NUMBER,
                "description": WRAP_DESCRIPTION,
                "quantity": wrap_qty,
                "unit_price_estimate": WRAP_UNIT_PRICE,
                "source": "replacement-panel",
                "package_id": package_id,
                "package_kind": "replacement_panel",
                "package_title": f"{position_label} package",
            },
        ],
    })


def _spring_unit_price(db: Session, tier: str, part_number: str, fallback: float = 0.0) -> Optional[float]:
    from app.services.spring_pricing import price_of

    book = price_of(part_number)
    unit = price_for_customer(
        part_number,
        db=db,
        tier=tier,
        category=None,
        fallback=book if book is not None else fallback,
    )
    if unit is None and book is not None:
        return _money(book)
    return unit


def apply_portal_prices_to_spring_result(
    result: dict,
    *,
    db: Session,
    bc_customer_id: Optional[str],
    include_cones: bool = True,
) -> dict:
    """Replace retail/cost fields with portal prices and package subtotals."""
    if not result:
        return result
    tier = customer_tier(db, bc_customer_id)
    springs = dict(result.get("springs") or {})
    length = None
    calc = result.get("calculation") or result.get("replacement") or result.get("specs") or {}
    if isinstance(calc, dict):
        length = calc.get("length")
    length_in = float(math.ceil(float(length))) if length else 1.0

    priced_springs = {}
    for side in ("lh", "rh"):
        spring = dict(springs.get(side) or {})
        if not spring:
            continue
        part = spring.get("part_number")
        matched = bool(spring.get("matched")) or (part and item_in_inventory(part))
        spring["matched"] = matched
        unit = _spring_unit_price(db, tier, part, fallback=_money(spring.get("price") or 0)) if part else None
        spring["price"] = unit
        spring["unit_price"] = unit
        if unit is not None:
            spring["line_total"] = round(unit * length_in, 2)
        priced_springs[side] = spring
    if priced_springs:
        result["springs"] = priced_springs

    cone_sets = dict(result.get("cone_sets") or {})
    priced_cones = {}
    for side in ("lh", "rh"):
        cone = dict(cone_sets.get(side) or {})
        if not cone:
            continue
        part = cone.get("part_number")
        unit = _spring_unit_price(db, tier, part, fallback=_money(cone.get("unit_price") or 0)) if part else None
        priced_cones[side] = {
            "part_number": part,
            "description": cone.get("description"),
            "unit_price": unit,
            "price": unit,
        }
    if priced_cones:
        result["cone_sets"] = priced_cones

    packages = []
    package_subtotal = 0.0
    for side in ("lh", "rh"):
        spring = (result.get("springs") or {}).get(side) or {}
        if not spring.get("part_number"):
            continue
        lines = []
        spring_total = _money(spring.get("line_total") or 0)
        if spring.get("unit_price") is not None:
            lines.append({
                "item_number": spring["part_number"],
                "description": spring.get("description") or f"{side.upper()} spring",
                "quantity": length_in,
                "unit_price": spring.get("unit_price"),
                "line_total": spring_total,
            })
        cone_total = 0.0
        cone = (result.get("cone_sets") or {}).get(side) or {}
        if include_cones and cone.get("part_number"):
            cone_price = _money(cone.get("unit_price") or 0)
            cone_total = cone_price
            lines.append({
                "item_number": cone["part_number"],
                "description": cone.get("description") or f"{side.upper()} winding and stationary cones",
                "quantity": 1,
                "unit_price": cone.get("unit_price"),
                "line_total": cone_price,
            })
        subtotal = round(spring_total + cone_total, 2)
        package_subtotal += subtotal
        packages.append({
            "side": side,
            "title": (
                f"{'Left' if side == 'lh' else 'Right'} hand complete spring with cones"
                if include_cones
                else f"{'Left' if side == 'lh' else 'Right'} hand spring"
            ),
            "include_cones": include_cones,
            "lines": lines,
            "package_subtotal": subtotal,
        })

    result["packages"] = packages
    result["package_subtotal"] = round(package_subtotal, 2)
    result["include_cones"] = include_cones
    result["pricing_tier"] = tier
    result["default_cycles"] = 10000
    result["freight_note"] = "Freight extra"

    # Drop duplex cost fields; keep portal cone prices only.
    for opt in result.get("duplex_options") or []:
        if not isinstance(opt, dict):
            continue
        for key in ("outer", "inner"):
            block = opt.get(key)
            if isinstance(block, dict):
                block.pop("unit_cost", None)
        opt.pop("total_cone_cost", None)
        cone_price = 0.0
        for cone_key in ("outer_cones", "inner_cones"):
            cones = opt.get(cone_key) or {}
            cleaned = {}
            for side in ("lh", "rh"):
                cone = dict(cones.get(side) or {})
                part = cone.get("part_number")
                unit = _spring_unit_price(db, tier, part, fallback=_money(cone.get("unit_price") or 0)) if part else None
                if part:
                    cleaned[side] = {
                        "part_number": part,
                        "description": cone.get("description"),
                        "unit_price": unit,
                    }
                    cone_price += _money(unit or 0)
            if cleaned:
                opt[cone_key] = cleaned
        opt["cone_package_price"] = round(cone_price, 2)

    options = []
    for opt in result.get("options") or []:
        if not isinstance(opt, dict):
            options.append(opt)
            continue
        cleaned = {k: v for k, v in opt.items() if k not in _INTERNAL_KEYS}
        options.append(cleaned)
    if options:
        result["options"] = options

    return redact_customer_payload(result)


def expand_cart_items(items: list[dict], *, include_wrap_for_panels: bool = True) -> list[dict]:
    """Turn cart rows into quote lines, adding WRAP for standalone panels."""
    expanded = []
    seen_wrap_packages = set()
    has_panel = False
    has_wrap = False
    for raw in items or []:
        item = dict(raw)
        number = str(item.get("item_number") or "").strip()
        if not number:
            continue
        if number.upper() == WRAP_ITEM_NUMBER:
            has_wrap = True
        category = classify_storefront_item(number, item.get("description") or "")
        if category == "replacement_panels":
            has_panel = True
        expanded.append(item)

    if include_wrap_for_panels and has_panel and not has_wrap:
        panel_qty = sum(
            int(item.get("quantity") or 1)
            for item in expanded
            if classify_storefront_item(item.get("item_number") or "", item.get("description") or "") == "replacement_panels"
        )
        expanded.append({
            "item_number": WRAP_ITEM_NUMBER,
            "description": WRAP_DESCRIPTION,
            "quantity": max(panel_qty, 1),
            "source": "replacement-panel",
            "package_kind": "replacement_panel",
        })
        seen_wrap_packages.add("auto")
    return expanded


def price_cart_lines(
    db: Session,
    *,
    bc_customer_id: Optional[str],
    items: list[dict],
    delivery_type: str = "delivery",
) -> dict:
    """Price expanded cart lines with floors, WRAP, grouped packages, and freight."""
    tier = customer_tier(db, bc_customer_id)
    expanded = expand_cart_items(items)
    numbers = [str(item.get("item_number")) for item in expanded if item.get("item_number")]
    inventory = { _item_number(row): row for row in load_inventory() }
    _seed_price_cache(inventory[n] for n in numbers if n in inventory)

    line_pricing = []
    replacement_indexes = []
    for item in expanded:
        number = str(item.get("item_number") or "")
        description = str(item.get("description") or "")
        try:
            qty = float(item.get("quantity") or 1)
        except (TypeError, ValueError):
            qty = 1.0
        if qty <= 0:
            qty = 1.0
        row = inventory.get(number) or lookup_inventory_item(number) or {}
        if not description:
            description = _description(row)
        category = classify_storefront_item(number, description)
        if number.upper() == WRAP_ITEM_NUMBER:
            unit = WRAP_UNIT_PRICE
        elif number.upper() == "FREIGHT":
            continue
        else:
            unit = price_for_customer(
                number,
                db=db,
                tier=tier,
                category=category,
                description=description,
                fallback=_money(row.get("unitPrice") or item.get("unit_price_estimate") or 0),
            )
            if unit is None:
                unit = _money(item.get("unit_price_estimate") or 0)
        line = {
            "item_number": number,
            "description": description,
            "quantity": qty,
            "unit_price": unit,
            "line_total": round(_money(unit) * qty, 2),
            "package_id": item.get("package_id"),
            "package_kind": item.get("package_kind") or (
                "replacement_panel" if category == "replacement_panels" or number.upper() == WRAP_ITEM_NUMBER else item.get("source")
            ),
            "package_title": item.get("package_title"),
            "panel_position": item.get("panel_position") or (
                panel_position(description, number) if category == "replacement_panels" else None
            ),
        }
        if category == "replacement_panels":
            replacement_indexes.append(len(line_pricing))
        line_pricing.append(line)

    packages = _group_packages(line_pricing)
    product_total = round(sum(_money(line["line_total"]) for line in line_pricing), 2)

    customer = None
    if bc_customer_id:
        try:
            customer = db.query(BCCustomer).filter(BCCustomer.bc_customer_id == bc_customer_id).first()
        except Exception:
            customer = None
    freight = calculate_freight(
        product_total,
        _customer_province(db, bc_customer_id),
        delivery_type or "delivery",
        db,
        freight_policy=customer_freight_policy(customer) if customer else None,
    )
    freight_amount = 0.0 if freight.get("skip") else _money(freight.get("amount"))
    freight_line = None
    if freight_amount:
        freight_line = {
            "item_number": "FREIGHT",
            "description": freight.get("description") or "Freight",
            "quantity": 1,
            "unit_price": freight_amount,
            "line_total": freight_amount,
        }

    subtotal = product_total
    total = round(product_total + freight_amount, 2)
    return redact_customer_payload({
        "pricing_tier": tier,
        "line_pricing": line_pricing,
        "packages": packages,
        "freight": freight_line,
        "freight_note": "Freight extra",
        "pricing": {
            "subtotal": subtotal,
            "tax": 0.0,
            "freight": freight_amount,
            "total": total,
        },
        "expanded_items": expanded,
    })


def _group_packages(lines: list[dict]) -> list[dict]:
    groups: dict[str, dict] = {}
    order = []
    for line in lines:
        kind = line.get("package_kind")
        package_id = line.get("package_id")
        if kind == "replacement_panel" or (line.get("item_number") or "").upper() == WRAP_ITEM_NUMBER:
            key = package_id or "replacement-panels"
            title = line.get("package_title") or "Replacement panels"
        elif kind in {"spring-builder", "spring_assembly"} or line.get("source") == "spring-builder":
            key = package_id or "spring-assembly"
            title = line.get("package_title") or "Complete spring assembly"
        else:
            continue
        if key not in groups:
            groups[key] = {
                "package_id": key,
                "title": title,
                "package_kind": kind or "replacement_panel",
                "lines": [],
                "package_subtotal": 0.0,
                "freight_note": "Freight extra",
            }
            order.append(key)
        groups[key]["lines"].append({
            "item_number": line.get("item_number"),
            "description": line.get("description"),
            "quantity": line.get("quantity"),
            "unit_price": line.get("unit_price"),
            "line_total": line.get("line_total"),
            "panel_position": line.get("panel_position"),
        })
        groups[key]["package_subtotal"] = round(
            groups[key]["package_subtotal"] + _money(line.get("line_total")),
            2,
        )
    return [groups[key] for key in order]


def local_quote_from_cart(
    db: Session,
    *,
    user_id: int,
    bc_customer_id: Optional[str],
    items: list[dict],
) -> dict:
    priced = price_cart_lines(db, bc_customer_id=bc_customer_id, items=items)
    quote_id = f"local-{user_id}-{uuid.uuid4().hex[:10]}"
    quote_number = f"SQ-LOCAL-{user_id}"
    return {
        "bc_quote_id": quote_id,
        "bc_quote_number": quote_number,
        "local_quote": True,
        **priced,
        "lines_failed": [],
    }
