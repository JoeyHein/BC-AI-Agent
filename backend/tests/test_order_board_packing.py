"""Upwardor packing-slip text marks the row, and Friday stays a draft."""
from app.services.order_board_packing import friday_slip_draft, parse_upwardor_packing_slip
from app.services.order_board_sync import scan_messages


SLIP = "UPWARDOR\nPACKING SLIP\nPurchase Order PO-001059\nShipped"


def test_a_packing_slip_pdf_names_the_purchase_order():
    parsed = parse_upwardor_packing_slip(SLIP)
    assert parsed["shipped"] is True
    assert parsed["purchase_orders"] == ["PO-001059"]
    assert parse_upwardor_packing_slip("Invoice only PO-001059")["shipped"] is False


def test_pdf_text_marks_the_row_purple_evidence_without_sending():
    found = scan_messages([{
        "folder": "inbox",
        "subject": "Documents",
        "bodyPreview": "",
        "pdf_text": SLIP,
        "receivedDateTime": "2026-12-14T16:00:00Z",
        "from_address": "mpadda@upwardor.com",
    }])
    slot = found["1059"]
    assert slot["packing_slip_in"] is True
    assert slot["po_sent"] is True


def test_friday_slip_note_is_a_draft():
    draft = friday_slip_draft([
        {"packing_slip_in": True, "upwardor": True, "purchase_order": "PO-001059", "sales_order": "SO-001059", "customer_name": "Jayco"},
        {"packing_slip_in": True, "upwardor": False, "vendor_name": "Elton", "purchase_order": "PO-001200", "sales_order": "SO-9"},
    ])
    assert draft["sent"] is False
    assert draft["status"] == "draft"
    assert "PO-001059" in draft["body"]
    assert "PO-001200" not in draft["body"]
    assert draft["line_count"] == 1
