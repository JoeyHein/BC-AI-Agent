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
    OrderBoardAckReminder,
    OrderBoardCommunication,
    OrderBoardIgnoredPo,
    OrderBoardOrder,
    OrderBoardOverride,
    OrderBoardPoLink,
    OrderBoardPoNote,
    OrderBoardSyncRun,
)
from app.services.order_board_service import assemble
from app.services.order_board_sync import (
    GRAPH_NEEDED,
    apply_snapshot,
    import_overrides,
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


def _po(number="PO-001136", status="Draft", description="Built from SO-001410", vendor="Upwardor"):
    number_code = "ELT" if vendor == "Elton" else "UPW"
    return {
        "number": number,
        "status": status,
        "orderDate": "2026-08-01",
        "vendorNumber": number_code,
        "vendorName": vendor,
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
        OrderBoardAckReminder.__table__,
        OrderBoardCommunication.__table__,
        OrderBoardPoNote.__table__,
        OrderBoardIgnoredPo.__table__,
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
    def test_body_mention_is_not_the_send_and_a_pdf_name_is(self):
        body_only = scan_messages([{
            "folder": "sent",
            "subject": "Following up",
            "bodyPreview": "Please see PO-001136",
            "sentDateTime": "2026-12-09T15:00:00Z",
            "from_address": "joey@opendc.ca",
            "toRecipients": [{"emailAddress": {"address": "mpadda@upwardor.com"}}],
        }])
        assert "email_sent_at" not in body_only.get("1136", {})
        named = scan_messages([{
            "folder": "sent",
            "subject": "Purchase order",
            "bodyPreview": "",
            "attachments": [{"name": "PO-001136.pdf"}],
            "sentDateTime": "2026-12-16T14:46:00Z",
            "from_address": "joey@opendc.ca",
        }])
        assert named["1136"]["email_sent_at"] == datetime(2026, 12, 16, 14, 46)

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

    def test_one_ack_is_not_copied_onto_every_purchase_order(self):
        found = scan_messages([{
            "folder": "inbox",
            "subject": "Acknowledgements",
            "bodyPreview": "PO-001103 S-ORD117036\nPO-001104 S-ORD117035",
            "receivedDateTime": "2026-11-19T12:00:00Z",
            "from_address": "mpadda@upwardor.com",
        }])
        assert found["1103"]["vendor_ack"] == "S-ORD 117036"
        assert found["1104"]["vendor_ack"] == "S-ORD 117035"

    def test_an_unpaired_ack_is_not_stamped_on_every_purchase_order(self):
        found = scan_messages([{
            "folder": "inbox",
            "subject": "PO-001103 and PO-001104",
            "bodyPreview": "S-ORD117036",
            "receivedDateTime": "2026-11-19T12:00:00Z",
            "from_address": "mpadda@upwardor.com",
        }])
        assert "vendor_ack" not in found.get("1103", {})
        assert "vendor_ack" not in found.get("1104", {})

    def test_not_yet_shipped_is_not_a_packing_slip(self):
        found = scan_messages([{
            "folder": "inbox",
            "subject": "PO-001136",
            "bodyPreview": "This order is not yet shipped.",
            "receivedDateTime": "2026-12-10T12:00:00Z",
            "from_address": "mpadda@upwardor.com",
        }])
        assert found["1136"].get("packing_slip_in") is not True

    def test_a_shipping_notice_is_a_real_ship_signal(self):
        found = scan_messages([{
            "folder": "inbox",
            "subject": "Shipping notice PO-001136",
            "bodyPreview": "Left the dock.",
            "receivedDateTime": "2026-12-10T12:00:00Z",
            "from_address": "mpadda@upwardor.com",
        }])
        assert found["1136"]["packing_slip_in"] is True

    def test_on_hold_shows_on_the_board_and_is_not_overdue(self, db):
        apply_snapshot(db, [_so()], [_po(status="Open")], [], {}, [], now=NOW)
        link = db.query(OrderBoardPoLink).one()
        link.ack_hold = "on_hold"
        db.commit()
        row = assemble(db, now=NOW)["rows"][0]
        assert row["status_label"] == "On hold"
        assert row["colour"] == "blue"
        assert row["ack_overdue"] is False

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


class TestPurchaseOrderMatching:
    def test_work_description_links_a_purchase_order_the_text_scan_missed(self, db):
        apply_snapshot(
            db,
            [_so("SO-001445")],
            [],
            [],
            {"SO-001445": "PO-001157 (Upwardor) Ack: S-ORD117342"},
            [],
            now=NOW,
        )
        link = db.query(OrderBoardPoLink).one()
        assert link.po_number == "PO-001157"
        assert link.origin == "work_description"
        assert link.vendor_ack == "S-ORD117342"
        assert link.po_sent is True
        apply_snapshot(db, [_so("SO-001445")], [], [], {"SO-001445": "PO-001157 (Upwardor) Ack: S-ORD117342"}, [], now=NOW)
        assert db.query(OrderBoardPoLink).count() == 1

    def test_your_reference_links_the_sales_order(self, db):
        purchase = _po("PO-001146", status="Draft", description="Door package")
        purchase["yourReference"] = "SO-001429"
        apply_snapshot(db, [_so("SO-001429")], [purchase], [], {}, [], now=NOW)
        link = db.query(OrderBoardPoLink).one()
        assert link.so_number == "SO-001429"
        assert link.po_number == "PO-001146"

    def test_closed_work_description_purchase_order_is_received(self, db):
        apply_snapshot(
            db,
            [_so("SO-001241")],
            [],
            [{"orderNumber": "PO-000978", "vendorName": "Upwardor"}],
            {"SO-001241": "PO-000978 (Upwardor) Ack: S-ORD100"},
            [],
            now=NOW,
        )
        link = db.query(OrderBoardPoLink).one()
        assert link.received_status == "Received"
        assert link.vendor_name == "Upwardor"
        board = assemble(db, now=NOW)
        assert board["rows"][0]["colour"] == "green"

    def test_draft_with_a_work_description_ack_is_sent(self, db):
        apply_snapshot(
            db,
            [_so()],
            [_po(status="Draft")],
            [],
            {"SO-001410": "PO-001136 (Upwardor) Ack: S-ORD117322"},
            [],
            now=NOW,
        )
        link = db.query(OrderBoardPoLink).one()
        assert link.po_status == "Draft"
        assert link.po_sent is True
        assert link.vendor_ack == "S-ORD117322"
        assert assemble(db, now=NOW)["rows"][0]["colour"] == "blue"

    def test_each_work_description_ack_stays_on_its_purchase_order(self, db):
        text = (
            "PO-001146 (Upwardor) Ack: S-ORD111 | "
            "PO-001147 (Elton) Ack: S-ORD222"
        )
        apply_snapshot(
            db,
            [_so("SO-001429")],
            [
                _po("PO-001146", status="Draft", description="no sales order here"),
                _po("PO-001147", status="Draft", description="also no sales order", vendor="Elton"),
            ],
            [],
            {"SO-001429": text},
            [],
            now=NOW,
        )
        by_po = {row.po_number: row for row in db.query(OrderBoardPoLink).all()}
        assert set(by_po) == {"PO-001146", "PO-001147"}
        assert by_po["PO-001146"].vendor_ack == "S-ORD111"
        assert by_po["PO-001147"].vendor_ack == "S-ORD222"
        board = assemble(db, now=NOW)
        shown = {row["purchase_order"]: row["vendor_ack"] for row in board["rows"]}
        assert shown == {"PO-001146": "S-ORD111", "PO-001147": "S-ORD222"}

    def test_self_addressed_digest_does_not_count_as_sent(self):
        found = scan_messages([{
            "folder": "sent",
            "subject": "Daily digest",
            "bodyPreview": "Still open: PO-001136",
            "sentDateTime": "2026-12-09T15:00:00Z",
            "from_address": "joey@opendc.ca",
            "to": "joey@opendc.ca",
        }])
        assert found == {}

    def test_import_without_stock_stays_none(self, db):
        result = import_overrides(db, {"SO-001500": {"links": ["PO-001999"], "note": "Tracks only"}})
        row = db.query(OrderBoardOverride).filter(OrderBoardOverride.so_number == "SO-001500").one()
        assert row.stock == "none"
        assert row.note == "Tracks only"
        assert result["manual_links"] == 1
        link = db.query(OrderBoardPoLink).one()
        assert link.po_number == "PO-001999"
        assert link.origin == "manual"

    def test_excel_overrides_keep_every_note_and_the_deleted_po_is_ignored(self, db):
        from pathlib import Path
        import json
        path = Path(__file__).resolve().parents[1] / "data" / "order_board_excel_overrides.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        result = import_overrides(db, payload)
        assert result["po_notes"] == len(payload["po_status"])
        stock = db.query(OrderBoardOverride).filter(OrderBoardOverride.so_number == "SO-001375").one()
        assert stock.stock == "full"
        assert "Pulling from stock" in stock.note
        link = db.query(OrderBoardPoLink).filter(
            OrderBoardPoLink.so_number == "SO-001241",
            OrderBoardPoLink.po_number == "PO-000978",
        ).one()
        assert link.origin == "manual"
        ignored = db.query(OrderBoardPoLink).filter(
            OrderBoardPoLink.so_number == "SO-001429",
            OrderBoardPoLink.po_number == "PO-001163",
        ).one()
        assert ignored.ignored is True
        note = db.query(OrderBoardPoNote).filter(OrderBoardPoNote.po_number == "PO-001031").one()
        assert "Janus" in note.note
        assert db.query(OrderBoardPoNote).count() == len(payload["po_status"])
        sos = {row.so_number for row in db.query(OrderBoardOverride).all()}
        assert set(payload["stock"]) <= sos
        assert set(payload["so_status"]) <= sos
        assert set(payload["links"]) <= sos
        assert set(payload["ignore_pos"]) <= sos
        panels = {
            row.so_number
            for row in db.query(OrderBoardPoLink).filter(OrderBoardPoLink.po_number == "PO-001060").all()
        }
        assert panels == {"SO-001376", "SO-001419", "SO-001428", "SO-001449"}
        springs = db.query(OrderBoardPoNote).filter(OrderBoardPoNote.po_number == "PO-001172").one()
        assert "springs from stock" in springs.note
        hidden = {row.po_number for row in db.query(OrderBoardIgnoredPo).all()}
        assert hidden == {"PO-001099", "PO-001155", "PO-000885", "PO-001143"}
        assert result["ignored_pos_global"] == 4

    def test_a_globally_ignored_purchase_order_is_not_linked_from_any_source(self, db):
        import_overrides(db, {"ignored_pos_global": ["PO-001099"]})
        purchase = _po("PO-001099", description="Built from SO-001376")
        purchase["yourReference"] = "SO-001376"
        apply_snapshot(
            db,
            [_so("SO-001376")],
            [purchase, _po("PO-001136")],
            [],
            {"SO-001376": "PO-001099 (Upwardor) Ack: S-ORD117317 | PO-001136 (Upwardor) Ack: S-ORD1"},
            [],
            now=NOW,
        )
        board = assemble(db, now=NOW)
        shown = {row["purchase_order"] for row in board["rows"]}
        assert "PO-001099" not in shown
        assert "PO-001136" in shown
        stored = db.query(OrderBoardPoLink).filter(OrderBoardPoLink.po_number == "PO-001099").all()
        assert stored == [] or all(row.ignored for row in stored)

    def test_order_board_scope_can_import_and_is_not_on_the_automation_preset(self):
        from app.services.staff_service_keys_service import (
            AUTOMATION_SCOPES,
            grant_order_board_scopes,
            route_allowed,
        )
        read = {"order_board:read"}
        edit = {"order_board:edit"}
        assert route_allowed("GET", "/api/order-board", b"", read)[0] is True
        assert route_allowed("GET", "/api/order-board/communications", b"", read)[0] is True
        assert route_allowed("POST", "/api/order-board/sync", b"", edit)[0] is True
        assert route_allowed("POST", "/api/order-board/import", b"", edit)[0] is True
        patch, reason = route_allowed("PATCH", "/api/order-board/orders/SO-001241", b"{}", edit)
        assert patch is True
        assert route_allowed("POST", "/api/order-board/sync", b"", read)[1] == (
            "This service key does not include permission for this route."
        )
        for method, path in (
            ("GET", "/api/order-board"),
            ("GET", "/api/order-board/communications"),
            ("POST", "/api/order-board/sync"),
            ("POST", "/api/order-board/import"),
            ("PATCH", "/api/order-board/orders/SO-001437"),
        ):
            denied, _reason = route_allowed(method, path, b"{}", set(AUTOMATION_SCOPES))
            assert denied is False
        portal = grant_order_board_scopes(list(AUTOMATION_SCOPES))
        assert portal is not None
        assert "order_board:read" in portal
        assert "order_board:edit" in portal
        assert grant_order_board_scopes(["orders:read"]) is None
        assert grant_order_board_scopes(portal) is None

    def test_stock_overrides_file_marks_guardian_3pl_and_ignores_horizon_pos(self, db):
        result = import_overrides(db, {
            "stock": {"SO-001437": "Guardian 3PL stock in Redcliff"},
            "links": {"SO-001437": ["PO-001174"]},
            "ignore_pos": {"SO-001429": ["PO-001146", "1163", "PO-1175"]},
        })
        assert result["manual_links"] == 1
        stock = db.query(OrderBoardOverride).filter(OrderBoardOverride.so_number == "SO-001437").one()
        assert stock.stock == "none"
        assert "3PL" in stock.note
        guardian = db.query(OrderBoardPoLink).filter(OrderBoardPoLink.po_number == "PO-001174").one()
        assert guardian.tpl_stock is True
        hidden = {
            row.po_number
            for row in db.query(OrderBoardPoLink).filter(
                OrderBoardPoLink.so_number == "SO-001429",
                OrderBoardPoLink.ignored.is_(True),
            ).all()
        }
        assert hidden == {"PO-001146", "PO-001163", "PO-001175"}
