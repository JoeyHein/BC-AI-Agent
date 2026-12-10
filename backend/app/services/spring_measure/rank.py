"""Rank spring candidates the way the shop buys a replacement.

Closest cycle life to the request (10_000 unless the tech asked for more),
then the least steel. More springs of a lighter wire come out ahead of a
heavier wire when that is what the steel weight says. .393 wire and heavier
is penalized so it is rarely the pick. When that is tied, the portal price
of the spring set breaks the tie. A spring with no portal price sorts after
one that has a price. Bulk steel-plus-cones costing is not a replacement
price. A stocked spring wins only a tie.
"""

from __future__ import annotations

from typing import Any, Callable, Optional, Sequence

from app.services.spring_measure.cycles import actual_cycle_life
from app.services.spring_calculator_service import (
    calculate_spring_weight,
    spring_calculator,
)
from app.services import spring_pricing

# Added to the steel key. Large enough that .393 loses to any normal wire
# that makes the cycle life, and small enough that it still wins when it
# is the only wire that does.
WIRE_393_PENALTY_LB = 80.0


def _unwrap(obj: Any) -> Any:
    selection = getattr(obj, "selection", None)
    if selection is not None and getattr(selection, "is_duplex", False):
        return selection
    return obj


def _qty(obj: Any) -> int:
    raw = getattr(obj, "quantity", None)
    if raw is None:
        raw = getattr(obj, "spring_quantity", 1)
    return int(raw or 1)


def _wires(obj: Any) -> list[float]:
    body = _unwrap(obj)
    wires = [float(body.wire_diameter)]
    inner = getattr(body, "inner_wire_diameter", None)
    if inner:
        wires.append(float(inner))
    return wires


# .393 and anything heavier (.406, .421, .437, …) is rarely the right buy.
HEAVY_WIRE_IN = 0.3925


def is_393(obj: Any) -> bool:
    """True when any wire in the set is .393 or heavier.

    The old check matched only .393/.3938, so .4062, .4218, and .4375
    escaped the penalty and won on raw steel.
    """
    return any(wire + 1e-9 >= HEAVY_WIRE_IN for wire in _wires(obj))


def total_steel_lb(obj: Any) -> float:
    """Pounds of spring wire in the whole assembly, outer and inner."""
    body = _unwrap(obj)
    if getattr(body, "is_duplex", False):
        pairs = int(getattr(body, "duplex_pairs", 0) or _qty(body) // 2)
        outer = calculate_spring_weight(body.wire_diameter, body.coil_diameter, body.length) * pairs
        inner = calculate_spring_weight(
            body.inner_wire_diameter, body.inner_coil_diameter, body.inner_length,
        ) * pairs
        return outer + inner
    one = getattr(body, "weight", 0) or calculate_spring_weight(
        body.wire_diameter, body.coil_diameter, body.length,
    )
    return float(one) * _qty(body)


def portal_assembly_cost(obj: Any) -> Optional[float]:
    """Portal price of this spring set, or None when a part has no book price.

    This is the replacement price. It is not the bulk $/lb steel-plus-cones
    figure. None is not a stand-in for zero: an unpriced set must not look cheap.

    @param obj A spring result, selection, or existing-mode pick.
    @returns Dollars, or None.
    """
    body = _unwrap(obj)
    qty = _qty(body)
    if getattr(body, "is_duplex", False):
        return spring_pricing.assembly_cost(
            body.wire_diameter, body.coil_diameter, body.length, qty,
            is_duplex=True,
            inner_wire_diameter=getattr(body, "inner_wire_diameter", None),
            inner_coil_diameter=getattr(body, "inner_coil_diameter", None),
            inner_length=getattr(body, "inner_length", None),
            duplex_pairs=int(getattr(body, "duplex_pairs", 0) or 0),
        )
    return spring_pricing.assembly_cost(
        body.wire_diameter, body.coil_diameter, body.length, qty,
    )


def _mip(obj: Any) -> float:
    body = _unwrap(obj)
    mip = getattr(body, "mip_per_spring", 0) or getattr(obj, "mip_per_spring", 0) or 0
    return float(mip)


def candidate_cycle_life(obj: Any) -> int:
    """Actual cycle life. 0 means the wire cannot make 10,000 cycles at this load.

    A duplex is only as good as its weaker wire. A 0 from the inner spring
    stays 0; it is not ignored in favour of the outer.

    @param obj A spring result, selection, or existing-mode pick.
    @returns Standard cycle life, or 0.
    """
    mip = _mip(obj)
    if mip <= 0:
        return 0
    actual = actual_cycle_life(spring_calculator, _wires(obj)[0], mip)
    body = _unwrap(obj)
    if getattr(body, "is_duplex", False) and getattr(body, "inner_wire_diameter", None):
        inner_mip = getattr(body, "inner_mip_per_spring", None)
        if inner_mip is None:
            inner_mip = mip
        inner_actual = actual_cycle_life(spring_calculator, body.inner_wire_diameter, inner_mip) if inner_mip else 0
        actual = min(actual, inner_actual)
    return actual


def without_zero_cycles(candidates: Sequence[Any]) -> tuple[list[Any], int]:
    """Drop springs that rate 0 cycles.

    @param candidates Ranked or unranked spring objects.
    @returns The springs that rate at least 10k, and how many were dropped.
    """
    kept: list[Any] = []
    dropped = 0
    for item in candidates:
        if candidate_cycle_life(item) <= 0:
            dropped += 1
        else:
            kept.append(item)
    return kept, dropped


def cycle_distance(obj: Any, target_cycles: int) -> tuple[int, int]:
    """(band, distance from the target). Lower sorts first.

    Band 0 meets the request. Band 1 is a real rating under the request,
    closer to the target first. Band 2 is 0 cycles. A 0-cycle spring used
    to share band 1 with a 10k spring, so the lighter steel won.
    """
    actual = candidate_cycle_life(obj)
    if actual <= 0:
        return (2, 1_000_000)
    if actual < target_cycles:
        return (1, target_cycles - actual)
    return (0, actual - target_cycles)


def is_stocked(obj: Any) -> bool:
    """True when both windings of the outer spring have a price-book row."""
    from app.services.bc_part_number_mapper import get_bc_mapper

    body = _unwrap(obj)
    mapper = get_bc_mapper()
    lh = mapper.get_spring_part_number(float(body.wire_diameter), float(body.coil_diameter), "LH")
    rh = mapper.get_spring_part_number(float(body.wire_diameter), float(body.coil_diameter), "RH")
    return spring_pricing.price_of(lh.part_number) is not None and spring_pricing.price_of(rh.part_number) is not None


def rank_key(obj: Any, target_cycles: int) -> tuple:
    """Sort key. Lower is the spring we would buy.

    @param obj A SpringResult, SpringSelection, or duplex adapter.
    @param target_cycles Requested cycle life. 10_000 when the tech did not ask.
    """
    meets, distance = cycle_distance(obj, target_cycles)
    steel = total_steel_lb(obj)
    penalized = steel + (WIRE_393_PENALTY_LB if is_393(obj) else 0.0)
    # Cost is the portal price of the set. A missing price is (1, 0), which
    # sorts after every real price on this key and does not invent a $/lb figure.
    portal = portal_assembly_cost(obj)
    cost_key = (0, round(portal, 2)) if portal is not None else (1, 0.0)
    reasonable = 0 if float(getattr(_unwrap(obj), "length", 0) or 0) <= 75 else 1
    return (
        reasonable,
        meets,
        distance,
        round(penalized, 2),
        cost_key,
        0 if is_stocked(obj) else 1,
        _wires(obj)[0],
    )


def order_candidates(
    candidates: Sequence[Any],
    target_cycles: int,
    legacy_key: Optional[Callable[[Any], Any]] = None,
    priced_only: bool = True,
) -> list[Any]:
    """Candidates in buy order. Priced springs win the pool when any exist.

    An empty price book keeps every candidate and uses ``legacy_key`` only
    when ranking data is missing. With a book, unpriced springs drop out so
    a missing SKU cannot look free.

    @param candidates Springs that already cleared MIP and the shaft.
    @param target_cycles Requested cycle life.
    @param legacy_key Ordering used when nothing has a price.
    @returns The same objects, best first. Empty when ``candidates`` is empty.
    """
    if not candidates:
        return []
    # A 0-cycle spring is not a candidate. It used to tie with a real
    # under-target spring and win on steel weight.
    pool, _dropped = without_zero_cycles(candidates)
    if not pool:
        return []
    if priced_only and spring_pricing.has_price_book():
        priced = [item for item in pool if _assembly_priced(item)]
        if priced:
            pool = priced
        elif legacy_key is not None:
            return sorted(pool, key=legacy_key)
    ordered = sorted(pool, key=lambda item: rank_key(item, target_cycles))
    unique = []
    seen = set()
    for item in ordered:
        body = _unwrap(item)
        inner = getattr(body, "inner_wire_diameter", None) or 0
        ident = (
            round(float(body.wire_diameter), 4),
            round(float(body.coil_diameter), 3),
            round(float(body.length), 1),
            _qty(body),
            round(float(inner), 4),
            round(float(getattr(body, "inner_length", 0) or 0), 1),
        )
        if ident in seen:
            continue
        seen.add(ident)
        unique.append(item)
    return unique


def _assembly_priced(obj: Any) -> bool:
    return portal_assembly_cost(obj) is not None
