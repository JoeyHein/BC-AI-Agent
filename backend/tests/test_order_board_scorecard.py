"""Vendor ack and ship times against the targets."""
from datetime import date

from app.services.order_board_scorecard import vendor_scorecard

TODAY = date(2026, 12, 16)


def test_upwardor_ack_and_ship_against_targets():
    rows = [
        {
            "vendor_name": "Upwardor",
            "upwardor": True,
            "po_sent": True,
            "email_sent_at": "2026-12-01",
            "vendor_ack": "S-ORD1",
            "vendor_ack_on": "2026-12-03",
            "shipped_on": "2026-12-10",
            "received_status": "Not received",
        },
        {
            "vendor_name": "Upwardor",
            "upwardor": True,
            "po_sent": True,
            "email_sent_at": "2026-12-01",
            "vendor_ack": "",
            "received_status": "Not received",
        },
        {
            "vendor_name": "Elton",
            "upwardor": False,
            "po_sent": True,
            "email_sent_at": "2026-12-10",
            "vendor_ack": "0267878",
            "vendor_ack_on": "2026-12-12",
            "shipped_on": "2026-12-14",
        },
    ]
    by_vendor = {card["vendor"]: card for card in vendor_scorecard(rows, today=TODAY)}
    up = by_vendor["Upwardor"]
    assert up["ack_days_median"] == 2
    assert up["ack_target_days"] == 3
    assert up["late_acks"] == 1
    assert up["ship_days_median"] == 7
    assert up["ship_target_days"] == 21
    assert up["late_ships"] == 0
    assert by_vendor["Elton"]["ship_target_days"] is None
    assert by_vendor["Elton"]["ack_days_median"] == 2
