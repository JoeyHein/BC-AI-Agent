"""
Door Calculator Service
Calculates door weight, panel configuration, springs, struts, drums, cables, and hardware
Based on Thermalex Door Weight Calculator Excel data

This service provides accurate calculations for:
- Door weight based on model, dimensions, and options
- Panel section configuration (21" vs 24" sections)
- Hinge layout and quantities
- Spring selection (coil, wire, cycles)
- Drum selection based on weight and lift type
- Strut quantities based on door size
- Cable lengths and diameters
- Hardware kit components
"""

import logging
import math
from typing import Dict, List, Any, Optional, Tuple
from dataclasses import dataclass, field
from enum import Enum

from app.services.spring_calculator_service import (
    spring_calculator,
    SpringCalculatorService,
    SpringResult,
    normalize_wire_diameter,
    calculate_spring_weight,
    WIRE_393_TARGETS,
)
from app.services import spring_pricing

logger = logging.getLogger(__name__)


# ============================================================================
# CONSTANTS FROM THERMALEX CALCULATOR
# ============================================================================

# Door Model Weight per Foot (lbs/ft) by section height
DOOR_MODEL_WEIGHTS = {
    # Commercial models (from BC Items with Weights — PN40/PN50 BULK)
    "TX380": {"18": 3.4991, "21": 3.4992, "24": 3.9331, "28": 4.5, "32": 5.0},
    "TX450": {"18": 3.812, "21": 3.812, "24": 3.978, "28": 5.0, "32": 5.5},
    # 21" and 24" match the Mar 13 2026 Thermalex workbook and the BC weight
    # export (21" 4.5175, 24" 4.7145 lb/ft). 18" follows that 21" figure, the
    # same way the previous table copied one rate onto both. 28" and 32" are
    # still the earlier estimates.
    "TX450-20": {"18": 4.5175, "21": 4.5175, "24": 4.7145, "28": 6.2, "32": 6.8},
    "TX500": {"18": 4.002, "21": 4.002, "24": 4.570, "28": 5.2, "32": 5.7},
    "TX500-20": {"18": 5.2865, "21": 5.2865, "24": 5.63, "28": 6.1, "32": 6.6},
    # TX760 (3"): TX500 +15% interim estimate (matches part_number_service MODEL_WEIGHTS).
    # TODO: replace with exact PN74 BULK lbs/ft when the weights export is available.
    "TX760": {"18": 4.6023, "21": 4.6023, "24": 5.2555, "28": 5.98, "32": 6.555},
    # Kanata (Upwardor / BC weight export): 18", 21" and 24" sections.
    "KANATA": {"18": 3.7655, "21": 4.1875, "24": 4.6392, "28": 5.1363, "32": 6.1875},
    # Craft is a different door. Upwardor Craft Series is 1-3/4" polyurethane,
    # 26-gauge skins, 24-gauge reinforcement strips (2 per panel), and only
    # 28" (7') or 32" (8') sections, three per door. lb/ft is the Kanata BC
    # export's areal density (4.1875 lb/ft on a 21" section = 2.3929 lb/ft²)
    # times the Craft section height, plus ~0.031 lb/ft for the heavier
    # 24-gauge strips versus Kanata's 25-gauge strips. These are not the
    # Kanata 21"/24" rates copied onto Craft.
    # Upwardor chart (upwardor_kanata_craft_weight_by_size.csv): lb/ft is
    # constant from 8' to 20' wide. 28" is the 7' section, 32" is the 8' section.
    "CRAFT": {"28": 5.1375, "32": 6.1875},
}

# Upwardor bulk spring POs only. Portal replacement ranking uses the price
# book (see spring_pricing.portal_replacement_cost), not this rate.
STEEL_USD_PER_LB = 2.30
# Used when a cone card has no price book entry. Matches the live book so a
# missing price does not flip 3-3/4" and 6".
_CONE_FALLBACK_USD = {2.0: 15.75, 2.625: 20.08, 3.75: 28.93, 6.0: 39.37}
SHAFT_OVERHANG_IN = 18
MAX_PRACTICAL_SPRING_LENGTH = 75.0

# Multiplier factors for door models (converts to standard weight calculation)
DOOR_MODEL_MULTIPLIERS = {
    "TX380": 1.0,
    "TX450": 1.0,
    "TX450-20": 0.94,  # 20-gauge premium
    "TX500": 1.0225,
    "TX500-20": 1.0,
}

# Section height combinations table (Height in inches -> {21" sections, 24" sections, total})
SECTION_HEIGHT_TABLE = {
    63: {"21": 3, "24": 0, "total": 3},
    66: {"21": 2, "24": 1, "total": 3},
    69: {"21": 1, "24": 2, "total": 3},
    72: {"21": 0, "24": 3, "total": 3},
    75: {"21": 4, "24": 0, "total": 4, "note": "21\" to 12\" for top"},
    78: {"21": 4, "24": 0, "total": 4, "note": "21\" to 15\" for top"},
    81: {"21": 4, "24": 0, "total": 4, "note": "21\" to 18\" for top"},
    84: {"21": 4, "24": 0, "total": 4},
    87: {"21": 3, "24": 1, "total": 4},
    90: {"21": 2, "24": 2, "total": 4},
    93: {"21": 1, "24": 3, "total": 4},
    96: {"21": 0, "24": 4, "total": 4},
    99: {"21": 5, "24": 0, "total": 5, "note": "21\" to 15\" for top"},
    102: {"21": 5, "24": 0, "total": 5, "note": "21\" to 18\" for top"},
    105: {"21": 5, "24": 0, "total": 5},
    108: {"21": 4, "24": 1, "total": 5},
    111: {"21": 3, "24": 2, "total": 5},
    114: {"21": 2, "24": 3, "total": 5},
    117: {"21": 1, "24": 4, "total": 5},
    120: {"21": 0, "24": 5, "total": 5},
    123: {"21": 6, "24": 0, "total": 6, "note": "21\" to 18\" for top"},
    126: {"21": 6, "24": 0, "total": 6},
    129: {"21": 5, "24": 1, "total": 6},
    132: {"21": 4, "24": 2, "total": 6},
    135: {"21": 3, "24": 3, "total": 6},
    138: {"21": 2, "24": 4, "total": 6},
    141: {"21": 1, "24": 5, "total": 6},
    144: {"21": 0, "24": 6, "total": 6},
    147: {"21": 7, "24": 0, "total": 7},
    150: {"21": 6, "24": 1, "total": 7},
    153: {"21": 5, "24": 2, "total": 7},
    156: {"21": 4, "24": 3, "total": 7},
    159: {"21": 3, "24": 4, "total": 7},
    162: {"21": 2, "24": 5, "total": 7},
    165: {"21": 1, "24": 6, "total": 7},
    168: {"21": 0, "24": 7, "total": 7},
    171: {"21": 7, "24": 1, "total": 8},
    174: {"21": 6, "24": 2, "total": 8},
    177: {"21": 5, "24": 3, "total": 8},
    180: {"21": 4, "24": 4, "total": 8},
    183: {"21": 3, "24": 5, "total": 8},
    186: {"21": 2, "24": 6, "total": 8},
    189: {"21": 1, "24": 7, "total": 8},
    192: {"21": 0, "24": 8, "total": 8},
    195: {"21": 7, "24": 2, "total": 9},
    198: {"21": 6, "24": 3, "total": 9},
    201: {"21": 5, "24": 4, "total": 9},
    204: {"21": 4, "24": 5, "total": 9},
    207: {"21": 3, "24": 6, "total": 9},
    210: {"21": 2, "24": 7, "total": 9},
    213: {"21": 1, "24": 8, "total": 9},
    216: {"21": 0, "24": 9, "total": 9},
    219: {"21": 7, "24": 3, "total": 10},
    222: {"21": 6, "24": 4, "total": 10},
    225: {"21": 5, "24": 5, "total": 10},
    228: {"21": 4, "24": 6, "total": 10},
    231: {"21": 3, "24": 7, "total": 10},
    234: {"21": 2, "24": 8, "total": 10},
    237: {"21": 1, "24": 9, "total": 10},
    240: {"21": 0, "24": 10, "total": 10},
}

# Panel weights by model, end caps, gauge, and section height (in grams)
PANEL_WEIGHTS_GRAMS = {
    "TX380": {
        (1, 20, 21): 572, (1, 20, 24): 648,
        (1, 16, 21): None, (1, 16, 24): None,  # Not available in 16ga for TX380 single
        (2, 20, 21): 738, (2, 20, 24): 890,
        (2, 16, 21): None, (2, 16, 24): None,
    },
    "TX450": {
        (1, 20, 21): 556, (1, 20, 24): 638,
        (1, 16, 21): 894, (1, 16, 24): 1046,
        (2, 20, 21): 752, (2, 20, 24): 860,
        (2, 16, 21): 1194, (2, 16, 24): 1382,
        (3, 20, 21): 1308, (3, 20, 24): 1498,
        (3, 16, 21): 2088, (3, 16, 24): 2428,
    },
    "TX450-20": {
        (1, 20, 21): 556, (1, 20, 24): 638,
        (1, 16, 21): 894, (1, 16, 24): 1046,
        (2, 20, 21): 752, (2, 20, 24): 860,
        (2, 16, 21): 1194, (2, 16, 24): 1382,
        (3, 20, 21): 1308, (3, 20, 24): 1498,
        (3, 16, 21): 2088, (3, 16, 24): 2428,
    },
    "TX500": {
        (1, 20, 21): 581, (1, 20, 24): 665,
        (1, 16, 21): 894, (1, 16, 24): 1046,
        (2, 20, 21): 768, (2, 20, 24): 870,
        (2, 16, 21): 1280, (2, 16, 24): 1462,
        (3, 20, 21): 1349, (3, 20, 24): 1535,
        (3, 16, 21): 2174, (3, 16, 24): 2508,
    },
    "TX500-20": {
        (1, 20, 21): 581, (1, 20, 24): 665,
        (1, 16, 21): 894, (1, 16, 24): 1046,
        (2, 20, 21): 768, (2, 20, 24): 914,
        (2, 16, 21): 1280, (2, 16, 24): 1462,
        (3, 20, 21): 1349, (3, 20, 24): 1579,
        (3, 16, 21): 2174, (3, 16, 24): 2508,
    },
}

# Hinge weights (in grams)
HINGE_WEIGHTS_GRAMS = {
    "#1": 834,   # Standard hinge
    "#3": 1296,  # Heavy duty
    "#4": 1356,  # Heavy duty commercial
    "#5": 1392,  # Extra heavy
}

# Hardware component weights (lbs/ea or lbs/ft)
HARDWARE_WEIGHTS = {
    "3'' Top Bracket": {"qty_base": 4, "weight_grams": 1248},
    "EZ123 Bottom Bracket": {"qty_base": 2, "weight_grams": 1570},
    "3'' L/S": {"qty_base": 8, "weight_grams": 2904},  # Long side
    "3'' S/S": {"qty_base": 2, "weight_grams": 616},   # Short side
    "Step Kit": {"qty_base": 1, "weight_grams": 605},
    "Tek Screws": {"qty_per_panel": 27, "weight_grams_each": 6},  # 108 for 4 panels
}

# Bracket weights (lbs)
BRACKET_WEIGHTS_LBS = {
    "#5 Angle Bracket": 2,
    "#6 Angle Bracket": 2,
    "#7 Angle Bracket": 2,
}

# Aluminum profile weights (lbs/ft)
ALUMINUM_PROFILE_WEIGHTS = {
    "1.5\" Center Rail": 1.488,
    "2\" Center Rail": 2.64,
    "2\" End Rail": 3.13,
    "3\" End Rail": 3.6,
    "Double End Rail": 5.85,
    "2\" Top & Bottom Rail": 2.6875,
    "3\" Top & Bottom Rail": 3.135,
    "Double Top & Bottom Rail": 5.26,
    "Male Rail": 1.25,
    "Female Rail": 1.25,
    "Female Rail with Strut": 1.25,
    "Built-Up Rail": 2.25,
}

# Component weights (lbs/ft)
COMPONENT_WEIGHTS_LBS_FT = {
    "Bottom Retainer 1-3/8\"": 0.1824,
    "Bottom Retainer 1-3/4\"": 0.175,
    "Bottom Retainer 2\"": 0.1513,
    "Bottom Astragal Black": 0.2282,
    "Top Astragal Black": 0.1427,
    "End Cap Seal 24\"": 0.0441,
    "End Cap Seal 21\"": 0.0379,
    "T-Bar": 0.529104,
    "V-Strut": 0.8,
    "Hat Strut GA 20": 0.79,
    "Hat Strut GA 16": 1.05,
    "Lynx Hat Strut GA 16": 1.23,
}

# Window weights by model and size (lbs)
WINDOW_WEIGHTS = {
    "TX380": {"18x8": 5.25, "24x12": 7.375, "34x16": 15.5},
    "TX450": {"18x8": 5.35, "24x12": 8.125, "34x16": 15.5},
    "TX450-20": {"18x8": 5.35, "24x12": 8.125, "34x16": 15.5},
    "TX500": {"18x8": 5.5, "24x12": 8.375, "34x16": 15.5},
    "TX500-20": {"18x8": 5.5, "24x12": 8.375, "34x16": 15.5},
    # Residential — net weights (no cutout subtraction needed)
    # "slim" = 7"-tall Kanata slim window row — see matching comment in
    # part_number_service.RESI_WINDOW_WEIGHTS for the area-scaled estimate.
    "KANATA": {"short": 4.0, "long": 7.0, "slim": 5.6},
    "CRAFT": {"short": 10.0, "long": 10.0},
}

# Window cutout weight reduction (lbs)
WINDOW_CUTOUT_WEIGHTS = {
    "TX380": {"18x8": 1.76, "24x12": 2.375, "34x16": 6.5},
    "TX450": {"18x8": 2.85, "24x12": 2.968, "34x16": 5.73},
    "TX450-20": {"18x8": 2.9, "24x12": 3.13, "34x16": 6.5},
    "TX500": {"18x8": 3.0, "24x12": 3.375, "34x16": 6.5},
    "TX500-20": {"18x8": 3.2, "24x12": 3.5, "34x16": 6.5},
    # Residential weights above are already net — zero cutout
    "KANATA": {"short": 0, "long": 0, "slim": 0},
    "CRAFT": {"short": 0, "long": 0},
}

# Net window weight (window weight - cutout weight)
# Pre-calculated for convenience

# Stocked spring coil diameters (inches) — these are the only coils we carry
STOCKED_COIL_DIAMETERS = [2.0, 2.625, 3.75, 6.0]

# Shaft component widths (inches) — used for fitment validation
_DRUM_WIDTH_DEFAULT = 5.0
_BEARING_END_PLATE_WIDTH = 2.5
_COUPLER_WIDTH = 3.5
_CENTER_BEARING_WIDTH = 2.5
_CLEARANCE_PER_GAP = 0.25
_WINDER_CONE_WIDTHS = {2.0: 3.0, 2.625: 3.5, 3.75: 4.5, 6.0: 6.0}


def _duplex_fits_on_shaft(
    shaft_length_inches: float,
    installed_outer_length: float,
    duplex_pairs: int,
    drum_model: Optional[str] = None,
) -> bool:
    """Fit check for a duplex spring assembly.

    Each duplex pair (outer + inner nested) occupies ONE shaft position
    sized by the outer's installed length and a 6" outer winder cone. The
    inner cone sits inside the outer cone — no extra axial space needed.
    """
    drum = DRUM_TABLE.get(drum_model, {}) if drum_model else {}
    drum_w = drum.get("width", _DRUM_WIDTH_DEFAULT)
    outer_winder_w = _WINDER_CONE_WIDTHS.get(6.0, 6.0)
    num_couplers = max(0, duplex_pairs - 1)
    required = (
        2 * drum_w +                              # 2 drums
        2 * _BEARING_END_PLATE_WIDTH +            # 2 end plates
        num_couplers * _COUPLER_WIDTH +
        num_couplers * _CENTER_BEARING_WIDTH +
        duplex_pairs * outer_winder_w +           # one outer winder per pair
        duplex_pairs * installed_outer_length +   # one outer spring per pair
        (4 + duplex_pairs + num_couplers) * _CLEARANCE_PER_GAP
    )
    return required <= shaft_length_inches


def _ssc_torsion_fits(door_width_inches: float, installed_length: float, positions: int) -> bool:
    """Service Spring's torsion-width check (Engineering.checkTorsionWidth):
    (spring length + turns x wire) x number of springs/nests + 24" must be
    no wider than the door."""
    return installed_length * positions + 24 <= door_width_inches


def _springs_fit_on_shaft(
    door_width_inches: int,
    spring_length: float,
    spring_qty: int,
    coil_diameter: float,
    drum_model: str = None,
    turns: float = 0.0,
    wire_diameter: float = 0.0,
) -> bool:
    """Quick check: do the springs + shaft components fit within the door width?

    Spring length passed in is the Canimex *manufactured* length; on the
    shaft the spring grows by `turns × wire_diameter` once it's wound up
    to its preload. We use that installed length for the fit math so a
    high-cycle/high-turn spring doesn't get a green light at install
    time only to overrun the shaft after winding.

    Drum width comes from DRUM_TABLE per model (D400 ~ 4.5", D6375/D800 ~
    8", verticals up to 9.5"). Falling back to a 5" default for unknown
    models keeps legacy paths working.
    """
    winder_w = _WINDER_CONE_WIDTHS.get(coil_diameter, 3.0)
    num_couplers = max(0, (spring_qty // 2) - 1)
    drum = DRUM_TABLE.get(drum_model, {}) if drum_model else {}
    drum_w = drum.get("width", _DRUM_WIDTH_DEFAULT)
    installed_spring_length = spring_length + (turns * wire_diameter if turns and wire_diameter else 0)
    required = (
        2 * drum_w +                          # 2 drums (model-specific)
        2 * _BEARING_END_PLATE_WIDTH +        # 2 end bearings
        num_couplers * _COUPLER_WIDTH +       # shaft couplers
        num_couplers * _CENTER_BEARING_WIDTH + # center bearing plates
        spring_qty * winder_w +               # winder cones
        spring_qty * installed_spring_length + # springs (installed/wound)
        (2 + 2 + spring_qty + spring_qty + num_couplers) * _CLEARANCE_PER_GAP  # gaps
    )
    # The shaft is the door width plus 6" + 12" of overhang, not the opening.
    shaft_length = door_width_inches + SHAFT_OVERHANG_IN
    return required <= shaft_length


# Drum selection table
# Format: {drum_model: {max_height, max_weight, offset, cables, lift, radius, width}}
# `width` is axial footprint of the drum on the shaft in inches — needed for
# the spring/shaft fit check. Larger drums (D6375, D800-120, vertical-lift
# 1100/1350) take more shaft length.
def _spring_sellable(wire: float, coil: float) -> bool:
    """True when BC sells the exact oil-tempered SP11 spring (both winds).

    The calculator must only propose springs we can quote as-is: the parts
    service's wire step-up keeps the computed length, so a non-sellable pick
    becomes a heavier, over-strong spring on the quote. Returns True when the
    item cache isn't loaded (tests / cold start) so selection still works.
    """
    try:
        from app.services.bc_part_number_mapper import get_bc_mapper
        mapper = get_bc_mapper()
    except Exception:
        return True
    if not mapper.spring_items:
        return True
    lh = mapper.get_spring_part_number(wire, coil, "LH").part_number
    rh = mapper.get_spring_part_number(wire, coil, "RH").part_number
    return lh in mapper.spring_items and rh in mapper.spring_items


def _cones_fit_shaft(obj, bore: float) -> bool:
    """True when every coil on this candidate has a winder for ``bore``.

    A 1" plug does not go on a 1-1/4" bar. Coils with no 1-1/4" card
    (3-3/4" and smaller) stay off those doors.
    """
    if bore <= 1.01:
        return True
    try:
        from app.services.bc_part_number_mapper import get_bc_mapper
        mapper = get_bc_mapper()
    except Exception:
        return True
    if not getattr(mapper, "WINDER_SETS", None):
        return True
    coils = []
    sel = obj.selection if isinstance(obj, DoorCalculatorService._DuplexCandidate) else obj
    coils.append(getattr(sel, "coil_diameter", None))
    if getattr(sel, "is_duplex", False) or isinstance(obj, DoorCalculatorService._DuplexCandidate):
        coils.append(getattr(sel, "inner_coil_diameter", None))
    for coil in coils:
        if coil is None:
            return False
        closest = min(mapper.COIL_SIZE_CODES, key=lambda c: abs(c - coil))
        for hand in ("LH", "RH"):
            if (closest, bore, hand) not in mapper.WINDER_SETS:
                return False
    return True


def _is_393_wire(wire: float) -> bool:
    return any(abs(wire - target) <= 0.004 for target in WIRE_393_TARGETS)


def _cone_pair_cost(coil: float, hands: int) -> float:
    """Dollar cost of ``hands`` winding-cone sets at this coil.

    Prefers the price book (the LH card; LH and RH are the same price on the
    live book). Falls back to the published cone prices so 3-3/4" still beats
    6" when the book is empty.
    """
    from app.services import spring_pricing
    from app.services.bc_part_number_mapper import get_bc_mapper

    cost = None
    try:
        mapper = get_bc_mapper()
        pn = mapper.get_winder_stationary_set(coil, 1.0, "LH").part_number
        cost = spring_pricing.price_of(pn)
    except Exception:
        cost = None
    if cost is None:
        closest = min(_CONE_FALLBACK_USD, key=lambda c: abs(c - coil))
        cost = _CONE_FALLBACK_USD[closest]
    return float(cost) * hands


def _candidate_facts(obj) -> dict:
    """Fields the ranker needs, from a SpringResult, SpringSelection, or duplex adapter."""
    if isinstance(obj, DoorCalculatorService._DuplexCandidate):
        obj = obj.selection
    is_duplex = bool(getattr(obj, "is_duplex", False))
    qty = getattr(obj, "quantity", None)
    if qty is None:
        qty = obj.spring_quantity
    wire = obj.wire_diameter
    coil = obj.coil_diameter
    length = obj.length
    turns = getattr(obj, "turns", 0) or 0
    ippt = getattr(obj, "ippt", None)
    mip = getattr(obj, "mip_per_spring", None)
    if is_duplex:
        pairs = getattr(obj, "duplex_pairs", 0) or max(1, qty // 2)
        inner_wire = obj.inner_wire_diameter
        inner_coil = obj.inner_coil_diameter or 3.75
        inner_length = obj.inner_length or 0
        outer_lb = calculate_spring_weight(wire, coil, length) * pairs
        inner_lb = calculate_spring_weight(inner_wire, inner_coil, inner_length) * pairs
        steel = outer_lb + inner_lb
        # One cone set per spring, outer and inner.
        cones = _cone_pair_cost(coil, pairs) + _cone_pair_cost(inner_coil, pairs)
        wires = (wire, inner_wire)
    else:
        pairs = 0
        per = getattr(obj, "weight", None)
        if not per:
            per = calculate_spring_weight(wire, coil, length)
        steel = per * qty
        hands = 1 if qty <= 1 else qty
        cones = _cone_pair_cost(coil, hands)
        wires = (wire,)
    achieved = getattr(obj, "achieved_cycles", 0) or 0
    if not achieved and mip:
        achieved = spring_calculator.achieved_cycle_life(wire, mip)
    if not achieved:
        achieved = getattr(obj, "cycle_life", None) or getattr(obj, "cycles", 0) or 0
    return {
        "wire": wire,
        "coil": coil,
        "length": length,
        "qty": qty,
        "turns": turns,
        "ippt": ippt,
        "mip": mip,
        "steel": steel,
        "cones": cones,
        "achieved": achieved,
        "is_duplex": is_duplex,
        "is_393": any(_is_393_wire(w) for w in wires if w),
        "pairs": pairs,
    }


def portal_set_cost(obj) -> Optional[float]:
    """Portal price of this candidate, or None when its spring SKU has none."""
    if isinstance(obj, DoorCalculatorService._DuplexCandidate):
        obj = obj.selection
    qty = getattr(obj, "quantity", None)
    if qty is None:
        qty = obj.spring_quantity
    return spring_pricing.portal_replacement_cost(
        obj.wire_diameter,
        obj.coil_diameter,
        obj.length,
        qty,
        is_duplex=bool(getattr(obj, "is_duplex", False)),
        inner_wire_diameter=getattr(obj, "inner_wire_diameter", None),
        inner_coil_diameter=getattr(obj, "inner_coil_diameter", None),
        inner_length=getattr(obj, "inner_length", None),
        duplex_pairs=getattr(obj, "duplex_pairs", 0) or 0,
    )


def spring_rank_key(obj, target_cycles: int, stocked: bool = False):
    """Joey's Nov 16 2026 order, with portal prices on the cost tiebreak.

    1. Meets the requested cycle life, and stays inside a shippable length.
    2. Closest rated life to that target (10k unless the quote asked for more).
    3. .393 wire almost never — it only wins when nothing else qualifies.
    4. A coil that has a winding cone, then the portal price of the set
       (spring price × inches × count, plus cones that have a portal price).
       A spring with no portal price sorts after the priced options. No
       $2.30/lb figure is invented for it.
    5. Least steel, then lighter wire, then more springs.
    6. A stocked BC spring breaks a remaining tie.
    """
    facts = _candidate_facts(obj)
    meets = facts["achieved"] >= target_cycles and facts["achieved"] > 0
    practical = facts["length"] <= MAX_PRACTICAL_SPRING_LENGTH
    if meets and practical:
        band = 0
    elif meets:
        band = 1
    else:
        band = 2
    portal_cost = portal_set_cost(obj)
    # 1.75" has no winding cone. A 2" spring at the same cycle life is the
    # one we can actually build; a few ounces of steel must not pick 1.75".
    has_cone = any(abs(facts["coil"] - coil) < 0.01 for coil in (2.0, 2.625, 3.75, 6.0))
    return (
        band,
        abs(facts["achieved"] - target_cycles),
        1 if facts["is_393"] else 0,
        0 if has_cone else 1,
        0 if portal_cost is not None else 1,
        round(portal_cost, 2) if portal_cost is not None else 0,
        round(facts["steel"], 2),
        round(facts["wire"], 4),
        -facts["qty"],
        0 if stocked else 1,
        round(facts["length"], 2),
    )


# Regular springs longer than this carry a quote warning.
_DUPLEX_FALLBACK_LENGTH = 60.0


def _duplex_only_if_needed(candidates, target_cycles: int):
    """Drop duplex options when a regular spring layout already works:
    meets ``target_cycles`` and is no longer than 60"."""
    def _is_duplex(c):
        if isinstance(c, DoorCalculatorService._DuplexCandidate):
            return True
        return bool(getattr(c, "is_duplex", False))

    regular_ok = False
    for c in candidates:
        if _is_duplex(c):
            continue
        facts = _candidate_facts(c)
        if facts["achieved"] >= target_cycles and facts["length"] <= _DUPLEX_FALLBACK_LENGTH:
            regular_ok = True
            break
    if regular_ok:
        candidates = [c for c in candidates if not _is_duplex(c)]
    # Prefer anything that meets the target without the 60" warning
    # (e.g. 4 duplex nests at 40" over 2 nests at 75").
    short = [
        c for c in candidates
        if _candidate_facts(c)["achieved"] >= target_cycles
        and _candidate_facts(c)["length"] <= _DUPLEX_FALLBACK_LENGTH
    ]
    return short or candidates


def _duplex_shares(obj, positions: int, ippt: float):
    """Outer/inner share of a nest's torque, by rate (same as sizing)."""
    inner_wire = getattr(obj, "inner_wire_diameter", None)
    if inner_wire and ippt and positions:
        nest = spring_calculator.duplex_nest(
            obj.wire_diameter, inner_wire, positions, ippt,
            outer_coil=obj.coil_diameter or 6.0,
            inner_coil=getattr(obj, "inner_coil_diameter", None) or 3.75,
        )
        if nest:
            return nest["outer_share"], nest["inner_share"]
    return 0.6, 0.4


def spring_cycle_estimate(obj) -> dict:
    """Stress-based cycle life for one spring option.

    A regular spring is stressed at IPPT × turns / quantity: the torque on
    each spring with the door closed. In a duplex nest the outer and inner
    share the position torque by rate (duplex_nest). The shorter life governs.
    """
    if isinstance(obj, DoorCalculatorService._DuplexCandidate):
        obj = obj.selection
    empty = {"estimated_cycles": 0, "corrected_stress_psi": None}
    is_duplex = bool(getattr(obj, "is_duplex", False))
    ippt = getattr(obj, "ippt", None) or 0
    turns = getattr(obj, "turns", None) or 0
    if is_duplex:
        qty = getattr(obj, "quantity", None) or getattr(obj, "spring_quantity", 0) or 0
        pairs = getattr(obj, "duplex_pairs", 0) or max(1, qty // 2)
        if not ippt or not turns or not pairs:
            return empty
        position = ippt * turns / pairs
        outer_share, inner_share = _duplex_shares(obj, pairs, ippt)
        lives = []
        outer_cycles, outer_stress = spring_calculator.estimated_cycle_life(
            obj.wire_diameter, obj.coil_diameter, outer_share * position,
        )
        if outer_cycles:
            lives.append((outer_cycles, outer_stress))
        inner_wire = getattr(obj, "inner_wire_diameter", None)
        if inner_wire:
            inner_cycles, inner_stress = spring_calculator.estimated_cycle_life(
                inner_wire,
                getattr(obj, "inner_coil_diameter", None) or 3.75,
                inner_share * position,
            )
            if inner_cycles:
                lives.append((inner_cycles, inner_stress))
        if not lives:
            return empty
        cycles, stress = min(lives, key=lambda pair: pair[0])
        return {"estimated_cycles": cycles, "corrected_stress_psi": round(stress)}
    mip = getattr(obj, "mip_per_spring", None)
    qty = getattr(obj, "quantity", None)
    if qty is None:
        qty = getattr(obj, "spring_quantity", None)
    if not mip and ippt and turns and qty:
        mip = ippt * turns / qty
    wire = getattr(obj, "wire_diameter", None)
    coil = getattr(obj, "coil_diameter", None)
    if not mip or not wire or not coil:
        return empty
    cycles, stress = spring_calculator.estimated_cycle_life(wire, coil, mip)
    return {
        "estimated_cycles": cycles,
        "corrected_stress_psi": round(stress) if stress else None,
    }


def attach_cycle_estimate(selection):
    """Write the stress-based life onto a SpringSelection and its top option."""
    if selection is None:
        return None
    estimate = spring_cycle_estimate(selection)
    selection.estimated_cycles = estimate["estimated_cycles"]
    selection.corrected_stress_psi = estimate["corrected_stress_psi"]
    if selection.alternatives:
        top = selection.alternatives[0]
        same = (
            abs((top.get("wire_diameter") or 0) - (selection.wire_diameter or 0)) < 1e-6
            and abs((top.get("coil_diameter") or 0) - (selection.coil_diameter or 0)) < 1e-6
            and top.get("quantity") == selection.quantity
        )
        if same:
            top["estimated_cycles"] = selection.estimated_cycles
            top["corrected_stress_psi"] = selection.corrected_stress_psi
        else:
            # BC resolution sold a different wire than the ranked row.
            # The first row is the spring that goes on the parts list.
            selection.alternatives[0] = {
                **top,
                "quantity": selection.quantity,
                "wire_diameter": selection.wire_diameter,
                "coil_diameter": selection.coil_diameter,
                "length": round(selection.length, 2),
                "cycles": selection.cycles,
                "estimated_cycles": selection.estimated_cycles,
                "corrected_stress_psi": selection.corrected_stress_psi,
                "ippt": selection.ippt,
                "turns": selection.turns,
            }
    return selection


def spring_option_payload(obj, stocked: bool = False) -> dict:
    """One ranked option for the specs panel and SpringFinder."""
    facts = _candidate_facts(obj)
    estimate = spring_cycle_estimate(obj)
    payload = {
        "quantity": facts["qty"],
        "wire_diameter": facts["wire"],
        "coil_diameter": facts["coil"],
        "length": round(facts["length"], 2),
        "ippt": round(facts["ippt"], 2) if facts["ippt"] else None,
        "turns": facts["turns"],
        "cycles": facts["achieved"],
        "estimated_cycles": estimate["estimated_cycles"],
        "corrected_stress_psi": estimate["corrected_stress_psi"],
        "wire_lb": round(facts["steel"], 2),
        "portal_price": portal_set_cost(obj),
        "stocked": stocked,
        "is_duplex": facts["is_duplex"],
    }
    if facts["is_duplex"] and not isinstance(obj, DoorCalculatorService._DuplexCandidate):
        payload["inner_wire_diameter"] = getattr(obj, "inner_wire_diameter", None)
        payload["inner_length"] = getattr(obj, "inner_length", None)
    elif isinstance(obj, DoorCalculatorService._DuplexCandidate):
        sel = obj.selection
        payload["inner_wire_diameter"] = sel.inner_wire_diameter
        payload["inner_length"] = sel.inner_length
    return payload


# Duplex shaft positions to try. Each position is one 6" outer + one 3-3/4"
# inner nested together; positions must be even so they split evenly LH/RH.
DUPLEX_POSITION_COUNTS = (2, 4, 6, 8)

DRUM_TABLE = {
    # Standard Lift Drums
    "D400-96":   {"max_height": 96,  "max_weight": 530,  "offset": 3.375, "cables": [0.125, 0.125],     "lift": "standard", "radius": 12, "width": 4.5},
    "D400-144":  {"max_height": 144, "max_weight": 750,  "offset": 3.375, "cables": [0.125, 0.15625],   "lift": "standard", "radius": 12, "width": 4.5},
    "D525-216":  {"max_height": 216, "max_weight": 1500, "offset": 4.375, "cables": [0.15625, 0.1875],  "lift": "standard", "radius": 15, "width": 5.5},
    "D800-384":  {"max_height": 384, "max_weight": 2200, "offset": 5.0,   "cables": [0.1875, 0.25],     "lift": "standard", "radius": 15, "width": 7.0},
    # High Lift Drums
    "D400-54":   {"max_height": 174, "max_weight": 550,  "offset": 4.375, "cables": [0.125, 0.15625],   "lift": "high",     "radius": 12, "width": 5.0},
    "D525-54":   {"max_height": 234, "max_weight": 1000, "offset": 4.375, "cables": [0.15625, 0.1875],  "lift": "high",     "radius": 15, "width": 6.0},
    "D575-120":  {"max_height": 264, "max_weight": 1000, "offset": 5.0,   "cables": [0.15625, 0.1875],  "lift": "high",     "radius": 15, "width": 6.5},
    "D6375-164": {"max_height": 393, "max_weight": 1600, "offset": 6.0,   "cables": [0.1875, 0.25],     "lift": "high",     "radius": 15, "width": 8.0},
    "D800-120":  {"max_height": 384, "max_weight": 2200, "offset": 6.0,   "cables": [0.1875, 0.25],     "lift": "high",     "radius": 15, "width": 8.0},
    # Vertical Lift Drums
    "850-132":   {"max_height": 132, "max_weight": 850,  "offset": 5.0,   "cables": [0.15625, 0.1875],  "lift": "vertical", "radius": 15, "width": 6.5},
    "1100-216":  {"max_height": 216, "max_weight": 1000, "offset": 6.0,   "cables": [0.15625, 0.1875],  "lift": "vertical", "radius": 15, "width": 8.0},
    "1350-336":  {"max_height": 336, "max_weight": 2200, "offset": 7.0,   "cables": [0.1875, 0.25],     "lift": "vertical", "radius": 15, "width": 9.5},
}

# Spring Maximum Inch Pound (MIP) Capacity Table
# Format: wire_diameter -> {cycles: MIP_capacity}
SPRING_MIP_TABLE = {
    0.218: {10000: 247, 15000: 229, 25000: 206, 50000: 177, 100000: 153},
    0.225: {10000: 268, 15000: 249, 25000: 224, 50000: 193, 100000: 166},
    0.234: {10000: 298, 15000: 276, 25000: 249, 50000: 214, 100000: 184},
    0.243: {10000: 337, 15000: 309, 25000: 279, 50000: 240, 100000: 206},
    0.250: {10000: 358, 15000: 332, 25000: 300, 50000: 257, 100000: 222},
    0.262: {10000: 411, 15000: 381, 25000: 343, 50000: 295, 100000: 254},
    0.273: {10000: 458, 15000: 425, 25000: 383, 50000: 329, 100000: 283},
    0.283: {10000: 506, 15000: 470, 25000: 424, 50000: 364, 100000: 313},
    0.295: {10000: 569, 15000: 527, 25000: 476, 50000: 408, 100000: 352},
    0.306: {10000: 633, 15000: 587, 25000: 529, 50000: 454, 100000: 391},
    0.312: {10000: 668, 15000: 619, 25000: 559, 50000: 480, 100000: 413},
    0.319: {10000: 710, 15000: 659, 25000: 594, 50000: 510, 100000: 439},
    0.331: {10000: 784, 15000: 727, 25000: 656, 50000: 563, 100000: 485},
    0.343: {10000: 871, 15000: 808, 25000: 729, 50000: 626, 100000: 538},
    0.362: {10000: 1011, 15000: 937, 25000: 845, 50000: 726, 100000: 625},
    0.375: {10000: 1111, 15000: 1030, 25000: 929, 50000: 798, 100000: 687},
    0.393: {10000: 1273, 15000: 1181, 25000: 1065, 50000: 914, 100000: 787},
    0.406: {10000: 1388, 15000: 1287, 25000: 1161, 50000: 997, 100000: 858},
    0.437: {10000: 1708, 15000: 1584, 25000: 1428, 50000: 1227, 100000: 1056},
}

# Spring coil diameters and their corresponding cycle counts
COIL_CYCLES = {
    2.0: {10000: 1, 15000: 2},
    2.625: {10000: 2, 15000: 2, 25000: 3, 50000: 4},
    3.75: {10000: 3, 15000: 3, 25000: 4, 50000: 4, 100000: 6},
    6.0: {25000: 4, 50000: 4, 100000: 8},
}

# Dead coil factors for spring calculation
DEAD_COIL_FACTORS = {
    # Coil diameter -> Factor 1 (< 3.5"), Factor 2 (>= 3.5")
    2.0: (1.09, 0.66),
    2.625: (1.13, 0.68),
    3.75: (1.17, 0.70),
    6.0: (1.22, 0.73),
}

# Thermalex Strutting Chart (commercial doors only)
# 2D lookup: width breakpoints (rows) × height breakpoints (columns) → strut count
# Strut TYPE determined by height column:
#   Height ≤ 121" (10'-1") → 20 gauge hat struts
#   Height 145"-217" (12'-1" to 18'-1") → 16 gauge hat struts
#   Height ≥ 241" (20'-1") → Z struts
THERMALEX_STRUT_WIDTH_BREAKS = [98, 110, 122, 134, 146, 158, 170, 182, 194, 206, 218, 230, 242, 254, 266, 278, 290, 302, 314]
THERMALEX_STRUT_HEIGHT_BREAKS = [98, 121, 145, 169, 193, 217, 241, 265, 289, 313]
THERMALEX_STRUT_TABLE = [
    # 98  121  145  169  193  217  241  265  289  313   ← door height (inches)
    [  0,   0,   0,   0,   0,   0,   0,  12,  13,  14],  #  98" width (8'-2")
    [  0,   0,   0,   0,   0,   0,   0,  12,  13,  14],  # 110" (9'-2")
    [  0,   0,   0,   0,   0,   0,   0,  12,  13,  14],  # 122" (10'-2")
    [  0,   0,   0,   0,   0,   0,   0,  12,  13,  14],  # 134" (11'-2")
    [  0,   0,   0,   0,   0,   0,   0,  12,  13,  14],  # 146" (12'-2")
    [  0,   0,   0,   0,   0,   0,   0,  12,  13,  14],  # 158" (13'-2")
    [  0,   0,   0,   0,   0,   0,   0,  12,  13,  14],  # 170" (14'-2")
    [  0,   0,   0,   0,   5,   6,   7,  12,  13,  14],  # 182" (15'-2")
    [  0,   0,   0,   5,   5,   6,   7,  12,  13,  14],  # 194" (16'-2")
    [  3,   4,   4,   5,   5,   6,   7,  12,  13,  14],  # 206" (17'-2")
    [  3,   4,   4,   5,   5,   6,   7,  12,  13,  14],  # 218" (18'-2")
    [  3,   4,   4,   5,   5,   6,   7,  12,  13,  14],  # 230" (19'-2")
    [  3,   4,   4,   5,   5,   6,   7,  12,  13,  14],  # 242" (20'-2")
    [  4,   5,   6,   7,   8,   9,  10,  12,  13,  14],  # 254" (21'-2")
    [  4,   5,   6,   7,   8,   9,  10,  12,  13,  14],  # 266" (22'-2")
    [  4,   5,   6,   7,   8,   9,  10,  12,  13,  14],  # 278" (23'-2")
    [  4,   5,   6,   7,   8,   9,  10,  12,  13,  14],  # 290" (24'-2")
    [  5,   6,   7,   8,   9,  10,  11,  12,  13,  14],  # 302" (25'-2")
    [  5,   6,   7,   8,   9,  10,  11,  12,  13,  14],  # 314" (26'-2"+)
]
# Strut weight per foot by type
STRUT_WEIGHT_PER_FT = {
    "20ga": 0.8025,   # from BC: 12.84 lbs / 16' = 0.8025
    "16ga": 1.0594,   # from BC: 25.425 lbs / 24' = 1.05938
    "z": 2.446,
}

# Lift type configurations
# NOTE: 12" radius tracks are ONLY available in 2" track (not 3")
# Low headroom comes in 2" (heights 7'–14') and 3" (heights 8'–20') kits.
# The mapper picks TR{02|03}-LHR-{height}; track-availability step-up handles
# the 7'-door + 3"-LHR case by rounding up to the smallest available height.
LIFT_TYPES = {
    "standard_15": {"name": "Standard Lift 15'' Radius", "radius": 15, "type": "standard", "allowed_track_sizes": [2, 3]},
    "standard_12": {"name": "Standard Lift 12'' Radius", "radius": 12, "type": "standard", "allowed_track_sizes": [2]},
    "low_headroom": {"name": "Low Headroom", "radius": 15, "type": "low_headroom", "allowed_track_sizes": [2, 3]},
    "high_lift": {"name": "High Lift", "radius": 15, "type": "high", "allowed_track_sizes": [2, 3]},
    "vertical": {"name": "Vertical Lift", "radius": None, "type": "vertical", "allowed_track_sizes": [2, 3]},
}


# ============================================================================
# DATA CLASSES
# ============================================================================

@dataclass
class DoorDimensions:
    """Door dimensions in inches"""
    width: int
    height: int

    @property
    def width_ft(self) -> float:
        return self.width / 12

    @property
    def height_ft(self) -> float:
        return self.height / 12

    @property
    def area_sqft(self) -> float:
        return (self.width * self.height) / 144


@dataclass
class PanelConfiguration:
    """Panel/section configuration"""
    total_sections: int
    sections_21: int
    sections_24: int
    gauge: int = 20  # 20 or 16
    end_caps: int = 1  # 1 = single, 2 = double
    heavy_duty_hinges: bool = False
    note: Optional[str] = None


@dataclass
class WeightBreakdown:
    """Door weight breakdown in lbs"""
    steel_weight: float = 0.0
    aluminum_weight: float = 0.0
    glazing_weight: float = 0.0
    hardware_weight: float = 0.0
    strut_weight: float = 0.0
    total_weight: float = 0.0

    def calculate_total(self):
        self.total_weight = (
            self.steel_weight +
            self.aluminum_weight +
            self.glazing_weight +
            self.hardware_weight +
            self.strut_weight
        )


@dataclass
class SpringSelection:
    """Spring configuration

    For duplex springs: outer spring is on 6" coil, inner spring is on 3.75" coil,
    nested inside the outer spring. duplex_pairs indicates how many shaft positions
    have duplex springs (each pair = 1 outer + 1 inner).
    """
    quantity: int  # Total spring count (for duplex: duplex_pairs * 2)
    coil_diameter: float  # Outer coil diameter (or only coil for non-duplex)
    wire_diameter: float  # Outer wire diameter (or only wire for non-duplex)
    length: float  # Outer spring length
    cycles: int
    turns: float
    galvanized: bool = False
    is_duplex: bool = False
    inner_coil_diameter: Optional[float] = None  # 3.75" for duplex
    inner_wire_diameter: Optional[float] = None
    inner_length: Optional[float] = None
    duplex_pairs: int = 0  # Number of shaft positions with duplex (each has outer+inner)
    # When True the spring assembly uses a tandem shaft (a second shaft
    # coupled to the primary one) to fit twice the springs. Drums stay
    # on the primary shaft; the tandem holds the extra spring positions.
    is_tandem: bool = False
    ippt: Optional[float] = None
    # Stress-based life of this spring (nearest 100). Not the cycle target.
    estimated_cycles: int = 0
    corrected_stress_psi: Optional[float] = None
    # Up to three other assemblies that also met the rules, best first.
    # Each entry has ippt, turns, cycles, estimated_cycles and wire_lb.
    alternatives: List[dict] = field(default_factory=list)


@dataclass
class DrumSelection:
    """Drum configuration"""
    model: str
    offset: float
    cable_diameter: float
    cable_length: float
    # Why this drum, for the specs panel. Not a customer quote line.
    reason: str = ""


@dataclass
class ShaftConfiguration:
    """Shaft configuration"""
    diameter: str  # "1" or "1-1/4"
    length: float
    pieces: int = 2
    coupler_qty: int = 1
    shaft_type: str = "solid"  # "tube", "solid", or "1-1/4"
    operator_length: float = None  # longer operator-side shaft (None = same as length)


@dataclass
class TrackConfiguration:
    """Track configuration"""
    size: int  # 2 or 3 inches
    vertical_length: float
    horizontal_length: float
    radius: int  # 12 or 15 degrees
    lift_type: str


@dataclass
class HardwareList:
    """Hardware component list"""
    hinges: Dict[str, int] = field(default_factory=dict)
    brackets: Dict[str, int] = field(default_factory=dict)
    bolts: Dict[str, int] = field(default_factory=dict)
    struts: Dict[str, int] = field(default_factory=dict)
    other: Dict[str, int] = field(default_factory=dict)
    z_strut_lengths: Optional[List[int]] = None  # Z strut piece lengths per strut (inches), only for Z struts


@dataclass
class DoorCalculation:
    """Complete door calculation result"""
    dimensions: DoorDimensions
    panel_config: PanelConfiguration
    weight: WeightBreakdown
    springs: Optional[SpringSelection] = None
    drums: Optional[DrumSelection] = None
    shaft: Optional[ShaftConfiguration] = None
    track: Optional[TrackConfiguration] = None
    hardware: Optional[HardwareList] = None
    warnings: List[str] = field(default_factory=list)


# ============================================================================
# DOOR CALCULATOR SERVICE
# ============================================================================

class DoorCalculatorService:
    """
    Comprehensive door calculation service.
    Calculates all door components based on Thermalex formulas.
    """

    class _DuplexCandidate:
        """Adapter so a duplex SpringSelection sorts alongside regular
        SpringCalculation candidates in the unfiltered fallback path."""
        def __init__(self, sel):
            self.selection = sel
            # Use the longer of outer/inner for shaft-fit considerations
            self.length = max(sel.length, sel.inner_length or 0)
            self.spring_quantity = sel.quantity
            self.coil_diameter = sel.coil_diameter
            self.wire_diameter = sel.wire_diameter
            self.cycle_life = sel.cycles
            self.turns = sel.turns

    def __init__(self):
        self.model_weights = DOOR_MODEL_WEIGHTS
        self.section_table = SECTION_HEIGHT_TABLE
        self.drum_table = DRUM_TABLE
        self.spring_mip = SPRING_MIP_TABLE

    # Coil IDs Open Distribution sells. 1-3/4" is not carried.
    _STOCKED_COILS = (2.0, 2.625, 3.75, 6.0)
    _LIGHT_DOOR_LBS = 250.0
    _LIGHT_WIRES = (0.1920, 0.2070)
    _LIGHT_COILS = (2.0,)

    def _enumerate_spring_candidates(
        self,
        door_weight: float,
        height_inches: int,
        track_radius: int,
        spring_qty: int,
        target_cycles: int,
        drum_model: Optional[str],
        high_lift_inches: int,
        low_headroom: bool = False,
        door_weight_for_wires: float = 0,
    ) -> List[Any]:
        """Every (coil, wire) that meets MIP at target_cycles for this spring count.

        The caller filters these by shaft fit and then picks on cost. Wires are
        taken from the Canimex divider table, so a pairing may still have no BC
        SKU — the cost model returns None for those and they drop out.
        """
        from app.services.spring_calculator_service import is_unsold_coil

        candidates = []
        coils = [c for c in self._STOCKED_COILS if not is_unsold_coil(c)]
        if door_weight_for_wires <= self._LIGHT_DOOR_LBS:
            coils = list(self._LIGHT_COILS) + [c for c in coils if c not in self._LIGHT_COILS]
        for coil in coils:
            for wire in sorted(spring_calculator.mip_capacity.keys()):
                # Wire/coil pairing must exist in the Canimex divider table
                if coil not in spring_calculator.dividers.get(wire, {}):
                    continue
                light_wire = (
                    door_weight_for_wires <= self._LIGHT_DOOR_LBS
                    and coil in self._LIGHT_COILS
                    and any(abs(wire - lw) < 0.0001 for lw in self._LIGHT_WIRES)
                )
                if not light_wire and not _spring_sellable(wire, coil):
                    continue
                result = spring_calculator.calculate_spring(
                    door_weight=door_weight,
                    door_height=height_inches,
                    track_radius=track_radius,
                    spring_qty=spring_qty,
                    wire_diameter=wire,
                    coil_diameter=coil,
                    target_cycles=target_cycles,
                    drum_model=drum_model,
                    high_lift_inches=high_lift_inches,
                    low_headroom=low_headroom,
                )
                if result is None:
                    continue
                # A snap can land on a wire this coil does not actually sell
                # (.375 x 3.75" has no SP11). Drop it. .192 and .207 on a light
                # door are kept even though BC has no SKU: stepping them up to
                # .218 changes the cycle life, which is the bug.
                light_result = (
                    door_weight_for_wires <= self._LIGHT_DOOR_LBS
                    and result.coil_diameter in self._LIGHT_COILS
                    and any(abs(result.wire_diameter - lw) < 0.0001 for lw in self._LIGHT_WIRES)
                )
                if not light_result and not _spring_sellable(result.wire_diameter, result.coil_diameter):
                    continue
                # Capacity is checked on the wire we would sell. A snap from
                # 0.2375/.4305 changes that wire and its length; the pre-snap
                # capacity must not be used.
                capacity = spring_calculator.get_mip_capacity(result.wire_diameter, target_cycles)
                if capacity is None or capacity < result.mip_per_spring:
                    continue
                candidates.append(result)
        return candidates

    def _candidate_is_stocked(self, obj, inventory: Optional[Dict[str, List[str]]]) -> bool:
        """True when this wire/coil is in the BC on-hand feed. Tiebreak only."""
        if not inventory:
            return False
        if isinstance(obj, self._DuplexCandidate):
            obj = obj.selection
        coil = obj.coil_diameter
        wire = obj.wire_diameter
        keys = {f"{coil:.1f}", f"{coil:.2f}", str(coil), str(int(coil)) if coil == int(coil) else str(coil)}
        # Inventory keys are "2.0", "2.625", "3.75", "6.0".
        wires = []
        for key, vals in inventory.items():
            try:
                if abs(float(key) - float(coil)) < 0.02:
                    wires.extend(vals)
            except (TypeError, ValueError):
                continue
        if not wires and not any(k in inventory for k in keys):
            return False
        for raw in wires:
            try:
                if abs(normalize_wire_diameter(float(raw)) - wire) <= 0.006:
                    return True
            except (TypeError, ValueError):
                continue
        return False

    def _cost_of(self, obj) -> Optional[float]:
        """Assembly cost of any spring candidate, or None if a part isn't priced.

        Handles all three shapes both selection paths produce:
        - `_DuplexCandidate` (unfiltered path adapter) — unwrapped to its
          SpringSelection, which carries the full inner-spring specs;
        - raw SpringResult (unfiltered candidates) — `.spring_quantity`, no duplex;
        - SpringSelection (inventory candidates) — `.quantity`, `.is_duplex`, inner_*.
        """
        if isinstance(obj, self._DuplexCandidate):
            obj = obj.selection
        qty = getattr(obj, "quantity", None)
        if qty is None:
            qty = obj.spring_quantity
        return portal_set_cost(obj)

    def calculate_door(
        self,
        door_model: str,
        width_inches: int,
        height_inches: int,
        lift_type: str = "standard_15",
        track_size: int = 3,
        window_type: Optional[str] = None,
        window_qty: int = 0,
        double_end_caps: bool = False,
        heavy_duty_hinges: bool = False,
        target_cycles: int = 10000,
        shaft_type: str = "auto",  # 'auto', 'single', 'split'
        spring_inventory: Optional[Dict[str, List[str]]] = None,  # stocked coil/wire combos
        high_lift_inches: Optional[int] = None,  # extra inches above door for high_lift
        door_type: str = "commercial",  # 'residential' or 'commercial'
        door_weight: Optional[float] = None,  # measured/weighed, for brands with no chart
        **kwargs,
    ) -> DoorCalculation:
        """
        Calculate complete door configuration.

        Args:
            door_model: TX380, TX450, TX450-20, TX500, TX500-20
            width_inches: Door width in inches
            height_inches: Door height in inches
            lift_type: standard_15, standard_12, lhr_front, lhr_rear, high_lift, vertical
            track_size: 2 or 3 inches
            window_type: "18x8", "24x12", "34x16" or None
            window_qty: Number of windows
            double_end_caps: Use double end caps/hinges
            heavy_duty_hinges: Use heavy duty hinges
            target_cycles: Spring cycle count (10000, 15000, 25000, 50000, 100000)

        Returns:
            DoorCalculation with all calculated components
        """
        dimensions = DoorDimensions(width=width_inches, height=height_inches)
        warnings = []

        # Normalize door model
        door_model = door_model.upper().replace(" ", "-")
        is_aluminum = door_model in ("AL976", "PANORAMA", "SOLALITE", "AL-SWD", "ALSWD")
        has_chart = is_aluminum or door_model in self.model_weights
        measured = door_weight if door_weight is not None else kwargs.get("measured_weight")
        weight_required = False
        if not has_chart and not measured:
            weight_required = True
            warnings.append(
                f"WEIGHT REQUIRED: '{door_model}' has no weight chart. "
                f"Enter a measured door weight before springs are sized. "
                f"TX450 weights were not used."
            )
        elif not has_chart:
            warnings.append(
                f"No weight chart for '{door_model}'. Using the measured door weight "
                f"of {float(measured):.0f} lb."
            )

        # 1. Calculate panel configuration
        panel_config = self._calculate_panel_config(
            height_inches,
            double_end_caps,
            heavy_duty_hinges
        )

        # Set correct steel gauge based on model
        if is_aluminum:
            panel_config.gauge = 0  # Aluminum — no steel gauge
        elif door_model in ["TX450-20", "TX500-20"]:
            panel_config.gauge = 20
        else:
            panel_config.gauge = 24

        # 2. Calculate struts (before weight, since struts add to door weight)
        strut_count, strut_type = self._calculate_struts(
            door_model, width_inches, height_inches, panel_config.total_sections
        )

        # 3. Calculate door weight (including strut weight)
        if weight_required:
            weight = WeightBreakdown()
        elif measured:
            # A scale weight already includes sections, hardware and struts.
            # Used for brands with no chart, and whenever the caller weighed the door.
            weight = WeightBreakdown(steel_weight=float(measured), total_weight=float(measured))
        else:
            weight = self._calculate_weight(
                door_model,
                dimensions,
                panel_config,
                track_size,
                window_type,
                window_qty,
                strut_count,
                strut_type,
                door_type=door_type,
                is_aluminum=is_aluminum,
                glazing_type=kwargs.get("glazing_type", "glass"),
                glass_pane_type=kwargs.get("glass_pane_type", "INSULATED"),
                include_top_seal=kwargs.get("include_top_seal", kwargs.get("includeTopSeal")),
            )

        # 4. Calculate track configuration
        lift_config = LIFT_TYPES.get(lift_type, LIFT_TYPES["standard_15"])

        # Enforce track size constraints
        allowed_sizes = lift_config.get("allowed_track_sizes", [2, 3])
        if track_size not in allowed_sizes:
            old_track_size = track_size
            track_size = allowed_sizes[0]
            warnings.append(
                f"{lift_config['name']} only supports {'/'.join(str(s) for s in allowed_sizes)}\" track. "
                f"Changed from {old_track_size}\" to {track_size}\"."
            )

        # Compute effective height based on lift type
        lift_type_str = lift_config.get("type", "standard")
        if lift_type_str == "high" and high_lift_inches:
            effective_height = height_inches + high_lift_inches
        else:
            # Standard and vertical both use door height
            effective_height = height_inches

        track = self._calculate_track(dimensions, track_size, lift_config, effective_height=effective_height)

        # 5. Select drum (3" track forces D525-216 minimum — no D400 drums)
        drums = self._select_drum(height_inches, weight.total_weight, lift_config, effective_height=effective_height, track_size=track_size)
        if drums is None and lift_type_str == "high" and high_lift_inches:
            warnings.append(
                f"High lift {high_lift_inches}\" exceeds every high-lift drum's data "
                f"(max {self.max_high_lift_supported(height_inches)}\" at {height_inches}\" door height). "
                f"Drum and springs need engineering, or convert to vertical lift."
            )
        elif drums is None:
            warnings.append("No suitable drum found for door specifications")

        # 6. Calculate springs (inventory-aware, progressive scaling, duplex support)
        is_residential = door_type == "residential"
        track_radius = lift_config.get("radius", 15)
        if weight_required:
            springs = None
        else:
            springs = self._calculate_springs(
                weight.total_weight,
                height_inches,
                width_inches,
                drums,
                target_cycles,
                track_radius=track_radius,
                spring_inventory=spring_inventory,
                high_lift_inches=high_lift_inches or 0,
                low_headroom=lift_type_str == "low_headroom",
                is_residential=is_residential,
            )

        # 6b. Spring warnings — show during configuration, before quote
        if weight_required:
            pass
        elif springs is None:
            warnings.append(
                f"No standard spring available for this configuration "
                f"({weight.total_weight:.0f} lbs, {height_inches}\"H, {target_cycles:,} cycles). "
                f"Contact office for custom spring quote."
            )
        else:
            MAX_SPRING_LENGTH = 60
            MAX_WIRE_SIZE = 0.625
            if math.ceil(springs.length) > MAX_SPRING_LENGTH:
                warnings.append(
                    f"Spring length ({math.ceil(springs.length)}\") exceeds maximum practical length ({MAX_SPRING_LENGTH}\"). "
                    f"Consider fewer cycles or contact office for custom quote."
                )
            if springs.is_tandem:
                warnings.append(
                    "TANDEM SHAFT: no single-shaft spring layout fits this door. "
                    "Office to review before quoting."
                )
            if springs.wire_diameter > MAX_WIRE_SIZE:
                warnings.append(
                    f"Wire size ({springs.wire_diameter}\") exceeds standard maximum ({MAX_WIRE_SIZE}\"). "
                    f"Contact office for custom spring quote."
                )
            # Check if this wire/coil combo exists in BC inventory.
            # If not, UPDATE the spring specs to match what the quote generator
            # will actually use, so specs and quoted parts always agree.
            from app.services.bc_part_number_mapper import get_bc_mapper
            from app.services.part_number_service import _light_wire_kept
            mapper = get_bc_mapper()
            if _light_wire_kept(springs.wire_diameter, springs.coil_diameter):
                missing = mapper.get_spring_part_number(
                    springs.wire_diameter, springs.coil_diameter, "LH"
                ).part_number
                warnings.append(
                    f"Spring {springs.wire_diameter}\" x {springs.coil_diameter}\" "
                    f"has no BC item ({missing}). Closest stocked wire is .218; "
                    f"it is not a substitute."
                )
                found, resolved_wire, resolved_coil = False, springs.wire_diameter, springs.coil_diameter
            else:
                found, resolved_wire, resolved_coil = mapper.resolve_spring_in_bc(
                    springs.wire_diameter, springs.coil_diameter
                )
            if _light_wire_kept(springs.wire_diameter, springs.coil_diameter):
                pass
            elif not found:
                warnings.append(
                    f"Calculated spring ({springs.wire_diameter}\" wire x {springs.coil_diameter}\" coil) "
                    f"is not available in standard inventory for {target_cycles:,} cycles. "
                    f"Contact office for custom spring quote."
                )
            elif springs.is_duplex:
                # Duplex wires were picked from sellable SKUs only, and a
                # single-spring re-size here would break the nest math.
                pass
            elif resolved_wire != springs.wire_diameter or resolved_coil != springs.coil_diameter:
                # A different SKU at the original length is the wrong spring.
                # Recompute length, IPPT and cycles for the wire we sell.
                logger.info(
                    f"Spring specs updated: {springs.wire_diameter}\" x {springs.coil_diameter}\" "
                    f"→ {resolved_wire}\" x {resolved_coil}\" (BC resolved, length recomputed)"
                )
                resized = spring_calculator.calculate_spring(
                    door_weight=weight.total_weight,
                    door_height=height_inches,
                    track_radius=track_radius,
                    spring_qty=springs.quantity,
                    wire_diameter=resolved_wire,
                    coil_diameter=resolved_coil,
                    target_cycles=target_cycles,
                    drum_model=drums.model if drums else None,
                    high_lift_inches=high_lift_inches or 0,
                    low_headroom=lift_type_str == "low_headroom",
                )
                new_length = resized.length if resized else springs.length
                new_cycles = (resized.achieved_cycles or resized.cycle_life) if resized else springs.cycles
                new_turns = resized.turns if resized else springs.turns
                new_ippt = resized.ippt if resized else springs.ippt
                springs = SpringSelection(
                    quantity=springs.quantity,
                    coil_diameter=resolved_coil,
                    wire_diameter=resolved_wire,
                    length=new_length,
                    turns=new_turns,
                    cycles=new_cycles,
                    galvanized=springs.galvanized,
                    is_duplex=springs.is_duplex,
                    inner_coil_diameter=springs.inner_coil_diameter,
                    inner_wire_diameter=springs.inner_wire_diameter,
                    inner_length=springs.inner_length,
                    duplex_pairs=springs.duplex_pairs,
                    is_tandem=springs.is_tandem,
                    ippt=new_ippt,
                    alternatives=springs.alternatives,
                )
                springs = attach_cycle_estimate(springs)

        # 7. Calculate shaft (spring count drives shaft count). A duplex
        # outer+inner nest occupies one shaft position, so count positions.
        spring_count = (springs.duplex_pairs if springs.is_duplex else springs.quantity) if springs else 2
        shaft = self._calculate_shaft(width_inches, weight.total_weight, shaft_type, is_residential=is_residential, spring_count=spring_count)

        # 8. Calculate hardware list
        hardware = self._calculate_hardware(
            dimensions,
            panel_config,
            track_size,
            strut_count,
            strut_type,
            door_model
        )

        return DoorCalculation(
            dimensions=dimensions,
            panel_config=panel_config,
            weight=weight,
            springs=springs,
            drums=drums,
            shaft=shaft,
            track=track,
            hardware=hardware,
            warnings=warnings
        )

    def _calculate_panel_config(
        self,
        height_inches: int,
        double_end_caps: bool,
        heavy_duty_hinges: bool
    ) -> PanelConfiguration:
        """Calculate panel/section configuration based on door height"""

        # Find closest height in table
        closest_height = min(
            self.section_table.keys(),
            key=lambda h: abs(h - height_inches)
        )

        config = self.section_table.get(closest_height, {
            "21": 0, "24": 4, "total": 4
        })

        return PanelConfiguration(
            total_sections=config["total"],
            sections_21=config["21"],
            sections_24=config["24"],
            gauge=24,  # Default to 24ga (standard), will be updated in calculate_door based on model
            end_caps=2 if double_end_caps else 1,
            heavy_duty_hinges=heavy_duty_hinges,
            note=config.get("note")
        )

    def _calculate_weight(
        self,
        door_model: str,
        dimensions: DoorDimensions,
        panel_config: PanelConfiguration,
        track_size: int,
        window_type: Optional[str],
        window_qty: int,
        strut_count: int = 0,
        strut_type: str = "16ga",
        door_type: str = "commercial",
        is_aluminum: bool = False,
        glazing_type: str = "glass",
        glass_pane_type: str = "INSULATED",
        include_top_seal: Optional[bool] = None,
    ) -> WeightBreakdown:
        """Calculate door weight breakdown matching part_number_service methodology.

        Steel weight includes: panels + end caps + retainer + astragal + seals.
        Hardware weight: from BC hardware kit (HK02/HK03) weights.
        Strut weight: 20ga/16ga struts (Z struts excluded from spring weight).
        Aluminum doors use separate frame + glazing weight model.
        """
        from app.services.part_number_service import (
            END_CAP_WEIGHT_LBS, RETAINER_LBS_PER_FT,
            BOTTOM_ASTRAGAL_LBS_PER_FT, TOP_ASTRAGAL_LBS_PER_FT,
            TOP_ASTRAGAL_MIN_WIDTH_IN, SEAL_WEIGHT_21, SEAL_WEIGHT_24,
            _get_hk_weight,
        )

        weight = WeightBreakdown()

        # Aluminum doors: separate weight model
        if is_aluminum:
            series = door_model.upper()
            width_ft = dimensions.width_ft
            height_ft = dimensions.height / 12
            door_area_sqft = width_ft * height_ft

            if series in ("PANORAMA", "SOLALITE"):
                weight.aluminum_weight = door_area_sqft * 1.5
            elif series in ("SWD", "AL976-SWD", "AL-SWD", "AL_SWD", "ALSWD"):
                # AL976-SWD: lighter frame + smaller glazed fraction than AL976.
                # See part_number_service._calculate_aluminum_door_weight for
                # the spreadsheet calibration (frame 0.557 lbs/ft²; glazing
                # rates scaled from AL976's per-material rates).
                frame_weight = door_area_sqft * 0.557
                if glazing_type == "polycarbonate":
                    glazing_lbs_per_sqft = 0.384
                elif glass_pane_type == "SINGLE":
                    glazing_lbs_per_sqft = 1.13
                else:
                    glazing_lbs_per_sqft = 2.36
                glazing_area = door_area_sqft * 0.85
                weight.aluminum_weight = frame_weight
                weight.glazing_weight = glazing_area * glazing_lbs_per_sqft
            else:
                # AL976: frame + glazing
                frame_weight = door_area_sqft * 1.39
                if glazing_type == "polycarbonate":
                    glazing_lbs_per_sqft = 0.54
                elif glass_pane_type == "SINGLE":
                    glazing_lbs_per_sqft = 1.59
                else:
                    glazing_lbs_per_sqft = 3.32
                glazing_area = door_area_sqft * 0.85
                weight.aluminum_weight = frame_weight
                weight.glazing_weight = glazing_area * glazing_lbs_per_sqft

            # Hardware — use commercial lookup
            weight.hardware_weight = _get_hk_weight(dimensions.width, dimensions.height, commercial=True)

            # Struts — all types (20ga/16ga/Z) hang from the springs as
            # part of the physical door, so all are included.
            if strut_count > 0:
                strut_lbs_per_ft = STRUT_WEIGHT_PER_FT.get(strut_type, 1.05)
                weight.strut_weight = strut_count * width_ft * strut_lbs_per_ft

            weight.calculate_total()
            return weight

        # Unknown series do not inherit TX450. Callers hold for a measured weight.
        if door_model not in self.model_weights:
            return weight
        model_weights = self.model_weights[door_model]
        width_ft = dimensions.width_ft
        series = door_model.upper()

        # 1. Panel weight
        panel_weight = 0.0
        if series == "CRAFT":
            # Upwardor Craft: three sections, 28" on a 7' door and 32" on an 8' door.
            sec_h = 28 if dimensions.height <= 84 else 32
            panel_weight = model_weights[str(sec_h)] * width_ft * 3
            panel_config.total_sections = 3
            panel_config.sections_21 = 0
            panel_config.sections_24 = 0
            panel_config.note = f"3 x {sec_h}\" Craft sections"
        else:
            if panel_config.sections_21 > 0 and "21" in model_weights:
                panel_weight += model_weights["21"] * width_ft * panel_config.sections_21
            if panel_config.sections_24 > 0 and "24" in model_weights:
                panel_weight += model_weights["24"] * width_ft * panel_config.sections_24

        # 2. End cap weight (2 caps per section — left + right)
        n21 = panel_config.sections_21
        n24 = panel_config.sections_24
        if series == "CRAFT":
            sec_h = 28 if dimensions.height <= 84 else 32
            ec = END_CAP_WEIGHT_LBS.get(("CRAFT", sec_h), 1.40 if sec_h == 28 else 0.0)
            end_cap_weight = ec * 2 * 3
            # Three tall sections. Use the 24" seal piece, three left + three right.
            n21, n24 = 0, 3
        else:
            ec_lbs_21 = END_CAP_WEIGHT_LBS.get((series, 21), END_CAP_WEIGHT_LBS.get(("TX450", 21), 1.26))
            ec_lbs_24 = END_CAP_WEIGHT_LBS.get((series, 24), END_CAP_WEIGHT_LBS.get(("TX450", 24), 1.45))
            end_cap_weight = ec_lbs_21 * 2 * n21 + ec_lbs_24 * 2 * n24

        # 3. Retainer weight
        retainer_per_ft = RETAINER_LBS_PER_FT.get(series, 0.175)
        retainer_count = 1
        if dimensions.width >= TOP_ASTRAGAL_MIN_WIDTH_IN:
            retainer_count = 2
        retainer_weight = retainer_count * width_ft * retainer_per_ft

        # 4. Astragal weight
        astragal_weight = width_ft * BOTTOM_ASTRAGAL_LBS_PER_FT
        if dimensions.width >= TOP_ASTRAGAL_MIN_WIDTH_IN:
            astragal_weight += width_ft * TOP_ASTRAGAL_LBS_PER_FT

        # 5. End cap seals
        seal_weight = (n21 * 2 * SEAL_WEIGHT_21) + (n24 * 2 * SEAL_WEIGHT_24)

        # 5b. Top seal weight — same rule as the quote line (top_seal_policy).
        # Doors 18' wide or narrower only count it when explicitly requested.
        # Wider commercial doors still need to be at least 10' tall.
        from app.services.top_seal_policy import include_top_seal as top_seal_selected
        TOP_SEAL_LBS_PER_INCH = 0.025  # 0.3 lbs per linear foot
        top_seal_weight = (
            dimensions.width * TOP_SEAL_LBS_PER_INCH
            if top_seal_selected(door_type, dimensions.width, dimensions.height, include_top_seal)
            else 0
        )

        # Steel = panels + end caps + retainer + astragal + seals + top seal
        weight.steel_weight = panel_weight + end_cap_weight + retainer_weight + astragal_weight + seal_weight + top_seal_weight

        # 6. Hardware kit weight (from BC HK02/HK03 weights)
        commercial = door_type == "commercial"
        weight.hardware_weight = _get_hk_weight(dimensions.width, dimensions.height, commercial)

        # 7. Strut weight — all types (20ga/16ga/Z) hang from the springs
        # as part of the physical door, so all are included.
        if strut_count > 0:
            strut_lbs_per_ft = STRUT_WEIGHT_PER_FT.get(strut_type, 1.05)
            weight.strut_weight = strut_count * width_ft * strut_lbs_per_ft

        # 8. Window weight
        if window_type and window_qty > 0:
            window_weights = WINDOW_WEIGHTS.get(door_model, WINDOW_WEIGHTS["TX450"])
            cutout_weights = WINDOW_CUTOUT_WEIGHTS.get(door_model, WINDOW_CUTOUT_WEIGHTS["TX450"])
            gross_window_wt = window_weights.get(window_type, 0)
            cutout_wt = cutout_weights.get(window_type, 0)
            weight.glazing_weight = (gross_window_wt - cutout_wt) * window_qty

        weight.calculate_total()
        return weight

    def _calculate_hardware_weight_grams(
        self,
        dimensions: DoorDimensions,
        panel_config: PanelConfiguration,
        track_size: int,
        door_model: str,
    ) -> int:
        """
        Calculate total hardware weight in grams per Thermalex methodology.

        Hardware = hinges + top brackets + bottom brackets + L/S + S/S + step kit + tek screws.
        Calibrated against Thermalex calculator reference values:
          - 8'x10' TX450 3" track: 10903g → 24 lbs (K30)
          - 16'x8' TX450 3" track: ~9534g → 21 lbs (user-verified)

        Model: base_grams + per_section × sections + per_width_inch × width
        where base = fixed components (brackets, S/S, step kit).
        """
        sections = panel_config.total_sections

        if track_size == 3:
            # Fixed: 2×top(312) + 2×bottom(785) + 2×S/S(308) + step(605)
            base_grams = 3415
            # Per section: hinges + L/S at each section level
            per_section_grams = 1476
            # Per inch of width: tek screws and width-dependent items
            per_width_inch_grams = 1.12
        else:
            # 2" track: lighter brackets and hinges
            # Fixed: 2×top(207) + 2×bottom(785) + 2×S/S(158) + step(605)
            base_grams = 2905
            # Scale per-section by ~0.65 (lighter hinges and L/S)
            per_section_grams = 960
            per_width_inch_grams = 1.12

        total_grams = base_grams + per_section_grams * sections + per_width_inch_grams * dimensions.width
        return int(round(total_grams))

    def _calculate_track(
        self,
        dimensions: DoorDimensions,
        track_size: int,
        lift_config: Dict,
        effective_height: Optional[int] = None,
    ) -> TrackConfiguration:
        """Calculate track configuration"""

        lift_type = lift_config.get("type", "standard")
        eff_h = effective_height or dimensions.height

        # Vertical track length depends on lift type
        if lift_type == "high":
            # High lift: vertical track extends to effective height minus 8"
            vertical_length = eff_h - 8
        elif lift_type == "vertical":
            # Vertical lift: full vertical track = door height
            vertical_length = dimensions.height
        else:
            # Standard: vertical track = door height - 8"
            vertical_length = dimensions.height - 8

        # Horizontal track length = door width (minimum 8')
        horizontal_length = max(dimensions.width, 96)

        radius = lift_config.get("radius", 15)

        return TrackConfiguration(
            size=track_size,
            vertical_length=vertical_length,
            horizontal_length=horizontal_length,
            radius=radius,
            lift_type=lift_config["name"]
        )

    def max_high_lift_supported(self, height_inches: int) -> int:
        """Largest high lift (inches) any HL drum has data for at this door height."""
        best = 0
        for name, spec in self.drum_table.items():
            if spec["lift"] != "high":
                continue
            for hl in sorted(spring_calculator.hl_drum_multipliers.get(name, {}).get("table", {}), reverse=True):
                if spring_calculator.hl_drum_supports(name, height_inches, hl):
                    best = max(best, hl)
                    break
        return best

    def _select_drum(
        self,
        height_inches: int,
        door_weight: float,
        lift_config: Dict,
        effective_height: Optional[int] = None,
        track_size: int = 2,
    ) -> Optional[DrumSelection]:
        """Select appropriate drum based on height and weight.

        For 3" track hardware, drums with radius 12 are excluded
        (e.g. D400-144 is skipped in favor of D525-216).
        """

        lift_type = lift_config.get("type", "standard")
        eff_h = effective_height or height_inches

        # Low headroom uses standard drums (the LHR conversion is in the track
        # kit; the drum itself is the same as a standard-lift door).
        drum_lift = "standard" if lift_type == "low_headroom" else lift_type

        # Filter drums by lift type
        eligible_drums = [
            (name, spec) for name, spec in self.drum_table.items()
            if spec["lift"] == drum_lift
        ]

        # 3" track requires 15" radius drums — exclude 12" radius drums (e.g. D400-144)
        if track_size == 3:
            eligible_drums = [
                (name, spec) for name, spec in eligible_drums
                if spec.get("radius") != 12
            ]

        # High lift: the drum must also have table data for this exact high-lift
        # amount (its cable capacity), not just a big enough height+HL sum.
        # Past every drum's limit we return None rather than the largest drum —
        # the caller flags it for office review instead of quoting bad springs.
        if lift_type == "high":
            hl_inches = max(0, eff_h - height_inches)
            eligible_drums = [
                (name, spec) for name, spec in eligible_drums
                if spring_calculator.hl_drum_supports(name, height_inches, hl_inches)
            ]
            if not eligible_drums:
                return None

        # High-lift chart max_height is the tallest DOOR in that drum's table,
        # not door height plus high lift. Cable capacity is the table cell
        # (hl_drum_supports, applied above). Comparing door+HL to max_height
        # rejected D575-120 for a 14' door at 120" HL (168+120=288 > 264)
        # even though the catalog has that cell.
        rated_height = height_inches if lift_type == "high" else eff_h
        if lift_type == "high":
            cable_length = eff_h + 8
        elif lift_type == "vertical":
            cable_length = height_inches + 8
        else:
            cable_length = height_inches + 8

        skipped = []
        for drum_name, spec in sorted(eligible_drums, key=lambda x: x[1]["max_height"]):
            reasons = []
            if rated_height > spec["max_height"]:
                reasons.append(
                    f"door height {rated_height}\" is past the {spec['max_height']}\" chart"
                )
            if door_weight > spec["max_weight"]:
                reasons.append(
                    f"{door_weight:.0f} lb exceeds the {spec['max_weight']} lb rating"
                )
            if reasons:
                skipped.append(f"{drum_name} ({'; '.join(reasons)})")
                continue
            cable_diam = spec["cables"][0] if door_weight < spec["max_weight"] * 0.6 else spec["cables"][1]
            return DrumSelection(
                model=drum_name,
                offset=spec["offset"],
                cable_diameter=cable_diam,
                cable_length=cable_length,
                reason=self._drum_reason(
                    drum_name, spec, lift_type, height_inches, eff_h, door_weight, skipped,
                ),
            )

        # Nothing is rated for this door. Keep the previous fallback: the
        # largest charted drum, and say why the smaller ones were skipped.
        if eligible_drums:
            # Prefer a drum whose chart covers the height, then the highest
            # weight rating (PR #23: D800-120 over D6375-164 on an
            # overweight 20' high-lift door; fewer turns, shorter springs).
            height_ok = [(n, sp) for n, sp in eligible_drums if rated_height <= sp["max_height"]]
            pool = height_ok or eligible_drums
            largest = max(pool, key=lambda x: (x[1]["max_weight"], x[1]["max_height"]))
            name, spec = largest
            return DrumSelection(
                model=name,
                offset=spec["offset"],
                cable_diameter=spec["cables"][1],
                cable_length=cable_length,
                reason=self._drum_reason(
                    name, spec, lift_type, height_inches, eff_h, door_weight, skipped,
                    over_rating=True,
                ),
            )

        return None

    @staticmethod
    def _drum_reason(
        drum_name, spec, lift_type, height_inches, eff_h, door_weight, skipped,
        over_rating=False,
    ) -> str:
        """Staff-facing explanation of the drum pick. Not a quote comment."""
        kind = {
            "high": "high-lift",
            "vertical": "vertical-lift",
            "low_headroom": "standard-lift",
            "standard": "standard-lift",
        }.get(lift_type, lift_type)
        if lift_type == "high":
            hl = max(0, eff_h - height_inches)
            covered = f"a {height_inches}\" door with {hl}\" of high lift"
        elif lift_type == "vertical":
            covered = f"a {height_inches}\" vertical-lift door"
        else:
            covered = f"a {height_inches}\" door"
        if over_rating:
            lead = (
                f"{drum_name} is the largest {kind} drum with chart data for {covered}, "
                f"and the door ({door_weight:.0f} lb) is over its {spec['max_weight']} lb rating"
            )
        else:
            lead = (
                f"{drum_name} is the smallest {kind} drum whose chart covers {covered} "
                f"and whose {spec['max_weight']} lb rating holds this {door_weight:.0f} lb door"
            )
        if skipped:
            return lead + ". Passed over " + "; ".join(skipped) + "."
        return lead + "."

    def _calculate_springs(
        self,
        door_weight: float,
        height_inches: int,
        width_inches: int,
        drums: Optional[DrumSelection],
        target_cycles: int,
        track_radius: int = 15,
        spring_qty: int = 2,
        spring_inventory: Optional[Dict[str, List[str]]] = None,
        high_lift_inches: int = 0,
        low_headroom: bool = False,
        is_residential: bool = False,
    ) -> Optional[SpringSelection]:
        """
        Calculate spring specifications using Canimex methodology.

        Uses the spring_calculator_service which implements exact Canimex formulas:
        - IPPT = Multiplier × Door Weight
        - MIP per spring = (IPPT × Turns) / Spring Quantity
        - Active Coils = (Spring Quantity × Divider) / IPPT
        - Total Spring Length = Active Coils + Dead Coil Factor

        Progressive scaling: tries 2 → 4 → 6 → 8 springs as door gets heavier.
        Duplex support: for narrow/tall doors, tries duplex springs (6" outer +
        3-3/4" inner nested) which provide more torque per shaft position.

        Args:
            door_weight: Door weight in lbs
            height_inches: Door height in inches
            width_inches: Door width in inches (used for duplex decision)
            drums: Drum selection (used for fallback if needed)
            target_cycles: Target cycle life (10000, 15000, 25000, 50000, 100000)
            track_radius: Track radius in inches (12 or 15, default 15)
            spring_qty: Number of springs (1 or 2, default 2)
            spring_inventory: Optional dict of stocked coil/wire combos
                e.g. {"2.0": ["0.2070", "0.2500"], "6.0": ["0.3750"]}
            high_lift_inches: Inches of high lift (for HL drum lookup)

        Returns:
            SpringSelection with complete spring specifications
        """
        # Enforce minimum 10,000 cycle standard
        if target_cycles < 10000:
            target_cycles = 10000

        if door_weight <= 0:
            logger.warning("Door weight must be greater than 0")
            return None

        drum_model = drums.model if drums else None

        # The BC inventory feed includes galvanized/other SP1x items, so a wire
        # can look "stocked" with no SP11 part behind it. Keep only sellable.
        if spring_inventory:
            spring_inventory = {
                coil: [w for w in wires if _spring_sellable(normalize_wire_diameter(float(w)), float(coil))]
                for coil, wires in spring_inventory.items()
            }

        # No drum for a high-lift door means the HL exceeds every drum's data.
        # Without this guard get_drum_data falls back to a STANDARD-lift drum
        # and sizes springs for the wrong turns.
        if drum_model is None and high_lift_inches:
            logger.warning(f"No high-lift drum covers {high_lift_inches}\" HL at {height_inches}\" — no springs")
            return None

        # Stock on hand is a tiebreak inside the ranker, not a filter. A
        # lighter unstocked spring beats a heavier stocked one.

        # Unfiltered calculation (no inventory, or inventory had no match)
        # For each qty, let the calculator auto-select wire/coil via its built-in
        # Canimex escalation (2" → 2.625" → 3.75" → 6") rather than brute-forcing
        # all coil sizes and picking cheapest. The cheapest-material approach
        # (bug #49) caused undersized springs — e.g. .218 x 2" instead of .312 x 2-5/8"
        # when the smaller combo barely met MIP but would fail prematurely.
        if door_weight >= 150:
            unfiltered_progression = list(dict.fromkeys([spring_qty, 2, 4, 6, 8]))
        else:
            unfiltered_progression = list(dict.fromkeys([spring_qty, 2, 4, 6, 8, 1]))

        all_candidates = []
        for qty in unfiltered_progression:
            # Enumerate every stocked coil × every wire that meets MIP at the
            # target cycle life (via _enumerate_spring_candidates), then let the
            # cost model below pick the cheapest that fits.
            #
            # This deliberately IS the brute-force cheapest-material search that
            # bug #49 once warned against. The safeguard that bug #49 lacked —
            # and the reason cheapest-material is now safe — is that
            # _enumerate_spring_candidates re-checks MIP capacity for every pinned
            # wire, so an undersized combo (e.g. .218 x 2" that barely clears MIP
            # then fails in service) can't enter the candidate set. calculate_spring
            # does NOT re-check capacity when the wire is pinned, so that guard
            # lives in the enumerator, not here.
            #
            # It also replaces the old calculate_spring(coil=2.0) auto-escalation,
            # which stopped at the first coil meeting MIP (a small coil → long
            # spring → fit-rejected → door fell through to duplex even when a
            # bigger coil fit) and returned the smallest wire (but price isn't
            # monotonic in wire: .421 x 6" is $17.18/in, the thicker .437 only
            # $10.28/in — cheaper, stronger, shorter).
            for result in self._enumerate_spring_candidates(
                door_weight=door_weight,
                height_inches=height_inches,
                track_radius=track_radius,
                spring_qty=qty,
                target_cycles=target_cycles,
                drum_model=drum_model,
                high_lift_inches=high_lift_inches,
                low_headroom=low_headroom,
                door_weight_for_wires=door_weight,
            ):
                if not _springs_fit_on_shaft(
                    width_inches, result.length, qty, result.coil_diameter, drum_model,
                    turns=result.turns, wire_diameter=result.wire_diameter,
                ):
                    logger.info(
                        f"Skipping {qty}x {result.coil_diameter}\" coil / "
                        f"{result.wire_diameter}\" wire ({result.length}\" long) — "
                        f"doesn't fit on {width_inches}\" wide door"
                    )
                    continue
                key = (
                    round(result.wire_diameter, 4),
                    round(result.coil_diameter, 3),
                    result.spring_quantity,
                    round(result.length, 1),
                )
                if any(getattr(c, "_dedupe", None) == key for c in all_candidates):
                    continue
                result._dedupe = key
                all_candidates.append(result)

        # Heavy doors that don't fit on a single regular spring layout often
        # work as duplex (6" outer + 3.75" inner). Try 2/4/6 shaft positions (totals
        # 4/8/12 springs). No inventory constraint here — calculator walks
        # the Canimex table for any valid wire/coil pairing.
        for duplex_pairs in DUPLEX_POSITION_COUNTS:
            duplex = self._calculate_duplex_springs(
                door_weight, height_inches, target_cycles,
                track_radius, inventory=None, duplex_pairs=duplex_pairs,
                drum_model=drum_model,
                high_lift_inches=high_lift_inches,
                width_inches=width_inches,
                low_headroom=low_headroom,
            )
            if duplex is None:
                continue
            # Convert SpringSelection to a SpringCalculation-shaped object
            # so it sorts alongside the regular candidates. We use a small
            # adapter rather than reshaping the sort_key.
            all_candidates.append(self._DuplexCandidate(duplex))

        # Tandem is a last resort: drop tandem duplex packs whenever any
        # single-shaft layout (another nest count or regular springs) exists.
        _non_tandem = [
            c for c in all_candidates
            if not (isinstance(c, self._DuplexCandidate) and c.selection.is_tandem)
        ]
        if _non_tandem:
            all_candidates = _non_tandem

        # Duplex is a fallback, not a price play. When a regular layout
        # meets the cycle target on one shaft without the 60" length
        # warning, quote that; otherwise duplex competes on the ranker.
        all_candidates = _duplex_only_if_needed(all_candidates, target_cycles)

        # A light residential door that already has a one- or two-spring
        # option does not get a duplex. A duplex that only "meets" 10k
        # because its cycle field was the request, not the real life, was
        # ranking ahead of a 25 lb pair.
        light_residential = is_residential and door_weight <= 750
        has_pair = any(
            not isinstance(c, self._DuplexCandidate) and getattr(c, "spring_quantity", 99) <= 2
            for c in all_candidates
        )
        if light_residential and has_pair:
            all_candidates = [c for c in all_candidates if not isinstance(c, self._DuplexCandidate)]

        # Over 2000 lb the shaft is 1-1/4". A 3-3/4" cone is only sold for a
        # 1" bar, so that coil cannot be the replacement on this door.
        if door_weight > 2000:
            all_candidates = [c for c in all_candidates if _cones_fit_shaft(c, 1.25)]

        if not all_candidates:
            logger.warning(
                f"No spring found for {door_weight} lbs, {height_inches}\" height, "
                f"{target_cycles} cycles"
            )
            return None

        ranked = sorted(
            all_candidates,
            key=lambda c: spring_rank_key(
                c, target_cycles, stocked=self._candidate_is_stocked(c, spring_inventory),
            ),
        )
        best = ranked[0]
        options = [
            spring_option_payload(c, stocked=self._candidate_is_stocked(c, spring_inventory))
            for c in ranked[:3]
        ]
        # Duplex candidate already has all the inner-spring info populated;
        # return it directly so the caller sees is_duplex=True and the inner
        # specs flow through to the parts service.
        if isinstance(best, self._DuplexCandidate):
            logger.info(
                f"Selected duplex: {best.spring_quantity} springs "
                f"(outer {best.coil_diameter}\"/{best.wire_diameter}\", "
                f"inner {best.selection.inner_coil_diameter}\"/{best.selection.inner_wire_diameter}\")"
            )
            best.selection.alternatives = options
            return attach_cycle_estimate(best.selection)
        logger.info(
            f"Selected spring: {best.spring_quantity}x "
            f"{best.coil_diameter}\" coil / {best.wire_diameter}\" wire "
            f"({best.length}\" long, {options[0].get('wire_lb')} lb steel, "
            f"{options[0].get('cycles')} cycles)"
        )
        achieved = getattr(best, "achieved_cycles", 0) or best.cycle_life
        return attach_cycle_estimate(SpringSelection(
            quantity=best.spring_quantity,
            coil_diameter=best.coil_diameter,
            wire_diameter=best.wire_diameter,
            length=best.length,
            cycles=achieved,
            turns=best.turns,
            galvanized=False,
            ippt=getattr(best, "ippt", None),
            alternatives=options,
        ))

    def _calculate_springs_from_inventory(
        self,
        door_weight: float,
        height_inches: int,
        target_cycles: int,
        track_radius: int,
        inventory: Dict[str, List[str]],
        width_inches: int = 240,
        drum_model: Optional[str] = None,
        starting_qty: int = 2,
        high_lift_inches: int = 0,
    ) -> Optional[SpringSelection]:
        """
        Find the best spring from stocked inventory.

        Progressive scaling strategy:
        1. Try regular springs at starting_qty, then 2, 4, 6, 8
        2. Try duplex springs at 2 pairs, 4 pairs (for narrow/tall doors)
        3. Pick the most economical option:
           - Fewest total springs
           - For narrow doors (<=14'), prefer duplex over same-count regular
           - Shortest spring length

        Duplex springs: 6" outer coil with 3-3/4" inner coil nested inside,
        providing more torque per shaft position for narrow/tall doors.

        Returns:
            SpringSelection or None if nothing in inventory works
        """
        # Build list of stocked (coil, wire) pairs
        stocked_pairs = []
        for coil_str, wire_list in inventory.items():
            try:
                coil_diam = float(coil_str)
            except (ValueError, TypeError):
                continue
            for wire_str in wire_list:
                try:
                    wire_diam = normalize_wire_diameter(float(wire_str))
                except (ValueError, TypeError):
                    continue
                stocked_pairs.append((coil_diam, wire_diam))

        if not stocked_pairs:
            return None

        # Sort by coil diameter (prefer smaller/cheaper coils first)
        stocked_pairs.sort(key=lambda x: (x[0], x[1]))

        all_candidates = []

        # Try regular springs: 1, 2, 4, 6, 8 (include 1-spring for lighter doors)
        # Doors >= 150 lbs must use 2+ springs
        if door_weight >= 150:
            qty_progression = list(dict.fromkeys([starting_qty, 2, 4, 6, 8]))  # no single spring for heavy doors
        else:
            qty_progression = list(dict.fromkeys([1, starting_qty, 2, 4, 6, 8]))  # deduplicated, order preserved
        for spring_qty in qty_progression:
            qty_candidates = []
            for coil_diam, wire_diam in stocked_pairs:
                result = spring_calculator.calculate_spring(
                    door_weight=door_weight,
                    door_height=height_inches,
                    track_radius=track_radius,
                    spring_qty=spring_qty,
                    wire_diameter=wire_diam,
                    coil_diameter=coil_diam,
                    target_cycles=target_cycles,
                    drum_model=drum_model,
                    high_lift_inches=high_lift_inches,
                )
                if result is not None:
                    # Verify MIP capacity is sufficient
                    mip_capacity = spring_calculator.get_mip_capacity(wire_diam, target_cycles)
                    if mip_capacity and mip_capacity >= result.mip_per_spring:
                        # Verify springs physically fit on the shaft
                        if not _springs_fit_on_shaft(
                            width_inches, result.length, spring_qty, coil_diam, drum_model,
                            turns=result.turns, wire_diameter=result.wire_diameter,
                        ):
                            logger.info(
                                f"Skipping stocked {spring_qty}x {coil_diam}\"/{wire_diam}\" "
                                f"({result.length}\" long) — doesn't fit on {width_inches}\" wide door"
                            )
                            continue
                        qty_candidates.append(result)

            if qty_candidates:
                # Pick best spring for this quantity by real assembly cost when a
                # price book is loaded; otherwise the legacy smaller-coil proxy.
                # (Every candidate here already met MIP at the target cycles and
                # fits the shaft, so cost is a safe tiebreak.)
                def _qty_key(r):
                    cost = spring_pricing.portal_replacement_cost(
                        r.wire_diameter, r.coil_diameter, r.length, r.spring_quantity
                    )
                    # Unpriced options sort last, then fall back to coil/length.
                    return (0 if cost is not None else 1,
                            cost if cost is not None else 0.0,
                            r.coil_diameter, r.length)
                best = min(qty_candidates, key=_qty_key)
                all_candidates.append(SpringSelection(
                    quantity=best.spring_quantity,
                    coil_diameter=best.coil_diameter,
                    wire_diameter=best.wire_diameter,
                    length=best.length,
                    cycles=best.achieved_cycles or best.cycle_life,
                    turns=best.turns,
                    galvanized=False,
                    is_duplex=False,
                    ippt=best.ippt,
                    estimated_cycles=best.estimated_cycles,
                    corrected_stress_psi=best.corrected_stress_psi,
                ))

            if spring_qty == 2 and not qty_candidates:
                logger.info(
                    f"No stocked 2-spring solution for {door_weight} lbs / "
                    f"{height_inches}\" height, trying more springs..."
                )

        # Try duplex springs at 2/4/6 positions (totals 4/8/12) — heavy
        # doors that don't fit on regular springs often work with more
        # duplex positions.
        for duplex_pairs in DUPLEX_POSITION_COUNTS:
            duplex = self._calculate_duplex_springs(
                door_weight, height_inches, target_cycles,
                track_radius, inventory, duplex_pairs,
                drum_model=drum_model,
                high_lift_inches=high_lift_inches,
                width_inches=width_inches,
            )
            if duplex is not None:
                all_candidates.append(duplex)

        # Tandem only as a last resort (see _calculate_springs).
        _non_tandem = [c for c in all_candidates if not getattr(c, "is_tandem", False)]
        if _non_tandem:
            all_candidates = _non_tandem
        all_candidates = _duplex_only_if_needed(all_candidates, target_cycles)

        if not all_candidates:
            return None

        # Same Nov 16 rules as the open search. Every candidate here is stocked.
        best = min(all_candidates, key=lambda c: spring_rank_key(c, target_cycles, stocked=True))
        best.alternatives = [
            spring_option_payload(c, stocked=True)
            for c in sorted(all_candidates, key=lambda c: spring_rank_key(c, target_cycles, stocked=True))[:3]
        ]

        logger.info(
            f"Selected {'duplex ' if best.is_duplex else ''}"
            f"spring: {best.quantity}x "
            f"{best.coil_diameter}\" coil / {best.wire_diameter}\" wire "
            f"({best.length}\" long)"
            f"{f' + inner {best.inner_coil_diameter}\"/{best.inner_wire_diameter}\"' if best.is_duplex else ''}"
            f" from inventory"
        )
        return attach_cycle_estimate(best)

    def _calculate_duplex_springs(
        self,
        door_weight: float,
        height_inches: int,
        target_cycles: int,
        track_radius: int,
        inventory: Optional[Dict[str, List[str]]],
        duplex_pairs: int = 2,
        drum_model: Optional[str] = None,
        high_lift_inches: int = 0,
        width_inches: int = 240,
        low_headroom: bool = False,
    ) -> Optional[SpringSelection]:
        """
        Calculate duplex spring configuration.

        Duplex springs have a 6" outer coil with a 3-3/4" inner coil nested inside.
        Each shaft position provides torque from both springs combined.

        Sized like Service Spring's Spring Engineering: each nest's outer
        and inner share the position's torque by rate (see
        SpringCalculatorService.duplex_nest), inner 1" shorter than outer.
        ``duplex_pairs`` counts nests (= SSC "Number of Springs"), half LH
        and half RH; total springs = 2 x nests. This is the same count the
        parts, pricing and ship-weight paths already use.

        Args:
            door_weight: Door weight in lbs
            height_inches: Door height in inches
            target_cycles: Target cycle life
            track_radius: Track radius (12 or 15)
            inventory: Stocked coil/wire inventory. Pass None to consider
                every wire size in the Canimex divider table that pairs
                with 6"/3.75" coils — used by the unfiltered fallback when
                no inventory was supplied.
            duplex_pairs: Number of duplex POSITIONS on the shaft (each an
                outer+inner nest). total springs = 2 × positions; half the
                positions are LH, half RH.

        Returns:
            SpringSelection with duplex fields populated, or None
        """
        total_qty = duplex_pairs * 2  # outer + inner at each position

        if inventory is not None:
            outer_wires = inventory.get("6.0", [])
            inner_wires = inventory.get("3.75", [])
            if not outer_wires or not inner_wires:
                return None
        else:
            # No inventory constraint — use every wire that pairs with 6"
            # and 3.75" coils in the Canimex divider table.
            outer_wires = [
                str(w) for w, by_coil in spring_calculator.dividers.items()
                if 6.0 in by_coil
            ]
            inner_wires = [
                str(w) for w, by_coil in spring_calculator.dividers.items()
                if 3.75 in by_coil
            ]
            if not outer_wires or not inner_wires:
                return None

        # Only SKUs BC actually sells (see _spring_sellable)
        outer_wires = [w for w in outer_wires if _spring_sellable(normalize_wire_diameter(float(w)), 6.0)]
        inner_wires = [w for w in inner_wires if _spring_sellable(normalize_wire_diameter(float(w)), 3.75)]

        drum_data = spring_calculator.get_drum_data(
            height_inches, track_radius, drum_model,
            high_lift_inches=high_lift_inches, low_headroom=low_headroom,
        )
        if drum_data is None:
            return None

        drum_model, multiplier, turns = drum_data
        ippt = spring_calculator.calculate_ippt(multiplier, door_weight)
        # One nest per shaft position. Torque per position is shared by the
        # outer and inner in proportion to their rates (duplex_nest), the
        # same way Service Spring's Spring Engineering sizes a duplex.
        position_mip = spring_calculator.calculate_mip(ippt, turns, duplex_pairs)

        def _wires(raw):
            out = []
            for w in raw:
                try:
                    wd = normalize_wire_diameter(float(w))
                except (ValueError, TypeError):
                    continue
                if wd not in out:
                    out.append(wd)
            return sorted(out)

        CONE_CLEARANCE_IN = 1.0
        combos = []
        for ow in _wires(outer_wires):
            cap_o = spring_calculator.get_mip_capacity(ow, target_cycles)
            if not cap_o:
                continue
            for iw in _wires(inner_wires):
                if iw >= ow:
                    continue  # inner is the lighter wire
                cap_i = spring_calculator.get_mip_capacity(iw, target_cycles)
                if not cap_i:
                    continue
                nest = spring_calculator.duplex_nest(
                    ow, iw, duplex_pairs, ippt, cone_clearance=CONE_CLEARANCE_IN,
                )
                if nest is None:
                    continue
                mip_o = position_mip * nest["outer_share"]
                mip_i = position_mip * nest["inner_share"]
                if cap_o < mip_o or cap_i < mip_i:
                    continue
                life_o = spring_calculator.achieved_cycle_life(ow, mip_o)
                life_i = spring_calculator.achieved_cycle_life(iw, mip_i)
                if not life_o or not life_i:
                    continue
                combos.append({
                    "ow": ow, "iw": iw,
                    "ol": nest["outer_length"], "il": nest["inner_length"],
                    "life_o": life_o, "life_i": life_i,
                    "cycles": min(life_o, life_i),
                })

        # Service Spring's own wire choice for this nest (65% / 35% MIP
        # split). Preferred whenever it fits on the shaft so we land on the
        # same outer/inner wires SSC's Spring Engineering would pick.
        ssc_combo = None
        ssc_pick = spring_calculator.ssc_duplex_wires(
            position_mip, target_cycles, _wires(outer_wires), _wires(inner_wires),
        )
        if ssc_pick is not None:
            s_ow, s_iw = ssc_pick
            ssc_combo = next(
                (c for c in combos if c["ow"] == s_ow and c["iw"] == s_iw), None
            )
            if ssc_combo is None and s_iw < s_ow:
                nest = spring_calculator.duplex_nest(
                    s_ow, s_iw, duplex_pairs, ippt, cone_clearance=CONE_CLEARANCE_IN,
                )
                if nest is not None:
                    life_o = spring_calculator.achieved_cycle_life(
                        s_ow, position_mip * nest["outer_share"])
                    life_i = spring_calculator.achieved_cycle_life(
                        s_iw, position_mip * nest["inner_share"])
                    if life_o and life_i:
                        ssc_combo = {
                            "ow": s_ow, "iw": s_iw,
                            "ol": nest["outer_length"], "il": nest["inner_length"],
                            "life_o": life_o, "life_i": life_i,
                            "cycles": min(life_o, life_i),
                        }
                        combos.append(ssc_combo)

        if not combos:
            logger.info(
                f"Duplex {duplex_pairs} nests: no outer/inner pair meets "
                f"{target_cycles} cycles"
            )
            return None

        # Shaft fit. A nest occupies ONE shaft position sized by the outer's
        # installed (wound) length. Single shaft first. A tandem shaft is a
        # last resort only: _calculate_springs drops tandem packs whenever
        # any other nest count or spring layout fits on one shaft.
        shaft_length = width_inches + 18

        def _installed(c):
            return c["ol"] + (turns or 0) * c["ow"]

        is_tandem = False
        # Single-shaft fit uses Service Spring's torsion-width check
        # (Engineering.checkTorsionWidth): wound outer length x nests + 24"
        # must not exceed the door width.
        feasible = [
            c for c in combos
            if _ssc_torsion_fits(width_inches, _installed(c), duplex_pairs)
        ]
        if not feasible:
            pairs_primary = (duplex_pairs + 1) // 2
            pairs_tandem = duplex_pairs // 2
            feasible = [
                c for c in combos
                if _duplex_fits_on_shaft(shaft_length, _installed(c), pairs_primary, drum_model)
                and (pairs_tandem == 0 or _duplex_fits_on_shaft(shaft_length, _installed(c), pairs_tandem, None))
            ]
            if not feasible:
                logger.info(f"Duplex {duplex_pairs} nests: does not fit even on a tandem shaft")
                return None
            is_tandem = True
            logger.info(f"Duplex {duplex_pairs} nests: only fits on a tandem shaft (last resort)")

        if ssc_combo is not None and ssc_combo in feasible:
            feasible = [ssc_combo]

        # Outer must fatigue first so a break is visible on the outside spring.
        visible = [c for c in feasible if c["life_o"] <= c["life_i"]]
        if visible:
            feasible = visible

        def _selection(c):
            return SpringSelection(
                quantity=total_qty,
                coil_diameter=6.0,
                wire_diameter=c["ow"],
                length=c["ol"],
                cycles=c["cycles"],
                turns=turns,
                galvanized=False,
                is_duplex=True,
                inner_coil_diameter=3.75,
                inner_wire_diameter=c["iw"],
                inner_length=c["il"],
                duplex_pairs=duplex_pairs,
                is_tandem=is_tandem,
                ippt=ippt,
            )

        best = min(feasible, key=lambda c: spring_rank_key(_selection(c), target_cycles))
        logger.info(
            f"Duplex option: {duplex_pairs} nests ({total_qty} springs) - "
            f"outer {best['ow']} x 6 x {best['ol']} / inner {best['iw']} x 3.75 x {best['il']}"
            f"{' TANDEM' if is_tandem else ''}"
        )
        return attach_cycle_estimate(_selection(best))

    def _calculate_shaft(
        self,
        width_inches: int,
        door_weight: float,
        shaft_type: str = "auto",
        is_residential: bool = False,
        spring_count: int = 2,
    ) -> ShaftConfiguration:
        """Calculate shaft configuration with asymmetric overhang.

        Overhang: 6" non-operator + 12" operator = door_width + 18" total.
        Shaft count N = max(ceil(spring_count / 2), width_minimum_shafts).
        For N >= 2: N-1 standard shafts + 1 longer operator shaft + N-1 couplers.

        Args:
            width_inches: Door width in inches
            door_weight: Door weight in lbs
            shaft_type: 'auto', 'single', or 'split'
            is_residential: Whether the door is residential
            spring_count: Number of springs (drives minimum shaft count)
        """

        # Shaft diameter and type based on weight and door type
        if door_weight > 2000:
            diameter = "1-1/4"
            shaft_material = "1-1/4"
        elif is_residential and door_weight <= 750 and spring_count < 4:
            # A hollow tube shaft is for a single pair. Four or more springs
            # (a heavy multi-spring set) go on solid keyed shaft.
            diameter = "1"
            shaft_material = "tube"
        elif is_residential and spring_count >= 4:
            diameter = "1"
            shaft_material = "solid"
        else:
            diameter = "1"
            shaft_material = "solid"

        # Calculate shaft count N
        # Spring-driven: 2 springs per shaft section
        spring_driven = math.ceil(spring_count / 2)
        # Width-driven: single SH11 max 186" covers doors up to 170"
        width_minimum = 2 if width_inches > 170 else 1
        N = max(spring_driven, width_minimum)

        # Apply user overrides
        if shaft_type == "single":
            N = 1
        elif shaft_type == "split" and N < 2:
            N = 2

        if N == 1:
            # Single shaft: door_width + 18" total (6" non-op + 12" operator)
            shaft_length = width_inches + 18
            return ShaftConfiguration(
                diameter=diameter,
                length=round(shaft_length, 1),
                pieces=1,
                coupler_qty=0,
                shaft_type=shaft_material,
            )
        else:
            # Multi-shaft: total = door_width + 18"
            # N-1 standard shafts (shorter) + 1 operator shaft (longer)
            total_length = width_inches + 18
            base = total_length / N
            # Standard shafts: round DOWN to nearest 6" increment
            standard_length = math.floor(base / 6) * 6
            # Operator shaft gets the remainder
            operator_length = total_length - (standard_length * (N - 1))
            # Round operator UP to nearest 6"
            operator_length = math.ceil(operator_length / 6) * 6

            return ShaftConfiguration(
                diameter=diameter,
                length=round(standard_length, 1),
                pieces=N,
                coupler_qty=N - 1,
                shaft_type=shaft_material,
                operator_length=round(operator_length, 1),
            )

    def _calculate_struts(
        self,
        door_model: str,
        width_inches: int,
        height_inches: int,
        total_panels: int
    ) -> Tuple[int, str]:
        """
        Calculate number of struts and strut type.

        Residential doors (KANATA, CRAFT): always 1 x 20ga strut.
        Commercial doors: Thermalex Strutting Chart lookup (width × height).
        Strut type determined by height:
          ≤121" → 20ga, 145"-217" → 16ga, ≥241" → Z struts.

        Returns:
            (strut_count, strut_type) where strut_type is "20ga", "16ga", or "z"
        """
        is_residential = door_model.upper() in ["KANATA", "CRAFT"]

        if is_residential:
            from app.services.part_number_service import PartNumberService
            info = PartNumberService.residential_balance_struts(door_model, width_inches)
            return (info["count"], info["type"])

        # Same Thermalex chart the quote uses to sell the struts. Brackets
        # are "up to" sizes, so a door between two columns rounds up. Flooring
        # to the previous column made the specs panel lighter than the parts
        # list (an 18'×14' door was 4 struts here and 5 on the quote), and the
        # two paths then picked different springs.
        from app.services.part_number_service import part_number_service
        info = part_number_service._get_strut_requirements(width_inches, height_inches)
        return (info["count"], info["type"])

    def _calculate_z_strut_combo(self, width_inches: int) -> List[int]:
        """
        Calculate the best combination of Z strut pieces to span the door width.
        Z struts only come in 8' (96"), 10' (120"), and 12' (144") lengths.
        Returns list of piece lengths in inches, e.g. [120, 120, 96] for a 28' door.
        """
        target = width_inches
        best_combo = None
        best_waste = float('inf')
        best_count = float('inf')

        max_pieces = target // 96 + 1

        for n12 in range(max_pieces + 1):
            if n12 * 144 > target + 144:
                break
            for n10 in range(max_pieces + 1 - n12):
                covered = n12 * 144 + n10 * 120
                if covered > target + 144:
                    break
                if covered >= target:
                    combo = [144] * n12 + [120] * n10
                    waste = covered - target
                    count = n12 + n10
                else:
                    n8 = math.ceil((target - covered) / 96)
                    combo = [144] * n12 + [120] * n10 + [96] * n8
                    waste = (covered + n8 * 96) - target
                    count = n12 + n10 + n8

                if waste < best_waste or (waste == best_waste and count < best_count):
                    best_combo = combo
                    best_waste = waste
                    best_count = count

        return best_combo if best_combo else [144] * math.ceil(target / 144)

    def _calculate_hardware(
        self,
        dimensions: DoorDimensions,
        panel_config: PanelConfiguration,
        track_size: int,
        strut_count: int,
        strut_type: str,
        door_model: str = "TX450"
    ) -> HardwareList:
        """Calculate hardware component list"""

        hardware = HardwareList()
        sections = panel_config.total_sections

        # Hinges: (sections + 1) rows × hinges_per_row
        hinges_per_row = max(2, math.ceil(dimensions.width / 48))
        hinge_rows = sections + 1

        if panel_config.heavy_duty_hinges:
            hardware.hinges["#3 Hinge"] = hinge_rows * hinges_per_row
        else:
            hardware.hinges["#1 Hinge"] = hinge_rows * hinges_per_row

        # Brackets
        hardware.brackets[f"{track_size}'' Top Bracket"] = 2
        hardware.brackets["EZ123 Bottom Bracket"] = 2
        ls_count = (sections - 1) * 2
        hardware.brackets[f"{track_size}'' L/S"] = ls_count
        hardware.brackets[f"{track_size}'' S/S"] = 2

        # Tek screws (~2.2 per section per foot of width)
        tek_per_section = max(12, round(2.2 * dimensions.width_ft))
        hardware.bolts["Tek Screws"] = tek_per_section * sections

        # Struts
        if strut_count > 0:
            if strut_type == "z":
                z_combo = self._calculate_z_strut_combo(dimensions.width)
                hardware.z_strut_lengths = z_combo
                combo_desc = "+".join(f"{l // 12}'" for l in z_combo)
                hardware.struts[f"Z Strut ({combo_desc} per strut)"] = strut_count
            else:
                strut_label = "20ga Hat Strut" if strut_type == "20ga" else "16ga Hat Strut"
                hardware.struts[strut_label] = strut_count
            hardware.struts["Strut Clips"] = strut_count * 4

        # Other
        hardware.other["Step Kit"] = 1

        return hardware

    def get_calculation_summary(self, calc: DoorCalculation) -> Dict[str, Any]:
        """Get a summary dict for API response"""
        return {
            "dimensions": {
                "width_inches": calc.dimensions.width,
                "height_inches": calc.dimensions.height,
                "width_ft": calc.dimensions.width_ft,
                "height_ft": calc.dimensions.height_ft,
                "area_sqft": round(calc.dimensions.area_sqft, 2)
            },
            "panels": {
                "total_sections": calc.panel_config.total_sections,
                "sections_21_inch": calc.panel_config.sections_21,
                "sections_24_inch": calc.panel_config.sections_24,
                "gauge": calc.panel_config.gauge,
                "end_caps": calc.panel_config.end_caps,
                "heavy_duty_hinges": calc.panel_config.heavy_duty_hinges,
                "note": calc.panel_config.note
            },
            "weight": {
                "steel_lbs": round(calc.weight.steel_weight, 2),
                "aluminum_lbs": round(calc.weight.aluminum_weight, 2),
                "glazing_lbs": round(calc.weight.glazing_weight, 2),
                "hardware_lbs": round(calc.weight.hardware_weight, 2),
                "strut_lbs": round(calc.weight.strut_weight, 2),
                "total_lbs": round(calc.weight.total_weight, 2)
            },
            "springs": {
                "quantity": calc.springs.quantity if calc.springs else None,
                "coil_diameter": calc.springs.coil_diameter if calc.springs else None,
                "wire_diameter": calc.springs.wire_diameter if calc.springs else None,
                "length": calc.springs.length if calc.springs else None,
                "cycles": calc.springs.cycles if calc.springs else None,
                "estimated_cycles": calc.springs.estimated_cycles if calc.springs else None,
                "corrected_stress_psi": calc.springs.corrected_stress_psi if calc.springs else None,
                "turns": calc.springs.turns if calc.springs else None,
                "ippt": calc.springs.ippt if calc.springs else None,
                "is_duplex": calc.springs.is_duplex if calc.springs else False,
                "inner_coil_diameter": calc.springs.inner_coil_diameter if calc.springs else None,
                "inner_wire_diameter": calc.springs.inner_wire_diameter if calc.springs else None,
                "inner_length": calc.springs.inner_length if calc.springs else None,
                "duplex_pairs": calc.springs.duplex_pairs if calc.springs else 0,
                "wire_lb": (calc.springs.alternatives[0].get("wire_lb") if calc.springs and calc.springs.alternatives else None),
                "portal_price": (calc.springs.alternatives[0].get("portal_price") if calc.springs and calc.springs.alternatives else None),
                # Top 3 assemblies: IPPT, turns, cycles, wire lb.
                "options": (calc.springs.alternatives or [])[:3] if calc.springs else [],
            } if calc.springs else None,
            "drum": {
                "model": calc.drums.model if calc.drums else None,
                "offset": calc.drums.offset if calc.drums else None,
                "cable_diameter": calc.drums.cable_diameter if calc.drums else None,
                "cable_length": calc.drums.cable_length if calc.drums else None,
                "reason": calc.drums.reason if calc.drums else None,
            } if calc.drums else None,
            "shaft": {
                "diameter": calc.shaft.diameter if calc.shaft else None,
                "length_each": calc.shaft.length if calc.shaft else None,
                "pieces": calc.shaft.pieces if calc.shaft else None,
                "couplers": calc.shaft.coupler_qty if calc.shaft else None,
                "shaft_type": calc.shaft.shaft_type if calc.shaft else None,
                "operator_length": calc.shaft.operator_length if calc.shaft else None,
            } if calc.shaft else None,
            "track": {
                "size_inches": calc.track.size if calc.track else None,
                "vertical_length": calc.track.vertical_length if calc.track else None,
                "horizontal_length": calc.track.horizontal_length if calc.track else None,
                "radius": calc.track.radius if calc.track else None,
                "lift_type": calc.track.lift_type if calc.track else None,
            } if calc.track else None,
            "hardware": {
                "hinges": calc.hardware.hinges if calc.hardware else {},
                "brackets": calc.hardware.brackets if calc.hardware else {},
                "bolts": calc.hardware.bolts if calc.hardware else {},
                "struts": calc.hardware.struts if calc.hardware else {},
                "other": calc.hardware.other if calc.hardware else {},
                "z_strut_lengths": calc.hardware.z_strut_lengths if calc.hardware else None,
            } if calc.hardware else None,
            "weight_required": any("WEIGHT REQUIRED" in w for w in calc.warnings),
            "warnings": calc.warnings
        }


# Global instance
door_calculator = DoorCalculatorService()


# ============================================================================
# HELPER FUNCTIONS
# ============================================================================

def calculate_door_from_config(config: Dict[str, Any]) -> Dict[str, Any]:
    """
    Calculate door specifications from a configuration dictionary.

    Args:
        config: Dictionary with door configuration:
            - door_model: str (TX380, TX450, TX450-20, TX500, TX500-20)
            - width: int (inches) or dict with {feet: int, inches: int}
            - height: int (inches) or dict with {feet: int, inches: int}
            - lift_type: str (optional, default "standard_15")
            - track_size: int (optional, default 3)
            - window_type: str (optional, "18x8", "24x12", "34x16")
            - window_qty: int (optional, default 0)
            - double_end_caps: bool (optional, default False)
            - heavy_duty_hinges: bool (optional, default False)
            - target_cycles: int (optional, default 10000)

    Returns:
        Dictionary with complete calculation results
    """
    # Parse dimensions
    if isinstance(config.get("width"), dict):
        width = config["width"].get("feet", 0) * 12 + config["width"].get("inches", 0)
    else:
        width = config.get("width", 120)

    if isinstance(config.get("height"), dict):
        height = config["height"].get("feet", 0) * 12 + config["height"].get("inches", 0)
    else:
        height = config.get("height", 84)

    calc = door_calculator.calculate_door(
        door_model=config.get("door_model", config.get("doorModel", "TX450")),
        width_inches=width,
        height_inches=height,
        lift_type=config.get("lift_type", config.get("liftType", "standard_15")),
        track_size=config.get("track_size", config.get("trackSize", 3)),
        window_type=config.get("window_type", config.get("windowType")),
        window_qty=config.get("window_qty", config.get("windowQty", 0)),
        double_end_caps=config.get("double_end_caps", config.get("doubleEndCaps", False)),
        heavy_duty_hinges=config.get("heavy_duty_hinges", config.get("heavyDutyHinges", False)),
        target_cycles=config.get("target_cycles", config.get("targetCycles", 10000)),
        shaft_type=config.get("shaft_type", config.get("shaftType", "auto")),
        high_lift_inches=config.get("high_lift_inches", config.get("highLiftInches")),
        door_type=config.get("door_type", config.get("doorType", "commercial")),
        glazing_type=config.get("glazing_type", config.get("glazingType", "glass")),
        glass_pane_type=config.get("glass_pane_type", config.get("glassPaneType", "INSULATED")),
    )

    return door_calculator.get_calculation_summary(calc)
