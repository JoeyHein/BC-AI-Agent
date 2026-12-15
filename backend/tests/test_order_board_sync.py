"""Sync idempotence and the rule that staff edits win."""

from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db.models import (
    OrderBoardOrder,
    OrderBoardOverride,
    OrderBoardPoLink,
    OrderBoardSyncRun,
)
from app.services.order_board_service import assemble
from app.services.order_board_sync import (
    GRAPH_NEEDED,
    apply_snapshot,
    run_sync,
    scan_messages,
    sync_status,
)

NOW = datetime(2026, 12, 15, 15, 0)


def _so(number="SO-001410"):
    return {
        "id": f"id-{number}",
        "number": number,
        "orderDate": "2026-11-02",
        "customerName": "Jayco",
        "externalDocumentNumber": "JAY-1",
        "totalAmountExcludingTax": 2460,
        "fullyShipped": True,
        "salesOrderLines": [{
            "lineType": "Item",
            "quantity": 2,
            "shippedQuantity": 0,
            "invoicedQuantity": 0,
        }],
    }


def _po(number="PO-001136", status="Draft", description="Built from SO-001410"):
    return {
        "number": number,
        "status": status,
        "orderDate": "2026-08-01",
        "vendorNumber": "UPW",
        "vendorName": "Upwardor",
        "purchaseOrderLines": [{
            "lineType": "Item",
            "quantity": 2,
            "receivedQuantity": 0,
            "description": description,
        }],
    }


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    for table in (
        OrderBoardOrder.__table__,
        OrderBoardOverride.__table__,
        OrderBoardPoLink.__table__,
        OrderBoardSyncRun.__table__,
    ):
        table.create(engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = Session()
    try:
        yield session
    finally:
        session.close()


class TestMailAndSync:
    def test_batch_email_is_evidence_but_not_the_send_date(self):
        found = scan_messages([{
            "folder": "sent",
            "subject": "PO-001136 order",
            "bodyPreview": "Please proceed",
            "sentDateTime": "2026-12-09T15:00:00Z",
            "from_address": "joey@opendc.ca",
        }])
        slot = found["1136"]
        assert slot["po_sent"] is True
        assert slot["email_sent_at"] == datetime(2026, 12, 9, 15, 0)
        assert "po_sent_on" not in slot

    def test_ack_and_packing_slip_from_the_inbox(self):
        found = scan_messages([{
            "folder": "inbox",
            "subject": "Acknowledgement S-ORD 44120 for PO-001136",
            "bodyPreview": "Packing slip attached. Shipped.",
            "receivedDateTime": "2026-12-10T12:00:00Z",
            "from_address": "mpadda@upwardor.com",
        }])
        slot = found["1136"]
        assert slot["vendor_ack"] == "S-ORD 44120"
        assert slot["packing_slip_in"] is True
        assert slot["po_sent"] is True

    def test_sync_is_idempotent_and_keeps_staff_edits(self, db):
        db.add(OrderBoardOverride(so_number="SO-001410", stock="partial", note="Tracks only"))
        db.commit()
        sales = [_so()]
        purchase_orders = [_po()]
        first = apply_snapshot(db, sales, purchase_orders, [], {}, [], now=NOW)
        second = apply_snapshot(db, sales, purchase_orders, [], {}, [], now=NOW)
        assert first["sales_orders"] == second["sales_orders"] == 1
        assert db.query(OrderBoardOrder).count() == 1
        assert db.query(OrderBoardPoLink).count() == 1
        mark = db.query(OrderBoardOverride).filter(OrderBoardOverride.so_number == "SO-001410").one()
        assert mark.stock == "partial"
        assert mark.note == "Tracks only"
        stored = db.query(OrderBoardOrder).one()
        assert stored.shipped_status == "Not shipped"
        link = db.query(OrderBoardPoLink).one()
        assert link.origin == "sync"
        assert link.po_sent is False

        from app.services.order_board_sync import _manual_link, _set_ignored
        _manual_link(db, "SO-001410", "PO-009999", "Elton", "ELT")
        _set_ignored(db, "SO-001410", "PO-001136", True)
        db.commit()
        apply_snapshot(db, sales, purchase_orders, [], {}, [], now=NOW)
        rows = {row.po_number: row for row in db.query(OrderBoardPoLink).all()}
        assert rows["PO-009999"].origin == "manual"
        assert rows["PO-009999"].ignored is False
        assert rows["PO-001136"].ignored is True
        assert rows["PO-001136"].origin == "sync"
        board = assemble(db, now=NOW)
        numbers = {row["purchase_order"] for row in board["rows"]}
        assert "PO-001136" not in numbers
        assert "PO-009999" in numbers
        visible = next(row for row in board["rows"] if row["purchase_order"] == "PO-009999")
        assert visible["stock"] == "partial"
        assert visible["note"] == "Tracks only"

    def test_receipt_marks_received_and_mail_does_not_set_the_send_date(self, db):
        messages = [{
            "folder": "sent",
            "subject": "PO 1136",
            "bodyPreview": "",
            "sentDateTime": "2026-12-09T15:00:00Z",
            "from_address": "joey@opendc.ca",
        }]
        apply_snapshot(
            db,
            [_so("SO-001421")],
            [_po("PO-001136", description="Built from SO-001421")],
            [{"orderNumber": "PO-001136", "postingDate": "2026-12-12"}],
            {},
            messages,
            now=NOW,
        )
        link = db.query(OrderBoardPoLink).one()
        assert link.po_sent is True
        assert link.po_sent_on is None
        assert link.email_sent_at == datetime(2026, 12, 9, 15, 0)
        assert link.received_status == "Received"
        board = assemble(db, now=NOW)
        assert board["rows"][0]["colour"] == "green"

    def test_open_status_keeps_the_purchase_order_date(self, db):
        apply_snapshot(
            db,
            [_so()],
            [_po(status="Open")],
            [],
            {},
            [{
                "folder": "sent",
                "subject": "PO-001136",
                "sentDateTime": "2026-12-09T15:00:00Z",
                "from_address": "joey@opendc.ca",
            }],
            now=NOW,
        )
        link = db.query(OrderBoardPoLink).one()
        assert link.po_sent_on.isoformat() == "2026-08-01"
        assert link.email_sent_at == datetime(2026, 12, 9, 15, 0)

    def test_expected_date_and_staff_ack_survive_the_next_sync(self, db):
        from app.services.order_board_sync import set_staff_fields
        purchase = _po(status="Open")
        purchase["expectedReceiptDate"] = "2026-12-20"
        purchase["purchaseOrderLines"][0]["expectedReceiptDate"] = "2026-12-18"
        apply_snapshot(
            db,
            [_so()],
            [purchase],
            [],
            {"SO-001410": "S-ORD117322"},
            [{
                "folder": "inbox",
                "subject": "PO-001136",
                "bodyPreview": "Expected 2026-12-22",
                "receivedDateTime": "2026-12-11T09:00:00Z",
                "from_address": "mpadda@upwardor.com",
            }],
            now=NOW,
        )
        link = db.query(OrderBoardPoLink).one()
        assert link.vendor_ack == "S-ORD117322"
        assert link.expected_on.isoformat() == "2026-12-22"
        assert link.expected_source == "vendor"
        set_staff_fields(
            db,
            "SO-001410",
            po_number="PO-001136",
            vendor_ack="S-ORD999999",
            vendor_ack_on="2026-12-01",
            expected_on="2027-01-15",
            set_ack=True,
            set_ack_on=True,
            set_expected=True,
        )
        apply_snapshot(
            db,
            [_so()],
            [purchase],
            [],
            {"SO-001410": "S-ORD117322"},
            [],
            now=NOW,
        )
        link = db.query(OrderBoardPoLink).one()
        assert link.ack_override == "S-ORD999999"
        assert link.ack_on_override.isoformat() == "2026-12-01"
        assert link.expected_override.isoformat() == "2027-01-15"
        board = assemble(db, now=NOW)
        row = board["rows"][0]
        assert row["vendor_ack"] == "S-ORD999999"
        assert row["vendor_ack_source"] == "staff"
        assert row["vendor_ack_on"] == "2026-12-01"
        assert row["expected_on"] == "2027-01-15"
        assert row["po_date"] == "2026-08-01"
        assert row["status_label"] == "Sent"

    def test_failed_sync_keeps_the_stored_board_and_is_stale(self, db):
        apply_snapshot(db, [_so()], [], [], {}, [], now=NOW)
        assert db.query(OrderBoardOrder).count() == 1

        class Down:
            def list_all_sales_orders(self):
                raise RuntimeError("BC down")

            def list_all_purchase_orders(self):
                return []

            def list_purchase_receipt_headers(self):
                return []

            def list_sales_order_work_descriptions(self):
                return {}

        result = run_sync(db, Down(), None, now=NOW)
        assert result["status"] == "failed"
        assert "BC down" in result["error"]
        assert db.query(OrderBoardOrder).count() == 1
        status = sync_status(db, NOW)
        assert status["stale"] is True
        assert status["mail"]["status"] == "skipped"
        assert "GRAPH_TENANT_ID" in status["mail"]["detail"]
        assert GRAPH_NEEDED.startswith("GRAPH_TENANT_ID")

    def test_a_success_within_thirty_minutes_is_fresh(self, db):
        class Ok:
            def list_all_sales_orders(self):
                return [_so()]

            def list_all_purchase_orders(self):
                return []

            def list_purchase_receipt_headers(self):
                return []

            def list_sales_order_work_descriptions(self):
                return {}

        result = run_sync(db, Ok(), None, now=NOW)
        assert result["status"] == "success"
        assert result["summary"]["mail"]["status"] == "skipped"
        fresh = sync_status(db, NOW + timedelta(minutes=10))
        assert fresh["stale"] is False
        old = sync_status(db, NOW + timedelta(minutes=31))
        assert old["stale"] is True
        again = run_sync(db, Ok(), None, now=NOW)
        assert again["status"] == "success"
        assert db.query(OrderBoardOrder).count() == 1
