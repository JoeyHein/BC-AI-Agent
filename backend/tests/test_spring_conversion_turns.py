"""Existing-spring conversion must carry the door's turns.

Picking the cheapest wire without checking it can take the turns the
measured spring was rated for offered a .2187 x 16.26 for a .2437 x 27
pair: max 5.6 turns on a door that needs 7.7, a 0-cycle spring.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services.spring_calculator_service import SpringCalculatorService


def test_replacement_takes_the_measured_turns():
    calc = SpringCalculatorService()
    r = calc.calculate_conversion(
        current_wire=0.2437, current_coil=2.0, current_length=27,
        current_spring_qty=2, replacement_spring_qty=2, target_cycles=10000,
    )
    assert r["success"]
    cur, rep = r["current"], r["replacement"]
    assert rep["max_turns"] >= cur["max_turns"]
    assert rep["mip_capacity"]["target"] * rep["spring_quantity"] >= cur["mip_capacity"]["10k"] * cur["spring_quantity"]


def test_pair_to_single_still_carries_the_turns():
    calc = SpringCalculatorService()
    r = calc.calculate_conversion(
        current_wire=0.2253, current_coil=2.0, current_length=26,
        current_spring_qty=2, replacement_spring_qty=1, target_cycles=10000,
    )
    if r.get("replacement"):
        cur, rep = r["current"], r["replacement"]
        assert rep["mip_capacity"]["target"] * 1 >= cur["mip_capacity"]["10k"] * 2 - 1e-6
