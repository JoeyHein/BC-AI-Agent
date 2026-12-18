"""Size commercial door operators from the published LiftMaster and Nice/Micanan charts.

The seed file is the published table. An AppSettings document, when present,
replaces it so an admin edit survives a restart. Missing chart cells stay
unpublished: an operator with no weight and no area for the door class is
not offered. There is no house horsepower minimum.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException

logger = logging.getLogger(__name__)

_SEED_PATH = os.path.normpath(os.path.join(
    os.path.dirname(__file__), "..", "..", "data", "operator_sizing.json"
))

SETTINGS_KEY = "operator_sizing"

SIZED_BRANDS = {"LiftMaster", "Micanan", "Nice"}

# Same capacity: prefer the mount the opening actually uses. This does not
# drop the other mount. It only breaks a tie.
_MOUNT_RANK = {
    "standard": {"trolley": 0, "jackshaft": 1, "hoist": 2},
    "low_headroom": {"trolley": 0, "jackshaft": 1, "hoist": 2},
    "high_lift": {"hoist": 0, "jackshaft": 1, "trolley": 2},
    "vertical": {"hoist": 0, "jackshaft": 1, "trolley": 2},
}
_DUTY_RANK = {
    "limited": 0,
    "standard": 1,
    "medium": 2,
    "commercial": 3,
    "extended": 4,
    "industrial": 5,
}

_INSULATED_SERIES = {
    "TX380": 24,
    "TX450": 24,
    "TX500": 24,
    "TX760": 24,
    "TX450-20": 20,
    "TX500-20": 20,
    "KANATA": 26,
    "CRAFT": 26,
}
_ALUMINUM_SERIES = {"AL976", "SWD", "AL-SWD", "ALSWD", "PANORAMA", "SOLALITE"}

_VOLTAGE_RE = re.compile(
    r"(\d{3})(?:\s*/\s*(\d{3}))?(?:\s*/\s*(\d{3}))?\s*V",
    re.IGNORECASE,
)


def _load_seed() -> Dict[str, Any]:
    with open(_SEED_PATH, encoding="utf-8") as handle:
        return json.load(handle)


def load_document(db=None) -> Dict[str, Any]:
    """Seed, or the admin override stored in AppSettings."""
    if db is not None:
        try:
            from app.db.models import AppSettings
            row = db.query(AppSettings).filter(
                AppSettings.setting_key == SETTINGS_KEY
            ).first()
            if row and isinstance(row.setting_value, dict) and row.setting_value.get("operators"):
                return copy.deepcopy(row.setting_value)
        except Exception:
            logger.warning("Operator sizing settings could not be read", exc_info=True)
    return _load_seed()


def save_document(db, document: Dict[str, Any]) -> Dict[str, Any]:
    from datetime import datetime
    from app.db.models import AppSettings

    _validate_document(document)
    stored = copy.deepcopy(document)
    row = db.query(AppSettings).filter(AppSettings.setting_key == SETTINGS_KEY).first()
    if row:
        row.setting_value = stored
        row.updated_at = datetime.utcnow()
        row.description = "Commercial operator sizing charts and settings"
    else:
        db.add(AppSettings(
            setting_key=SETTINGS_KEY,
            setting_value=stored,
            description="Commercial operator sizing charts and settings",
            updated_at=datetime.utcnow(),
        ))
    db.commit()
    return stored


def reset_document(db) -> None:
    from app.db.models import AppSettings
    row = db.query(AppSettings).filter(AppSettings.setting_key == SETTINGS_KEY).first()
    if row:
        db.delete(row)
        db.commit()


def _validate_document(document: Dict[str, Any]) -> None:
    settings = document.get("settings") or {}
    enforcement = settings.get("enforcement", "warn")
    if enforcement not in ("warn", "block"):
        raise HTTPException(status_code=400, detail="enforcement must be warn or block")
    cycles = settings.get("default_cycles_per_day")
    margin = settings.get("weight_margin_pct")
    if cycles is None or float(cycles) < 0:
        raise HTTPException(status_code=400, detail="default_cycles_per_day must be zero or more")
    if margin is None or float(margin) < 0:
        raise HTTPException(status_code=400, detail="weight_margin_pct must be zero or more")
    seen = set()
    for row in document.get("operators") or []:
        if not row.get("id") or not row.get("brand") or not row.get("model"):
            raise HTTPException(status_code=400, detail="Each operator needs an id, brand, and model")
        if not row.get("source_url"):
            raise HTTPException(status_code=400, detail=f"{row.get('id')} needs a source URL")
        if row["id"] in seen:
            raise HTTPException(status_code=400, detail=f"Duplicate operator id {row['id']}")
        seen.add(row["id"])


def _door_value(door: Any, *names):
    if isinstance(door, dict):
        for name in names:
            if name in door and door[name] not in (None, ""):
                return door[name]
        return None
    for name in names:
        if hasattr(door, name):
            value = getattr(door, name)
            if value not in (None, ""):
                return value
    return None


def _series_key(series: Optional[str]) -> str:
    return (series or "").upper().replace(" ", "-").replace("_", "-")


def door_class_for(series: Optional[str], door_type: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """Return (class key, note). A missing class means the area chart has no column."""
    key = _series_key(series)
    if key in _ALUMINUM_SERIES or (door_type or "") == "aluminium":
        return "aluminum", None
    if key in _INSULATED_SERIES:
        gauge = _INSULATED_SERIES[key]
        if gauge == 26:
            return "insulated_steel_26", (
                "26-gauge insulated steel is not a column on the LiftMaster or Micanan charts. "
                "Area-rated operators are not offered. TODO: a published 26-gauge cell."
            )
        return f"insulated_steel_{gauge}", None
    if key:
        return None, f"No operator-chart column is mapped for series {key}."
    if (door_type or "") == "commercial":
        return "insulated_steel_24", None
    return None, "Door construction is not on the operator charts."


def _lift_key(raw: Optional[str]) -> str:
    text = (raw or "standard").lower()
    if "vertical" in text:
        return "vertical"
    if "high" in text:
        return "high_lift"
    if "low" in text or text.startswith("lhr"):
        return "low_headroom"
    return "standard"


def _parse_voltages(text: str) -> List[str]:
    found = []
    for match in _VOLTAGE_RE.finditer(text or ""):
        for group in match.groups():
            if group:
                found.append(group)
    # 110V catalog wording is the same supply as 115V.
    return ["115" if item == "110" else item for item in found]


def resolve_door_weight(door: Any) -> Tuple[Optional[float], str]:
    """Measured doorWeight wins. Otherwise use DOOR_MODEL_WEIGHTS via the calculator."""
    measured = _door_value(door, "doorWeight", "door_weight")
    if measured is not None:
        try:
            return float(measured), "measured"
        except (TypeError, ValueError):
            return None, "measured"
    series = _door_value(door, "doorSeries", "door_series", "doorModel")
    width = _door_value(door, "doorWidth", "width_inches", "widthInches")
    height = _door_value(door, "doorHeight", "height_inches", "heightInches")
    if not series or not width or not height:
        return None, "missing"
    try:
        from app.services.door_calculator_service import door_calculator
        lift = _lift_key(_door_value(door, "liftType", "lift_type"))
        calc_lift = {
            "high_lift": "high_lift",
            "vertical": "vertical",
            "low_headroom": "lhr_front",
        }.get(lift, "standard_15")
        door_type = _door_value(door, "doorType", "door_type") or "commercial"
        result = door_calculator.calculate_door(
            str(series),
            int(width),
            int(height),
            lift_type=calc_lift,
            door_type=door_type if door_type != "aluminium" else "commercial",
            high_lift_inches=_door_value(door, "highLiftInches", "high_lift_inches") or 0,
        )
        weight = float(result.weight.total_weight or 0)
        if weight <= 0:
            return None, "chart"
        return weight, "chart"
    except Exception:
        logger.warning("Operator sizing could not calculate door weight", exc_info=True)
        return None, "chart"


def _area_limit(row: Dict[str, Any], door_class: Optional[str], document: Dict[str, Any]) -> Optional[float]:
    table = row.get("area_by_class") or None
    if not table or not door_class:
        return None
    if door_class in table and table[door_class] is not None:
        return float(table[door_class])
    alias = (document.get("area_aliases") or {}).get(door_class)
    if alias and table.get(alias) is not None:
        return float(table[alias])
    return None


def _capacity_sort(row: Dict[str, Any], door_class: Optional[str], document: Dict[str, Any]) -> float:
    area = _area_limit(row, door_class, document)
    if area is not None:
        return area
    if row.get("max_weight_lb"):
        return float(row["max_weight_lb"])
    return 10_000_000.0


def evaluate_row(
    row: Dict[str, Any],
    *,
    door_class: Optional[str],
    class_note: Optional[str],
    lift: str,
    width_ft: float,
    height_ft: float,
    sizing_weight: Optional[float],
    weight_lb: Optional[float],
    cycles_per_day: float,
    cycles_per_hour: Optional[float],
    voltage: Optional[str],
    part_voltages: Optional[List[str]],
    document: Dict[str, Any],
    weight_margin_pct: float,
) -> Dict[str, Any]:
    reasons: List[str] = []
    failed: List[str] = []
    assumed = bool((row.get("assumed") or {}).get("cycles_per_day")) and row.get("cycles_per_day") is not None

    if row.get("todo") and row.get("max_weight_lb") is None and not row.get("area_by_class"):
        failed.append("Published capacity is missing (marked TODO). It is not offered.")

    lift_types = row.get("lift_types")
    if lift_types:
        if lift not in lift_types:
            allowed = ", ".join(lift_types)
            failed.append(f"Chart allows {allowed}, not {lift.replace('_', ' ')}.")
        else:
            reasons.append(f"Lift {lift.replace('_', ' ')} is allowed.")

    if row.get("max_height_ft") is not None and height_ft > float(row["max_height_ft"]):
        failed.append(
            f"Door is {height_ft:.0f} ft high and this model stops at {row['max_height_ft']:g} ft."
        )
    if row.get("max_width_ft") is not None and width_ft > float(row["max_width_ft"]):
        failed.append(
            f"Door is {width_ft:.0f} ft wide and this model stops at {row['max_width_ft']:g} ft."
        )

    over_20 = (
        door_class and door_class.startswith("insulated")
        and width_ft > 20 and height_ft > 20
        and row.get("brand") in ("Micanan", "Nice")
    )
    if over_20:
        failed.append("Insulated doors over 20 ft by 20 ft: consult Devanco.")

    has_weight_rating = row.get("max_weight_lb") is not None
    area_cap = _area_limit(row, door_class, document)
    has_area_table = bool(row.get("area_by_class"))

    if has_weight_rating:
        if sizing_weight is None:
            failed.append("Door weight is unknown, so a weight-rated operator cannot be checked.")
        elif sizing_weight > float(row["max_weight_lb"]):
            failed.append(
                f"Needs {sizing_weight:.0f} lb after the {weight_margin_pct:g}% margin "
                f"and this model is rated {row['max_weight_lb']:g} lb."
            )
        else:
            base = f"{weight_lb:.0f} lb" if weight_lb is not None else "the door"
            reasons.append(
                f"Rated {row['max_weight_lb']:g} lb, which covers {base} "
                f"plus {weight_margin_pct:g}% ({sizing_weight:.0f} lb)."
            )

    if has_area_table and not over_20:
        if door_class is None or (class_note and area_cap is None):
            failed.append(class_note or "This door has no column on the area chart.")
        elif area_cap is None:
            failed.append(
                f"No published square-foot cell for {door_class.replace('_', ' ')}."
            )
        else:
            area = width_ft * height_ft
            if area > area_cap:
                failed.append(
                    f"Door is {area:.0f} sq ft and the chart allows {area_cap:g} sq ft "
                    f"for this door."
                )
            else:
                reasons.append(f"Chart allows {area_cap:g} sq ft and the door is {area:.0f} sq ft.")

    if not has_weight_rating and not has_area_table and not failed:
        failed.append("No published weight or area rating.")

    day_cap = row.get("cycles_per_day")
    if day_cap is not None and cycles_per_day > float(day_cap):
        assumed_text = " (assumed rating)" if assumed else ""
        failed.append(
            f"Asked for {cycles_per_day:g} openings a day and the rating is "
            f"{float(day_cap):g}/day{assumed_text}."
        )
    elif day_cap is not None:
        assumed_text = " Assumed rating." if assumed else ""
        reasons.append(f"Duty covers {cycles_per_day:g} openings a day.{assumed_text}")

    hour_cap = row.get("cycles_per_hour")
    if cycles_per_hour is not None and hour_cap is not None and cycles_per_hour > float(hour_cap):
        failed.append(
            f"Asked for {cycles_per_hour:g} cycles an hour and the rating is {float(hour_cap):g}/hour."
        )

    volts = part_voltages or []
    if voltage and volts and voltage not in volts:
        failed.append(f"Supply is {voltage}V and this unit is {'/'.join(volts)}V.")
    elif voltage and volts:
        reasons.append(f"Voltage {voltage}V matches.")

    eligible = not failed
    if eligible:
        capacity = [item for item in reasons if "sq ft" in item or " lb" in item]
        text = (capacity or reasons or ["Meets the published chart."])[0]
    else:
        text = failed[0]
    return {
        "id": row.get("id"),
        "brand": row.get("brand"),
        "family": row.get("family"),
        "model": row.get("model"),
        "hp": row.get("hp"),
        "hp_label": row.get("hp_label"),
        "operator_type": row.get("operator_type"),
        "duty": row.get("duty"),
        "eligible": eligible,
        "recommended": False,
        "reason": text,
        "failures": failed,
        "assumed": assumed,
        "part_numbers": list(row.get("bc_part_numbers") or []),
        "source_url": row.get("source_url"),
        "todo": list(row.get("todo") or []),
    }


def _recommend(results: List[Dict[str, Any]], rows_by_id: Dict[str, Dict[str, Any]], lift: str, door_class, document) -> Optional[Dict[str, Any]]:
    eligible = [item for item in results if item["eligible"]]
    if not eligible:
        return None
    mount = _MOUNT_RANK.get(lift, _MOUNT_RANK["standard"])

    def sort_key(item: Dict[str, Any]):
        row = rows_by_id[item["id"]]
        hp = row.get("hp")
        # A printed horsepower is comparable with other printed horsepowers.
        # MAXUM rows print pounds instead, so they sort among themselves by
        # weight class and only win when no horsepower-rated row qualifies.
        return (
            0 if hp is not None else 1,
            float(hp) if hp is not None else 0.0,
            _capacity_sort(row, door_class, document),
            _DUTY_RANK.get(row.get("duty") or "", 9),
            mount.get(row.get("operator_type") or "", 9),
            item.get("model") or "",
        )

    best = sorted(eligible, key=sort_key)[0]
    best["recommended"] = True
    label = best.get("hp_label")
    hp_text = f"{label} HP " if label else ""
    duty = best.get("duty") or ""
    duty_text = f"{duty} " if duty else ""
    mount_name = (best.get("operator_type") or "operator").replace("_", " ")
    best_reason = (
        f"{best['model']} {hp_text}{duty_text}{mount_name} is the smallest published match. "
        f"{best['reason']}"
    ).strip()
    return {
        "id": best["id"],
        "brand": best["brand"],
        "family": best["family"],
        "model": best["model"],
        "hp": best["hp"],
        "hp_label": best.get("hp_label"),
        "operator_type": best.get("operator_type"),
        "reason": best_reason,
        "part_numbers": best.get("part_numbers") or [],
        "assumed": best.get("assumed"),
    }


def size_door(door: Any, db=None, *, openings_per_day: Optional[float] = None,
              cycles_per_hour: Optional[float] = None, voltage: Optional[str] = None) -> Dict[str, Any]:
    document = load_document(db)
    settings = document.get("settings") or {}
    margin = float(settings.get("weight_margin_pct", 10))
    if openings_per_day is None:
        openings_per_day = _door_value(door, "openingsPerDay", "openings_per_day")
    if openings_per_day is None:
        openings_per_day = float(settings.get("default_cycles_per_day", 40))
    else:
        openings_per_day = float(openings_per_day)
    if cycles_per_hour is None:
        raw_hour = _door_value(door, "cyclesPerHour", "cycles_per_hour")
        cycles_per_hour = float(raw_hour) if raw_hour is not None else None
    if voltage is None:
        voltage = _door_value(door, "operatorVoltage", "voltage")
    if voltage is not None:
        voltage = str(voltage).replace("V", "").strip()
        if voltage == "110":
            voltage = "115"

    series = _door_value(door, "doorSeries", "door_series", "doorModel")
    door_type = _door_value(door, "doorType", "door_type")
    door_class, class_note = door_class_for(series, door_type)
    width_in = float(_door_value(door, "doorWidth", "width_inches", "widthInches") or 0)
    height_in = float(_door_value(door, "doorHeight", "height_inches", "heightInches") or 0)
    width_ft = width_in / 12.0
    height_ft = height_in / 12.0
    lift = _lift_key(_door_value(door, "liftType", "lift_type"))
    weight_lb, weight_source = resolve_door_weight(door)
    sizing_weight = None if weight_lb is None else weight_lb * (1 + margin / 100.0)

    rows = document.get("operators") or []
    rows_by_id = {row["id"]: row for row in rows}
    by_brand: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        result = evaluate_row(
            row,
            door_class=door_class,
            class_note=class_note,
            lift=lift,
            width_ft=width_ft,
            height_ft=height_ft,
            sizing_weight=sizing_weight,
            weight_lb=weight_lb,
            cycles_per_day=openings_per_day,
            cycles_per_hour=cycles_per_hour,
            voltage=voltage,
            part_voltages=None,
            document=document,
            weight_margin_pct=margin,
        )
        by_brand.setdefault(row.get("brand") or "Other", []).append(result)

    brands = {}
    for brand, results in by_brand.items():
        recommended = _recommend(results, rows_by_id, lift, door_class, document)
        brands[brand] = {"recommended": recommended, "results": results}

    parts = _catalog_parts(
        brands, rows_by_id, document, door_class, class_note, lift, width_ft, height_ft,
        sizing_weight, weight_lb, openings_per_day, cycles_per_hour, voltage, margin,
    )
    return {
        "applies": True,
        "settings": {
            "default_cycles_per_day": settings.get("default_cycles_per_day", 40),
            "weight_margin_pct": margin,
            "enforcement": settings.get("enforcement", "warn"),
            "openings_per_day": openings_per_day,
        },
        "door": {
            "series": series,
            "door_type": door_type,
            "door_class": door_class,
            "class_note": class_note,
            "width_ft": round(width_ft, 2),
            "height_ft": round(height_ft, 2),
            "area_sqft": round(width_ft * height_ft, 1),
            "lift": lift,
            "weight_lb": None if weight_lb is None else round(weight_lb, 1),
            "sizing_weight_lb": None if sizing_weight is None else round(sizing_weight, 1),
            "weight_source": weight_source,
            "voltage": voltage,
        },
        "brands": brands,
        "parts": parts,
    }


def _catalog_parts(brands, rows_by_id, document, door_class, class_note, lift, width_ft, height_ft,
                   sizing_weight, weight_lb, openings_per_day, cycles_per_hour, voltage, margin) -> Dict[str, Any]:
    from app.services.operator_service import _load_catalog
    catalog = _load_catalog()
    part_to_row = {}
    for row in rows_by_id.values():
        for part in row.get("bc_part_numbers") or []:
            part_to_row[part] = row

    recommended_ids = {
        block["recommended"]["id"]
        for block in brands.values()
        if block.get("recommended")
    }
    parts: Dict[str, Any] = {}
    for item in catalog:
        if item.get("type") != "Commercial" or not item.get("include"):
            continue
        brand = item.get("brand")
        if brand not in SIZED_BRANDS:
            continue
        row = part_to_row.get(item["partNumber"])
        if row is None:
            parts[item["partNumber"]] = {
                "eligible": False,
                "unsized": False,
                "recommended": False,
                "reason": "No published sizing row for this part.",
                "brand": brand,
            }
            continue
        part_volts = _parse_voltages(item.get("displayName") or "")
        result = evaluate_row(
            row,
            door_class=door_class,
            class_note=class_note,
            lift=lift,
            width_ft=width_ft,
            height_ft=height_ft,
            sizing_weight=sizing_weight,
            weight_lb=weight_lb,
            cycles_per_day=openings_per_day,
            cycles_per_hour=cycles_per_hour,
            voltage=voltage,
            part_voltages=part_volts,
            document=document,
            weight_margin_pct=margin,
        )
        recommended = result["eligible"] and row["id"] in recommended_ids
        # When several catalog units share the recommended chart row, tag the
        # one that matches the requested voltage, otherwise the first 115V unit.
        parts[item["partNumber"]] = {
            "eligible": result["eligible"],
            "unsized": False,
            "recommended": False,
            "reason": result["reason"],
            "brand": brand,
            "model": row.get("model"),
            "row_id": row["id"],
            "voltages": part_volts,
            "_candidate": recommended,
        }
    _pick_recommended_part(parts, voltage)
    return parts


def _pick_recommended_part(parts: Dict[str, Any], voltage: Optional[str]) -> None:
    candidates = [pn for pn, info in parts.items() if info.pop("_candidate", False)]
    if not candidates:
        return
    def rank(pn: str):
        volts = parts[pn].get("voltages") or []
        if voltage and voltage in volts:
            return (0, pn)
        if not voltage and (not volts or "115" in volts):
            return (1, pn)
        return (2, pn)
    chosen = sorted(candidates, key=rank)[0]
    parts[chosen]["recommended"] = True


def enforce_operator_sizing(doors: List[Any], db=None, override: bool = False) -> List[Dict[str, Any]]:
    """Warn, or refuse the quote, when a sized operator does not fit.

    Default enforcement is warn. A staff override keeps the quote and marks
    each warning overridden. Brands with no chart are ignored.
    """
    if not doors:
        return []
    document = load_document(db)
    enforcement = (document.get("settings") or {}).get("enforcement", "warn")
    warnings: List[Dict[str, Any]] = []
    for index, door in enumerate(doors):
        part = _door_value(door, "operator")
        if not part or part == "NONE":
            continue
        sized = size_door(door, db)
        info = (sized.get("parts") or {}).get(part)
        if info is None or info.get("unsized"):
            continue
        if info.get("eligible"):
            continue
        door_override = bool(_door_value(door, "operatorSizingOverride", "operator_sizing_override"))
        warnings.append({
            "door_index": index,
            "part_number": part,
            "reason": info.get("reason"),
            "model": info.get("model"),
            "enforcement": enforcement,
            "overridden": bool(override or door_override),
        })
    blocking = [item for item in warnings if not item["overridden"]]
    if enforcement == "block" and blocking and not override:
        raise HTTPException(
            status_code=422,
            detail={
                "message": "An operator on this quote is outside the published sizing chart.",
                "operator_sizing_warnings": blocking,
            },
        )
    return warnings
