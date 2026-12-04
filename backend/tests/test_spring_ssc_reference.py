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
