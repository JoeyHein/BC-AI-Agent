"""Tech measure adapter (ported from elevated-doors-platform spring_calc/measure.py).

Runs on the live OpenDC calculator. SKUs, duplex conversions, no install steps.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import json
import math
from pathlib import Path

import pytest

from app.services.spring_measure.measure import ippt_blocks_auto_quote, measure, wire_from_coil_count
from app.services.spring_calculator_service import SpringCalculatorService, normalize_wire_diameter  # noqa: F401



def test_coil_count_is_wire_size():
    assert wire_from_coil_count(2.5, 10) == 0.25
    with pytest.raises(ValueError):
        wire_from_coil_count(2.5, 11)


def test_existing_spring_offers_duplex_shorter_than_the_original():
    result = measure({
        "mode": "existing",
        "wireInches": 0.421,
        "coilInches": 6.0,
        "lengthInches": 58,
        "wind": "LH",
        "count": 2,
    })
    assert result["customerScript"]
    assert result["options"]
    assert all(option.get("cycles") != 0 for option in result["options"])
    duplex = [option for option in result["options"] if option["kind"] == "duplex"]
    # A duplex that cannot make 10k cycles is left off, not offered as shorter.
    if not duplex:
        assert any("0-cycle" in warning for warning in result["warnings"])
        return
    for option in duplex:
        outers = [line for line in option["lines"] if line.get("coilInches") == 6.0]
        assert outers
        assert outers[0]["lengthInches"] < 58
        assert outers[0]["sku"].startswith("SP11-")
        assert {line["hand"] for line in outers} == {"LH", "RH"}
        assert outers[0]["sku"].endswith("-01") or outers[0]["sku"].endswith("-02")
    blob = json.dumps(result).lower()
    assert "price" not in blob
    assert "winding bar" not in blob


def test_door_measurement_returns_a_spring_pair():
    result = measure({
        "mode": "door",
        "widthInches": 108,
        "heightInches": 84,
        "weightPounds": 180,
        "liftType": "standard",
        "trackRadius": 15,
        "cycleLife": 10000,
        "doorType": "residential",
    })
    assert result["options"]
    skus = [line["sku"] for line in result["options"][0]["lines"] if line["category"] == "spring"]
    assert any(sku.endswith("-01") for sku in skus)
    assert any(sku.endswith("-02") for sku in skus)
    assert result["shaft"]
    assert result["customerScript"].startswith("Please stay clear")
    assert result["autoQuote"] is True


PAIR_243 = {
    "mode": "existing",
    "wireInches": 0.243,
    "coilInches": 2.0,
    "lengthInches": 30,
    "wind": "LH",
    "count": 2,
}


def _spring_lines(option):
    return [line for line in option["lines"] if line["category"] == "spring"]


def _replacement(result):
    return next(option for option in result["options"] if option["id"] == "replacement")


def _total_ippt(wire, coil, length, qty):
    calc = SpringCalculatorService()
    norm = normalize_wire_diameter(wire)
    divider = calc.get_divider(norm, coil)
    active = length - calc.get_dead_coil_factor(norm, coil)
    return qty * divider / active


def test_existing_243_pair_stays_a_pair_of_the_same_lift():
    """A .243 x 2 x 30 pair must not come back as two .281 springs."""
    result = measure(PAIR_243)
    springs = _spring_lines(_replacement(result))
    assert len(springs) == 2
    assert {line["hand"] for line in springs} == {"LH", "RH"}
    assert springs[0]["wireInches"] == pytest.approx(0.2437, abs=0.001)
    assert springs[0]["coilInches"] == pytest.approx(2.0)
    assert springs[0]["lengthInches"] == pytest.approx(30, abs=0.5)
    assert springs[0]["wireInches"] < 0.26
    measured = _total_ippt(0.243, 2.0, 30, 2)
    recommended = _total_ippt(springs[0]["wireInches"], springs[0]["coilInches"], springs[0]["lengthInches"], 2)
    assert recommended == pytest.approx(measured, rel=0.15)
    assert result["autoQuote"] is True
    assert not any("15%" in warning for warning in result["warnings"])


def test_existing_single_uses_the_measured_hand():
    result = measure({**PAIR_243, "count": 1, "wind": "RH"})
    springs = _spring_lines(_replacement(result))
    assert len(springs) == 1
    assert springs[0]["hand"] == "RH"
    assert springs[0]["sku"].endswith("-02")
    assert result["autoQuote"] is True


def test_unknown_single_hand_is_not_guessed():
    payload = {key: value for key, value in PAIR_243.items() if key != "wind"}
    payload["count"] = 1
    result = measure(payload)
    assert result["autoQuote"] is False
    assert any("hand is unknown" in warning for warning in result["warnings"])
    assert _spring_lines(_replacement(result)) == []
    assert "LH" not in json.dumps(_replacement(result))


def test_pair_duplex_is_one_of_each_hand():
    result = measure(PAIR_243)
    duplex = [option for option in result["options"] if option["kind"] == "duplex"]
    assert duplex
    for option in duplex:
        outers = [line for line in _spring_lines(option) if line["coilInches"] == 6.0]
        inners = [line for line in _spring_lines(option) if line["coilInches"] == 3.75]
        assert {line["hand"] for line in outers} == {"LH", "RH"}
        assert {line["hand"] for line in inners} == {"LH", "RH"}
    assert result["autoQuote"] is True


def test_single_duplex_uses_the_measured_hand():
    result = measure({**PAIR_243, "count": 1, "wind": "RH"})
    duplex = next(option for option in result["options"] if option["kind"] == "duplex")
    assert {line["hand"] for line in _spring_lines(duplex)} == {"RH"}


def test_pair_to_single_combines_ippt():
    result = measure({**PAIR_243, "wind": "RH", "replacementCount": 1})
    measured = _total_ippt(0.243, 2.0, 30, 2)
    assert result["options"]
    assert len(result["options"]) <= 3
    for option in result["options"]:
        springs = _spring_lines(option)
        assert springs
        recommended = 0.0
        for line in springs:
            copies = round(line["quantity"] / max(1, math.ceil(line["lengthInches"])))
            recommended += _total_ippt(line["wireInches"], line["coilInches"], line["lengthInches"], copies)
        assert recommended == pytest.approx(measured, rel=0.15)
    assert result["autoQuote"] is True


def test_single_to_pair_splits_ippt():
    result = measure({**PAIR_243, "count": 1, "wind": "LH", "replacementCount": 2})
    springs = _spring_lines(_replacement(result))
    assert len(springs) == 2
    assert {line["hand"] for line in springs} == {"LH", "RH"}
    measured = _total_ippt(0.243, 2.0, 30, 1)
    recommended = _total_ippt(springs[0]["wireInches"], springs[0]["coilInches"], springs[0]["lengthInches"], 2)
    assert recommended == pytest.approx(measured, rel=0.15)
    assert result["autoQuote"] is True


def test_unknown_door_does_not_assume_kanata():
    result = measure({
        "mode": "door",
        "widthInches": 108,
        "heightInches": 84,
        "doorType": "residential",
    })
    assert result["warnings"] == ["needs weight/measure"]
    assert result["options"] == []
    assert result["autoQuote"] is False
    assert "KANATA" not in json.dumps(result).upper()
    commercial = measure({
        "mode": "door",
        "widthInches": 192,
        "heightInches": 168,
        "doorType": "commercial",
    })
    assert commercial["warnings"] == ["needs weight/measure"]
    assert commercial["options"] == []


def test_named_door_series_can_be_sized_without_a_scale_weight():
    result = measure({
        "mode": "door",
        "widthInches": 108,
        "heightInches": 84,
        "doorType": "residential",
        "doorSeries": "KANATA",
        "liftType": "standard",
        "trackRadius": 15,
        "cycleLife": 10000,
    })
    assert result["options"]
    assert result["autoQuote"] is True
    assert result["warnings"] != ["needs weight/measure"]


def test_kanata_16x7_still_returns_a_pair_without_a_weight_service():
    """Main sized this door from the series table. A missing Node lookup must not refuse it."""
    result = measure({
        "mode": "door",
        "widthInches": 192,
        "heightInches": 84,
        "doorType": "residential",
        "doorSeries": "KANATA",
        "liftType": "standard",
        "trackRadius": 15,
        "cycleLife": 10000,
    })
    assert result["options"]
    assert result["autoQuote"] is True
    assert not any("unavailable" in warning.lower() for warning in result["warnings"])
    skus = [line["sku"] for line in result["options"][0]["lines"] if line["category"] == "spring"]
    assert any(sku.endswith("-01") for sku in skus)
    assert any(sku.endswith("-02") for sku in skus)


def test_supplied_table_weight_is_what_gets_sized():
    shared = {
        "mode": "door",
        "widthInches": 192,
        "heightInches": 84,
        "liftType": "standard",
        "trackRadius": 15,
        "doorType": "residential",
    }
    craft = measure({
        **shared,
        "brand": "Upwardor",
        "model": "Craft",
        "weightPounds": 268.45,
        "tableWeight": _table(268.45, "high"),
    })
    kanata = measure({
        **shared,
        "brand": "Upwardor",
        "model": "Kanata",
        "weightPounds": 291.80,
        "tableWeight": _table(291.80, "high"),
    })
    assert craft["doorWeight"]["pounds"] == pytest.approx(268.45, abs=0.01)
    assert kanata["doorWeight"]["pounds"] == pytest.approx(291.80, abs=0.01)
    assert craft["doorWeight"]["pounds"] < kanata["doorWeight"]["pounds"]
    assert craft["autoQuote"] is True
    assert kanata["autoQuote"] is True


def test_unknown_table_weight_stays_a_range():
    result = measure({
        "mode": "door",
        "brand": "Clopay",
        "model": "Classic",
        "widthInches": 192,
        "heightInches": 84,
        "liftType": "standard",
        "tableWeight": {
            "pounds": None,
            "lowLb": 153.44,
            "highLb": 318.08,
            "confidence": "low",
            "source": "area-range",
            "flags": ["Brand is not on a weight table."],
        },
    })
    assert result["warnings"][0] == "needs weight/measure"
    assert "1.37-2.84" in result["warnings"][1]
    assert result["doorWeight"]["pounds"] is None
    assert result["doorWeight"]["confidence"] == "low"
    assert result["options"] == []
    assert result["autoQuote"] is False


def test_measured_springs_that_disagree_with_door_weight_are_flagged():
    result = measure({
        "mode": "door",
        "brand": "Upwardor",
        "model": "Kanata",
        "widthInches": 96,
        "heightInches": 84,
        "weightPounds": 153.57,
        "tableWeight": _table(153.57, "high"),
        "wireInches": 0.243,
        "coilInches": 2.0,
        "lengthInches": 30,
        "wind": "LH",
        "count": 2,
        "liftType": "standard",
        "trackRadius": 15,
    })
    assert result["crossCheck"]["flagged"] is True
    assert result["autoQuote"] is False
    assert any("disagree by more than 15%" in warning for warning in result["warnings"])


def test_scale_weight_still_quotes_when_pre_id_confidence_is_not_required():
    result = measure({
        "mode": "door",
        "widthInches": 108,
        "heightInches": 84,
        "weightPounds": 180,
        "requireHighConfidence": True,
        "liftType": "standard",
        "trackRadius": 15,
    })
    assert result["autoQuote"] is True
    assert "doorWeight" not in result


def test_medium_confidence_pre_id_does_not_auto_quote():
    result = measure({
        "mode": "door",
        "doorSeries": "KANATA",
        "widthInches": 96,
        "heightInches": 84,
        "weightPounds": 153.57,
        "requireHighConfidence": True,
        "tableWeight": _table(153.57, "medium"),
        "liftType": "standard",
        "trackRadius": 15,
    })
    assert result["doorWeight"]["confidence"] == "medium"
    assert result["autoQuote"] is False
    assert any("Tech review is required" in warning for warning in result["warnings"])


def _table(pounds: float, confidence: str) -> dict:
    return {
        "pounds": pounds,
        "lowLb": pounds,
        "highLb": pounds,
        "confidence": confidence,
        "source": "upwardor-factory",
        "flags": [],
    }


def test_doubled_lift_blocks_auto_quote():
    assert ippt_blocks_auto_quote(78.46, 156.92, deliberate=False) is True
    assert ippt_blocks_auto_quote(78.46, 85.0, deliberate=False) is False
    assert ippt_blocks_auto_quote(78.46, 78.46 * 1.15, deliberate=False) is False
    assert ippt_blocks_auto_quote(78.46, 78.46 * 1.16, deliberate=False) is True
    assert ippt_blocks_auto_quote(78.46, 156.92, deliberate=True) is False
    assert ippt_blocks_auto_quote(0, 78.46, deliberate=False) is True
    assert ippt_blocks_auto_quote(0, 78.46, deliberate=True) is True

