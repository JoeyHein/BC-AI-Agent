"""Vendor Order No. and PDF parsers outrank the email regex."""
from app.services.order_board_vendor_acks import choose_ack, parse_vendor_document


PDF = "Purchase Order PO-001136\nS-ORD117342\nCompletion Date: 2026-12-20"


def test_business_central_vendor_order_no_wins_over_a_different_email():
    number, source = choose_ack(
        vendor_order_no="S-ORD117300",
        vendor="Upwardor",
        pdf_text=PDF,
        email_text="PO-001136 S-ORD117999",
        po_number="PO-001136",
    )
    assert number == "S-ORD117300"
    assert source == "vendor_order_no"


def test_upwardor_pdf_parser_beats_the_email_regex():
    number, source = choose_ack(
        vendor="Upwardor",
        pdf_text=PDF,
        email_text="PO-001136 S-ORD117999",
        po_number="PO-001136",
    )
    assert number == "S-ORD117342"
    assert source == "pdf"


def test_named_vendor_parsers():
    assert parse_vendor_document("ADH Guardian", "Guardian SO #14060") == "14060"
    assert parse_vendor_document("Elton", "sales order 0267878") == "0267878"
    assert parse_vendor_document("Janus", "quote Q-77620") == "Q-77620"
    assert parse_vendor_document("DEK Canada", "order 502548-00") == "502548-00"
    assert parse_vendor_document("Nice", "SO-888714 and SO-888715") == "SO-888714 / SO-888715"


def test_email_regex_is_only_the_fallback():
    number, source = choose_ack(
        vendor="Upwardor",
        email_text="PO-001136\nS-ORD117257",
        po_number="PO-001136",
    )
    assert number == "S-ORD 117257"
    assert source == "email"


def test_placeholder_vendor_order_no_does_not_block_the_pdf():
    number, source = choose_ack(
        vendor_order_no="pending",
        vendor="Guardian",
        pdf_text="SO #14060",
        po_number="PO-001147",
    )
    assert number == "14060"
    assert source == "pdf"
