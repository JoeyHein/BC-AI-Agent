"""Fit LiftMaster and Nice/Micanan operators to a configured door.

Nice owns Micanan. Manaras is a separate brand and is not offered here.
iControls and other catalog brands stay off the customer builder.

Sizing uses door type, width, height, estimated weight, and lift type.
Customer payloads never include unit cost.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from app.services.operator_service import _load_catalog

CUSTOMER_BRANDS = ("LiftMaster", "Micanan")
BRAND_LABELS = {
    "LiftMaster": "LiftMaster",
    "Micanan": "Nice / Micanan",
}

_HP = re.compile(r"(\d+(?:\.\d+)?)\s*HP", re.IGNORECASE)
_LBS = re.compile(r"(\d+)\s*LBS", re.IGNORECASE)
_JACKSHAFT = re.compile(r"jackshaft|rjo|wall mount", re.IGNORECASE)
_TROLLEY = re.compile(r"trolley|chain drive|belt drive", re.IGNORECASE)
_HOIST = re.compile(r"hoist", re.IGNORECASE)

# Rough finished-door weights used only when the caller does not pass one.
_SERIES_LB_PER_SQFT = {
    "KANATA": 1.6,
    "CRAFT": 1.8,
    "TX450": 2.1,
    "TX450-20": 2.2,
    "TX500": 2.3,
    "AL976": 1.4,
}


def estimate_door_weight(
    *,
    door_width: float,
    door_height: float,
    door_series: str = "",
    door_weight: Optional[float] = None,
) -> float:
    if door_weight not in (None, ""):
        try:
            value = float(door_weight)
            if value > 0:
                return value
        except (TypeError, ValueError):
            pass
    sqft = max(float(door_width or 0), 0) * max(float(door_height or 0), 0) / 144.0
    rate = _SERIES_LB_PER_SQFT.get(str(door_series or "").upper(), 1.8)
    return round(max(sqft * rate, 40.0), 1)


def _horsepower(item: dict) -> Optional[float]:
    match = _HP.search(item.get("displayName") or "") or _HP.search(item.get("notes") or "")
    if not match:
        return None
    try:
        return float(match.group(1))
    except (TypeError, ValueError):
        return None


def _rated_lbs(item: dict) -> Optional[float]:
    match = _LBS.search(item.get("displayName") or "") or _LBS.search(item.get("notes") or "")
    if not match:
        return None
    try:
        return float(match.group(1))
    except (TypeError, ValueError):
        return None


def _is_jackshaft(item: dict) -> bool:
    text = f"{item.get('displayName') or ''} {item.get('notes') or ''}"
    if item.get("mount") == "shaft" and _JACKSHAFT.search(text):
        return True
    return bool(_JACKSHAFT.search(text))


def _is_trolley(item: dict) -> bool:
    if item.get("mount") == "trolley":
        return True
    text = f"{item.get('displayName') or ''} {item.get('notes') or ''}"
    return bool(_TROLLEY.search(text)) and not _is_jackshaft(item)


def _is_hoist(item: dict) -> bool:
    text = f"{item.get('displayName') or ''} {item.get('notes') or ''}"
    return bool(_HOIST.search(text)) or (
        item.get("type") == "Commercial" and item.get("mount") == "shaft" and not _is_jackshaft(item)
    )


def _rail_limit_inches(item: dict) -> Optional[float]:
    text = f"{item.get('displayName') or ''} {item.get('notes') or ''}"
    if re.search(r"\b12\s*ft\b", text, re.IGNORECASE):
        return 144.0
    if re.search(r"\b14\s*ft\b", text, re.IGNORECASE):
        return 168.0
    return None


def operator_fits_door(item: dict, door: dict) -> tuple[bool, str]:
    """Return (fits, reason). Reason is empty when the operator fits."""
    door_type = str(door.get("doorType") or door.get("door_type") or "residential").lower()
    width = float(door.get("doorWidth") or door.get("door_width") or 0)
    height = float(door.get("doorHeight") or door.get("door_height") or 0)
    lift = str(door.get("liftType") or door.get("lift_type") or "standard").lower()
    weight = estimate_door_weight(
        door_width=width,
        door_height=height,
        door_series=str(door.get("doorSeries") or door.get("door_series") or ""),
        door_weight=door.get("doorWeight") or door.get("door_weight"),
    )
    commercial = door_type in {"commercial", "aluminium", "aluminum"}
    expected_type = "Commercial" if commercial else "Residential"
    if item.get("type") != expected_type:
        return False, "Wrong door type"
    if item.get("brand") not in CUSTOMER_BRANDS:
        return False, "Brand not offered"

    jackshaft = _is_jackshaft(item)
    trolley = _is_trolley(item)
    hoist = _is_hoist(item)
    specialty_lift = lift in {"high_lift", "vertical", "low_headroom"}

    if specialty_lift and trolley and not jackshaft:
        return False, "Rail operators need standard lift"
    if height > 120 and trolley and not jackshaft:
        return False, "Rail operators stop at 10 ft door height"
    rail_limit = _rail_limit_inches(item)
    if rail_limit and height > rail_limit:
        return False, "Door is taller than this rail"
    if trolley and width > 216 and not commercial:
        return False, "Residential rail operators stop at 18 ft width"

    rated = _rated_lbs(item)
    if rated and weight > rated:
        return False, f"Door weight exceeds {int(rated)} lb rating"

    hp = _horsepower(item)
    if commercial:
        if weight > 1200 and hp is not None and hp < 1.0 and not rated:
            return False, "Needs a 1 HP operator for this door weight"
        if weight > 700 and hp is not None and hp < 0.75 and (rated or 0) < 1200:
            return False, "Needs a 3/4 HP or larger operator"
        if hoist and specialty_lift:
            return True, ""
        if jackshaft:
            return True, ""
        if trolley and not specialty_lift and height <= 144:
            return True, ""
        if hoist and not specialty_lift:
            return True, ""
        return True, ""

    # Residential
    if specialty_lift and not jackshaft:
        return False, "High lift, vertical, and low headroom need a jackshaft"
    if jackshaft and weight > 850:
        return False, "Residential jackshaft is over capacity"
    return True, ""


def _public_operator(item: dict, *, fits: bool, reason: str) -> dict:
    brand = item["brand"]
    return {
        "id": item["partNumber"],
        "name": item["displayName"],
        "brand": BRAND_LABELS.get(brand, brand),
        "catalogBrand": brand,
        "partNumber": item["partNumber"],
        "notes": item.get("notes") or "",
        "mount": item.get("mount") or "",
        "fits": fits,
        "reason": reason,
    }


def fit_operators_for_door(door: dict) -> Dict[str, Any]:
    """Customer-safe operator list for one door. Costs are omitted."""
    catalog = _load_catalog()
    active = [
        item for item in catalog
        if item.get("include") and item.get("status") == "CURRENT" and item.get("type") in {"Residential", "Commercial"}
    ]
    door_type = str(door.get("doorType") or door.get("door_type") or "residential").lower()
    commercial = door_type in {"commercial", "aluminium", "aluminum"}
    expected_type = "Commercial" if commercial else "Residential"

    fitted: List[dict] = []
    hidden: List[dict] = []
    for item in active:
        if item.get("brand") not in CUSTOMER_BRANDS:
            continue
        if item.get("type") != expected_type:
            continue
        fits, reason = operator_fits_door(item, door)
        row = _public_operator(item, fits=fits, reason=reason)
        if fits:
            fitted.append(row)
        else:
            hidden.append(row)

    grouped: Dict[str, List[dict]] = {}
    for row in fitted:
        grouped.setdefault(row["brand"], []).append(row)

    accessories = []
    for item in catalog:
        if not item.get("include") or item.get("status") != "CURRENT" or item.get("type") != "Accessory":
            continue
        if item.get("brand") not in CUSTOMER_BRANDS:
            continue
        if not commercial and item.get("brand") != "LiftMaster":
            continue
        accessories.append({
            "id": item["partNumber"],
            "name": item["displayName"],
            "brand": BRAND_LABELS.get(item["brand"], item["brand"]),
            "partNumber": item["partNumber"],
        })

    acc_grouped: Dict[str, List[dict]] = {}
    for row in accessories:
        acc_grouped.setdefault(row["brand"], []).append(row)

    weight = estimate_door_weight(
        door_width=float(door.get("doorWidth") or door.get("door_width") or 0),
        door_height=float(door.get("doorHeight") or door.get("door_height") or 0),
        door_series=str(door.get("doorSeries") or door.get("door_series") or ""),
        door_weight=door.get("doorWeight") or door.get("door_weight"),
    )
    recommended = fitted[0]["id"] if fitted else None
    # Prefer a jackshaft on specialty lifts, otherwise the first fitted unit.
    lift = str(door.get("liftType") or door.get("lift_type") or "standard").lower()
    if lift in {"high_lift", "vertical", "low_headroom"}:
        jack = next((row["id"] for row in fitted if _JACKSHAFT.search(row["name"] or "")), None)
        if jack:
            recommended = jack

    return {
        "operators": grouped,
        "accessories": acc_grouped,
        "fitted": fitted,
        "hidden_count": len(hidden),
        "door_weight": weight,
        "recommended": recommended,
        "brands": [BRAND_LABELS[b] for b in CUSTOMER_BRANDS],
    }
