"""Published LiftMaster and Nice/Micanan operator charts.

A 16x14 insulated standard-lift door must not be offered MH501 or LHE501.
The smallest published fit is the 700 lb TDC7 on the LiftMaster side and the
Micanan PRO-T row. PRO-T's 1/3 HP cell is 260 sq ft, which covers 224 sq ft,
so that is the recommendation. Rounding it up to 1/2 HP would be a house
minimum, which these charts do not add.
"""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.services.operator_sizing_service import (
    enforce_operator_sizing,
    load_document,
    size_door,
)


def _door(**overrides):
    door = {
        "doorSeries": "TX450",
        "doorType": "commercial",
        "doorWidth": 16 * 12,
        "doorHeight": 14 * 12,
        "liftType": "standard",
    }
    door.update(overrides)
    return door


def _brand(sized, brand):
    return sized["brands"][brand]


def _row(sized, brand, model):
    return next(item for item in _brand(sized, brand)["results"] if item["model"] == model)


def test_16x14_insulated_standard_excludes_mh501_and_lhe_and_picks_the_smallest_fit():
    sized = size_door(_door())
    assert sized["door"]["area_sqft"] == 224
    assert sized["door"]["door_class"] == "insulated_steel_24"
    assert sized["door"]["weight_source"] == "chart"
    assert sized["door"]["sizing_weight_lb"] == pytest.approx(sized["door"]["weight_lb"] * 1.10, abs=0.2)

    mh = _row(sized, "LiftMaster", "MH501")
    lhe = _row(sized, "Micanan", "LHE501")
    assert mh["eligible"] is False
    assert "standard" in mh["reason"]
    assert lhe["eligible"] is False
    assert "25" in lhe["reason"]

    liftmaster = _brand(sized, "LiftMaster")["recommended"]
    nice = _brand(sized, "Micanan")["recommended"]
    assert liftmaster["model"] == "TDC7"
    assert "700" in liftmaster["reason"]
    assert nice["family"] == "PRO-T"
    assert nice["hp"] == pytest.approx(1 / 3, rel=0.02)
    assert _row(sized, "Micanan", "PRO-T")["model"] == "PRO-T"
    half = next(
        item for item in _brand(sized, "Micanan")["results"]
        if item["family"] == "PRO-T" and item["hp"] == 0.5
    )
    assert half["eligible"] is True
    assert sized["parts"]["OP19-01040-00"]["eligible"] is False
    assert sized["parts"]["OP20-01001-00"]["eligible"] is False
    assert sized["parts"]["OP19-01107-00"]["eligible"] is True
    assert sized["parts"]["OP19-01107-00"]["recommended"] is False


def test_12x12_stays_on_the_700_lb_and_one_third_hp_rows():
    sized = size_door(_door(doorWidth=12 * 12, doorHeight=12 * 12))
    assert sized["door"]["area_sqft"] == 144
    assert _brand(sized, "LiftMaster")["recommended"]["model"] == "TDC7"
    assert _row(sized, "LiftMaster", "TDC7")["eligible"] is True
    assert _row(sized, "LiftMaster", "MH501")["eligible"] is False
    nice = _brand(sized, "Micanan")["recommended"]
    assert nice["family"] == "PRO-T"
    assert nice["hp"] == pytest.approx(1 / 3, rel=0.02)
    assert _row(sized, "Micanan", "LHE501")["eligible"] is False


def test_12x12_at_20_openings_lets_lhe_back_in():
    sized = size_door(_door(doorWidth=12 * 12, doorHeight=12 * 12, openingsPerDay=20))
    lhe = _row(sized, "Micanan", "LHE501")
    assert lhe["eligible"] is True
    assert lhe["assumed"] is True
    # 1/3 HP PRO-T is still the smaller published fit.
    assert _brand(sized, "Micanan")["recommended"]["hp"] == pytest.approx(1 / 3, rel=0.02)


def test_20x16_steps_up_to_tdc12_and_half_hp_pro_t():
    sized = size_door(_door(doorWidth=20 * 12, doorHeight=16 * 12))
    assert sized["door"]["area_sqft"] == 320
    assert _row(sized, "LiftMaster", "TDC7")["eligible"] is False
    assert _brand(sized, "LiftMaster")["recommended"]["model"] == "TDC12"
    half = next(
        item for item in _brand(sized, "Micanan")["results"]
        if item["family"] == "PRO-T" and item["hp_label"] == "1/2"
    )
    third = next(
        item for item in _brand(sized, "Micanan")["results"]
        if item["family"] == "PRO-T" and item["hp_label"] == "1/3"
    )
    assert third["eligible"] is False
    assert half["eligible"] is True
    assert _brand(sized, "Micanan")["recommended"]["hp"] == 0.5
    assert _row(sized, "Micanan", "LHE501")["eligible"] is False


def test_high_lift_over_16_ft_changes_the_offer():
    short = size_door(_door(doorWidth=12 * 12, doorHeight=18 * 12, liftType="high_lift"))
    assert short["door"]["height_ft"] == 18
    assert _row(short, "LiftMaster", "MH501")["eligible"] is True
    assert _row(short, "LiftMaster", "TDC7")["eligible"] is True
    # MH501 is the published 1/2 HP medium-duty hoist, smaller than a 700 lb MAXUM.
    assert _brand(short, "LiftMaster")["recommended"]["model"] == "MH501"
    assert _brand(short, "Micanan")["recommended"]["operator_type"] == "hoist"

    tall = size_door(_door(
        doorWidth=12 * 12,
        doorHeight=26 * 12,
        liftType="high_lift",
        doorWeight=400,
    ))
    assert tall["door"]["weight_source"] == "measured"
    assert _row(tall, "LiftMaster", "TDC7")["eligible"] is False
    assert "24" in _row(tall, "LiftMaster", "TDC7")["reason"]
    assert _row(tall, "LiftMaster", "JHDC7")["eligible"] is True
    assert _brand(tall, "LiftMaster")["recommended"]["model"] == "JHDC7"


def test_measured_weight_overrides_the_chart():
    sized = size_door(_door(doorWidth=20 * 12, doorHeight=16 * 12, doorWeight=100))
    assert sized["door"]["weight_source"] == "measured"
    assert sized["door"]["sizing_weight_lb"] == pytest.approx(110, abs=0.1)
    assert _row(sized, "LiftMaster", "TDC7")["eligible"] is True


def test_unpublished_rows_are_not_offered():
    document = load_document(None)
    rbh = next(row for row in document["operators"] if row["model"] == "RBH")
    assert rbh["area_by_class"] is None
    assert "area_by_class" in rbh["todo"]
    assert rbh["max_weight_lb"] is None
    sized = size_door(_door())
    assert _row(sized, "LiftMaster", "RBH")["eligible"] is False
    mh = next(row for row in document["operators"] if row["model"] == "MH501")
    assert mh["max_height_ft"] is None
    assert "max_height_ft" in mh["todo"]
    assert "max_width_ft" in mh["todo"]


def test_insulated_over_20_by_20_consults_devanco():
    sized = size_door(_door(doorWidth=22 * 12, doorHeight=22 * 12, doorWeight=400))
    nice = _brand(sized, "Micanan")["recommended"]
    assert nice is None
    assert _row(sized, "Micanan", "PRO-T")["eligible"] is False
    assert "Devanco" in _row(sized, "Micanan", "PRO-T")["reason"]


def test_warn_mode_reports_and_block_mode_stops(monkeypatch):
    door = SimpleNamespace(
        doorSeries="TX450",
        doorType="commercial",
        doorWidth=16 * 12,
        doorHeight=14 * 12,
        liftType="standard",
        doorWeight=None,
        openingsPerDay=None,
        operatorVoltage=None,
        operator="OP20-01001-00",
        operatorSizingOverride=False,
        highLiftInches=None,
    )
    warnings = enforce_operator_sizing([door], db=None)
    assert warnings and warnings[0]["part_number"] == "OP20-01001-00"
    assert warnings[0]["enforcement"] == "warn"
    assert warnings[0]["overridden"] is False

    document = load_document(None)
    document["settings"]["enforcement"] = "block"
    monkeypatch.setattr(
        "app.services.operator_sizing_service.load_document",
        lambda db=None: document,
    )
    with pytest.raises(HTTPException) as raised:
        enforce_operator_sizing([door], db=None)
    assert raised.value.status_code == 422

    kept = enforce_operator_sizing([door], db=None, override=True)
    assert kept[0]["overridden"] is True
