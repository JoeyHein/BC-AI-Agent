"""Promised ship dates."""
from datetime import date

from app.services.order_board_schedule import promised_ship, ship_schedule


def test_upwardor_is_three_weeks_from_the_ack_until_the_vendor_names_a_date():
    day, source = promised_ship(
        {"vendor_name": "Upwardor", "upwardor": True},
        date(2026, 12, 1),
    )
    assert day == date(2026, 12, 22)
    assert source == "ack_plus_3_weeks"
    named, named_source = promised_ship(
        {"vendor_name": "Upwardor", "upwardor": True, "expected_source": "vendor", "expected_on": date(2026, 12, 18)},
        date(2026, 12, 1),
    )
    assert named == date(2026, 12, 18)
    assert named_source == "vendor"


def test_schedule_lists_only_rows_that_have_a_date():
    rows = ship_schedule([
        {"sales_order": "SO-2", "purchase_order": "PO-2", "vendor_name": "Upwardor", "promised_ship_on": "2026-12-22", "promised_ship_source": "ack_plus_3_weeks"},
        {"sales_order": "SO-1", "purchase_order": "PO-1", "vendor_name": "Elton", "promised_ship_on": "2026-12-18", "promised_ship_source": "vendor"},
        {"sales_order": "SO-3", "purchase_order": None},
    ])
    assert [row["sales_order"] for row in rows] == ["SO-1", "SO-2"]
