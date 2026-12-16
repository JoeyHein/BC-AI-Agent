"""Shipped notices stay drafts."""
from app.services.order_board_notices import customer_ship_drafts


def test_a_shipped_row_becomes_a_draft_and_is_not_sent():
    drafts = customer_ship_drafts([
        {"packing_slip_in": True, "sales_order": "SO-001410", "customer_name": "Jayco", "purchase_order": "PO-001059"},
        {"packing_slip_in": True, "sales_order": "SO-001410", "customer_name": "Jayco", "purchase_order": "PO-001060"},
        {"packing_slip_in": False, "sales_order": "SO-001400", "customer_name": "Brooks"},
    ])
    assert len(drafts) == 1
    assert drafts[0]["sent"] is False
    assert drafts[0]["status"] == "draft"
    assert drafts[0]["subject"] == "Your order SO-001410 has shipped"
    assert "PO-001059" in drafts[0]["body"]
    assert "send" not in drafts[0]
