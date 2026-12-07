"""Replacement-spring quotes: wire, cones, and PVC as separate BC lines.

Spring spec mode quotes the springs a customer already measured. Door mode
asks the existing Canimex calculator to pick the spring, then uses the same
part mapping. Neither mode writes a rolled-up wire line or a combined
winder/stationary set.

Item numbers come from the BC item export (``backend/data/bc_analysis/bc_items.json``).
A part is used only when that card exists, is not blocked, and its description
agrees with the wire, inside diameter, hand, and shaft bore. A missing or
blocked card is reported. Nothing is stepped up to a nearby size.
"""

from __future__ import annotations

import logging
import math
import re
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

# Open Distribution does not sell this inside diameter.
UNSOLD_COIL_ID = 1.75
SOLD_COIL_IDS = (2.0, 2.625, 3.75, 6.0)

PVC_TUBE_PN = "PK14-00003-00"
DEFAULT_CYCLES = 10000
# Same shaft rule the door quote uses: over 2,000 lb gets a 1-1/4" shaft.
HEAVY_DOOR_BORE_LB = 2000

# Wire and coil digits in SP10/SP11 numbers. Kept aligned with
# BCPartNumberMapper so a .362 x 6" RH spring is SP11-36260-02.
WIRE_SIZE_CODES = {
    0.1875: "187",
    0.192: "192",
    0.207: "207",
    0.218: "218",
    0.225: "225",
    0.234: "234",
    0.243: "243",
    0.250: "250",
    0.262: "262",
    0.273: "273",
    0.283: "283",
    0.295: "295",
    0.306: "306",
    0.312: "312",
    0.319: "319",
    0.331: "331",
    0.343: "343",
    0.362: "362",
    0.375: "375",
    0.393: "393",
    0.406: "406",
    0.421: "421",
    0.437: "437",
    0.453: "453",
    0.469: "469",
    0.500: "500",
}
COIL_SIZE_CODES = {
    2.0: "20",
    2.625: "25",
    3.75: "36",
    6.0: "60",
}

# Preference order. The first unblocked card whose description matches the
# bore (and hand, when the card is handed) is the one we sell.
#
# 6" stationary: SP12-00178-00 / SP12-00179-00 are the 1-1/4"-only cards.
# They are blocked in the item export. SP12-00176-00 / SP12-00177-00 are
# unblocked and their descriptions say 1" and 1-1/4". Those are the fallback,
# not a different inside diameter.
#
# Combined "WINDERS & STATIONARY PLUGS SET" items (SP12-002xx) are what the
# door builder sells as one line. This quote lists the winding plug and the
# stationary cone separately, so those sets are not candidates.
# Universal 6" cards SP12-00198-00 / SP12-00199-00 are not candidates either:
# a handed card exists. The short 3-3/4" stationary SP12-00174-03 is not
# the standard cone.
CONE_CANDIDATES = {
    ("winder", 2.0, 1.0): ["SP12-00182-00"],
    ("stationary", 2.0, 1.0): ["SP12-00173-00"],
    ("winder", 2.625, 1.0): ["SP12-00181-00"],
    ("stationary", 2.625, 1.0): ["SP12-00172-00"],
    ("winder", 3.75, 1.0): ["SP12-00183-00"],
    ("stationary", 3.75, 1.0): ["SP12-00174-00"],
    # The 3-3/4" stationary card says it fits 1" and 1-1/4". No 1-1/4" winder
    # card exists for that ID.
    ("stationary", 3.75, 1.25): ["SP12-00174-00"],
    ("winder", 6.0, 1.0, "LH"): ["SP12-00185-00"],
    ("winder", 6.0, 1.0, "RH"): ["SP12-00186-00"],
    ("stationary", 6.0, 1.0, "LH"): ["SP12-00176-00"],
    ("stationary", 6.0, 1.0, "RH"): ["SP12-00177-00"],
    ("winder", 6.0, 1.25, "LH"): ["SP12-00187-00"],
    ("winder", 6.0, 1.25, "RH"): ["SP12-00188-00"],
    ("stationary", 6.0, 1.25, "LH"): ["SP12-00178-00", "SP12-00176-00"],
    ("stationary", 6.0, 1.25, "RH"): ["SP12-00179-00", "SP12-00177-00"],
}

_GUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_WIRE_IN_DESCRIPTION = re.compile(
    r"\.(?P<wire>\d{3,4})\s*X\s*(?P<coil>\d+(?:\s*\d+\s*/\s*\d+)?)",
    re.IGNORECASE,
)
_INTERNAL_NOTE = re.compile(
    r"\b(cost|margin|vendor|unit cost|markup|gold-\d+)\b",
    re.IGNORECASE,
)

# Words that must never land on a BC document from this builder.
_BC_DESCRIPTION_FORBIDDEN = ("cost", "margin", "vendor", "markup")


class SpringQuoteError(Exception):
    """The request itself is unusable. Catalog gaps are per-spring errors."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def format_wire(wire: float) -> str:
    """``.362``, ``.250``, ``.1875``."""
    text = f"{float(wire):.4f}"
    whole, frac = text.split(".")
    frac = frac.rstrip("0")
    if len(frac) < 3:
        frac = frac.ljust(3, "0")
    text = f"{whole}.{frac}"
    if text.startswith("0"):
        text = text[1:]
    return text


def format_coil(coil: float) -> str:
    if abs(coil - 2.0) < 0.01:
        return "2"
    if abs(coil - 2.625) < 0.01:
        return "2-5/8"
    if abs(coil - 3.75) < 0.01:
        return "3-3/4"
    if abs(coil - 6.0) < 0.01:
        return "6"
    if abs(coil - 1.75) < 0.02:
        return "1-3/4"
    return f"{coil:g}"


def format_shaft(bore: float) -> str:
    return '1-1/4"' if abs(bore - 1.25) < 0.01 else '1"'


def spring_label(index: int, wire: float, coil: float, length: int, hand: str, qty: int, kind: str = "") -> str:
    label = f"Spring {index}: {format_wire(wire)} x {format_coil(coil)} x {length} {hand}"
    if qty > 1:
        label += f" x {qty}"
    if kind:
        label += f" ({kind})"
    return label


def parse_shaft(value: Any) -> float:
    text = str(value or "").strip().lower()
    text = text.replace("inches", "").replace("inch", "").replace('"', "").replace("″", "")
    text = text.replace(" ", "")
    if text in {"1", "1.0", "1.00", "1in", "1.000"}:
        return 1.0
    if text in {"1.25", "1.250", "1-1/4", "11/4", "1¼", "1-1/4in"}:
        return 1.25
    raise SpringQuoteError('Shaft size must be 1" or 1-1/4".')


def parse_hand(value: Any) -> str:
    text = str(value or "").strip().upper()
    if text in {"LH", "LHW", "L", "LEFT"}:
        return "LH"
    if text in {"RH", "RHW", "R", "RIGHT"}:
        return "RH"
    raise SpringQuoteError("Wind must be LH or RH.")


def parse_finish(value: Any, default: str = "oil_tempered") -> str:
    if value is None or str(value).strip() == "":
        return default
    text = str(value).strip().lower().replace("-", "_").replace(" ", "_")
    if text in {"oil", "oil_tempered", "ot", "sp11", "tempered"}:
        return "oil_tempered"
    if text in {"galvanized", "galv", "galvanised", "sp10", "zinc"}:
        return "galvanized"
    raise SpringQuoteError("Finish must be oil_tempered or galvanized.")


def parse_coil(value: Any) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        coil = float(value)
    else:
        text = str(value or "").strip().lower()
        text = text.replace('"', "").replace("″", "").replace("inch", "").replace("inches", "")
        text = text.replace(" ", "")
        aliases = {
            "2": 2.0,
            "2.0": 2.0,
            "2in": 2.0,
            "2-5/8": 2.625,
            "25/8": 2.625,
            "2.625": 2.625,
            "3-3/4": 3.75,
            "33/4": 3.75,
            "3.75": 3.75,
            "6": 6.0,
            "6.0": 6.0,
            "1-3/4": 1.75,
            "13/4": 1.75,
            "1.75": 1.75,
        }
        if text not in aliases:
            raise SpringQuoteError(
                f'Inside diameter "{value}" is not a size we quote. '
                "Use 2\", 2-5/8\", 3-3/4\", or 6\"."
            )
        coil = aliases[text]
    if abs(coil - UNSOLD_COIL_ID) < 0.02:
        raise SpringQuoteError(
            'Open Distribution does not carry 1-3/4" ID springs. '
            "That size is not quoted."
        )
    for sold in SOLD_COIL_IDS:
        if abs(coil - sold) < 0.01:
            return sold
    raise SpringQuoteError(
        f'Inside diameter {coil}" is not a size we quote. '
        "Use 2\", 2-5/8\", 3-3/4\", or 6\"."
    )


def _first(data: dict, *keys: str) -> Any:
    for key in keys:
        if key in data and data[key] not in (None, ""):
            return data[key]
    return None


def normalize_quote_ref(raw: Any) -> tuple[str, str]:
    """Return ('guid', uuid) or ('number', 'SQ-XXXXXX')."""
    value = str(raw or "").strip()
    if not value:
        raise SpringQuoteError("Quote number is required to add lines.")
    if _GUID_RE.fullmatch(value):
        return ("guid", value)
    upper = value.upper()
    if upper.startswith("SQ-"):
        return ("number", upper)
    if value.isdigit():
        return ("number", f"SQ-{int(value):06d}")
    raise SpringQuoteError(f"Invalid quote number '{raw}'.")


def _quote_customer_field(customer_ref: str) -> dict:
    ref = str(customer_ref).strip()
    if _GUID_RE.fullmatch(ref):
        return {"customerId": ref}
    return {"customerNumber": ref}


def covers_bore(display: str, bore: float) -> bool:
    """True when the BC description names this shaft bore.

    A card that says ``1" & 1-1/4"`` covers both. A card that only says
    ``1 1/4"`` does not cover 1".
    """
    text = (display or "").replace("″", '"').replace("”", '"').replace("“", '"')
    dual = re.search(r'1\s*"\s*&\s*1\s*[- ]\s*1/4', text) is not None
    one_and_quarter = re.search(r"1\s*[- ]\s*1/4|1\.25", text) is not None
    one_inch = re.search(r'(?<![\d.])1\s*"', text) is not None
    if abs(bore - 1.25) < 0.01:
        return one_and_quarter or dual
    if abs(bore - 1.0) < 0.01:
        if dual:
            return True
        return one_inch and not one_and_quarter
    return False


def hand_of(display: str) -> Optional[str]:
    """LH, RH, or None when the card is not handed."""
    upper = (display or "").upper()
    left = "LHW" in upper or re.search(r"\bLH\b", upper) is not None
    right = "RHW" in upper or re.search(r"\bRH\b", upper) is not None
    if left and not right:
        return "LH"
    if right and not left:
        return "RH"
    return None


def description_spec(display: str) -> Optional[tuple[float, float]]:
    """Wire and inside diameter parsed from a spring card, or None."""
    match = _WIRE_IN_DESCRIPTION.search(display or "")
    if not match:
        return None
    wire = float(f"0.{match.group('wire')}")
    coil_text = match.group("coil").strip()
    fraction = re.fullmatch(r"(\d+)\s*(\d+)\s*/\s*(\d+)", coil_text)
    if fraction:
        coil = int(fraction.group(1)) + int(fraction.group(2)) / int(fraction.group(3))
    else:
        try:
            coil = float(coil_text)
        except ValueError:
            return None
    return wire, coil


def _catalog_item(mapper, part_number: str) -> Optional[dict]:
    item = (mapper.bc_items or {}).get(part_number)
    if item:
        return item
    return (mapper.spring_items or {}).get(part_number)


def _exact_wire(wire: float) -> Optional[tuple[float, str]]:
    """BC wire code for this diameter. No next-size-up.

    0.001" covers Canimex rounding (0.3625 → 0.362) and does not bridge
    neighboring stocked wires. Two codes inside that window is ambiguous.
    """
    hits = [
        (size, code)
        for size, code in WIRE_SIZE_CODES.items()
        if abs(size - float(wire)) <= 0.001
    ]
    if len(hits) == 1:
        return hits[0]
    return None


def _wire_part(mapper, wire: float, coil: float, hand: str, finish: str) -> dict:
    """One wire line, or an error dict with ``error`` set."""
    if abs(coil - UNSOLD_COIL_ID) < 0.02:
        return {
            "error": 'Open Distribution does not carry 1-3/4" ID springs.',
            "code": "id_not_carried",
        }
    matched = _exact_wire(wire)
    coil_code = COIL_SIZE_CODES.get(coil)
    if matched is None or coil_code is None:
        return {
            "error": (
                f"No BC wire item for {format_wire(wire)} x {format_coil(coil)}. "
                "The size was not matched to a nearby wire."
            ),
            "code": "wire_not_in_catalog",
        }
    bc_wire, wire_code = matched
    prefix = "SP10" if finish == "galvanized" else "SP11"
    part_number = f"{prefix}-{wire_code}{coil_code}-{'01' if hand == 'LH' else '02'}"
    item = _catalog_item(mapper, part_number)
    if item is None:
        return {
            "error": f"{part_number} is not in the BC item master.",
            "code": "wire_not_in_catalog",
            "part_number": part_number,
        }
    if item.get("blocked"):
        return {
            "error": f"{part_number} is blocked in BC and was not quoted.",
            "code": "wire_blocked",
            "part_number": part_number,
        }
    display = item.get("displayName") or ""
    parsed = description_spec(display)
    if parsed is not None:
        card_wire, card_coil = parsed
        if abs(card_wire - bc_wire) > 0.002 or abs(card_coil - coil) > 0.05:
            return {
                "error": (
                    f"{part_number} description is '{display}', which does not "
                    f"match {format_wire(wire)} x {format_coil(coil)}. Not quoted."
                ),
                "code": "wire_description_mismatch",
                "part_number": part_number,
            }
    card_hand = hand_of(display)
    if card_hand and card_hand != hand:
        return {
            "error": (
                f"{part_number} is marked {card_hand} on the item card, "
                f"not {hand}. Not quoted."
            ),
            "code": "wire_hand_mismatch",
            "part_number": part_number,
        }
    return {
        "part_number": part_number,
        "description": display,
        "uom": item.get("baseUnitOfMeasureCode") or "IN",
    }


def _pick_cone(mapper, role: str, coil: float, bore: float, hand: str) -> dict:
    keys = [
        (role, coil, bore, hand),
        (role, coil, bore),
    ]
    skipped_blocked: list[str] = []
    saw_candidate = False
    for key in keys:
        for part_number in CONE_CANDIDATES.get(key, []):
            saw_candidate = True
            item = _catalog_item(mapper, part_number)
            if item is None:
                continue
            display = item.get("displayName") or ""
            if item.get("blocked"):
                skipped_blocked.append(part_number)
                continue
            if not covers_bore(display, bore):
                continue
            card_hand = hand_of(display)
            if card_hand and card_hand != hand:
                continue
            note = None
            if skipped_blocked:
                blocked = ", ".join(skipped_blocked)
                note = (
                    f"{blocked} is blocked in BC. Using {part_number}, whose "
                    f"description covers this ID, hand, and {format_shaft(bore)} bore."
                )
            return {
                "part_number": part_number,
                "description": display,
                "uom": item.get("baseUnitOfMeasureCode") or "EA",
                "handed": card_hand is not None,
                "mapping_note": note,
            }
    bore_label = format_shaft(bore)
    role_label = "winding cone" if role == "winder" else "stationary cone"
    if not saw_candidate:
        message = (
            f"No {role_label} is stocked for a {format_coil(coil)}\" ID "
            f"on a {bore_label} shaft. The {bore_label} cone was not replaced "
            "with a different bore."
        )
    elif skipped_blocked:
        message = (
            f"The {role_label} for a {format_coil(coil)}\" ID on a {bore_label} "
            f"shaft ({', '.join(skipped_blocked)}) is blocked in BC. "
            "No other card matches this bore."
        )
    else:
        message = (
            f"No {role_label} card matches a {format_coil(coil)}\" ID, "
            f"{hand}, and {bore_label} bore."
        )
    return {"error": message, "code": "cone_not_stocked", "blocked": skipped_blocked}


def _pvc_line(mapper, coil: float, length: int, qty: int) -> Optional[dict]:
    if abs(coil - 6.0) > 0.01:
        return None
    item = _catalog_item(mapper, PVC_TUBE_PN)
    if item is None:
        return {
            "error": f"{PVC_TUBE_PN} (PVC tube for 6\" springs) is not in the BC item master.",
            "code": "pvc_not_in_catalog",
        }
    if item.get("blocked"):
        return {
            "error": f"{PVC_TUBE_PN} is blocked in BC and was not quoted.",
            "code": "pvc_blocked",
        }
    uom = item.get("baseUnitOfMeasureCode")
    if uom and uom != "IN":
        return {
            "error": (
                f"{PVC_TUBE_PN} is sold by {uom}, not by the inch. "
                "The filler tube was not guessed as a 12' stick."
            ),
            "code": "pvc_uom",
        }
    return {
        "part_number": PVC_TUBE_PN,
        "description": f'PVC TUBE FOR 6" SPRING, {length}" LONG',
        "quantity": length * qty,
        "uom": "IN",
    }


def _item_line(role: str, part_number: str, description: str, quantity: int, uom: str, **extra) -> dict:
    if _INTERNAL_NOTE.search(description or ""):
        raise SpringQuoteError(f"Refusing a BC description that carries an internal note: {description}")
    line = {
        "role": role,
        "line_type": "Item",
        "part_number": part_number,
        "description": description,
        "quantity": int(quantity),
        "uom": uom,
        "unit_price": None,
        "price_source": None,
        "on_hand": None,
        "short": None,
    }
    line.update(extra)
    return line


def map_one_spring(
    mapper,
    *,
    index: int,
    wire: float,
    coil: float,
    length: int,
    hand: str,
    qty: int,
    bore: float,
    finish: str,
    kind: str = "",
    filler: bool = True,
) -> dict:
    label = spring_label(index, wire, coil, length, hand, qty, kind)
    errors = []
    notes = []
    warnings = []
    lines = [{
        "role": "header",
        "line_type": "Comment",
        "part_number": None,
        "description": label,
        "quantity": 0,
        "uom": None,
        "unit_price": None,
        "on_hand": None,
        "short": None,
    }]

    wire_hit = _wire_part(mapper, wire, coil, hand, finish)
    if wire_hit.get("error"):
        errors.append({"code": wire_hit.get("code"), "message": wire_hit["error"]})
    else:
        lines.append(_item_line(
            "wire",
            wire_hit["part_number"],
            wire_hit["description"],
            length * qty,
            wire_hit.get("uom") or "IN",
        ))

    for role in ("winder", "stationary"):
        cone = _pick_cone(mapper, role, coil, bore, hand)
        if cone.get("error"):
            errors.append({"code": cone.get("code"), "message": cone["error"]})
            continue
        if cone.get("mapping_note"):
            notes.append(cone["mapping_note"])
            warnings.append(cone["mapping_note"])
        lines.append(_item_line(
            role,
            cone["part_number"],
            cone["description"],
            qty,
            cone.get("uom") or "EA",
            handed=cone.get("handed"),
        ))

    if filler:
        pvc = _pvc_line(mapper, coil, length, qty)
        if pvc is None:
            notes.append(
                f"No PVC filler tube is stocked for a {format_coil(coil)}\" ID. "
                "None was added."
            )
        elif pvc.get("error"):
            errors.append({"code": pvc.get("code"), "message": pvc["error"]})
        else:
            lines.append(_item_line(
                "pvc",
                pvc["part_number"],
                pvc["description"],
                pvc["quantity"],
                pvc.get("uom") or "IN",
            ))

    return {
        "index": index,
        "label": label,
        "wire": wire,
        "id": coil,
        "length": length,
        "hand": hand,
        "qty": qty,
        "finish": finish,
        "kind": kind or None,
        "errors": errors,
        "notes": notes,
        "warnings": warnings,
        "lines": lines,
    }


def _positive_int(value: Any, name: str) -> int:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise SpringQuoteError(f"{name} must be a number.")
    if number <= 0 or number > 500:
        raise SpringQuoteError(f"{name} must be between 1 and 500.")
    return int(math.ceil(number))


def _normalize_spring(raw: dict, finish_default: str) -> dict:
    if not isinstance(raw, dict):
        raise SpringQuoteError("Each spring must be an object.")
    wire_raw = _first(raw, "wire", "wire_size", "wireSize")
    coil_raw = _first(raw, "id", "coil", "inside_diameter", "insideDiameter", "ID")
    length_raw = _first(raw, "length", "length_inches", "lengthInches")
    hand_raw = _first(raw, "hand", "wind", "wind_hand", "windHand")
    qty_raw = _first(raw, "qty", "quantity")
    if wire_raw is None or coil_raw is None or length_raw is None or hand_raw is None:
        raise SpringQuoteError("Each spring needs wire, id, length, and hand.")
    try:
        wire = float(wire_raw)
    except (TypeError, ValueError):
        raise SpringQuoteError(f"Wire size '{wire_raw}' is not a number.")
    if wire <= 0 or wire > 1:
        raise SpringQuoteError(f"Wire size {wire} is not a torsion-spring wire.")
    coil = parse_coil(coil_raw)
    length = _positive_int(length_raw, "Length")
    hand = parse_hand(hand_raw)
    qty = 1 if qty_raw is None else _positive_int(qty_raw, "Quantity")
    finish = parse_finish(_first(raw, "finish"), finish_default)
    kind = str(raw.get("kind") or "")
    filler = raw.get("filler", True)
    return {
        "wire": wire,
        "coil": coil,
        "length": length,
        "hand": hand,
        "qty": qty,
        "finish": finish,
        "kind": kind,
        "filler": bool(filler),
        "length_was": float(length_raw),
    }


def _springs_from_selection(selection, finish: str) -> list[dict]:
    """Turn a calculator SpringSelection into spec rows. No 1-3/4\" ID."""
    from app.services.spring_calculator_service import is_unsold_coil

    if selection is None:
        raise SpringQuoteError("No spring configuration found for this door.")

    def _reject(coil: float) -> None:
        if is_unsold_coil(coil) or abs(float(coil) - UNSOLD_COIL_ID) < 0.02:
            raise SpringQuoteError(
                'The calculator returned a 1-3/4" ID spring. '
                "Open Distribution does not carry that size, so nothing was quoted."
            )

    is_duplex = bool(getattr(selection, "is_duplex", False))
    quantity = int(selection.quantity or 0)
    positions = int(selection.duplex_pairs or 0) if is_duplex else quantity
    if positions <= 0:
        raise SpringQuoteError("The calculator did not return a spring quantity.")
    if is_duplex:
        lh = positions // 2
        rh = positions - lh
    elif quantity <= 1:
        lh, rh = 1, 0
    else:
        pair = quantity // 2
        lh, rh = pair, pair

    rows = []

    def add(wire, coil, length, hand, count, kind, filler):
        if count <= 0:
            return
        _reject(coil)
        rows.append({
            "wire": float(wire),
            "id": float(coil),
            "length": int(math.ceil(length)),
            "hand": hand,
            "qty": int(count),
            "finish": finish,
            "kind": kind,
            "filler": filler,
        })

    outer_filler = not is_duplex
    for hand, count in (("LH", lh), ("RH", rh)):
        add(
            selection.wire_diameter,
            selection.coil_diameter,
            selection.length,
            hand,
            count,
            "outer" if is_duplex else "",
            outer_filler,
        )
    if is_duplex:
        for hand, count in (("LH", lh), ("RH", rh)):
            add(
                selection.inner_wire_diameter,
                selection.inner_coil_diameter,
                selection.inner_length,
                hand,
                count,
                "inner",
                True,
            )
    return rows


def springs_from_door(door: dict, finish: str) -> tuple[list[dict], dict]:
    """Size springs with the door calculator. Default cycle life is 10,000."""
    from app.services.door_calculator_service import DrumSelection, door_calculator

    if not isinstance(door, dict):
        raise SpringQuoteError("Door specs must be an object.")
    try:
        weight = float(_first(door, "weight", "door_weight", "doorWeight"))
        width = float(_first(door, "width", "door_width", "doorWidth"))
        height = float(_first(door, "height", "door_height", "doorHeight"))
    except (TypeError, ValueError):
        raise SpringQuoteError("Door mode needs weight, width, and height in inches (weight in pounds).")
    if weight <= 0 or width <= 0 or height <= 0:
        raise SpringQuoteError("Door weight, width, and height must be greater than zero.")

    cycles_raw = _first(door, "cycles", "target_cycles", "targetCycles")
    cycles = DEFAULT_CYCLES if cycles_raw is None else int(cycles_raw)
    if cycles < DEFAULT_CYCLES:
        cycles = DEFAULT_CYCLES

    lift = str(_first(door, "lift", "lift_type", "liftType") or "standard").strip().lower()
    lift_map = {
        "standard": "standard",
        "standard_15": "standard",
        "standard_12": "standard",
        "high": "high",
        "high_lift": "high",
        "vertical": "vertical",
        "low_headroom": "low_headroom",
        "low": "low_headroom",
    }
    if lift not in lift_map:
        raise SpringQuoteError(
            "Lift must be standard, high_lift, vertical, or low_headroom."
        )
    dc_lift = lift_map[lift]
    radius = 12 if lift == "standard_12" else int(_first(door, "track_radius", "trackRadius") or 15)
    high_lift = int(_first(door, "high_lift_inches", "highLiftInches") or 0)
    effective_height = int(height) + high_lift if dc_lift == "high" else int(height)

    drum_name = _first(door, "drum", "drum_model", "drumModel")
    drums = None
    if drum_name:
        spec = door_calculator.drum_table.get(str(drum_name))
        if not spec:
            raise SpringQuoteError(f"Unknown drum '{drum_name}'.")
        cables = spec.get("cables") or [0.125]
        drums = DrumSelection(
            model=str(drum_name),
            offset=spec["offset"],
            cable_diameter=cables[0],
            cable_length=int(height) + 8,
        )
    else:
        drums = door_calculator._select_drum(
            int(height),
            weight,
            {"type": dc_lift, "radius": radius},
            effective_height=effective_height,
        )
        if drums is None:
            raise SpringQuoteError(
                "No drum in the calculator covers this door. "
                "Pass a drum model or change the lift."
            )

    spring_qty = _first(door, "spring_qty", "springQty")
    selection = door_calculator._calculate_springs(
        door_weight=weight,
        height_inches=int(height),
        width_inches=int(width),
        drums=drums,
        target_cycles=cycles,
        track_radius=radius,
        spring_qty=int(spring_qty) if spring_qty else 2,
        high_lift_inches=high_lift,
        low_headroom=(dc_lift == "low_headroom"),
    )
    rows = _springs_from_selection(selection, finish)
    sizing = {
        "weight_lb": weight,
        "width_inches": int(width),
        "height_inches": int(height),
        "lift": lift,
        "cycles": cycles,
        "drum": drums.model if drums else None,
        "turns": getattr(selection, "turns", None),
        "ippt": getattr(selection, "ippt", None),
        "estimated_cycles": getattr(selection, "estimated_cycles", None),
        "is_duplex": bool(getattr(selection, "is_duplex", False)),
        "customer_visible": False,
    }
    return rows, sizing


def _demand_key(part_number: str) -> str:
    return part_number or ""


def build_spring_quote(payload: dict, mapper=None) -> dict:
    """Map a bot or portal payload to component lines. Does not call BC."""
    if not isinstance(payload, dict):
        raise SpringQuoteError("Request body must be a JSON object.")
    if mapper is None:
        from app.services.bc_part_number_mapper import get_bc_mapper
        mapper = get_bc_mapper()

    finish_default = parse_finish(_first(payload, "finish"), "oil_tempered")
    mode = str(payload.get("mode") or "").strip().lower()
    raw_springs = payload.get("springs")
    door = payload.get("door")
    sizing = None
    if mode in {"", "spring", "spring_spec", "spec"} and raw_springs:
        mode = "spring_spec"
    elif mode in {"", "door", "door_spec"} and door and not raw_springs:
        mode = "door"
    elif mode in {"door", "door_spec"}:
        mode = "door"
    else:
        mode = "spring_spec"

    shaft_raw = _first(payload, "shaft", "shaft_size", "shaftSize", "bore")
    if mode == "door":
        raw_springs, sizing = springs_from_door(door or {}, finish_default)
        if shaft_raw is None:
            weight = float(sizing["weight_lb"])
            bore = 1.25 if weight > HEAVY_DOOR_BORE_LB else 1.0
            shaft_source = "door_weight"
        else:
            bore = parse_shaft(shaft_raw)
            shaft_source = "request"
    else:
        if not raw_springs:
            raise SpringQuoteError(
                "Spring spec mode needs springs: [{wire, id, length, hand, qty}]."
            )
        if shaft_raw is None:
            raise SpringQuoteError('Spring spec mode needs a shaft size: 1" or 1-1/4".')
        bore = parse_shaft(shaft_raw)
        shaft_source = "request"

    springs = []
    for offset, raw in enumerate(raw_springs, start=1):
        spec = raw if mode == "door" else _normalize_spring(raw, finish_default)
        # Door rows are already normalized dicts with id/coil mixed.
        if mode == "door":
            spec = _normalize_spring(spec, finish_default)
        mapped = map_one_spring(
            mapper,
            index=offset,
            wire=spec["wire"],
            coil=spec["coil"],
            length=spec["length"],
            hand=spec["hand"],
            qty=spec["qty"],
            bore=bore,
            finish=spec["finish"],
            kind=spec.get("kind") or "",
            filler=spec.get("filler", True),
        )
        if spec["length_was"] != spec["length"]:
            mapped["notes"].append(
                f"Length {spec['length_was']} was rounded up to {spec['length']} inches."
            )
        springs.append(mapped)

    warnings = []
    for spring in springs:
        for error in spring["errors"]:
            warnings.append({
                "spring": spring["index"],
                "code": error.get("code"),
                "message": error.get("message"),
            })
        for note in spring.get("warnings") or []:
            warnings.append({"spring": spring["index"], "message": note})

    committable = bool(springs) and all(not spring["errors"] for spring in springs)
    plan = {
        "ok": committable,
        "committable": committable,
        "mode": mode,
        "shaft_inches": bore,
        "shaft": format_shaft(bore),
        "shaft_source": shaft_source,
        "finish": finish_default,
        "springs": springs,
        "warnings": warnings,
        "sizing": sizing,
        "customer": None,
        "quote": None,
    }
    return apply_subtotals(plan)


def attach_customer(plan: dict, customer: Any) -> None:
    if customer is None:
        return
    plan["customer"] = {
        "id": getattr(customer, "bc_customer_id", None),
        "name": getattr(customer, "company_name", None),
        "price_group": getattr(customer, "bc_price_group", None),
    }


def lookup_customer(db, ref: str):
    """BC customer row by id, or by the customer number stored at sync time."""
    if db is None or not ref:
        return None
    from app.db.models import BCCustomer

    text = str(ref).strip()
    row = db.query(BCCustomer).filter(BCCustomer.bc_customer_id == text).first()
    if row is not None:
        return row
    # The number (for example the code staff type into BC) is inside the
    # sync blob. The configurator search already loads this table.
    try:
        rows = db.query(BCCustomer).filter(BCCustomer.customer_metadata.isnot(None)).all()
    except Exception:
        logger.warning("Customer number lookup failed", exc_info=True)
        return None
    for candidate in rows:
        meta = candidate.customer_metadata or {}
        number = str(meta.get("number") or "").strip()
        if number and number.lower() == text.lower():
            return candidate
    return None


def attach_prices(plan: dict, price_fn: Callable[[str, str, int], Any]) -> None:
    """price_fn(customer_id, part_number, qty) -> object with unit_price_cents and price_source, or None."""
    customer = plan.get("customer") or {}
    customer_id = customer.get("id")
    if not customer_id or price_fn is None:
        return
    cache: dict[tuple, Any] = {}
    for spring in plan["springs"]:
        for line in spring["lines"]:
            part_number = line.get("part_number")
            if not part_number:
                continue
            qty = int(line.get("quantity") or 1)
            key = (part_number, qty)
            if key not in cache:
                try:
                    cache[key] = price_fn(customer_id, part_number, qty)
                except Exception:
                    logger.warning("Price lookup failed for %s", part_number, exc_info=True)
                    cache[key] = None
            resolved = cache[key]
            if resolved is None:
                continue
            cents = getattr(resolved, "unit_price_cents", None)
            if cents is None and isinstance(resolved, dict):
                cents = resolved.get("unit_price_cents")
            if cents is None:
                continue
            line["unit_price"] = round(int(cents) / 100, 2)
            source = getattr(resolved, "price_source", None)
            if source is None and isinstance(resolved, dict):
                source = resolved.get("price_source")
            line["price_source"] = source
    apply_subtotals(plan)


def attach_stock(plan: dict, stock_fn: Callable[[list], dict]) -> None:
    """stock_fn(part_numbers) -> {part_number: item dict with inventory, or a number}."""
    numbers = []
    for spring in plan["springs"]:
        for line in spring["lines"]:
            if line.get("part_number"):
                numbers.append(line["part_number"])
    if not numbers or stock_fn is None:
        return
    try:
        found = stock_fn(sorted(set(numbers))) or {}
    except Exception:
        logger.warning("Stock lookup failed", exc_info=True)
        plan["warnings"].append({
            "code": "stock_unavailable",
            "message": "Stock on hand could not be read. Shortfalls were not guessed.",
        })
        return

    demand: dict[str, float] = {}
    for spring in plan["springs"]:
        for line in spring["lines"]:
            part_number = line.get("part_number")
            if part_number:
                demand[part_number] = demand.get(part_number, 0) + float(line.get("quantity") or 0)

    for spring in plan["springs"]:
        for line in spring["lines"]:
            part_number = line.get("part_number")
            if not part_number:
                continue
            raw = found.get(part_number)
            on_hand = _on_hand(raw)
            line["on_hand"] = on_hand
            line["demand"] = demand.get(part_number)
            if on_hand is None:
                line["short"] = None
            else:
                line["short"] = on_hand + 1e-6 < demand.get(part_number, 0)


def _on_hand(raw: Any) -> Optional[float]:
    if raw is None:
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    if isinstance(raw, dict):
        if "inventory" not in raw or raw.get("inventory") is None:
            return None
        try:
            return float(raw["inventory"])
        except (TypeError, ValueError):
            return None
    return None


def _extended_price(line: dict) -> Optional[float]:
    if line.get("role") == "header" or line.get("line_type") == "Comment":
        return None
    price = line.get("unit_price")
    if price is None:
        return None
    try:
        return round(float(price) * float(line.get("quantity") or 0), 2)
    except (TypeError, ValueError):
        return None


def apply_subtotals(plan: dict) -> dict:
    """Staff totals. Each spring subtotal is the sum of its component lines.

    A missing unit price leaves that spring's subtotal unset so a partial
    sum is not presented as the package price.
    """
    grand_cents = 0
    grand_ok = bool(plan.get("springs"))
    for spring in plan.get("springs") or []:
        cents = 0
        complete = False
        missing = False
        for line in spring.get("lines") or []:
            if line.get("role") == "header":
                line["extended_price"] = None
                continue
            complete = True
            extended = _extended_price(line)
            line["extended_price"] = extended
            if extended is None:
                missing = True
            else:
                cents += int(round(extended * 100))
        if complete and not missing:
            spring["subtotal"] = round(cents / 100, 2)
            grand_cents += cents
        else:
            spring["subtotal"] = None
            grand_ok = False
    plan["grand_total"] = round(grand_cents / 100, 2) if grand_ok else None
    return plan


def bc_document_lines(plan: dict) -> list[dict]:
    """Lines safe to send to BC. No costs, vendors, or mapping notes.

    The spring header is marked the same way a door header is: Output on
    that comment subtotals the item lines under it and hides their prices
    on the printed quote. Component item lines stay on the document with
    their part numbers, and they do not get Output.
    """
    from app.services.quote_line_layout import line_needs_output

    if not plan.get("committable"):
        raise SpringQuoteError("This spring quote has unmapped parts and was not sent to BC.")
    lines = []
    for spring in plan["springs"]:
        for line in spring["lines"]:
            description = line["description"]
            lowered = description.lower()
            for word in _BC_DESCRIPTION_FORBIDDEN:
                if word in lowered:
                    raise SpringQuoteError("A quote line description contained an internal note.")
            if line["line_type"] == "Comment":
                probe = {
                    "lineType": "Comment",
                    "description": description,
                    "is_door_desc": True,
                }
                lines.append({
                    "lineType": "Comment",
                    "description": description,
                    "output": line_needs_output(probe, layout_v2=False),
                })
            else:
                probe = {
                    "lineType": "Item",
                    "part_number": line["part_number"],
                    "description": description,
                    "category": "spring",
                }
                lines.append({
                    "lineType": "Item",
                    "lineObjectNumber": line["part_number"],
                    "description": description,
                    "quantity": line["quantity"],
                    "output": line_needs_output(probe, layout_v2=False),
                })
    return lines


def commit_spring_quote(plan: dict, client, customer_ref: str, quote_ref: Optional[str] = None) -> dict:
    """Create a sales quote or append lines. ``client`` is a BC client or a fake.

    Output is set only on the spring header, the same check the door builder
    sets on a door description. BC then prints one package price for the
    lines under that header and leaves the component prices off the customer
    document. The part-numbered item lines are still on the quote.
    """
    document_lines = bc_document_lines(plan)
    created = False
    if quote_ref:
        kind, value = normalize_quote_ref(quote_ref)
        if kind == "guid":
            existing = client.get_sales_quote(value)
        else:
            existing = client.get_sales_quote_by_number(value)
        if not existing:
            raise SpringQuoteError(f"Quote {value} was not found. No new quote was created.")
        quote_id = existing.get("id") or value
        quote_number = existing.get("number") or value
    else:
        if not customer_ref:
            raise SpringQuoteError("A BC customer is required to create a quote.")
        created_quote = client.create_sales_quote(_quote_customer_field(customer_ref))
        quote_id = created_quote.get("id")
        quote_number = created_quote.get("number")
        created = True
        if not quote_id:
            raise SpringQuoteError("BC did not return a quote id.")

    added = 0
    for document in document_lines:
        output = document.pop("output", False)
        posted = client.add_quote_line(quote_id, document)
        added += 1
        sequence = posted.get("sequence") if isinstance(posted, dict) else None
        if output and sequence and quote_number and hasattr(client, "set_quote_line_output"):
            client.set_quote_line_output(quote_number, sequence, True)
        elif output:
            plan.setdefault("warnings", []).append({
                "code": "output_flag",
                "message": (
                    f"Line {added} on {quote_number or quote_id} has no sequence, "
                    "so its print flag was not set."
                ),
            })
        _copy_posted_price(plan, added, posted)

    apply_subtotals(plan)
    return {
        "bc_quote_id": quote_id,
        "bc_quote_number": quote_number,
        "lines_added": added,
        "created": created,
    }


def _copy_posted_price(plan: dict, added_index: int, posted: Any) -> None:
    if not isinstance(posted, dict) or posted.get("unitPrice") in (None, ""):
        return
    cursor = 0
    for spring in plan["springs"]:
        for line in spring["lines"]:
            cursor += 1
            if cursor != added_index:
                continue
            if line["line_type"] != "Item":
                return
            try:
                line["unit_price"] = round(float(posted["unitPrice"]), 2)
                line["price_source"] = line.get("price_source") or "bc_quote"
            except (TypeError, ValueError):
                return
            return


def customer_ref_for_commit(plan: dict, requested: Optional[str]) -> str:
    """Prefer the synced customer id so the quote is priced on their group."""
    customer = plan.get("customer") or {}
    if customer.get("id"):
        return customer["id"]
    return str(requested or "").strip()


def live_price_fn(db):
    """Same SalesPriceLists order the door builder preview uses."""
    from app.services.external_pricing_service import resolve_price

    def _price(customer_id: str, part_number: str, qty: int):
        return resolve_price(db, customer_id, part_number, qty)

    return _price


def run_spring_quote(
    payload: dict,
    *,
    db=None,
    bc=None,
    price_fn: Optional[Callable] = None,
    stock_fn: Optional[Callable] = None,
) -> dict:
    """Map parts, optionally price and stock them, optionally write the quote.

    ``bc`` is only used when the caller asks to create or extend a quote,
    or when no ``stock_fn`` was passed and a client is available. Tests pass
    fakes. This function does not construct the production BC client.
    """
    plan = build_spring_quote(payload)
    requested = _first(payload, "customer", "customer_number", "customer_id", "customerId")
    if requested:
        requested = str(requested).strip()
    if db is not None and requested:
        attach_customer(plan, lookup_customer(db, requested))

    if price_fn is None and db is not None and (plan.get("customer") or {}).get("id"):
        price_fn = live_price_fn(db)
    if price_fn is not None:
        attach_prices(plan, price_fn)

    if stock_fn is None and bc is not None and hasattr(bc, "get_items_by_numbers"):
        def stock_fn(part_numbers, _client=bc):
            errors: list = []
            found = _client.get_items_by_numbers(part_numbers, errors=errors)
            if errors and len(found or {}) < len(set(part_numbers)):
                # A failed batch must not look like zero stock.
                raise RuntimeError(errors[0])
            return found
    if stock_fn is not None:
        attach_stock(plan, stock_fn)

    short = []
    for spring in plan["springs"]:
        for line in spring["lines"]:
            if line.get("short"):
                short.append(
                    f"{line['part_number']} needs {line.get('demand')} and "
                    f"{line.get('on_hand')} are on hand."
                )
    if short:
        plan["warnings"].append({
            "code": "stock_short",
            "message": "Short on hand: " + " ".join(short),
        })

    do_commit = bool(
        payload.get("commit") or payload.get("create_quote") or payload.get("createQuote")
    )
    if not do_commit:
        return plan
    if not plan["committable"]:
        raise SpringQuoteError(
            "The spring quote was not sent to BC because a part could not be mapped."
        )
    quote_ref = _first(
        payload, "quote_number", "quoteNumber", "bc_quote_number", "bcQuoteNumber",
    )
    customer_ref = customer_ref_for_commit(plan, requested)
    if not quote_ref and not customer_ref:
        raise SpringQuoteError("A BC customer is required to create a quote.")
    if bc is None:
        raise SpringQuoteError("No Business Central client is available.")
    plan["quote"] = commit_spring_quote(
        plan, bc, customer_ref, str(quote_ref).strip() if quote_ref else None,
    )
    return plan
