"""Supplier status mail: parse, store, queue, approve.

Sample messages stand in for the formats that land in joey@opendc.ca.
Business Central methods raise if the poll calls them. Only an approval
click may write, and it writes the one field on that row.
"""

import os
import sys
from datetime import datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.api.ops_dispatch import get_current_admin, get_db, router as dispatch_router
from app.db.models import (
    OpsActivity,
    OpsTrackedPo,
    PackingSlip,
    SupplierBcChange,
    SupplierConfirmation,
    SupplierConfirmationSource,
    SupplierDateChange,
)
from app.services import supplier_confirmation_service as confirm
from app.services.supplier_confirmation_parser import parse_confirmation_text

UPWARDOR_ACK = {
    "id": "msg-upw-ack",
    "subject": "Confirmation Order#116440 / PO#001114",
    "sender": "andrew@upwardor.com",
    "from": {"emailAddress": {"address": "andrew@upwardor.com", "name": "Andrew Couture"}},
    "body": {"content": "Please see the attached acknowledgement.\nCompletion Date: December 4, 2026\nAlso on the desk: PO-001130 and PO-001131."},
    "webLink": "https://outlook.office.com/mail/inbox/upw-ack",
    "attachments": [{"name": "S-ORD116440.pdf", "contentBytes": ""}],
}

UPWARDOR_QUEUED = {
    "id": "msg-upw-pick",
    "subject": "Orders queued for picking",
    "sender": "shipping@upwardor.com",
    "from": {"emailAddress": {"address": "shipping@upwardor.com"}},
    "body": {"content": (
        "The following orders are queued for picking:\n"
        "PO-001114  S-ORD116440\n"
        "PO-001130  S-ORD116510\n"
        "PO 1131    S-ORD116511\n"
        "PO-001138  S-ORD116520  Ready date: December 8, 2026\n"
    )},
    "webLink": "https://outlook.office.com/mail/inbox/upw-pick",
    "attachments": [],
}

NICE_CONFIRM = {
    "id": "msg-nice",
    "subject": "Order Confirmation NC-88421",
    "sender": "orders@niceforyou.com",
    "from": {"emailAddress": {"address": "orders@niceforyou.com", "name": "Nice Group"}},
    "body": {"content": (
        "Nice Group\n"
        "Your PO: PO-001114\n"
        "Our confirmation: NC-88421\n"
        "Expected ship date: December 12, 2026\n"
    )},
    "webLink": "https://outlook.office.com/mail/inbox/nice",
    "attachments": [],
}

NICE_READY = {
    "id": "msg-nice-ready",
    "subject": "Ready for pickup — PO-001130",
    "sender": "shipping@niceforyou.com",
    "from": {"emailAddress": {"address": "shipping@niceforyou.com"}},
    "body": {"content": "Confirmation NC-88430 is ready for pickup on December 9, 2026."},
    "webLink": "https://outlook.office.com/mail/inbox/nice-ready",
    "attachments": [],
}

ULTRA_CONFIRM = {
    "id": "msg-ultra",
    "subject": "Order Acknowledgement UL-44921",
    "sender": "orders@ultralitedoors.ca",
    "from": {"emailAddress": {"address": "orders@ultralitedoors.ca"}},
    "body": {"content": (
        "Ultra-Lite Doors\n"
        "Purchase Order PO-001131\n"
        "Our Order Number: UL-44921\n"
        "Ship Date: 2026-12-10\n"
    )},
    "webLink": "https://outlook.office.com/mail/inbox/ultra",
    "attachments": [],
}

ULTRA_READY = {
    "id": "msg-ultra-ready",
    "subject": "PO-001131 ready for pickup",
    "sender": "dispatch@ultralitedoors.ca",
    "from": {"emailAddress": {"address": "dispatch@ultralitedoors.ca"}},
    "body": {"content": "Order UL-44921 is ready for pickup on December 11, 2026."},
    "webLink": "https://outlook.office.com/mail/inbox/ultra-ready",
    "attachments": [],
}

CARDINAL_CONFIRM = {
    "id": "msg-cardinal",
    "subject": "Confirmation CD-22018 for PO-001138",
    "sender": "sales@cardinaldoor.com",
    "from": {"emailAddress": {"address": "sales@cardinaldoor.com"}},
    "body": {"content": (
        "Cardinal Door\n"
        "Customer PO: PO-001138\n"
        "Order No: CD-22018\n"
        "Expected completion date: December 15, 2026\n"
    )},
    "webLink": "https://outlook.office.com/mail/inbox/cardinal",
    "attachments": [],
}

CARDINAL_READY = {
    "id": "msg-cardinal-ready",
    "subject": "Ready for pickup",
    "sender": "shipping@cardinaldoor.com",
    "from": {"emailAddress": {"address": "shipping@cardinaldoor.com"}},
    "body": {"content": "Your order CD-22018 / PO-001138 is ready for pickup on December 16, 2026."},
    "webLink": "https://outlook.office.com/mail/inbox/cardinal-ready",
    "attachments": [],
}

GUARDIAN_CONFIRM = {
    "id": "msg-guardian",
    "subject": "Guardian Order Confirmation G-7781",
    "sender": "orders@guardiandoor.com",
    "from": {"emailAddress": {"address": "orders@guardiandoor.com"}},
    "body": {"content": (
        "Guardian Door\n"
        "PO Number: PO-001114\n"
        "Confirmation Number: G-7781\n"
        "Promised date: December 18, 2026\n"
    )},
    "webLink": "https://outlook.office.com/mail/inbox/guardian",
    "attachments": [],
}

GUARDIAN_READY = {
    "id": "msg-guardian-ready",
    "subject": "Ready for pickup",
    "sender": "warehouse@guardiandoor.com",
    "from": {"emailAddress": {"address": "warehouse@guardiandoor.com"}},
    "body": {"content": "Guardian order G-7782, your PO PO-001131, is ready for pickup on December 16, 2026."},
    "webLink": "https://outlook.office.com/mail/inbox/guardian-ready",
    "attachments": [],
}

ELTON_CONFIRM = {
    "id": "msg-elton",
    "subject": "Order Confirmation",
    "sender": "orders@eltonmfg.com",
    "from": {"emailAddress": {"address": "orders@eltonmfg.com"}},
    "body": {"content": (
        "Elton Manufacturing\n"
        "Customer PO: PO-001107\n"
        "Our Order: E-44521\n"
        "Expected Ship Date: December 4, 2026\n"
    )},
    "webLink": "https://outlook.office.com/mail/inbox/elton",
    "attachments": [],
}

ELTON_READY = {
    "id": "msg-elton-ready",
    "subject": "Ready for Pickup",
    "sender": "dispatch@eltonmfg.com",
    "from": {"emailAddress": {"address": "dispatch@eltonmfg.com"}},
    "body": {"content": "Elton order E-44521 for PO-001107 is ready for pickup on December 4, 2026."},
    "webLink": "https://outlook.office.com/mail/inbox/elton-ready",
    "attachments": [],
}

UPWARDOR_SHIPPED = {
    "id": "msg-upw-ship",
    "subject": "Shipment notice PO-001138",
    "sender": "shipping@upwardor.com",
    "from": {"emailAddress": {"address": "shipping@upwardor.com"}},
    "body": {"content": "S-ORD116520 has shipped on December 9, 2026. Freight is booked. BOL #44190."},
    "webLink": "https://outlook.office.com/mail/inbox/upw-ship",
    "attachments": [],
}


class BoomBC:
    def get_purchase_order_by_number(self, number):
        raise AssertionError(f"Business Central was read for {number}")

    def update_purchase_order_line(self, *args, **kwargs):
        raise AssertionError("expectedReceiptDate was patched without approval")

    def set_purchase_order_vendor_order_no(self, *args, **kwargs):
        raise AssertionError("Vendor Order No. was patched without approval")


def _db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    for model in (
        SupplierConfirmation, SupplierConfirmationSource, SupplierDateChange,
        SupplierBcChange, OpsTrackedPo, OpsActivity, PackingSlip,
    ):
        model.__table__.create(engine)
    return sessionmaker(bind=engine)()


def _track(db, number, vendor):
    db.add(OpsTrackedPo(
        po_number=number,
        vendor_name=vendor,
        status="Open",
        bc_open=True,
        fully_received=False,
        lifecycle="waiting_ack",
        ack_status="none",
        created_at=datetime(2026, 11, 1),
        updated_at=datetime(2026, 11, 1),
    ))
    db.flush()


def _po(number, vendor, expected="2026-11-03"):
    return {
        "id": f"id-{number}",
        "number": number,
        "vendorName": vendor,
        "status": "Open",
        "orderDate": "2026-10-01",
        "purchaseOrderLines": [{
            "id": f"line-{number}",
            "lineType": "Item",
            "quantity": 2,
            "receivedQuantity": 0,
            "expectedReceiptDate": expected,
        }],
    }


class TestParseSamples:
    def test_upwardor_acknowledgement_uses_the_pdf_name_and_ignores_other_pos(self):
        parsed = parse_confirmation_text(
            subject=UPWARDOR_ACK["subject"],
            body=UPWARDOR_ACK["body"]["content"],
            sender=UPWARDOR_ACK["sender"],
            filename="S-ORD116440.pdf",
        )
        assert len(parsed) == 1
        row = parsed[0]
        assert row.vendor_key == "upwardor"
        assert row.supplier_order_no == "S-ORD116440"
        assert row.po_numbers == ["PO-001114"]
        assert row.expected_date.isoformat() == "2026-12-04"
        assert row.mail_status == "acknowledged"

    def test_upwardor_queued_for_picking_keeps_each_po(self):
        parsed = parse_confirmation_text(
            subject=UPWARDOR_QUEUED["subject"],
            body=UPWARDOR_QUEUED["body"]["content"],
            sender=UPWARDOR_QUEUED["sender"],
        )
        by_po = {row.po_numbers[0]: row for row in parsed}
        assert set(by_po) == {"PO-001114", "PO-001130", "PO-001131", "PO-001138"}
        assert by_po["PO-001130"].supplier_order_no == "S-ORD116510"
        assert by_po["PO-001131"].supplier_order_no == "S-ORD116511"
        assert by_po["PO-001138"].expected_date.isoformat() == "2026-12-08"
        assert all(row.mail_status == "queued_for_picking" for row in parsed)

    @pytest.mark.parametrize("message,vendor,number,po,day,status", [
        (NICE_CONFIRM, "nice", "NC-88421", "PO-001114", "2026-12-12", "acknowledged"),
        (NICE_READY, "nice", "NC-88430", "PO-001130", "2026-12-09", "ready_for_pickup"),
        (ULTRA_CONFIRM, "ultralite", "UL-44921", "PO-001131", "2026-12-10", "acknowledged"),
        (ULTRA_READY, "ultralite", "UL-44921", "PO-001131", "2026-12-11", "ready_for_pickup"),
        (CARDINAL_CONFIRM, "cardinal", "CD-22018", "PO-001138", "2026-12-15", "acknowledged"),
        (CARDINAL_READY, "cardinal", "CD-22018", "PO-001138", "2026-12-16", "ready_for_pickup"),
        (GUARDIAN_CONFIRM, "guardian", "G-7781", "PO-001114", "2026-12-18", "acknowledged"),
        (GUARDIAN_READY, "guardian", "G-7782", "PO-001131", "2026-12-16", "ready_for_pickup"),
        (ELTON_CONFIRM, "elton", "E-44521", "PO-001107", "2026-12-04", "acknowledged"),
        (ELTON_READY, "elton", "E-44521", "PO-001107", "2026-12-04", "ready_for_pickup"),
    ])
    def test_supplier_samples(self, message, vendor, number, po, day, status):
        parsed = parse_confirmation_text(
            subject=message["subject"],
            body=message["body"]["content"],
            sender=message["sender"],
        )
        assert len(parsed) == 1
        row = parsed[0]
        assert row.vendor_key == vendor
        assert row.supplier_order_no == number
        assert row.po_numbers == [po]
        assert row.expected_date.isoformat() == day
        assert row.mail_status == status

    def test_shipped_notice_and_freight_booked(self):
        parsed = parse_confirmation_text(
            subject=UPWARDOR_SHIPPED["subject"],
            body=UPWARDOR_SHIPPED["body"]["content"],
            sender=UPWARDOR_SHIPPED["sender"],
        )
        assert parsed[0].mail_status == "shipped"
        assert parsed[0].po_numbers == ["PO-001138"]
        assert parsed[0].supplier_order_no == "S-ORD116520"
        assert parsed[0].freight_booked is True
        assert parsed[0].expected_date.isoformat() == "2026-12-09"


class TestIngestAndApproval:
    def test_ingest_writes_the_tracker_and_does_not_call_business_central(self, monkeypatch):
        monkeypatch.setattr(confirm, "bc_client", BoomBC())
        db = _db()
        _track(db, "PO-001114", "Upwardor")
        result = confirm.ingest_messages(
            db, [UPWARDOR_ACK],
            purchase_orders=[_po("PO-001114", "Upwardor")],
        )
        assert result["write_bc"] is False
        assert result["bc_written"] == 0
        stored = db.query(SupplierConfirmation).one()
        assert stored.supplier_order_no == "S-ORD116440"
        assert stored.our_po_number == "PO-001114"
        assert stored.mail_status == "acknowledged"
        assert stored.source_web_link.endswith("upw-ack")
        tracked = db.query(OpsTrackedPo).one()
        assert tracked.vendor_order_no == "S-ORD116440"
        assert tracked.supplier_status == "acknowledged"
        assert tracked.supplier_promised_date.isoformat() == "2026-12-04"
        assert tracked.source_email_url.endswith("upw-ack")
        assert tracked.ack_status == "acknowledged"
        pending = {row.field_name: row.proposed_value for row in db.query(SupplierBcChange).all()}
        assert pending["vendor_order_no"] == "S-ORD116440"
        assert pending["expected_receipt_date"] == "2026-12-04"
        note = db.query(OpsActivity).one()
        assert note.web_link.endswith("upw-ack")
        assert note.po_number == "PO-001114"

    def test_rerun_does_not_duplicate(self, monkeypatch):
        monkeypatch.setattr(confirm, "bc_client", BoomBC())
        db = _db()
        _track(db, "PO-001114", "Nice")
        first = confirm.ingest_messages(db, [NICE_CONFIRM], purchase_orders=[_po("PO-001114", "Nice")])
        second = confirm.ingest_messages(db, [NICE_CONFIRM], purchase_orders=[_po("PO-001114", "Nice")])
        assert first["stored"] == 1
        assert second["skipped"] == 1
        assert second["stored"] == 0
        assert db.query(SupplierConfirmation).count() == 1
        assert db.query(SupplierBcChange).count() == 2

    def test_queued_mail_matches_four_purchase_orders(self, monkeypatch):
        monkeypatch.setattr(confirm, "bc_client", BoomBC())
        db = _db()
        for number in ("PO-001114", "PO-001130", "PO-001131", "PO-001138"):
            _track(db, number, "Upwardor")
        confirm.ingest_messages(db, [UPWARDOR_QUEUED], purchase_orders=[])
        rows = {row.our_po_number: row for row in db.query(SupplierConfirmation).all()}
        assert rows["PO-001130"].supplier_order_no == "S-ORD116510"
        assert rows["PO-001138"].mail_status == "queued_for_picking"
        assert rows["PO-001138"].expected_receipt_date.isoformat() == "2026-12-08"
        tracked = db.query(OpsTrackedPo).filter_by(po_number="PO-001131").one()
        assert tracked.vendor_order_no == "S-ORD116511"
        assert tracked.source_email_url.endswith("upw-pick")
        dated = db.query(SupplierBcChange).filter_by(field_name="expected_receipt_date").one()
        assert dated.po_number == "PO-001138"
        assert dated.status == "pending"

    def test_approve_date_patches_only_expected_receipt_date(self, monkeypatch):
        calls = []

        class FakeBC:
            def get_purchase_order_by_number(self, number):
                return _po(number, "Elton")

            def update_purchase_order_line(self, po_id, line_id, data):
                calls.append({"po_id": po_id, "line_id": line_id, "data": data})
                return data

            def set_purchase_order_vendor_order_no(self, *args, **kwargs):
                raise AssertionError("Vendor Order No. was written with the date")

        monkeypatch.setattr(confirm, "bc_client", FakeBC())
        db = _db()
        _track(db, "PO-001107", "Elton")
        confirm.ingest_messages(db, [ELTON_CONFIRM], purchase_orders=[_po("PO-001107", "Elton")])
        change = db.query(SupplierBcChange).filter_by(field_name="expected_receipt_date").one()
        payload = confirm.approve_bc_change(db, change.id, user_id=7)
        db.commit()
        assert payload["status"] == "written"
        assert calls == [{
            "po_id": "id-PO-001107",
            "line_id": "line-PO-001107",
            "data": {"expectedReceiptDate": "2026-12-04"},
        }]
        again = confirm.approve_bc_change(db, change.id, user_id=7)
        assert again["status"] == "written"
        assert len(calls) == 1

    def test_approve_vendor_order_no_does_not_touch_lines(self, monkeypatch):
        calls = []

        class FakeBC:
            def set_purchase_order_vendor_order_no(self, po_number, vendor_order_no):
                calls.append((po_number, vendor_order_no))
                return {"number": po_number, "Vendor_Order_No": vendor_order_no}

            def update_purchase_order_line(self, *args, **kwargs):
                raise AssertionError("A line was patched for Vendor Order No.")

            def get_purchase_order_by_number(self, *args, **kwargs):
                raise AssertionError("Lines were loaded for Vendor Order No.")

        monkeypatch.setattr(confirm, "bc_client", FakeBC())
        db = _db()
        _track(db, "PO-001114", "Guardian")
        confirm.ingest_messages(db, [GUARDIAN_CONFIRM], purchase_orders=[_po("PO-001114", "Guardian", None)])
        change = db.query(SupplierBcChange).filter_by(field_name="vendor_order_no").one()
        confirm.approve_bc_change(db, change.id, user_id=3)
        assert calls == [("PO-001114", "G-7781")]
        assert db.query(OpsTrackedPo).one().vendor_order_no == "G-7781"

    def test_reject_does_not_call_business_central(self, monkeypatch):
        monkeypatch.setattr(confirm, "bc_client", BoomBC())
        db = _db()
        _track(db, "PO-001138", "Cardinal")
        confirm.ingest_messages(db, [CARDINAL_CONFIRM], purchase_orders=[_po("PO-001138", "Cardinal")])
        change = db.query(SupplierBcChange).filter_by(field_name="vendor_order_no").one()
        payload = confirm.reject_bc_change(db, change.id, user_id=3)
        assert payload["status"] == "rejected"
        with pytest.raises(ValueError):
            confirm.approve_bc_change(db, change.id, user_id=3)

    def test_ready_for_pickup_flags_freight_after_two_business_days(self, monkeypatch):
        monkeypatch.setattr(confirm, "bc_client", BoomBC())
        db = _db()
        _track(db, "PO-001130", "Nice")
        confirm.ingest_messages(db, [NICE_READY], purchase_orders=[_po("PO-001130", "Nice")])
        tracked = db.query(OpsTrackedPo).one()
        tracked.supplier_status_at = datetime(2026, 11, 20, 15, 0)  # Friday
        db.commit()
        assert confirm.freight_pickup_flags(db, today=datetime(2026, 11, 23).date()) == []
        flags = confirm.freight_pickup_flags(db, today=datetime(2026, 11, 24).date())
        assert [row["po_number"] for row in flags] == ["PO-001130"]
        assert flags[0]["business_days"] == 2
        assert flags[0]["source_email_url"].endswith("nice-ready")
        confirm.mark_freight_booked(db, "PO-001130")
        assert confirm.freight_pickup_flags(db, today=datetime(2026, 11, 24).date()) == []
        confirm.mark_freight_booked(db, "PO-001130")
        assert db.query(OpsActivity).filter_by(event_type="freight_booked").count() == 1

    def test_shipped_mail_clears_the_freight_flag_and_books_freight(self, monkeypatch):
        monkeypatch.setattr(confirm, "bc_client", BoomBC())
        db = _db()
        _track(db, "PO-001138", "Upwardor")
        confirm.ingest_messages(db, [UPWARDOR_QUEUED], purchase_orders=[])
        confirm.ingest_messages(db, [UPWARDOR_SHIPPED], purchase_orders=[])
        tracked = db.query(OpsTrackedPo).filter_by(po_number="PO-001138").one()
        assert tracked.supplier_status == "shipped"
        assert tracked.lifecycle == "shipped"
        assert tracked.freight_booked_at is not None
        assert confirm.freight_pickup_flags(db, today=datetime(2026, 12, 20).date()) == []

    def test_approve_route_is_explicit(self, monkeypatch):
        calls = []

        class FakeBC:
            def get_purchase_order_by_number(self, number):
                return _po(number, "Ultra-Lite")

            def update_purchase_order_line(self, po_id, line_id, data):
                calls.append(data)
                return data

            def set_purchase_order_vendor_order_no(self, *args, **kwargs):
                raise AssertionError("wrong field")

        monkeypatch.setattr(confirm, "bc_client", FakeBC())
        db = _db()
        _track(db, "PO-001131", "Ultra-Lite")
        confirm.ingest_messages(db, [ULTRA_CONFIRM], purchase_orders=[_po("PO-001131", "Ultra-Lite")])
        change = db.query(SupplierBcChange).filter_by(field_name="expected_receipt_date").one()
        app = FastAPI()
        app.include_router(dispatch_router)

        def _override_db():
            yield db

        app.dependency_overrides[get_db] = _override_db
        app.dependency_overrides[get_current_admin] = lambda: type("User", (), {"id": 4, "is_active": True})()
        client = TestClient(app)
        denied = FastAPI()
        denied.include_router(dispatch_router)
        assert TestClient(denied).post(f"/api/admin/ops-dispatch/bc-changes/{change.id}/approve").status_code in (401, 403)
        response = client.post(f"/api/admin/ops-dispatch/bc-changes/{change.id}/approve")
        assert response.status_code == 200
        assert response.json()["status"] == "written"
        assert calls == [{"expectedReceiptDate": "2026-12-10"}]
        summary = client.get("/api/admin/ops-dispatch")
        assert summary.status_code == 200
        waiting = [row["id"] for row in summary.json()["bc_changes"]]
        assert change.id not in waiting
