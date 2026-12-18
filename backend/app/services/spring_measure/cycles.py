"""Rated cycle life for a wire at a given MIP (Canimex 10k-100k table)."""
from __future__ import annotations

CYCLE_LIVES = (10000, 15000, 25000, 50000, 100000)


def actual_cycle_life(calc, wire: float, mip_per_spring: float) -> int:
    """Highest standard cycle life this wire can carry at this MIP.

    @returns 0 when even 10k is past the wire's capacity.
    """
    best = 0
    for cycles in CYCLE_LIVES:
        cap = calc.get_mip_capacity(wire, cycles)
        if cap is not None and cap + 1e-6 >= mip_per_spring:
            best = cycles
        else:
            break
    return best
