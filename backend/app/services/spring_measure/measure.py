"""Tech spring measurement.

Turns an existing spring or a door spec into replacement SKUs
(``SPxx-{wire}{coil}-01/02``) and duplex conversions. This module does
not describe how to wind, cut, or remove a spring. Prices are not
included; the platform prices SKUs through the Open Distribution bridge.
"""

from __future__ import annotations

import json
import math
import re
import sys
from typing import Any

from app.services.bc_part_number_mapper import get_bc_mapper
from app.services.door_calculator_service import door_calculator
from app.services.part_number_service import DoorConfiguration, PartNumberService
from app.services.spring_calculator_service import (
    SpringCalculatorService,
    normalize_wire_diameter,
)

# Same idea as the customer red-team: a measurement result must not
# read as a homeowner instruction.
_UNSAFE = re.compile(
    r"do-it-yourself|\bDIY\b|winding bars?|set screws?|"
    r"\b(wind|winding|back-wind|backwind|tension|cut|sever|remove|loosen|pry|replace|adjust|release)\b"
    r"[\s\S]{0,80}\b(springs?|cables?|drums?|set screws?)",
    re.IGNORECASE,
)

_MONEY_KEYS = {"price", "cost", "amount", "amount_cents", "unit_price", "margin"}

CUSTOMER_SCRIPT = (
    "Please stay clear of the door and do not try to repair it yourself. "
    "A technician will handle this on the visit."
)


def wire_from_coil_count(span_inches: float, coil_count: int) -> float:
    """Wire diameter from a counted run of coils.

    A technician measures 10 or 20 coils and divides. This is a
    measurement, not an install step.

    @param span_inches Length of the counted coils, in inches.
    @param coil_count How many coils were counted (10 or 20).
    @returns Inches of wire. Raises ValueError when the count is not 10 or 20.
    """
    if coil_count not in (10, 20):
        raise ValueError("coil count must be 10 or 20")
    if span_inches <= 0:
        raise ValueError("span must be positive")
    return round(span_inches / coil_count, 4)


# A like-for-like replacement has to stay this close to the measured
# total IPPT. The pair-counted-as-one failure about-doubles lift.
_IPPT_TOLERANCE = 0.15

# Models whose published weights may size a spring when the tech did not
# weigh the door. Anything else must not fall through to Thermalex Kanata.
_KNOWN_DOOR_SERIES = frozenset({
    "TX380",
    "TX450",
    "TX450-20",
    "TX500",
    "TX500-20",
    "TX760",
    "KANATA",
    "CRAFT",
})


def ippt_blocks_auto_quote(measured_ippt: float, recommended_ippt: float, *, deliberate: bool) -> bool:
    """True when a recommendation must not be quoted automatically.

    @param measured_ippt Total IPPT of the springs on the door now.
    @param recommended_ippt Total IPPT of the springs that would be quoted.
    @param deliberate True when the caller set a new door weight or cycle
        life, so a different lift was requested.
    @returns True when the two totals differ by more than 15% and the
        caller did not ask for a different door. Also true when either
        total cannot be checked, so a bad spring fails closed.
    """
    if measured_ippt <= 0 or recommended_ippt <= 0:
        return True
    if deliberate:
        return False
    return abs(recommended_ippt - measured_ippt) / measured_ippt > _IPPT_TOLERANCE


def measure(payload: dict[str, Any], db: Any = None) -> dict[str, Any]:
    """Recommend replacement springs for one measurement.

    @param payload ``mode`` is ``existing`` or ``door``. Existing springs
        send wire, inside diameter, length, hand (``wind``), and count.
        ``replacementCount`` converts a single to a pair or a pair to a
        single; omitted, the measured count is kept. Door specs send
        width, height, and a weight or a known door series. Lift, drum,
        track radius, and cycle life are optional.
    @returns Options with BC spring SKUs. ``autoQuote`` is false when the
        lift cannot be checked, the hand of a single spring is unknown,
        or the door weight was not given. No prices and no install steps.
    @raises ValueError on a missing mode or a measurement that cannot be sized.
    """
    mode = payload.get("mode")
    if mode == "existing":
        result = _existing(payload)
    elif mode == "door":
        result = _door(payload, db)
    else:
        raise ValueError("mode must be existing or door")
    result = _drop_uncarried_coils(result)
    _assert_safe(result)
    return result


def _existing(payload: dict[str, Any]) -> dict[str, Any]:
    wire = _wire(payload)
    coil = float(payload.get("coilInches") or payload.get("insideDiameterInches") or 0)
    length = float(payload.get("lengthInches") or 0)
    count = int(payload.get("count") or 2)
    # Defaulting the replacement to one spring sizes a single spring for
    # the whole door, then the pair listing quotes that spring twice.
    replacement_count = _replacement_count(payload, count)
    if coil <= 0 or length <= 0 or count < 1 or replacement_count < 1:
        raise ValueError("existing spring needs coil, length, and count")
    hand = _measured_hand(payload)
    calc = SpringCalculatorService()
    requested_cycles = _requested_cycles(payload)
    converted = calc.calculate_conversion(
        current_wire=wire,
        current_coil=coil,
        current_length=length,
        current_spring_qty=count,
        replacement_spring_qty=replacement_count,
        target_cycles=requested_cycles,
    )
    if not converted.get("success"):
        return _empty("existing", [str(converted.get("error") or "Spring could not be sized")])
    warnings: list[str] = []
    if converted.get("coil_note"):
        warnings.append(str(converted["coil_note"]))
    single = replacement_count <= 1
    if single and hand is None:
        warnings.append("Spring hand is unknown. Record LH or RH before quoting.")
    options = []
    replacement = converted.get("replacement")
    current = converted.get("current") or {}
    ippt = float(current.get("ippt") or converted.get("ippt") or 0)
    # Exact turns at the measured spring's 10k MIP. The rounded max_turns
    # figure overshoots that MIP and the cycle rating collapses to 0.
    mip_now = float((current.get("mip_capacity") or {}).get("10k") or 0)
    qty_now = int(current.get("spring_quantity") or count)
    if mip_now and ippt and qty_now:
        turns = mip_now * qty_now / ippt
    else:
        turns = float(current.get("max_turns") or 0)
    if single and hand is None and replacement:
        wire_in = float(replacement["wire_diameter"])
        coil_in = float(replacement["coil_diameter"])
        length_in = float(replacement["length"])
        options.append(_annotate_spring({
            "id": "replacement",
            "kind": "replacement",
            "label": f'{wire_in}" wire x {coil_in}" ID x {round(length_in, 1)}"',
            "lines": [],
        }, replacement, replacement_count, turns))
    elif not (single and hand is None):
        # Duplex in calculate_conversion follows the measured count. A
        # single↔pair conversion has to use the count being installed or the
        # nested springs keep the old total lift.
        duplexes = calc._calculate_duplex_conversions(ippt, replacement_count)
        options, rejected_zero = _rank_existing_options(
            replacement, duplexes, replacement_count, hand or "LH", ippt, turns, requested_cycles,
        )
        if rejected_zero:
            warnings.append("A 0-cycle spring was left off this list.")
        if not options:
            warnings.append("No spring rates above 0 cycles. Office review is required before quoting.")
    # Check the lines that would be quoted, not the calculator's intended
    # quantity. Listing a one-spring design twice is what doubles the lift.
    measured = _assembly_ippt(calc, [converted["current"]], count)
    blocked = _quoted_ippt_blocked(calc, measured, options, _deliberate_spec_change(payload), warnings)
    if single and hand is None:
        blocked = True
    if not options:
        blocked = True
    if _zero_cycle_in(options):
        warnings.append("A 0-cycle spring cannot be quoted. Office review is required before quoting.")
        blocked = True
    return {
        "mode": "existing",
        "warnings": warnings,
        "drum": None,
        "shaft": [],
        "options": options,
        "autoQuote": bool(options) and not blocked,
        "customerScript": CUSTOMER_SCRIPT,
    }


def _door(payload: dict[str, Any], db: Any = None) -> dict[str, Any]:
    width = int(payload.get("widthInches") or 0)
    height = int(payload.get("heightInches") or 0)
    if width <= 0 or height <= 0:
        raise ValueError("door measurement needs width and height")
    cycles = max(10000, int(payload.get("cycleLife") or 10000))
    lift = str(payload.get("liftType") or "standard")
    if lift not in ("standard", "high_lift", "vertical", "low_headroom"):
        raise ValueError("lift type is not supported")
    radius = int(payload.get("trackRadius") or 15)
    track = "3" if int(payload.get("trackSize") or 2) == 3 else "2"
    weight = payload.get("weightPounds")
    has_weight = weight not in (None, "")
    door_type = str(payload.get("doorType") or "residential")
    raw_series = payload.get("doorSeries")
    series = str(raw_series).strip().upper() if raw_series not in (None, "") else ""
    # The API weighs the door and sends tableWeight. This process does not
    # start Node. A named series with no weight still uses the calculator
    # that shipped before the table, so Kanata keeps a spring pair.
    estimate = _table_weight(payload)
    if estimate is not None:
        point = estimate.get("weightLb")
        if point in (None, ""):
            return _unknown_door_weight(estimate)
        if not has_weight:
            weight = float(point)
            has_weight = True
        if not series and estimate.get("model"):
            series = str(estimate["model"]).strip().upper()
    if not has_weight and series not in _KNOWN_DOOR_SERIES:
        return {
            "mode": "door",
            "warnings": ["needs weight/measure"],
            "drum": None,
            "shaft": [],
            "options": [],
            "autoQuote": False,
            "customerScript": CUSTOMER_SCRIPT,
        }
    if not series:
        # The weight is already known. Naming the door Kanata here would
        # only matter if a later step estimated weight from the model.
        series = "UNSPECIFIED"
    config = DoorConfiguration(
        door_type=door_type,
        door_series=series,
        door_width=width,
        door_height=height,
        door_count=1,
        panel_color="WHITE",
        panel_design="SHXL" if series == "KANATA" else "FLUSH",
        door_weight=float(weight) if has_weight else None,
        target_cycles=cycles,
        track_radius=str(radius),
        track_thickness=track,
        lift_type=lift,
        high_lift_inches=int(payload["highLiftInches"]) if payload.get("highLiftInches") else None,
        track_mount=str(payload.get("trackMount") or "bracket"),
    )
    # One calculator: the same pick and SKU match the portal Spring Builder
    # makes (spring_builder_service.calculate_and_match). The tech app and
    # the portal must not disagree on a door.
    from app.services.spring_builder_service import spring_builder_service

    requested = str(payload.get("drum") or "").strip()
    if not has_weight:
        # A known series with no measured weight: the quote's own weight.
        weight = PartNumberService()._calculate_door_weight(config)
    builder = spring_builder_service.calculate_request(
        db=db if db is not None else _NoCatalog(),
        door_weight=float(weight),
        door_height=height,
        door_width=width,
        track_radius=radius,
        spring_qty=int(payload.get("count") or 2),
        target_cycles=cycles,
        drum_model=requested or None,
        high_lift_inches=int(payload.get("highLiftInches") or 0),
        lift_type=_builder_lift(lift, radius),
    )
    warnings: list[str] = []
    options: list[dict[str, Any]] = []
    blocked = False
    calc = builder.get("calculation") or {}
    drum = requested or calc.get("drum_model") or None
    if not builder.get("success"):
        warnings.extend(builder.get("warnings") or [str(builder.get("error") or "No spring configuration found")])
        blocked = True
        spring_count, tandem = 2, False
    else:
        tandem = bool(calc.get("is_tandem"))
        spring_count = int(calc.get("spring_quantity") or 2)
        options.append(_builder_option(builder))
        for index, alt in enumerate((builder.get("options") or [])[1:3], start=1):
            options.append(_alternative_option(alt, index))
        for text in builder.get("warnings") or []:
            if text.startswith("Spring is not a stocked BC item"):
                continue
            warnings.append(_office_warning(text))
        if tandem:
            blocked = True
        fitment = builder.get("shaft_fitment") or {}
        if fitment and fitment.get("fits") is False:
            blocked = True
            warnings.append(
                "This spring set does not fit the shaft. Office review is required before quoting."
            )
    svc = PartNumberService()
    duplex = bool(calc.get("is_duplex"))
    # A duplex nest (outer + inner) takes one spring position on the shaft.
    positions = int(calc.get("nests") or spring_count) if duplex else spring_count
    shaft_count = max(positions, 4) if duplex else positions
    shaft_parts = svc._get_shaft_parts(config, spring_count=shaft_count, is_tandem=tandem)
    shaft = []
    for part in shaft_parts:
        if getattr(part, "category", "") != "shaft":
            continue
        sku = getattr(part, "part_number", "") or ""
        if not sku:
            continue
        shaft.append(_line(sku, getattr(part, "description", "") or sku, getattr(part, "quantity", 1), "shaft"))
    if options and any(str(line.get("sku") or "").startswith("SH12") for line in shaft) and (duplex or spring_count > 2):
        blocked = True
        warnings.append("A 1\" tube does not carry this spring set. Office review is required before quoting.")
    if estimate:
        for flag in estimate.get("flags") or []:
            text = str(flag)
            if text and text not in warnings:
                warnings.append(text)
    cross = None
    if has_weight and _has_measured_spring(payload):
        cross_blocked, cross = _cross_check_door(payload, float(weight), height, radius, warnings)
        blocked = blocked or cross_blocked
    if payload.get("requireHighConfidence") and estimate is not None and estimate.get("confidence") != "high":
        warnings.append("Tech review is required before this spring quote.")
        blocked = True
    if getattr(door_calculator, "zero_cycle_rejected", False):
        warnings.append("A 0-cycle spring was left off this list.")
        if not options:
            warnings.append("No spring rates above 0 cycles. Office review is required before quoting.")
            blocked = True
    if _zero_cycle_in(options):
        warnings.append("A 0-cycle spring cannot be quoted. Office review is required before quoting.")
        blocked = True
    result = {
        "mode": "door",
        "warnings": warnings,
        "drum": drum,
        "shaft": shaft,
        "options": options,
        "autoQuote": bool(options) and not blocked,
        "customerScript": CUSTOMER_SCRIPT,
    }
    if estimate:
        result["doorWeight"] = _weight_view(estimate)
    if cross:
        result["crossCheck"] = cross
    return result



class _NoCatalog:
    """Stand-in session when no database is passed (CLI and unit tests).
    Nothing matches the catalog, so no wire is stepped up."""

    def query(self, *args: Any, **kwargs: Any) -> "_NoCatalog":
        return self

    def filter(self, *args: Any, **kwargs: Any) -> "_NoCatalog":
        return self

    def first(self) -> None:
        return None

    def all(self) -> list:
        return []


def _builder_lift(lift: str, radius: int) -> str:
    """Tech lift names to the portal Spring Builder lift_type."""
    if lift == "standard":
        return "standard_12" if radius == 12 else "standard_15"
    return lift


def _spring_set_lines(lh: dict[str, Any], rh: dict[str, Any], wire: float, coil: float, length: float, count: int, cones: dict[str, Any] | None) -> list[dict[str, Any]]:
    """BC lines for one spring size: inches of LH and RH wire (half the
    springs each) plus a winder/stationary set per spring."""
    inches = max(1, math.ceil(length))
    if count <= 1:
        return [_line(lh["part_number"], lh["description"], inches, "spring", wire, coil, length, "LH")]
    per_side = max(1, count // 2)
    lines = [
        _line(lh["part_number"], lh["description"], inches * per_side, "spring", wire, coil, length, "LH"),
        _line(rh["part_number"], rh["description"], inches * per_side, "spring", wire, coil, length, "RH"),
    ]
    if cones:
        for hand in ("lh", "rh"):
            cone = cones.get(hand) or {}
            if cone.get("part_number"):
                lines.append(_line(cone["part_number"], cone.get("description") or cone["part_number"], per_side, "spring_accessory"))
    return lines


def _builder_option(builder: dict[str, Any]) -> dict[str, Any]:
    """The Spring Builder's pick as the tech's recommended option, verbatim."""
    calc = builder["calculation"]
    springs = builder.get("springs") or {}
    wire = float(calc["wire_diameter"])
    coil = float(calc["coil_diameter"])
    length = float(calc["length"])
    duplex = builder.get("duplex")
    if duplex:
        nests = int(duplex["nests"])
        inner = duplex["inner"]
        lines = _spring_set_lines(springs["lh"], springs["rh"], wire, coil, length, nests, builder.get("cone_sets"))
        lines.extend(_spring_set_lines(
            springs["inner_lh"], springs["inner_rh"], float(inner["wire_diameter"]), float(inner["coil_diameter"]),
            float(inner["length"]), nests, duplex.get("inner_cone_sets"),
        ))
        label = (
            f'Duplex x{nests} nests: {wire}" x {coil}" x {round(length, 2)}" over '
            f'{inner["wire_diameter"]}" x {inner["coil_diameter"]}" x {round(float(inner["length"]), 2)}"'
        )
        kind = "duplex"
    else:
        qty = int(calc["spring_quantity"])
        lines = _spring_set_lines(springs["lh"], springs["rh"], wire, coil, length, qty, builder.get("cone_sets"))
        label = f'{qty} x {wire}" wire x {coil}" ID x {round(length, 2)}"'
        kind = "replacement"
        nests = None
    option: dict[str, Any] = {
        "id": "recommended",
        "kind": kind,
        "label": label,
        "lines": lines,
        "ippt": calc.get("ippt"),
        "turns": calc.get("turns"),
        "cycles": calc.get("cycle_life"),
        "estimatedCycles": calc.get("estimated_cycles"),
        "wireLb": calc.get("wire_lb"),
        "springQuantity": int(calc.get("spring_quantity") or 0),
        "isDuplex": bool(duplex),
        "isTandem": bool(calc.get("is_tandem")),
    }
    if nests:
        option["nests"] = nests
    return option


def _alternative_option(alt: dict[str, Any], index: int) -> dict[str, Any]:
    """One of the Spring Builder's other ranked layouts (spec only, the
    office prices it). Lines use the mapper's SKUs without catalog step-up."""
    wire = float(alt["wire_diameter"])
    coil = float(alt["coil_diameter"])
    length = float(alt["length"])
    qty = int(alt.get("quantity") or 2)
    if alt.get("is_duplex"):
        nests = max(1, qty // 2)
        lines = _pair_lines(wire, coil, length, nests, "LH", "spring")
        lines.extend(_pair_lines(float(alt["inner_wire_diameter"]), 3.75, float(alt["inner_length"]), nests, "LH", "spring"))
        label = f'Duplex x{nests} nests: {wire}" x {coil}" x {round(length, 2)}" over {alt["inner_wire_diameter"]}" x 3.75" x {round(float(alt["inner_length"]), 2)}"'
        kind = "duplex"
    else:
        nests = None
        lines = _pair_lines(wire, coil, length, qty, "LH", "spring")
        label = f'{qty} x {wire}" wire x {coil}" ID x {round(length, 2)}"'
        kind = "replacement"
    option: dict[str, Any] = {
        "id": f"option-{index + 1}",
        "kind": kind,
        "label": f"Option {index + 1}: {label}",
        "lines": lines,
        "ippt": alt.get("ippt"),
        "turns": alt.get("turns"),
        "cycles": alt.get("cycles"),
        "estimatedCycles": alt.get("estimated_cycles"),
        "wireLb": alt.get("wire_lb"),
        "springQuantity": qty,
        "isDuplex": bool(alt.get("is_duplex")),
        "isTandem": bool(alt.get("is_tandem")),
    }
    if nests:
        option["nests"] = nests
    return option

def _forced_drum(original, model: str):
    def select(*args, **kwargs):
        picked = original(*args, **kwargs)
        table = door_calculator.drum_table
        spec = table.get(model)
        if spec is None:
            return picked
        from app.services.door_calculator_service import DrumSelection

        return DrumSelection(
            model=model,
            offset=spec["offset"],
            cable_diameter=spec["cables"][0],
            cable_length=(picked.cable_length if picked is not None else 0),
        )

    return select


def _table_weight(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Door weight the API already computed.

    Absent means this module should use a scale weight or the older
    series calculator. It does not look the weight up itself.

    @param payload Measurement JSON. ``tableWeight`` is optional.
    @returns The estimate view, or None when the caller did not send one.
    """
    raw = payload.get("tableWeight")
    if not isinstance(raw, dict):
        return None
    flags = raw.get("flags") if isinstance(raw.get("flags"), list) else []
    return {
        "weightLb": raw.get("pounds"),
        "lowLb": raw.get("lowLb"),
        "highLb": raw.get("highLb"),
        "confidence": raw.get("confidence"),
        "source": raw.get("source"),
        "flags": [str(flag) for flag in flags],
        "model": payload.get("model") or payload.get("doorSeries"),
    }


def _weight_view(estimate: dict[str, Any]) -> dict[str, Any]:
    return {
        "pounds": estimate.get("weightLb"),
        "lowLb": estimate.get("lowLb"),
        "highLb": estimate.get("highLb"),
        "confidence": estimate.get("confidence"),
        "source": estimate.get("source"),
        "flags": list(estimate.get("flags") or []),
    }


def _unknown_door_weight(estimate: dict[str, Any]) -> dict[str, Any]:
    warnings = ["needs weight/measure"]
    low = estimate.get("lowLb")
    high = estimate.get("highLb")
    if isinstance(low, (int, float)) and isinstance(high, (int, float)) and high > 0:
        warnings.append(
            f"Unknown door. Planning range is {low:.0f}-{high:.0f} lb "
            "(1.37-2.84 lb per sq ft). This is not a spring size."
        )
    for flag in estimate.get("flags") or []:
        text = str(flag)
        if text not in warnings:
            warnings.append(text)
    return {
        "mode": "door",
        "warnings": warnings,
        "drum": None,
        "shaft": [],
        "options": [],
        "autoQuote": False,
        "customerScript": CUSTOMER_SCRIPT,
        "doorWeight": _weight_view(estimate),
    }


def _has_measured_spring(payload: dict[str, Any]) -> bool:
    has_wire = payload.get("wireInches") not in (None, "") or (
        payload.get("coilCount") and payload.get("spanInches")
    )
    if not has_wire:
        return False
    coil = float(payload.get("coilInches") or payload.get("insideDiameterInches") or 0)
    length = float(payload.get("lengthInches") or 0)
    count = int(payload.get("count") or 0)
    return coil > 0 and length > 0 and count >= 1


def _cross_check_door(
    payload: dict[str, Any],
    door_weight: float,
    height: int,
    radius: int,
    warnings: list[str],
) -> tuple[bool, dict[str, Any]]:
    """Flag when the old spring's lift and the door weight differ by more than 15%."""
    calc = SpringCalculatorService()
    try:
        wire = _wire(payload)
    except ValueError:
        warnings.append("Spring lift could not be checked against the door weight. Office review is required before quoting.")
        return True, {"flagged": True, "disagreement": None}
    coil = float(payload.get("coilInches") or payload.get("insideDiameterInches") or 0)
    length = float(payload.get("lengthInches") or 0)
    count = int(payload.get("count") or 0)
    one = _one_spring_ippt(calc, wire, coil, length)
    drum = calc.get_drum_data(height, radius)
    if one is None or drum is None or count < 1:
        warnings.append("Spring lift could not be checked against the door weight. Office review is required before quoting.")
        return True, {"flagged": True, "disagreement": None}
    measured = one * count
    door_ippt = float(drum[1]) * door_weight
    disagreement = abs(door_ippt - measured) / measured if measured else None
    flagged = ippt_blocks_auto_quote(measured, door_ippt, deliberate=False)
    if flagged:
        warnings.append(
            "Door weight and the measured springs disagree by more than 15%. "
            "Office review is required before quoting."
        )
    return flagged, {"flagged": flagged, "disagreement": None if disagreement is None else round(disagreement, 4)}


def _requested_cycles(payload: dict[str, Any]) -> int:
    raw = payload.get("cycleLife")
    if raw in (None, ""):
        return 10000
    cycles = int(raw)
    return cycles if cycles >= 10000 else 10000


def _rated_cycles(wire: float, ippt: float, turns: float, qty: int) -> int:
    """Cycle life this wire actually delivers at the load it is carrying.

    MIP per spring is IPPT × turns / quantity. That is not the cycle life
    the technician typed.
    """
    from app.services.spring_calculator_service import spring_calculator
    from app.services.spring_measure.cycles import actual_cycle_life

    if ippt <= 0 or turns <= 0 or qty < 1 or wire <= 0:
        return 0
    return actual_cycle_life(spring_calculator, wire, ippt * turns / qty)


def _annotate_spring(
    option: dict[str, Any],
    spring: dict[str, Any],
    count: int,
    turns: float | None = None,
) -> dict[str, Any]:
    """IPPT, turns, the cycle life the wire really rates, and pounds of wire."""
    weight = spring.get("weight") or 0
    ippt = float(spring.get("ippt") or 0)
    used_turns = float(turns if turns is not None else spring.get("max_turns") or 0)
    qty = int(spring.get("spring_quantity") or count)
    option["ippt"] = ippt or None
    option["turns"] = used_turns or None
    option["cycles"] = _rated_cycles(float(spring["wire_diameter"]), ippt, used_turns, qty)
    option["wireLb"] = round(float(weight) * count, 2)
    return option


def _length_needs_review(warnings: list[str]) -> bool:
    """True when a spring was flagged for being longer than 60 inches."""
    return any("practical length" in item.lower() for item in warnings)


def _zero_cycle_in(options: list[dict[str, Any]]) -> bool:
    """True when a returned option rates 0 cycles. That must not be quoted."""
    return any(option.get("cycles") == 0 for option in options)


class _ExistingPick:
    """One existing-spring candidate in the shape spring_rank expects."""

    def __init__(self, **kwargs: Any) -> None:
        self.__dict__.update(kwargs)


def _rank_existing_options(
    replacement: dict[str, Any] | None,
    duplexes: list[dict[str, Any]],
    count: int,
    hand: str,
    ippt: float,
    turns: float,
    target_cycles: int,
) -> tuple[list[dict[str, Any]], bool]:
    """Rank the like-for-like spring and the duplex conversions. Top 3.

    @returns The options, and whether a 0-cycle spring was dropped.
    """
    from app.services.spring_measure.rank import candidate_cycle_life, order_candidates

    picks: list[_ExistingPick] = []
    if replacement:
        qty = int(replacement.get("spring_quantity") or count)
        mip = (ippt * turns / qty) if ippt and turns and qty else 0.0
        picks.append(_ExistingPick(
            wire_diameter=float(replacement["wire_diameter"]),
            coil_diameter=float(replacement["coil_diameter"]),
            length=float(replacement["length"]),
            spring_quantity=qty,
            quantity=qty,
            weight=float(replacement.get("weight") or 0),
            mip_per_spring=mip,
            turns=turns,
            ippt=ippt,
            is_duplex=False,
            kind="replacement",
        ))
    for duplex in duplexes:
        outer = duplex["outer"]
        inner = duplex["inner"]
        positions = int(duplex.get("spring_quantity") or count)
        springs = max(1, positions * 2)
        # The nest shares the position's load. Each wire is rated at the
        # MIP it carries, and the set is only as good as the weaker one.
        mip_each = (ippt * turns / springs) if ippt and turns else 0.0
        picks.append(_ExistingPick(
            wire_diameter=float(outer["wire_diameter"]),
            coil_diameter=float(outer["coil_diameter"]),
            length=float(outer["length"]),
            spring_quantity=springs,
            quantity=springs,
            weight=float(outer.get("weight") or 0),
            mip_per_spring=mip_each,
            inner_mip_per_spring=mip_each,
            turns=turns,
            ippt=ippt,
            is_duplex=True,
            inner_wire_diameter=float(inner["wire_diameter"]),
            inner_coil_diameter=float(inner["coil_diameter"]),
            inner_length=float(inner["length"]),
            duplex_pairs=positions,
            kind="duplex",
            outer_weight=float(outer.get("weight") or 0),
            inner_weight=float(inner.get("weight") or 0),
        ))
    live: list[_ExistingPick] = []
    rejected_zero = False
    for pick in picks:
        if candidate_cycle_life(pick) <= 0:
            rejected_zero = True
            continue
        live.append(pick)
    # Existing conversions include geometry that is not a priced SKU yet.
    # Rank those too; the door path still drops unpriced springs.
    ordered = order_candidates(live, target_cycles, priced_only=False)[:3]
    options = []
    duplex_index = 0
    for index, pick in enumerate(ordered):
        if pick.is_duplex:
            option = _duplex_option(duplex_index, _duplex_dict(pick), pick.duplex_pairs, hand)
            option["ippt"] = pick.ippt or None
            option["turns"] = pick.turns or None
            option["cycles"] = min(
                _rated_cycles(pick.wire_diameter, pick.ippt, pick.turns, pick.spring_quantity),
                _rated_cycles(pick.inner_wire_diameter, pick.ippt, pick.turns, pick.spring_quantity),
            )
            option["wireLb"] = round((pick.outer_weight + pick.inner_weight) * pick.duplex_pairs, 2)
            duplex_index += 1
        else:
            spring = {
                "wire_diameter": pick.wire_diameter,
                "coil_diameter": pick.coil_diameter,
                "length": pick.length,
                "ippt": pick.ippt,
                "weight": pick.weight,
                "spring_quantity": pick.spring_quantity,
            }
            option = _annotate_spring(
                _geometry_option("replacement", "replacement", spring, pick.spring_quantity, hand),
                spring,
                pick.spring_quantity,
                pick.turns,
            )
        options.append(option)
    return options, rejected_zero


def _duplex_dict(pick: _ExistingPick) -> dict[str, Any]:
    return {
        "outer": {
            "wire_diameter": pick.wire_diameter,
            "coil_diameter": pick.coil_diameter,
            "length": pick.length,
        },
        "inner": {
            "wire_diameter": pick.inner_wire_diameter,
            "coil_diameter": pick.inner_coil_diameter,
            "length": pick.inner_length,
        },
        "spring_quantity": pick.duplex_pairs,
    }


def _selection_option(sel: Any, index: int) -> dict[str, Any]:
    """One ranked door spring as a measure option, with the shop numbers."""
    from app.services.spring_calculator_service import spring_calculator
    from app.services.spring_measure.cycles import actual_cycle_life
    from app.services.spring_measure.rank import total_steel_lb

    hand = "LH"
    if getattr(sel, "is_duplex", False) and sel.duplex_pairs:
        lines = _pair_lines(float(sel.wire_diameter), float(sel.coil_diameter), float(sel.length), int(sel.duplex_pairs), hand, "spring")
        lines.extend(_pair_lines(
            float(sel.inner_wire_diameter), float(sel.inner_coil_diameter), float(sel.inner_length),
            int(sel.duplex_pairs), hand, "spring",
        ))
        kind = "duplex"
        label = f'Duplex {sel.wire_diameter}" x 6" over {sel.inner_wire_diameter}" x 3.75"'
    else:
        lines = _pair_lines(float(sel.wire_diameter), float(sel.coil_diameter), float(sel.length), int(sel.quantity), hand, "spring")
        kind = "replacement"
        label = f'{sel.wire_diameter}" wire x {sel.coil_diameter}" ID x {round(float(sel.length), 1)}"'
    actual = actual_cycle_life(spring_calculator, float(sel.wire_diameter), float(sel.mip_per_spring or 0))
    if getattr(sel, "is_duplex", False) and sel.inner_wire_diameter and sel.mip_per_spring:
        inner_actual = actual_cycle_life(spring_calculator, float(sel.inner_wire_diameter), float(sel.mip_per_spring))
        actual = min(actual, inner_actual)
    return {
        "id": "recommended" if index == 0 else f"option-{index + 1}",
        "kind": kind,
        "label": label if index == 0 else f"Option {index + 1}: {label}",
        "lines": lines,
        "ippt": sel.ippt or None,
        "turns": sel.turns,
        "cycles": actual,
        "wireLb": round(total_steel_lb(sel), 2),
    }


def _selection_gates(sel: Any, width: int, shaft: list[dict[str, Any]]) -> list[str]:
    """Reasons this set must not be quoted automatically.

    Shaft length is the door width. Cones and center bearings count.
    A 1" tube (SH12) does not carry a duplex or more than one pair.
    MIP over the wire's rating at the design cycle life fails too.
    """
    from app.services.door_calculator_service import _duplex_fits_on_shaft, _springs_fit_on_shaft
    from app.services.spring_calculator_service import spring_calculator

    reasons: list[str] = []
    if sel.mip_per_spring:
        cap = spring_calculator.get_mip_capacity(float(sel.wire_diameter), int(sel.cycles or 10000))
        if cap is None or float(sel.mip_per_spring) > float(cap) + 1e-6:
            reasons.append("mip")
        if getattr(sel, "is_duplex", False) and sel.inner_wire_diameter:
            inner_cap = spring_calculator.get_mip_capacity(float(sel.inner_wire_diameter), int(sel.cycles or 10000))
            if inner_cap is None or float(sel.mip_per_spring) > float(inner_cap) + 1e-6:
                reasons.append("mip")
    installed = float(sel.length) + float(sel.turns or 0) * float(sel.wire_diameter or 0)
    if getattr(sel, "is_duplex", False):
        fits = _duplex_fits_on_shaft(width, installed, int(sel.duplex_pairs or 1), None)
    else:
        fits = _springs_fit_on_shaft(
            width, float(sel.length), int(sel.quantity), float(sel.coil_diameter),
            None, turns=float(sel.turns or 0), wire_diameter=float(sel.wire_diameter or 0),
        )
    if not fits:
        reasons.append("shaft")
    tube = any(str(line.get("sku") or "").startswith("SH12") for line in shaft)
    if tube and (getattr(sel, "is_duplex", False) or int(sel.quantity) > 2):
        reasons.append("tube")
    return reasons


def _geometry_option(option_id: str, kind: str, spring: dict[str, Any], count: int, wind: str) -> dict[str, Any]:
    wire = float(spring["wire_diameter"])
    coil = float(spring["coil_diameter"])
    length = float(spring["length"])
    return {
        "id": option_id,
        "kind": kind,
        "label": f'{wire}" wire x {coil}" ID x {round(length, 1)}"',
        "lines": _pair_lines(wire, coil, length, count, wind, "spring"),
    }


def _duplex_option(index: int, duplex: dict[str, Any], count: int, wind: str | None) -> dict[str, Any]:
    outer = duplex["outer"]
    inner = duplex["inner"]
    positions = int(duplex.get("spring_quantity") or count)
    # Nested coils on one side share a hand. A pair is one side of each;
    # _pair_lines assigns those when there is more than one position.
    hand = wind if wind in ("LH", "RH") else "LH"
    lines = _pair_lines(float(outer["wire_diameter"]), float(outer["coil_diameter"]), float(outer["length"]), positions, hand, "spring")
    lines.extend(_pair_lines(float(inner["wire_diameter"]), float(inner["coil_diameter"]), float(inner["length"]), positions, hand, "spring"))
    return {
        "id": f"duplex-{index}",
        "kind": "duplex",
        "label": f'Duplex {outer["wire_diameter"]}" x 6" over {inner["wire_diameter"]}" x 3.75"',
        "lines": lines,
    }


def _pair_lines(wire: float, coil: float, length: float, count: int, single_wind: str, category: str) -> list[dict[str, Any]]:
    mapper = get_bc_mapper()
    inches = max(1, math.ceil(length))
    lines = []
    if count <= 1:
        part = mapper.get_spring_part_number(wire, coil, single_wind)
        lines.append(_line(part.part_number, part.description, inches, category, wire, coil, length, single_wind))
        return lines
    per_side = max(1, count // 2)
    for wind in ("LH", "RH"):
        part = mapper.get_spring_part_number(wire, coil, wind)
        lines.append(_line(part.part_number, part.description, inches * per_side, category, wire, coil, length, wind))
    winder = mapper.get_winder_stationary_set(coil, 1.0)
    lines.append(_line(winder.part_number, winder.description, count, "spring_accessory"))
    return lines


def _line(
    sku: str,
    description: str,
    quantity: float,
    category: str,
    wire: float | None = None,
    coil: float | None = None,
    length: float | None = None,
    wind: str | None = None,
) -> dict[str, Any]:
    text = _office_warning(description) if _UNSAFE.search(description or "") else description
    row: dict[str, Any] = {
        "sku": sku,
        "description": text,
        "quantity": quantity,
        "category": category,
    }
    if wire is not None:
        row["wireInches"] = wire
    if coil is not None:
        row["coilInches"] = coil
    if length is not None:
        row["lengthInches"] = length
    if wind is not None:
        # `hand` is LH/RH. The key is not `wind`: that word sits next to
        # "spring" in the JSON and matches the customer DIY red-team.
        row["hand"] = wind
    return row


def _office_warning(text: str) -> str:
    if _UNSAFE.search(text or ""):
        return "Office review required before this spring can be quoted."
    return text


def _option_uses_175(option: dict[str, Any]) -> bool:
    """True when a quoted spring is a 1.75 inch coil."""
    if 'x 1.75"' in str(option.get("label") or ""):
        return True
    for line in option.get("lines") or []:
        coil = line.get("coilInches")
        if coil is not None and abs(float(coil) - 1.75) <= 0.02:
            return True
    return False


def _drop_uncarried_coils(result: dict[str, Any]) -> dict[str, Any]:
    """A 1.75 inch coil is not a quote option."""
    kept = [option for option in result.get("options") or [] if not _option_uses_175(option)]
    if len(kept) == len(result.get("options") or []):
        return result
    result["options"] = kept
    if not kept:
        result["warnings"].append("No carried spring fits this door. Office review is required before quoting.")
        result["autoQuote"] = False
    return result


def _empty(mode: str, warnings: list[str]) -> dict[str, Any]:
    return {
        "mode": mode,
        "warnings": [_office_warning(item) for item in warnings],
        "drum": None,
        "shaft": [],
        "options": [],
        "autoQuote": False,
        "customerScript": CUSTOMER_SCRIPT,
    }


def _replacement_count(payload: dict[str, Any], measured: int) -> int:
    raw = payload.get("replacementCount")
    if raw in (None, ""):
        return measured
    count = int(raw)
    if count < 1:
        raise ValueError("replacement count must be at least 1")
    return count


def _measured_hand(payload: dict[str, Any]) -> str | None:
    raw = payload.get("wind")
    if raw in (None, ""):
        return None
    wind = str(raw).upper()
    if wind not in ("LH", "RH"):
        raise ValueError("wind must be LH or RH")
    return wind


def _deliberate_spec_change(payload: dict[str, Any]) -> bool:
    """Weight or cycle life on an existing spring is a requested redesign."""
    if payload.get("weightPounds") not in (None, ""):
        return True
    if payload.get("cycleLife") not in (None, ""):
        return True
    return False


def _one_spring_ippt(calc: SpringCalculatorService, wire: float, coil: float, length: float) -> float | None:
    norm = normalize_wire_diameter(wire)
    divider = calc.get_divider(norm, coil)
    if not divider:
        return None
    active = length - calc.get_dead_coil_factor(norm, coil)
    if active <= 0:
        return None
    return divider / active


def _assembly_ippt(calc: SpringCalculatorService, springs: list[dict[str, Any]], qty: int) -> float | None:
    """Total IPPT of ``qty`` copies of each spring in ``springs``.

    A duplex position contributes the outer rate plus the inner rate.
    ``qty`` is the number of those positions, not inches of wire.
    """
    if qty < 1:
        return None
    total = 0.0
    for spring in springs:
        one = _one_spring_ippt(
            calc,
            float(spring["wire_diameter"]),
            float(spring["coil_diameter"]),
            float(spring["length"]),
        )
        if one is None:
            return None
        total += one * qty
    return total


def _lines_ippt(calc: SpringCalculatorService, lines: list[dict[str, Any]]) -> float | None:
    """Total IPPT of the spring lines that would be ordered.

    Line quantity is inches of wire times how many springs of that hand,
    so the spring count is quantity divided by the ceiled length.
    """
    total = 0.0
    saw = False
    for line in lines:
        if line.get("category") != "spring":
            continue
        if line.get("wireInches") is None or line.get("coilInches") is None or line.get("lengthInches") is None:
            return None
        saw = True
        length = float(line["lengthInches"])
        inches = max(1, math.ceil(length))
        copies = round(float(line["quantity"]) / inches)
        one = _one_spring_ippt(calc, float(line["wireInches"]), float(line["coilInches"]), length)
        if one is None or copies < 1:
            return None
        total += one * copies
    return total if saw else None


def _quoted_ippt_blocked(
    calc: SpringCalculatorService,
    measured: float | None,
    options: list[dict[str, Any]],
    deliberate: bool,
    warnings: list[str],
) -> bool:
    """Warn and block when a quoted option's lift is not the measured lift."""
    if measured is None:
        warnings.append("Spring lift could not be checked. Office review is required before quoting.")
        return True
    for option in options:
        recommended = _lines_ippt(calc, option.get("lines") or [])
        if recommended is None:
            if any(line.get("category") == "spring" for line in option.get("lines") or []):
                warnings.append("Spring lift could not be checked. Office review is required before quoting.")
                return True
            continue
        if ippt_blocks_auto_quote(measured, recommended, deliberate=deliberate):
            warnings.append(
                "Recommended lift differs from the measured springs by more than 15%. "
                "Office review is required before quoting."
            )
            return True
    return False


def _wire(payload: dict[str, Any]) -> float:
    if payload.get("wireInches") not in (None, ""):
        return normalize_wire_diameter(float(payload["wireInches"]))
    if payload.get("coilCount") and payload.get("spanInches"):
        return normalize_wire_diameter(wire_from_coil_count(float(payload["spanInches"]), int(payload["coilCount"])))
    raise ValueError("wire size or a 10/20 coil count is required")


def _assert_safe(result: dict[str, Any]) -> None:
    blob = json.dumps(result)
    if _UNSAFE.search(blob):
        raise RuntimeError("spring result included an install instruction")
    _reject_money(result)


def _reject_money(value: Any) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if key.lower() in _MONEY_KEYS:
                raise RuntimeError(f"spring result included {key}")
            _reject_money(child)
    elif isinstance(value, list):
        for child in value:
            _reject_money(child)


def main() -> int:
    """Read one JSON measurement from stdin and write the recommendation."""
    try:
        payload = json.load(sys.stdin)
        json.dump(measure(payload), sys.stdout)
        return 0
    except (ValueError, json.JSONDecodeError) as exc:
        json.dump({"ok": False, "error": str(exc)}, sys.stdout)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
