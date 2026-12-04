"""Stress-based torsion-spring cycle life, and the two sizing mismatches beside it.

The cycle number is the Wahl-corrected bending stress read off the Canimex
MIP chart (the same chart the sizer uses), not the 10k/15k/25k target.
Oil-tempered and galvanized wire share that chart.

AL976 18'×14' polycarbonate, 3" track, 15" radius:
the specs panel used to floor the strut chart (4 struts, 574 lb) and the
parts list rounded it up (5 struts, 588 lb), so they picked different
springs. High lift of 120" used to leave D575-120 because door+HL was
compared to the chart's max door height, even though the catalog has the cell.
"""
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services.bc_part_number_mapper import get_bc_mapper
from app.services.door_calculator_service import door_calculator
from app.services.part_number_service import get_parts_for_door_config
from app.services.spring_calculator_service import (
    corrected_bending_stress_psi,
    spring_calculator,
    wahl_bending_factor,
)


def _al976(hl):
    calc = door_calculator.calculate_door(
        door_model="AL976",
        width_inches=18 * 12,
        height_inches=14 * 12,
        lift_type="high_lift",
        track_size=3,
        target_cycles=10000,
        high_lift_inches=hl,
        door_type="aluminium",
        glazing_type="polycarbonate",
    )
    parts = get_parts_for_door_config(dict(
        doorType="aluminium",
        doorSeries="AL976",
        doorWidth=18 * 12,
        doorHeight=14 * 12,
        doorCount=1,
        panelColor="CLEAR",
        panelDesign="FULL",
        glazingType="polycarbonate",
        trackRadius="15",
        trackThickness="3",
        liftType="high_lift",
        highLiftInches=hl,
        targetCycles=10000,
        hardware={},
    ))
    return calc, parts


class TestWahlStress:
    def test_wahl_factor_at_index_10(self):
        # C = (3.375 + 0.375) / 0.375 = 10
        # Kb = (4*100 - 10 - 1) / (4*10*9) = 389/360
        assert abs(wahl_bending_factor(0.375, 3.375) - (389 / 360)) < 1e-9

    def test_stress_uses_mean_diameter_and_torque(self):
        torque = 1000.0
        stress = corrected_bending_stress_psi(0.375, 6.0, torque)
        mean = 6.0 + 0.375
        c_ratio = mean / 0.375
        kb = (4 * c_ratio ** 2 - c_ratio - 1) / (4 * c_ratio * (c_ratio - 1))
        expected = kb * 32 * torque / (math.pi * 0.375 ** 3)
        assert abs(stress - expected) < 1e-6

    def test_cycles_rise_as_stress_falls(self):
        wire, coil = 0.375, 6.0
        cap = spring_calculator.get_mip_capacity(wire, 10000)
        previous_cycles = 0
        previous_stress = None
        for fraction in (1.0, 0.95, 0.9, 0.8, 0.7, 0.55):
            cycles, stress = spring_calculator.estimated_cycle_life(wire, coil, cap * fraction)
            assert cycles > previous_cycles
            if previous_stress is not None:
                assert stress < previous_stress
            previous_cycles = cycles
            previous_stress = stress

    def test_larger_coil_is_less_stressed(self):
        wire = 0.250
        torque = spring_calculator.get_mip_capacity(wire, 10000)
        small = corrected_bending_stress_psi(wire, 2.0, torque)
        large = corrected_bending_stress_psi(wire, 3.75, torque)
        assert large < small
        small_life, _ = spring_calculator.estimated_cycle_life(wire, 2.0, torque)
        large_life, _ = spring_calculator.estimated_cycle_life(wire, 3.75, torque)
        assert large_life > small_life

    def test_twenty_k_anchor_sits_between_15_and_25(self):
        wire = 0.331
        s15 = spring_calculator.allowable_corrected_stress(wire, 15000)
        s20 = spring_calculator.allowable_corrected_stress(wire, 20000)
        s25 = spring_calculator.allowable_corrected_stress(wire, 25000)
        assert s25 < s20 < s15
        # The anchor is on the log curve, so that stress reads back as 20,000.
        ref = spring_calculator.reference_coil(wire)
        # Invert stress = Kb * 32 * M / (pi d^3) for the torque that hits s20
        # on the reference coil, then estimate.
        kb = wahl_bending_factor(wire, ref)
        torque = s20 * math.pi * wire ** 3 / (32 * kb)
        cycles, _ = spring_calculator.estimated_cycle_life(wire, ref, torque)
        assert cycles == 20000

    def test_spring_at_10k_mip_is_at_least_about_10k(self):
        wire = 0.250
        torque = spring_calculator.get_mip_capacity(wire, 10000)
        ref = spring_calculator.reference_coil(wire)
        at_ref, _ = spring_calculator.estimated_cycle_life(wire, ref, torque)
        assert at_ref == 10000
        # Every sold coil is at least as large as the reference ID, so a
        # spring the sizer accepts at 10k is not under 10k.
        for coil in (2.0, 2.625, 3.75, 6.0):
            if coil not in spring_calculator.dividers[wire]:
                continue
            cycles, _ = spring_calculator.estimated_cycle_life(wire, coil, torque)
            assert cycles >= 10000

    def test_sized_10k_spring_estimates_at_least_10k(self):
        """A spring the calculator accepts for a 10k target is about 10k or more."""
        result = spring_calculator.calculate_spring(
            door_weight=200,
            door_height=84,
            track_radius=15,
            spring_qty=2,
            wire_diameter=0.250,
            coil_diameter=2.0,
            target_cycles=10000,
            drum_model="D400-96",
        )
        assert result is not None
        assert result.achieved_cycles >= 10000
        assert result.estimated_cycles >= 10000
        assert result.corrected_stress_psi > 0


class TestAl976PartsMatchTheSelectedSpring:
    def test_high_lift_60_uses_the_top_option(self):
        calc, parts = _al976(60)
        spring = calc.springs
        top = spring.alternatives[0]
        assert spring.quantity == top["quantity"] == 4
        assert abs(spring.wire_diameter - 0.295) < 1e-6
        assert abs(spring.coil_diameter - 3.75) < 1e-6
        assert spring.estimated_cycles == top["estimated_cycles"] == 14000
        assert calc.drums.model == "D575-120"
        assert "60\"" in calc.drums.reason
        assert "1000 lb" in calc.drums.reason
        _assert_parts_are_the_selected_spring(calc, parts)
        assert parts["spring_engineering"]["estimated_cycles"] == 14000
        assert parts["spring_engineering"]["customer_visible"] is False

    def test_high_lift_120_stays_on_d575_and_matches_parts(self):
        calc, parts = _al976(120)
        spring = calc.springs
        top = spring.alternatives[0]
        assert calc.drums.model == "D575-120"
        assert "120\"" in calc.drums.reason
        assert spring_calculator.hl_drum_supports("D575-120", 168, 120)
        assert spring.quantity == top["quantity"] == 2
        assert abs(spring.wire_diameter - 0.4062) < 1e-6
        assert abs(spring.coil_diameter - 6.0) < 1e-6
        assert spring.estimated_cycles == top["estimated_cycles"] == 14700
        # The old pick was a 68" .437 spring with a 60" warning. This one fits.
        assert spring.length < 60
        warnings = [p for p in parts["parts_list"] if p.get("notes") == "spring_validation_warning"]
        assert warnings == []
        _assert_parts_are_the_selected_spring(calc, parts)
        assert parts["spring_engineering"]["drum_model"] == "D575-120"
        assert parts["spring_engineering"]["estimated_cycles"] == 14700

    def test_cycle_estimate_is_not_a_quote_comment(self):
        _, parts = _al976(60)
        for line in parts["parts_list"]:
            text = f"{line.get('description') or ''} {line.get('notes') or ''}".lower()
            assert "cycle" not in text
            assert "14,000" not in text
            assert "~14000" not in text


class TestDrumReason:
    def test_d575_has_chart_capacity_for_120_inch_lift(self):
        cell = spring_calculator.get_drum_data(168, 15, "D575-120", high_lift_inches=120)
        assert cell is not None
        drum = door_calculator._select_drum(
            168, 588, {"type": "high", "radius": 15},
            effective_height=168 + 120, track_size=3,
        )
        assert drum.model == "D575-120"
        assert "120\"" in drum.reason
        assert "D800-120" not in drum.reason

    def test_over_weight_d575_explains_the_step_up(self):
        drum = door_calculator._select_drum(
            168, 1500, {"type": "high", "radius": 15},
            effective_height=168 + 120, track_size=3,
        )
        assert drum.model != "D575-120"
        assert "D575-120" in drum.reason
        assert "1000 lb" in drum.reason


def _assert_parts_are_the_selected_spring(calc, parts):
    spring = calc.springs
    mapper = get_bc_mapper()
    lh = mapper.get_spring_part_number(spring.wire_diameter, spring.coil_diameter, "LH").part_number
    rh = mapper.get_spring_part_number(spring.wire_diameter, spring.coil_diameter, "RH").part_number
    lines = [p for p in parts["parts_list"] if p.get("category") == "spring" and p.get("part_number") in (lh, rh)]
    assert {p["part_number"] for p in lines} == {lh, rh}
    # Springs per hand: a duplex nest is one outer per position.
    hands = (spring.duplex_pairs // 2) if spring.is_duplex else spring.quantity // 2
    inches = math.ceil(spring.length) * hands
    assert all(p["quantity"] == inches for p in lines)
    eng = parts["spring_engineering"]
    assert eng["wire_diameter"] == spring.wire_diameter
    assert eng["coil_diameter"] == spring.coil_diameter
    assert eng["quantity"] == spring.quantity
    assert abs(eng["door_weight_lb"] - calc.weight.total_weight) < 1.0
