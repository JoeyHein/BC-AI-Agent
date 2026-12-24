"""Order board colour, linking, shipped quantities, and kiosk auth.

``fullyShipped`` and ``fullyReceived`` are ignored. Line quantities decide.
Every sales order in the input is a row, including a credit and an order
with no lines. A 9 December email does not become the send date.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.order_board import router
from app.api.staff_service_key_middleware import staff_service_key_middleware
from app.db.database import get_db as database_get_db
from app.db.models import (
    OrderBoardAckReminder,
    OrderBoardCommunication,
    OrderBoardKioskToken,
    OrderBoardOrder,
    OrderBoardOverride,
    OrderBoardIgnoredPo,
    OrderBoardPoLink,
    OrderBoardPoNote,
    OrderBoardSyncRun,
    StaffServiceKey,
    StaffServiceKeyAudit,
    User,
    UserRole,
)
from app.services import staff_service_keys_service as staff_keys
from app.services.auth_service import AuthService
from app.services.staff_service_keys_service import (
    AUTOMATION_SCOPES,
    ORDER_BOARD,
    ORDER_BOARD_READ,
    create_key,
)
from app.services.order_board_kiosk import create_token, revoke_token
from app.services.order_board_service import (
    clear_order_board_cache,
    ensure_seed_overrides,
    fetch_bc,
    get_snapshot,
)
from app.services.order_board_elevated import elevated_snapshot
from app.services.order_board_status import (
    SEED_FULL_STOCK,
    associated_ack,
    board_from_records,
    build_board,
    classify_row,
    receipt_status,
    shipment_status,
    shipping_mentioned,
    television_rows,
)
from app.services.staff_permissions import permission_for

TODAY = "2026-11-01"


def _so(number, **kwargs):
    order = {
        "id": f"id-{number}",
        "number": number,
        "orderDate": kwargs.pop("orderDate", TODAY),
        "customerName": kwargs.pop("customerName", "Prairie Door Co"),
        "externalDocumentNumber": kwargs.pop("externalDocumentNumber", "PO-CUST"),
        "status": "Open",
        "fullyShipped": kwargs.pop("fullyShipped", False),
        "totalAmountExcludingTax": kwargs.pop("totalAmountExcludingTax", 1200),
        "requestedDeliveryDate": kwargs.pop("requestedDeliveryDate", "2026-12-01"),
        "salesOrderLines": kwargs.pop("salesOrderLines", [
            {
                "lineType": "Item",
                "quantity": 2,
                "shippedQuantity": 0,
                "invoicedQuantity": 0,
                "lineObjectNumber": "TRACK",
            }
        ]),
    }
    order.update(kwargs)
    return order


def _po(number, **kwargs):
    po = {
        "id": f"po-{number}",
        "number": number,
        "status": kwargs.pop("status", "Draft"),
        "orderDate": kwargs.pop("orderDate", "2026-08-01"),
        "vendorNumber": kwargs.pop("vendorNumber", "UPW"),
        "vendorName": kwargs.pop("vendorName", "Upwardor"),
        "fullyReceived": kwargs.pop("fullyReceived", False),
        "purchaseOrderLines": kwargs.pop("purchaseOrderLines", [
            {
                "lineType": "Item",
                "quantity": 2,
                "receivedQuantity": 0,
                "description": "Tracks",
            }
        ]),
    }
    po.update(kwargs)
    return po


def _by_so(board, number, po=None):
    rows = [row for row in board["rows"] if row["sales_order"] == number]
    if po is None:
        assert len(rows) == 1, rows
        return rows[0]
    matched = [row for row in rows if row["purchase_order"] == po]
    assert len(matched) == 1, rows
    return matched[0]


class TestQuantitiesNotHeaderFlags:
    def test_fully_shipped_flag_does_not_mark_or_hide(self):
        order = _so(
            "SO-001500",
            fullyShipped=True,
            salesOrderLines=[{
                "lineType": "Item",
                "quantity": 4,
                "shippedQuantity": 0,
                "invoicedQuantity": 0,
            }],
        )
        assert shipment_status(order) == "Not shipped"
        board = build_board([order], [])
        row = _by_so(board, "SO-001500")
        assert row["shipped_status"] == "Not shipped"
        assert row["colour"] == "red"
        assert board["sales_order_count"] == 1

    def test_invoiced_quantity_counts_as_shipped(self):
        order = _so("SO-001501", salesOrderLines=[{
            "lineType": "Item",
            "quantity": 2,
            "shippedQuantity": 0,
            "invoicedQuantity": 2,
        }])
        assert shipment_status(order) == "Shipped"

    def test_partial_shipment(self):
        order = _so("SO-001502", salesOrderLines=[{
            "lineType": "Item",
            "quantity": 4,
            "shippedQuantity": 1,
            "invoicedQuantity": 0,
        }])
        assert shipment_status(order) == "Partial"

    def test_fully_received_flag_does_not_turn_the_row_green(self):
        board = build_board(
            [_so("SO-001503")],
            [_po("PO-001503", status="Open", fullyReceived=True, purchaseOrderLines=[{
                "lineType": "Item",
                "quantity": 2,
                "receivedQuantity": 0,
                "description": "Built from SO-001503",
            }])],
        )
        row = _by_so(board, "SO-001503")
        assert row["received_status"] == "Not received"
        assert row["colour"] == "blue"

    def test_received_lines_are_green(self):
        board = build_board(
            [_so("SO-001504")],
            [_po("PO-001504", status="Open", fullyReceived=False, purchaseOrderLines=[{
                "lineType": "Item",
                "quantity": 2,
                "receivedQuantity": 2,
                "description": "SO-001504",
            }])],
        )
        row = _by_so(board, "SO-001504")
        assert row["received_status"] == "Received"
        assert row["colour"] == "green"

    def test_partial_receipt_is_not_green(self):
        po = _po("PO-001505", status="Open", purchaseOrderLines=[
            {
                "lineType": "Item",
                "quantity": 4,
                "receivedQuantity": 2,
                "description": "SO-001505",
            },
            {
                "lineType": "Item",
                "quantity": 1,
                "receivedQuantity": 0,
                "description": "Tracks",
            },
        ])
        assert receipt_status(po) == "Partial"
        board = build_board([_so("SO-001505")], [po])
        row = _by_so(board, "SO-001505")
        assert row["received_status"] == "Partial"
        assert row["colour"] == "blue"
        assert "Partial receipt" in row["badges"]
        assert "Received" not in row["badges"]

    def test_partial_upwardor_with_packing_slip_is_purple(self):
        board = build_board(
            [_so("SO-001506")],
            [_po(
                "PO-001506",
                status="Open",
                ship_notice_status="shipped",
                purchaseOrderLines=[{
                    "description": "SO-001506",
                    "lineType": "Item",
                    "quantity": 2,
                    "receivedQuantity": 1,
                }],
            )],
        )
        row = _by_so(board, "SO-001506")
        assert row["received_status"] == "Partial"
        assert row["colour"] == "purple"
        assert "Partial receipt" in row["badges"]

    def test_stored_partial_receipt_is_not_treated_as_received(self):
        board = board_from_records(
            [{
                "so_number": "SO-001507",
                "stock": "none",
                "shipped_status": "Not shipped",
                "credit": False,
                "amount": 100,
            }],
            [{
                "so_number": "SO-001507",
                "po_number": "PO-001507",
                "po_sent": True,
                "received_status": "Partial",
                "upwardor": True,
                "packing_slip_in": True,
                "vendor_name": "Upwardor",
            }],
        )
        row = _by_so(board, "SO-001507")
        assert row["colour"] == "purple"
        assert row["received_status"] == "Partial"
        assert "Partial receipt" in row["badges"]
        green = board_from_records(
            [{
                "so_number": "SO-001508",
                "stock": "none",
                "shipped_status": "Not shipped",
                "credit": False,
            }],
            [{
                "so_number": "SO-001508",
                "po_number": "PO-001508",
                "po_sent": True,
                "received_status": "Received",
                "upwardor": True,
                "packing_slip_in": True,
            }],
        )
        assert _by_so(green, "SO-001508")["colour"] == "green"


class TestMailParsingHelpers:
    def test_associated_ack_does_not_bleed_across_purchase_orders(self):
        text = "PO-001138 Ack: S-ORD117227\nPO-001131 Ack: S-ORD117209"
        assert associated_ack(text, "PO-001138") == "S-ORD117227"
        assert associated_ack(text, "PO-001131") == "S-ORD117209"

    def test_shipping_mentioned_ignores_negation_and_future_tense(self):
        assert shipping_mentioned("Packing slip attached. Shipped.") is True
        assert shipping_mentioned("This order has not yet shipped") is False
        assert shipping_mentioned("The door hasn't shipped") is False
        assert shipping_mentioned("We will ship next week") is False
        assert shipping_mentioned("Item is unshipped") is False
        assert shipping_mentioned("Will be shipped Friday") is False
        colour, badges = classify_row(
            stock="none",
            has_po=True,
            sent=True,
            received=False,
            upwardor=False,
            packing_slip_in=False,
            partial=True,
        )
        assert colour == "blue"
        assert "Partial receipt" in badges


class TestEverySalesOrderIsListed:
    def test_credit_and_empty_orders_stay_on_the_board(self):
        credit = _so(
            "SO-001417",
            fullyShipped=True,
            totalAmountExcludingTax=-80,
            salesOrderLines=[{
                "lineType": "Item",
                "quantity": -1,
                "shippedQuantity": 0,
                "invoicedQuantity": 0,
                "description": "Credit memo",
            }],
        )
        empty = _so("SO-001370", salesOrderLines=[])
        board = build_board([credit, empty], [])
        assert board["counts_match"] is True
        assert board["sales_orders_missing"] == []
        credit_row = _by_so(board, "SO-001417")
        assert credit_row["shipped_status"] == "Not shipped"
        assert credit_row["credit"] is True
        assert "Credit" in credit_row["badges"]
        assert credit_row["amount"] == -80
        assert _by_so(board, "SO-001370")["shipped_status"] == "No lines"

    def test_fifty_one_sales_orders_all_appear(self):
        numbers = [f"SO-{n:06d}" for n in range(1374, 1425)]
        assert len(numbers) == 51
        assert "SO-001417" in numbers
        orders = []
        for number in numbers:
            if number == "SO-001417":
                orders.append(_so(
                    number,
                    fullyShipped=True,
                    salesOrderLines=[{
                        "lineType": "Item",
                        "quantity": -1,
                        "shippedQuantity": 0,
                        "invoicedQuantity": 0,
                    }],
                ))
            elif number == "SO-001374":
                orders.append(_so(number, fullyShipped=True, salesOrderLines=[]))
            else:
                orders.append(_so(number, fullyShipped=True))
        board = build_board(orders, [])
        assert board["sales_order_count"] == 51
        assert board["unique_sales_orders"] == 51
        assert board["row_count"] == 51
        assert board["counts_match"] is True
        assert board["sales_orders_missing"] == []
        assert _by_so(board, "SO-001417")["shipped_status"] == "Not shipped"
        assert _by_so(board, "SO-001374")["shipped_status"] == "No lines"


class TestLinkingAndRows:
    def test_one_purchase_order_covers_two_sales_orders(self):
        po = _po(
            "PO-001136",
            status="Open",
            orderDate="2026-10-02",
            purchaseOrderLines=[
                {"lineType": "Comment", "description": "Built from SO-001421 and SO-001422"},
                {"lineType": "Item", "quantity": 4, "receivedQuantity": 0, "description": "Sections"},
            ],
        )
        board = build_board(
            [_so("SO-001421", customerName="North Hill"), _so("SO-001422", customerName="South Hill")],
            [po],
        )
        assert board["sales_order_count"] == 2
        assert board["row_count"] == 2
        assert board["unique_sales_orders"] == 2
        assert board["counts_match"] is True
        for number in ("SO-001421", "SO-001422"):
            row = _by_so(board, number)
            assert row["purchase_order"] == "PO-001136"
            assert row["vendor_name"] == "Upwardor"
            assert row["po_sent"] is True
            assert row["po_sent_on"] == "2026-10-02"
            assert row["colour"] == "blue"

    def test_several_purchase_orders_become_several_rows(self):
        board = build_board(
            [_so("SO-001430")],
            [
                _po("PO-001200", status="Open", purchaseOrderLines=[{
                    "description": "Built from SO-001430",
                    "lineType": "Item",
                    "quantity": 1,
                    "receivedQuantity": 0,
                }]),
                _po("PO-001201", status="Draft", vendorNumber="ELT", vendorName="Elton", purchaseOrderLines=[{
                    "description": "SO-001430 hardware",
                    "lineType": "Item",
                    "quantity": 1,
                    "receivedQuantity": 0,
                }]),
            ],
        )
        assert board["sales_order_count"] == 1
        assert board["unique_sales_orders"] == 1
        assert board["row_count"] == 2
        assert board["counts_match"] is True
        colours = {row["purchase_order"]: row["colour"] for row in board["rows"]}
        assert colours == {"PO-001200": "blue", "PO-001201": "red"}
        labels = {row["purchase_order"]: row["status_label"] for row in board["rows"]}
        assert labels["PO-001201"] == "Not sent"

    def test_special_order_field_and_sales_order_id_link(self):
        order = _so("SO-001440")
        po = _po("PO-001440", status="Draft", purchaseOrderLines=[{
            "lineType": "Item",
            "quantity": 1,
            "receivedQuantity": 0,
            "specialOrderSalesNo": "1440",
            "description": "Tracks",
        }])
        board = build_board([order], [po])
        assert _by_so(board, "SO-001440")["purchase_order"] == "PO-001440"

        by_id = _po("PO-001441", status="Open", purchaseOrderLines=[{
            "lineType": "Item",
            "quantity": 1,
            "receivedQuantity": 0,
            "salesOrderId": "id-SO-001442",
            "description": "No text",
        }])
        board = build_board([_so("SO-001442")], [by_id])
        assert _by_so(board, "SO-001442")["colour"] == "blue"

    def test_portal_allocation_links_when_the_purchase_order_is_open(self):
        board = build_board(
            [_so("SO-001450")],
            [_po("PO-001450", status="Draft", purchaseOrderLines=[{
                "lineType": "Item",
                "quantity": 1,
                "receivedQuantity": 0,
                "description": "No sales order written on the line",
            }])],
            extra_po_by_so={"SO-001450": ["PO-001450"]},
        )
        assert _by_so(board, "SO-001450")["colour"] == "red"
        assert _by_so(board, "SO-001450")["status_label"] == "Not sent"

    def test_cancelled_purchase_order_does_not_count_as_linked(self):
        board = build_board(
            [_so("SO-001451")],
            [_po("PO-001451", status="Cancelled", purchaseOrderLines=[{
                "description": "Built from SO-001451",
                "lineType": "Item",
                "quantity": 1,
                "receivedQuantity": 0,
            }])],
        )
        row = _by_so(board, "SO-001451")
        assert row["purchase_order"] is None
        assert row["colour"] == "red"

    def test_work_description_is_the_ack_number(self):
        board = build_board(
            [_so("SO-001460", workDescription="S-ORD 44120")],
            [_po(
                "PO-001460",
                status="Open",
                vendor_order_no="S-ORD 1",
                purchaseOrderLines=[{"description": "SO-001460", "lineType": "Item", "quantity": 1, "receivedQuantity": 0}],
            )],
            work_descriptions={"SO-1461": "ignored unless that order exists"},
        )
        row = _by_so(board, "SO-001460")
        assert row["vendor_ack"] == "S-ORD44120"
        assert row["vendor_ack_source"] == "work_description"

        fallback = build_board(
            [_so("SO-001461")],
            [_po(
                "PO-001461",
                status="Draft",
                vendor_order_no="S-ORD 77",
                has_acknowledgement=True,
                purchaseOrderLines=[{"description": "SO-001461", "lineType": "Item", "quantity": 1, "receivedQuantity": 0}],
            )],
        )
        row = _by_so(fallback, "SO-001461")
        assert row["vendor_ack"] == "S-ORD 77"
        assert row["vendor_ack_source"] == "vendor_order_no"
        assert row["po_sent"] is True
        assert row["po_sent_on"] is None
        assert row["colour"] == "blue"


class TestSentDateAndColour:
    def test_batch_email_does_not_become_the_send_date(self):
        board = build_board(
            [_so("SO-001470", orderDate="2026-07-01")],
            [_po(
                "PO-001470",
                status="Draft",
                orderDate="2026-07-15",
                sent_at="2026-12-09T15:04:00",
                purchaseOrderLines=[{"description": "Built from SO-001470", "lineType": "Item", "quantity": 1, "receivedQuantity": 0}],
            )],
        )
        row = _by_so(board, "SO-001470")
        assert row["po_sent"] is True
        assert row["po_sent_on"] is None
        assert row["po_sent_source"] == "sent_date_unknown"
        assert row["colour"] == "blue"
        assert "2026-12-09" not in str(row["po_sent_on"])

    def test_open_status_uses_the_purchase_order_date_not_the_email(self):
        board = build_board(
            [_so("SO-001471")],
            [_po(
                "PO-001471",
                status="Open",
                orderDate="2026-08-01",
                sent_at="2026-12-09T15:04:00",
                purchaseOrderLines=[{"description": "SO-001471", "lineType": "Item", "quantity": 1, "receivedQuantity": 0}],
            )],
        )
        row = _by_so(board, "SO-001471")
        assert row["po_sent_on"] == "2026-08-01"
        assert row["po_sent_source"] == "bc_order_date"

    def test_draft_with_no_evidence_is_the_unsent_highlight(self):
        board = build_board(
            [_so("SO-001472")],
            [_po(
                "PO-001472",
                status="Draft",
                purchaseOrderLines=[{"description": "SO-001472", "lineType": "Item", "quantity": 1, "receivedQuantity": 0}],
            )],
        )
        row = _by_so(board, "SO-001472")
        assert row["colour"] == "red"
        assert row["status_label"] == "Not sent"
        assert row["po_sent"] is False
        assert "Not sent" in row["badges"]

    def test_upwardor_shipped_with_a_packing_slip_is_purple(self):
        board = build_board(
            [_so("SO-001473")],
            [_po(
                "PO-001473",
                status="Open",
                ship_notice_status="shipped",
                purchaseOrderLines=[{"description": "SO-001473", "lineType": "Item", "quantity": 1, "receivedQuantity": 0}],
            )],
        )
        row = _by_so(board, "SO-001473")
        assert row["colour"] == "purple"
        assert row["packing_slip_in"] is True
        assert "Packing slip in" in row["packing_slip"]

    def test_vendor_shipped_without_a_slip_stays_blue(self):
        board = build_board(
            [_so("SO-001474")],
            [_po(
                "PO-001474",
                status="Open",
                mail_status="shipped",
                purchaseOrderLines=[{"description": "SO-001474", "lineType": "Item", "quantity": 1, "receivedQuantity": 0}],
            )],
        )
        assert _by_so(board, "SO-001474")["colour"] == "blue"


class TestStockOverrides:
    def test_all_from_stock_is_green_without_a_purchase_order(self):
        board = build_board(
            [_so("SO-001375")],
            [],
            overrides={"SO-001375": {"stock": "full", "note": "Pulled from stock."}},
        )
        row = _by_so(board, "SO-001375")
        assert row["colour"] == "green"
        assert row["stock"] == "full"
        assert "All from stock" in row["badges"]

    def test_part_from_stock_without_a_purchase_order_stays_red(self):
        board = build_board(
            [_so("SO-001410", customerName="Jayco")],
            [],
            overrides={"SO-001410": {"stock": "partial", "note": "All in stock except the tracks"}},
        )
        row = _by_so(board, "SO-001410")
        assert row["colour"] == "red"
        assert row["stock"] == "partial"
        assert row["note"] == "All in stock except the tracks"
        assert "Part from stock" in row["badges"]
        assert "No purchase order" in row["badges"]

    def test_part_from_stock_with_a_sent_purchase_order_is_blue(self):
        board = build_board(
            [_so("SO-001410")],
            [_po("PO-001410", status="Open", purchaseOrderLines=[{
                "description": "Tracks for SO-001410",
                "lineType": "Item",
                "quantity": 1,
                "receivedQuantity": 0,
            }])],
            overrides={"SO-001410": {"stock": "partial", "note": "Tracks only"}},
        )
        row = _by_so(board, "SO-001410")
        assert row["colour"] == "blue"
        assert "Part from stock" in row["badges"]

    def test_problem_rows_sort_above_older_sent_orders(self):
        board = build_board(
            [
                _so("SO-000010", orderDate="2026-02-01", customerName="New red"),
                _so("SO-000011", orderDate="2026-01-01", customerName="Old red"),
                _so("SO-000012", orderDate="2026-06-01", customerName="Unsent"),
                _so("SO-000013", orderDate="2025-01-01", customerName="Old blue"),
            ],
            [_po("PO-000012", status="Draft", orderDate="2026-06-02", purchaseOrderLines=[{
                "description": "SO-000012",
                "lineType": "Item",
                "quantity": 1,
                "receivedQuantity": 0,
            }]),
             _po("PO-000013", status="Open", orderDate="2025-01-02", purchaseOrderLines=[{
                "description": "SO-000013",
                "lineType": "Item",
                "quantity": 1,
                "receivedQuantity": 0,
            }])],
        )
        assert [row["sales_order"] for row in board["rows"]] == [
            "SO-000011",
            "SO-000010",
            "SO-000012",
            "SO-000013",
        ]


class TestWallLayout:
    def test_green_orders_collapse_and_mixed_orders_stay_visible(self):
        board = build_board(
            [
                _so("SO-001375"),
                _so("SO-001410"),
                _so("SO-001421"),
                _so("SO-001400"),
            ],
            [
                _po("PO-001421", status="Open", purchaseOrderLines=[{
                    "description": "SO-001421",
                    "lineType": "Item",
                    "quantity": 1,
                    "receivedQuantity": 0,
                }]),
                _po("PO-001400", status="Open", fullyReceived=False, purchaseOrderLines=[{
                    "description": "SO-001400 door",
                    "lineType": "Item",
                    "quantity": 1,
                    "receivedQuantity": 1,
                }]),
                _po("PO-001399", status="Draft", vendorNumber="ELT", vendorName="Elton", purchaseOrderLines=[{
                    "description": "SO-001400 tracks",
                    "lineType": "Item",
                    "quantity": 1,
                    "receivedQuantity": 0,
                }]),
            ],
            overrides={"SO-001375": {"stock": "full", "note": "Pulled from stock."}},
        )
        tv = television_rows(board["rows"])
        assert board["tv"]["finished_sales_orders"] == tv["finished_sales_orders"]
        assert "SO-001375" in tv["finished_sales_orders"]
        assert "SO-001400" not in tv["finished_sales_orders"]
        assert any(row["sales_order"] == "SO-001410" and row["colour"] == "red" for row in tv["problems"])
        assert any(row["sales_order"] == "SO-001400" and row["status_label"] == "Not sent" for row in tv["problems"])
        assert any(row["sales_order"] == "SO-001421" for row in tv["moving"])
        assert all(row["colour"] != "green" for row in tv["problems"] + tv["moving"])
        shown = {row["sales_order"] for row in tv["problems"] + tv["moving"]}
        shown.update(tv["finished_sales_orders"])
        assert shown == {"SO-001375", "SO-001410", "SO-001421", "SO-001400"}


class TestElevatedDoorsPanel:
    def test_without_a_session_the_panels_name_the_endpoint_and_stay_empty(self, monkeypatch):
        monkeypatch.setattr("app.services.order_board_elevated.settings.ELEVATED_DOORS_BASE_URL", None)
        monkeypatch.setattr("app.services.order_board_elevated.settings.ELEVATED_DOORS_COOKIE", None)
        monkeypatch.setattr("app.services.order_board_elevated.settings.ELEVATED_DOORS_SERVICE_KEY", None)
        payload = elevated_snapshot()
        assert payload["connected"] is False
        assert "ELEVATED_DOORS_SERVICE_KEY" in payload["reason"]
        assert payload["newDoor"] is None
        titles = [panel["title"] for panel in payload["panels"]]
        assert titles == ["Today", "Upcoming", "Open quotes", "Unpaid invoices"]
        blob = str(payload)
        assert "dispatch/board" in blob
        assert "/api/v1/quotes" in blob
        assert "/api/v1/invoices" in blob
        assert "Jayco" not in blob
        assert all(panel["items"] == [] for panel in payload["panels"])

    def test_a_live_payload_is_passed_through_without_added_rows(self, monkeypatch):
        monkeypatch.setattr("app.services.order_board_elevated.settings.ELEVATED_DOORS_BASE_URL", "https://elevated-doors.com")
        monkeypatch.setattr("app.services.order_board_elevated.settings.ELEVATED_DOORS_COOKIE", "session=test")
        monkeypatch.setattr("app.services.order_board_elevated.settings.ELEVATED_DOORS_SERVICE_KEY", None)

        class Response:
            def __init__(self, body):
                self.status_code = 200
                self._body = body

            def json(self):
                return self._body

        def fetch(url, cookie):
            assert cookie == "session=test"
            if "dispatch/board" in url:
                return Response({"ok": True, "data": {"jobs": [{"customerName": "Real Customer", "status": "scheduled"}]}})
            if "dashboard/owner" in url:
                return Response({"ok": True, "data": {"tiles": {"bookingsFuture": 3, "openArCents": 100}}})
            if url.endswith("/api/v1/quotes"):
                return Response({"ok": True, "data": {"rows": [
                    {"status": "draft", "customerName": "Quote Customer"},
                    {"status": "accepted", "customerName": "Closed Quote"},
                ]}})
            if "status=finalized" in url:
                return Response({"ok": True, "data": [{"status": "finalized", "customerName": "Owes", "total": "100.00"}]})
            if "status=sent" in url:
                return Response({"ok": True, "data": []})
            raise AssertionError(url)

        payload = elevated_snapshot(fetch=fetch)
        assert payload["connected"] is True
        by_id = {panel["id"]: panel for panel in payload["panels"]}
        assert by_id["today"]["items"] == [{"label": "Real Customer", "detail": "scheduled"}]
        assert by_id["upcoming"]["summary"] == "3 booked ahead"
        assert by_id["upcoming"]["items"] == []
        assert [item["label"] for item in by_id["quotes"]["items"]] == ["Quote Customer"]
        assert by_id["invoices"]["items"][0]["label"] == "Owes"
        assert "Closed Quote" not in str(by_id["quotes"])

    def test_service_key_is_sent_and_the_cookie_is_not(self, monkeypatch):
        monkeypatch.setattr("app.services.order_board_elevated.settings.ELEVATED_DOORS_BASE_URL", "https://elevated-doors.com")
        monkeypatch.setattr("app.services.order_board_elevated.settings.ELEVATED_DOORS_SERVICE_KEY", "edk_test")
        monkeypatch.setattr("app.services.order_board_elevated.settings.ELEVATED_DOORS_COOKIE", "session=leftover")
        seen = []

        class Response:
            status_code = 200

            def json(self):
                return {"ok": True, "data": {"jobs": [], "tiles": {"bookingsFuture": 1}, "rows": []}}

        class DoorResponse(Response):
            def json(self):
                return {"ok": True, "data": {"visits": {"today": [], "upcoming": []}, "marketing": {"gaps": ["Follow-up dates are not tracked yet."]}}}

        def fetch_all(url, credential):
            seen.append((url, credential))
            if url.endswith("/new-door"):
                return DoorResponse()
            return Response()

        payload = elevated_snapshot(fetch=fetch_all)
        assert payload["connected"] is True
        assert seen
        assert {credential for _url, credential in seen} == {"edk_test"}
        assert payload["newDoor"]["marketing"]["gaps"][0].startswith("Follow-up")


class TestReadsAndCache:
    def test_business_central_read_is_three_gets(self):
        class Recorder:
            def __init__(self):
                self.called = []

            def list_all_sales_orders(self):
                self.called.append("list_all_sales_orders")
                return []

            def list_all_purchase_orders(self):
                self.called.append("list_all_purchase_orders")
                return []

            def list_sales_order_work_descriptions(self):
                self.called.append("list_sales_order_work_descriptions")
                return {}

        recorder = Recorder()
        assert fetch_bc(recorder)["sales_orders"] == []
        assert recorder.called == [
            "list_all_sales_orders",
            "list_all_purchase_orders",
            "list_sales_order_work_descriptions",
        ]

    def test_cache_and_stale_snapshot(self, monkeypatch):
        clear_order_board_cache()
        monkeypatch.setattr("app.services.order_board_service._ttl", lambda: 300)

        class Client:
            def __init__(self):
                self.calls = 0

            def list_all_sales_orders(self):
                self.calls += 1
                return [_so("SO-000099")]

            def list_all_purchase_orders(self):
                return []

            def list_sales_order_work_descriptions(self):
                return {}

        client = Client()
        first, meta = get_snapshot(client)
        second, hit = get_snapshot(client)
        assert first["sales_orders"][0]["number"] == "SO-000099"
        assert second is first
        assert meta["hit"] is False
        assert hit["hit"] is True
        assert client.calls == 1

        monkeypatch.setattr("app.services.order_board_service._ttl", lambda: 0)

        class Failing(Client):
            def list_all_sales_orders(self):
                raise RuntimeError("BC down")

        stale, meta = get_snapshot(Failing())
        assert stale["sales_orders"][0]["number"] == "SO-000099"
        assert meta["stale"] is True
        clear_order_board_cache()


@pytest.fixture
def client(monkeypatch):
    engine = create_engine(
        "sqlite://",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    for table in (
        User.__table__,
        OrderBoardOverride.__table__,
        OrderBoardKioskToken.__table__,
        OrderBoardOrder.__table__,
        OrderBoardPoLink.__table__,
        OrderBoardAckReminder.__table__,
        OrderBoardCommunication.__table__,
        OrderBoardPoNote.__table__,
        OrderBoardIgnoredPo.__table__,
        OrderBoardSyncRun.__table__,
        StaffServiceKey.__table__,
        StaffServiceKeyAudit.__table__,
    ):
        table.create(engine, checkfirst=True)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = Session()
    db.add(User(
        email="joey@opendc.ca",
        password_hash=AuthService.get_password_hash("test123"),
        name="Joey",
        role=UserRole.ADMIN,
        is_active=True,
        user_type="INTERNAL",
    ))
    db.add(User(
        email="view@opendc.ca",
        password_hash=AuthService.get_password_hash("test123"),
        name="Viewer",
        role=UserRole.VIEWER,
        is_active=True,
        user_type="INTERNAL",
    ))
    db.add(User(
        email="desk@opendc.ca",
        password_hash=AuthService.get_password_hash("test123"),
        name="Desk",
        role=UserRole.CONFIGURATOR,
        is_active=True,
        user_type="INTERNAL",
    ))
    db.commit()
    db.close()

    def new_session():
        return Session()

    monkeypatch.setattr(staff_keys, "new_session", new_session)

    def _override():
        scoped = Session()
        try:
            yield scoped
        finally:
            scoped.close()

    app = FastAPI()
    app.middleware("http")(staff_service_key_middleware)
    app.include_router(router)
    app.dependency_overrides[database_get_db] = _override
    test_client = TestClient(app)
    test_client.session_factory = Session
    return test_client


def _token_for(client, email):
    db = client.session_factory()
    try:
        user = db.query(User).filter(User.email == email).one()
        return AuthService.create_access_token({"sub": str(user.id)})
    finally:
        db.close()


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _mint_key(client, scopes):
    db = client.session_factory()
    try:
        admin = db.query(User).filter(User.email == "joey@opendc.ca").one()
        _row, plaintext = create_key(
            db,
            name="Order board test",
            created_by_user_id=admin.id,
            scopes=scopes,
        )
        return plaintext
    finally:
        db.close()


def _snapshot(client, monkeypatch=None):
    from datetime import datetime
    from app.services.order_board_sync import apply_snapshot
    db = client.session_factory()
    try:
        apply_snapshot(
            db,
            [
                _so("SO-001410", customerName="Jayco", orderDate="2026-11-02"),
                _so("SO-001375", customerName="Stock Co", orderDate="2026-10-01"),
            ],
            [],
            [],
            {},
            [],
            now=datetime(2026, 12, 15, 18, 0),
        )
    finally:
        db.close()


class TestOrderBoardApi:
    def test_permission_leaves_the_read_open_for_the_route(self):
        assert permission_for("GET", "/api/order-board") is None
        assert permission_for("GET", "/api/order-board/elevated") is None
        assert permission_for("GET", "/api/order-board?kiosk=obd_secret") is None
        assert permission_for("PATCH", "/api/order-board/orders/SO-001410") == (
            "perm",
            "sales_orders.edit",
        )
        assert permission_for("POST", "/api/order-board/kiosk-tokens") == ("perm", "users.manage")
        assert permission_for("GET", "/api/order-board/kiosk-tokens") == ("perm", "users.manage")

    def test_seed_does_not_overwrite_an_edit(self, client):
        db = client.session_factory()
        try:
            ensure_seed_overrides(db)
            ensure_seed_overrides(db)
            numbers = {row.so_number for row in db.query(OrderBoardOverride).all()}
            assert set(SEED_FULL_STOCK) <= numbers
            assert len(numbers) == len(SEED_FULL_STOCK)
            row = db.query(OrderBoardOverride).filter(OrderBoardOverride.so_number == "SO-001375").one()
            row.stock = "partial"
            row.note = "Leave this"
            db.commit()
            ensure_seed_overrides(db)
            row = db.query(OrderBoardOverride).filter(OrderBoardOverride.so_number == "SO-001375").one()
            assert row.stock == "partial"
            assert row.note == "Leave this"
        finally:
            db.close()

    def test_kiosk_can_read_and_cannot_change_stock(self, client, monkeypatch):
        _snapshot(client)
        missing = client.get("/api/order-board")
        assert missing.status_code == 401

        admin = _token_for(client, "joey@opendc.ca")
        created = client.post(
            "/api/order-board/kiosk-tokens",
            headers=_auth(admin),
            json={"name": "Office TV"},
        )
        assert created.status_code == 201, created.text
        plaintext = created.json()["token"]
        assert created.json()["path"] == f"/order-board/tv?kiosk={plaintext}"
        assert created.json()["scope"] == "order_board:read"
        assert plaintext.startswith("obd_")

        listed = client.get("/api/order-board/kiosk-tokens", headers=_auth(admin))
        assert listed.status_code == 200
        assert plaintext not in listed.text
        assert "key_hash" not in listed.text

        ok = client.get("/api/order-board", params={"kiosk": plaintext})
        assert ok.status_code == 200, ok.text
        body = ok.json()
        assert body["counts_match"] is True
        assert body["sales_order_count"] == 2
        assert body["read_only_business_central"] is True
        stock = {row["sales_order"]: row["stock"] for row in body["rows"]}
        assert stock["SO-001375"] == "full"
        assert stock["SO-001410"] == "none"

        denied = client.patch(
            "/api/order-board/orders/SO-001410",
            headers={"X-Order-Board-Token": plaintext},
            json={"stock": "full", "note": "nope"},
        )
        assert denied.status_code == 401

        token_id = created.json()["id"]
        revoked = client.post(
            f"/api/order-board/kiosk-tokens/{token_id}/revoke",
            headers=_auth(admin),
        )
        assert revoked.status_code == 200
        rejected = client.get("/api/order-board", headers={"X-Order-Board-Token": plaintext})
        assert rejected.status_code == 403
        assert rejected.json()["detail"] == "Kiosk token revoked"

    def test_staff_read_and_partial_stock_save(self, client, monkeypatch):
        _snapshot(client)
        viewer = _token_for(client, "view@opendc.ca")
        read = client.get("/api/order-board", headers=_auth(viewer))
        assert read.status_code == 200, read.text
        blocked = client.patch(
            "/api/order-board/orders/SO-001410",
            headers=_auth(viewer),
            json={"stock": "partial", "note": "tracks"},
        )
        assert blocked.status_code == 403

        desk = _token_for(client, "desk@opendc.ca")
        assert client.get("/api/order-board", headers=_auth(desk)).status_code == 403

        admin = _token_for(client, "joey@opendc.ca")
        saved = client.patch(
            "/api/order-board/orders/SO-001410",
            headers=_auth(admin),
            json={"stock": "partial", "note": "All in stock except the tracks"},
        )
        assert saved.status_code == 200, saved.text
        row = next(item for item in saved.json()["board"]["rows"] if item["sales_order"] == "SO-001410")
        assert row["colour"] == "red"
        assert row["stock"] == "partial"
        assert row["note"] == "All in stock except the tracks"
        assert saved.json()["board"]["counts_match"] is True

        again = client.get("/api/order-board", headers=_auth(viewer))
        kept = next(item for item in again.json()["rows"] if item["sales_order"] == "SO-001410")
        assert kept["stock"] == "partial"
        assert kept["note"] == "All in stock except the tracks"

    def test_service_key_can_read_the_board_and_communications(self, client):
        _snapshot(client)
        plaintext = _mint_key(client, list(AUTOMATION_SCOPES) + [ORDER_BOARD_READ, ORDER_BOARD])

        for headers in (_auth(plaintext), {"X-API-Key": plaintext}):
            board = client.get("/api/order-board", headers=headers)
            assert board.status_code == 200, board.text
            assert board.json()["sales_order_count"] == 2
            comms = client.get(
                "/api/order-board/communications",
                params={"po": "PO-001136"},
                headers=headers,
            )
            assert comms.status_code == 200, comms.text
            assert comms.json()["po_number"] == "PO-001136"
            assert comms.json()["communications"] == []

        saved = client.patch(
            "/api/order-board/orders/SO-001410",
            headers=_auth(plaintext),
            json={"stock": "partial", "note": "Service key"},
        )
        assert saved.status_code == 200, saved.text

        viewer = _token_for(client, "view@opendc.ca")
        staff = client.get("/api/order-board", headers=_auth(viewer))
        assert staff.status_code == 200, staff.text

    def test_service_key_read_rejects_missing_scope_and_bad_keys(self, client):
        _snapshot(client)
        scoped = _mint_key(client, ["orders:read"])
        denied = client.get("/api/order-board", headers=_auth(scoped))
        assert denied.status_code == 403
        assert denied.json()["detail"] == "This service key does not include permission for this route."
        denied_comms = client.get(
            "/api/order-board/communications",
            params={"po": "PO-001136"},
            headers={"X-API-Key": scoped},
        )
        assert denied_comms.status_code == 403
        assert denied_comms.json()["detail"] == "This service key does not include permission for this route."

        read_only = _mint_key(client, [ORDER_BOARD_READ])
        board = client.get("/api/order-board", headers=_auth(read_only))
        assert board.status_code == 200, board.text
        blocked = client.patch(
            "/api/order-board/orders/SO-001410",
            headers=_auth(read_only),
            json={"stock": "full", "note": "nope"},
        )
        assert blocked.status_code == 403
        assert blocked.json()["detail"] == "This service key does not include permission for this route."

        elevated = client.get("/api/order-board/elevated", headers=_auth(read_only))
        assert elevated.status_code == 403
        assert elevated.json()["detail"] == "This service key is not allowed to call this route."

        invalid = client.get(
            "/api/order-board",
            headers=_auth("osk_live_this_key_is_not_real_0001"),
        )
        assert invalid.status_code == 401
        assert invalid.json()["detail"] == "Invalid API key"

        missing = client.get("/api/order-board")
        assert missing.status_code == 401

    def test_revoke_helper_is_idempotent(self, client):
        db = client.session_factory()
        try:
            user = db.query(User).filter(User.email == "joey@opendc.ca").one()
            row, _plaintext = create_token(db, name="Once", created_by_user_id=user.id)
            assert revoke_token(db, token_id=row.id, revoked_by_user_id=user.id).status == "revoked"
            assert revoke_token(db, token_id=row.id, revoked_by_user_id=user.id).status == "revoked"
            assert db.query(OrderBoardKioskToken).one().status == "revoked"
        finally:
            db.close()
