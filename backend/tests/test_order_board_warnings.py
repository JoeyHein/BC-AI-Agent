"""The data-looks-wrong list."""
from datetime import date

from app.services.order_board_warnings import data_warnings

TODAY = date(2026, 12, 16)


def test_each_flag():
    rows = [
        {"sales_order": "SO-1", "purchase_order": "PO-001100", "po_status": "Released", "po_sent": False, "stock": "none"},
        {"sales_order": "SO-2", "purchase_order": None, "stock": "none", "order_date": "2026-12-15"},
        {"sales_order": "SO-3", "purchase_order": None, "stock": "full", "order_date": "2026-12-01"},
        {"sales_order": "SO-4", "purchase_order": None, "stock": "none", "order_date": "2026-12-16"},
        {"sales_order": "SO-5", "purchase_order": "PO-001137", "po_sent": True, "ack_hold": "on_hold", "stock": "none"},
        {
            "sales_order": "SO-6",
            "purchase_order": "PO-001147",
            "po_sent": True,
            "vendor_ack": "14060",
            "work_description": "PO-001147 (Guardian) Ack: pending",
            "stock": "none",
        },
        {"sales_order": "SO-7", "purchase_order": "PO-001136", "po_sent": True, "stock": "none"},
        {"sales_order": "SO-8", "purchase_order": "PO-001136", "po_sent": True, "stock": "none"},
    ]
    codes = {item["code"] for item in data_warnings(rows, today=TODAY)}
    assert codes == {"never_sent", "no_po", "held_but_sent", "ack_pending_in_work", "ambiguous_po"}
    assert not any(item["sales_order"] == "SO-3" for item in data_warnings(rows, today=TODAY))
    assert not any(item["sales_order"] == "SO-4" for item in data_warnings(rows, today=TODAY))
