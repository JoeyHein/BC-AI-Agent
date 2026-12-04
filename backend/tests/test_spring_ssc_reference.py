"""Service Spring Corp (SSC) Spring Engineering reference cases.

Our calculator must match SSC's results within one wire size, +/-1" of
length and 0.1 turns. Add a case here for every SSC result Joey sends
(see the Phase 0 ten-door list).
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services.door_calculator_service import door_calculator
from app.services.spring_calculator_service import spring_calculator

# Canimex wire steps used to measure "within one wire size".
WIRES = sorted(spring_calculator.dividers.keys())


def _wire_steps(a, b):
    ia = min(range(len(WIRES)), key=lambda i: abs(WIRES[i] - a))
    ib = min(range(len(WIRES)), key=lambda i: abs(WIRES[i] - b))
    return abs(ia - ib)


def _assert_close(ours_wire, ours_len, ssc_wire, ssc_len):
    assert _wire_steps(ours_wire, ssc_wire) <= 1, (ours_wire, ssc_wire)
    assert abs(ours_len - ssc_len) <= 1.0, (ours_len, ssc_len)


class TestSscSingleSpring:
    """SSC web: 16'0" x 8'0", 299 lb, Standard lift, 15" radius, APCO 400-8,
    Single, 2 springs, 1-3/4" ID, 10,000 cycles ->
    .250 wire, 1.75" ID, 38.5" long, 8.8 turns, TIPPT 77.1,
    multiplier 0.257806, 13,000 cycles."""

    def test_drum_turns_and_ippt(self):
        drum, multiplier, turns = spring_calculator.get_drum_data(96, 15, "D400-96")
        assert abs(turns - 8.8) <= 0.1
        assert multiplier == pytest.approx(0.257806, abs=0.0005)
        assert spring_calculator.calculate_ippt(multiplier, 299) == pytest.approx(77.1, abs=0.2)

    def test_spring_matches_ssc(self):
        r = spring_calculator.calculate_spring(
            door_weight=299, door_height=96, track_radius=15, spring_qty=2,
            coil_diameter=1.75, target_cycles=10000, drum_model="D400-96",
            sold_coils_only=False,
        )
        assert r is not None
        assert r.coil_diameter == 1.75
        assert abs(r.turns - 8.8) <= 0.1
        _assert_close(r.wire_diameter, r.length, 0.25, 38.5)


class TestSscDuplex28x20HighLift:
    """SSC/SSSpring Engineering 5.1.3 (Joey, PR #23): 28' x 20', 72" high
    lift, D800-120, 1900.9 lb, Duplex, 6 springs, 10,000 cycles ->
    outer .3625 x 6 x 38.25", inner .2955 x 3.75 x 37.25", 12.6 turns,
    multiplier 0.3910977. One shaft, no tandem."""

    def _sel(self):
        return door_calculator._calculate_duplex_springs(
            1900.9, 240, 10000, 15, inventory=None, duplex_pairs=6,
            drum_model="D800-120", high_lift_inches=72, width_inches=336,
        )

    def test_turns_and_multiplier(self):
        _, multiplier, turns = spring_calculator.get_drum_data(240, 15, "D800-120", high_lift_inches=72)
        assert abs(turns - 12.6) <= 0.1
        assert multiplier == pytest.approx(0.3910977, abs=0.0005)

    def test_nest_matches_ssc(self):
        sel = self._sel()
        assert sel is not None
        assert sel.is_duplex and sel.duplex_pairs == 6
        assert sel.is_tandem is False
        assert abs(sel.turns - 12.6) <= 0.1
        _assert_close(sel.wire_diameter, sel.length, 0.3625, 38.25)
        _assert_close(sel.inner_wire_diameter, sel.inner_length, 0.2955, 37.25)

    def test_nest_lengths_with_ssc_wires(self):
        ippt = 0.3910977 * 1900.9
        nest = spring_calculator.duplex_nest(0.3625, 0.2955, 6, ippt)
        assert nest["outer_length"] == pytest.approx(38.25, abs=1.0)
        assert nest["inner_length"] == pytest.approx(37.25, abs=1.0)
        assert nest["outer_length"] - nest["inner_length"] == pytest.approx(1.0, abs=0.01)

    def test_auto_selection_picks_the_ssc_nest(self):
        """Left to choose, the selector lands on SSC's 6-nest single-shaft pack."""
        drum = door_calculator._select_drum(
            240, 1900.9, {"type": "high", "radius": 15}, effective_height=312, track_size=3,
        )
        assert drum.model == "D800-120"
        sel = door_calculator._calculate_springs(
            door_weight=1900.9, height_inches=240, width_inches=336, drums=drum,
            target_cycles=10000, high_lift_inches=72,
        )
        assert sel is not None and sel.is_duplex
        assert sel.is_tandem is False
        assert sel.duplex_pairs == 6
        _assert_close(sel.wire_diameter, sel.length, 0.3625, 38.25)
        _assert_close(sel.inner_wire_diameter, sel.inner_length, 0.2955, 37.25)


# --- Service Spring engine, ten-door check (2026-12-04) ---------------------
# Expected wires/turns come from running Service Spring's own Spring
# Engineering engine (decompiled app, module 3298) on these exact inputs.
import pytest as _pytest

from app.services.door_calculator_service import door_calculator as _dc, _ssc_torsion_fits
from app.services.spring_calculator_service import spring_calculator as _sc, ssc_cycles_factor

_SSC_DUPLEX = [
    # (weight, height, width, hl, drum, cycles, nests, ssc outer, ssc inner, ssc outer length)
    (1341, 240, 288, 72, "D800-120", 25000, 4, 0.4062, 0.3195, 57.25),
    (644, 192, 192, 72, "D575-120", 25000, 2, 0.3625, 0.295, 51.0),
    (856, 192, 192, 36, "D525-54", 10000, 2, 0.3625, 0.283, 41.0),
    (1738, 240, 288, 0, "D800-384", 10000, 4, 0.3938, 0.3125, 35.25),
    (1108, 192, 240, 0, "1350-336", 25000, 4, 0.375, 0.3065, 54.25),
]


@_pytest.mark.parametrize("lb,h,w,hl,drum,cyc,nests,ow,iw,ol", _SSC_DUPLEX)
def test_duplex_wires_match_service_spring(lb, h, w, hl, drum, cyc, nests, ow, iw, ol):
    s = _dc._calculate_duplex_springs(lb, h, cyc, 15, None, nests, drum, hl, w)
    assert s is not None
    assert s.wire_diameter == ow
    assert s.inner_wire_diameter == iw
    # Lengths: our Canimex-divider nest vs SSC's own rate model, within 1.5"
    assert abs(s.length - ol) <= 1.5


def test_ssc_cycles_factor():
    assert ssc_cycles_factor(10000) == 1.0
    assert ssc_cycles_factor(25000) == 0.8218
    assert 0.8218 > ssc_cycles_factor(30000) > 0.7085


def test_vertical_drum_below_table_extrapolates_not_clamps():
    # SSC: 1350-336 at 16' vertical = 13.28 turns (table starts at 18' = 14.0)
    drum, mult, turns = _sc.get_drum_data(192, 15, "1350-336")
    assert turns == 13.3
    # In-table heights round up to the next row
    assert _sc.get_drum_data(216, 15, "1350-336")[2] == 14.0


def test_ssc_torsion_width_rule():
    # (wound length) x nests + 24" <= door width
    assert _ssc_torsion_fits(288, 62.36, 4)
    assert not _ssc_torsion_fits(240, 59.23, 4)


# --- Joey's rule decisions, 2026-12-04 --------------------------------------
from app.services.door_calculator_service import (
    _duplex_only_if_needed, SSC_MAX_ASSEMBLY_MIP as _MAXMIP,
)


def test_two_nest_pack_over_max_assembly_mip_is_not_offered():
    """Rule 3: 16x16 vertical 856 lb on 1100-216 gives ~2135 MIP per nest on
    2 nests (SSC: over max 2000). 2 nests is dropped, 4 nests is used."""
    assert _MAXMIP == 2000
    assert _dc._calculate_duplex_springs(856, 192, 10000, 15, None, 2, "1100-216", 0, 192) is None
    s = _dc._calculate_duplex_springs(856, 192, 10000, 15, None, 4, "1100-216", 0, 192)
    assert s is not None and s.duplex_pairs == 4


def test_over_cap_two_nest_door_auto_selects_four_nests():
    drum = _dc._select_drum(
        192, 856, {"type": "vertical", "radius": 15}, effective_height=192, track_size=3,
    )
    sel = _dc._calculate_springs(
        door_weight=856, height_inches=192, width_inches=192, drums=drum,
        target_cycles=10000,
    )
    assert sel is not None
    assert sel.is_duplex and sel.duplex_pairs == 4   # 2 nests is over the 2000 MIP cap


def test_no_maximum_spring_length():
    """Rule 4: a long spring is never rejected or ranked down for length.
    A regular layout that meets the cycle target keeps priority over duplex
    whatever its length; and no length warning is attached."""
    class _Reg:
        is_duplex = False
        spring_quantity = 2
    class _Dup:
        is_duplex = True
    import app.services.door_calculator_service as m
    orig = m._candidate_facts
    try:
        m._candidate_facts = lambda c: {"achieved": 25000, "length": 85.0 if isinstance(c, _Reg) else 40.0}
        reg, dup = _Reg(), _Dup()
        assert _duplex_only_if_needed([reg, dup], 25000) == [reg]   # 85" regular still wins
        assert _duplex_only_if_needed([dup], 25000) == [dup]
    finally:
        m._candidate_facts = orig
    import inspect
    assert "exceeds maximum practical length" not in inspect.getsource(m)
