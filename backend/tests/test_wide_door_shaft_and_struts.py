"""30'2" x 16'0" TX500, high lift, six 24x12 lites.

The strut chart used to stop at 26'2" and reuse that row, then relabel
anything 28' wide or more as Z-struts at 2.446 lb/ft. Thermalex's 16ga
sheet continues through 30'0". A 16' door on that row is 16 struts of
16ga, not 9 Z-struts.

A door this wide also takes four pieces of 1-1/4" keyed shaft. The
2,000 MIP cap stays per nest (one duplex assembly), not per coil.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services.door_calculator_service import door_calculator
from app.services.part_number_service import (
    PartNumberService,
    get_parts_for_door_config,
)
from app.services.spring_calculator_service import (
    SSC_MAX_ASSEMBLY_MIP,
    spring_calculator,
)

WIDTH = 30 * 12 + 2  # 362
HEIGHT = 16 * 12     # 192


def _calc(high_lift):
    return door_calculator.calculate_door(
        "TX500",
        WIDTH,
        HEIGHT,
        lift_type="high_lift",
        track_size=3,
        window_type="24x12",
        window_qty=6,
        target_cycles=10000,
        high_lift_inches=high_lift,
        door_type="commercial",
        double_end_caps=True,
    )


def _parts(high_lift):
    return get_parts_for_door_config({
        "doorType": "commercial",
        "doorSeries": "TX500",
        "doorWidth": WIDTH,
        "doorHeight": HEIGHT,
        "doorCount": 1,
        "panelColor": "WHITE",
        "panelDesign": "UDC",
        "hardware": {
            "struts": True, "tracks": True, "springs": True,
            "hardwareKits": True, "weatherStripping": True,
            "bottomRetainer": True, "shafts": True,
        },
        "targetCycles": 10000,
        "trackThickness": "3",
        "trackRadius": "15",
        "trackMount": "bracket",
        "liftType": "high_lift",
        "highLiftInches": high_lift,
        "hasWindows": True,
        "windowInsert": "24X12_THERMOPANE",
        "windowQty": 6,
    }).get("parts_list", [])


class TestStrutChartPast26Feet:
    def test_30_2_by_16_is_sixteen_16ga_struts(self):
        info = PartNumberService._get_strut_requirements(WIDTH, HEIGHT)
        assert info["count"] == 16
        assert info["type"] == "16ga"
        assert info["weight_per_ft"] == pytest.approx(1.0594)

    def test_26_2_row_is_not_reused_for_30_feet(self):
        # 26'2" (314") is the last row of the original sheet: 9 struts at 16'.
        # 28'0" is its own 16ga row and is still 9. 30'0" jumps to 16.
        at_26_2 = PartNumberService._get_strut_requirements(26 * 12 + 2, HEIGHT)
        at_28 = PartNumberService._get_strut_requirements(28 * 12, HEIGHT)
        at_30 = PartNumberService._get_strut_requirements(30 * 12, HEIGHT)
        assert at_26_2["count"] == 9 and at_26_2["type"] == "16ga"
        assert at_28["count"] == 9 and at_28["type"] == "16ga"
        assert at_30["count"] == 16 and at_30["type"] == "16ga"

    def test_calculator_strut_weight_is_the_16ga_rate(self):
        calc = _calc(80)
        # 16 struts x (362/12) ft x 1.0594 lb/ft
        assert calc.weight.strut_weight == pytest.approx(511.34, abs=0.1)
        assert calc.weight.total_weight == pytest.approx(1765.46, abs=0.2)
        assert calc.weight.strut_weight < 600


class TestWideShaft:
    def test_preview_is_four_pieces_of_one_and_a_quarter(self):
        shaft = _calc(80).shaft
        assert shaft.diameter == "1-1/4"
        assert shaft.pieces == 4
        assert shaft.coupler_qty == 3
        # Shortest stocked 1-1/4" stick. Ideal cuts are 7'6" and 9'6",
        # and those SKUs are not in the catalog.
        assert shaft.length == 186
        assert shaft.operator_length == 186

    def test_bom_matches_the_preview(self):
        parts = _parts(80)
        shafts = [
            p for p in parts
            if p.get("category") == "shaft" and (p.get("part_number") or "").startswith("SH")
        ]
        assert len(shafts) == 1
        assert shafts[0]["part_number"] == "SH10-21506-00"
        assert shafts[0]["quantity"] == 4
        assert not any(
            (p.get("part_number") or "").startswith("SH11-") for p in parts
        )
        couplers = [
            p for p in parts if p.get("part_number") == "SP12-00161-00"
        ]
        assert couplers and couplers[0]["quantity"] == 3
        assert not any(p.get("part_number") == "SP12-00160-00" for p in parts)
        notes = {p.get("notes") for p in parts}
        assert "shaft_cut_from_stock" in notes
        assert "shaft_bore_125" in notes

    def test_just_under_30_feet_stays_on_one_inch_shaft(self):
        # 29'11" is still on the wide strut sheet, but the four-piece
        # 1-1/4" rule starts at 30'0".
        info = PartNumberService._get_strut_requirements(29 * 12 + 11, HEIGHT)
        assert info["type"] == "16ga"
        from app.services.part_number_service import DoorConfiguration
        cfg = DoorConfiguration(
            door_type="commercial",
            door_series="TX500",
            door_width=29 * 12 + 11,
            door_height=HEIGHT,
            door_count=1,
            panel_color="WHITE",
            panel_design="UDC",
            door_weight=1500,
        )
        parts = PartNumberService()._get_shaft_parts(cfg, spring_count=2)
        shaft_pns = [
            p.part_number for p in parts
            if p.category == "shaft" and p.part_number.startswith("SH")
        ]
        assert shaft_pns
        assert all(pn.startswith("SH11-") for pn in shaft_pns)
        # Two 15'6" sticks are 372". The span is 377", so the count rises
        # to 3. The four-piece minimum does not apply under 30'.
        qty = sum(p.quantity for p in parts if p.part_number in shaft_pns)
        assert qty == 3


class TestSpringPackKeepsTheNestCap:
    @pytest.mark.parametrize("high_lift,length,inner_length", [
        (80, 35.7, 34.7),
        (82, 35.99, 34.99),
    ])
    def test_six_nests_clear_the_cap_and_four_do_not(self, high_lift, length, inner_length):
        # The cap is the MIP of one nest (IPPT x turns / nests), the same
        # quantity Service Spring calls the assembly MIP. It is not the MIP
        # of one coil inside the nest. Dividing by the coil count (2 x nests)
        # would let a 4-nest pack through.
        assert SSC_MAX_ASSEMBLY_MIP == 2000
        calc = _calc(high_lift)
        spring = calc.springs
        assert spring is not None
        assert spring.is_duplex
        assert spring.duplex_pairs == 6
        assert spring.quantity == 12
        assert spring.is_tandem is False
        assert spring.wire_diameter == pytest.approx(0.3625)
        assert spring.inner_wire_diameter == pytest.approx(0.289)
        assert spring.coil_diameter == pytest.approx(6.0)
        assert spring.inner_coil_diameter == pytest.approx(3.75)
        assert spring.length == pytest.approx(length, abs=0.05)
        assert spring.inner_length == pytest.approx(inner_length, abs=0.05)
        assert calc.drums.model == "D800-120"
        nest_mip = spring_calculator.calculate_mip(
            spring.ippt, spring.turns, spring.duplex_pairs,
        )
        assert nest_mip <= SSC_MAX_ASSEMBLY_MIP
        four = door_calculator._calculate_duplex_springs(
            calc.weight.total_weight, HEIGHT, 10000, 15, None,
            4, "D800-120", high_lift, WIDTH,
        )
        assert four is None

    def test_bom_spring_matches_the_preview_at_80(self):
        parts = _parts(80)
        comment = next(
            p["description"] for p in parts
            if p.get("category") == "spring_comment" and "Outer" in (p.get("description") or "")
        )
        assert "0.3625" in comment
        assert "0.289" in comment
        assert "3 LH + 3 RH" in comment
        # 6" cones match the 1-1/4" bar. 3-3/4" has no 1-1/4" winder set.
        assert any(p.get("part_number") == "SP12-00236-00" for p in parts)
        assert any(p.get("part_number") == "SP12-00242-00" for p in parts)
        assert any(p.get("notes") == "winder_bore_mismatch" for p in parts)
