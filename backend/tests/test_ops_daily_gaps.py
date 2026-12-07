"""Draft POs that were emailed, customer-update recipients, follow-ups, link check.

No live Business Central or Graph calls. Nothing here sends mail.
"""

from datetime import date, datetime

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.ops_dispatch import get_db, router as dispatch_router
from app.config import Settings
from app.db.models import (
    OpsActionItem,
    OpsOutboundMessage,
    OpsTrackedPo,
    SupplierConfirmation,
    SupplierDateChange,
    User,
    UserRole,
)
from app.services.auth_service import AuthService
from app.services.staff_permissions import permission_for
from app.services import supplier_confirmation_service as confirm
from app.services.customer_update_drafts import (
    recipient_for_order,
    sync_past_due_customer_drafts,
)
from app.services.ops_daily_review import (
    build_daily_review,
    email_followup_section,
    email_unlinked_section,
    overdue_receipts,
    unlinked_sales_orders,
    waiting_threads,
)
from app.services.staff_service_keys_service import PURCHASING_READ, route_allowed

TODAY = date(2026, 11, 23)  # Monday


def _db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    for model in (
        SupplierConfirmation, SupplierDateChange,
        OpsOutboundMessage, OpsActionItem, OpsTrackedPo,
    ):
        model.__table__.create(engine)
    return sessionmaker(bind=engine)()


def _so(number, customer, requested, order_date="2026-11-18", item="PN10", qty=2, **extra):
    row = {
        "number": number,
        "customerName": customer,
        "status": "Open",
        "orderDate": order_date,
        "requestedDeliveryDate": requested,
        "salesOrderLines": [{
            "lineType": "Item",
            "lineObjectNumber": item,
            "description": item,
            "quantity": qty,
            "shippedQuantity": 0,
        }],
    }
    row.update(extra)
    return row


def _po(number, vendor, item="PN10", status="Draft", expected="2026-11-01", received=0, **extra):
    row = {
        "number": number,
        "vendorName": vendor,
        "status": status,
        "orderDate": "2026-10-01",
        "purchaseOrderLines": [{
            "lineType": "Item",
            "lineObjectNumber": item,
            "description": item,
            "quantity": 2,
            "receivedQuantity": received,
            "expectedReceiptDate": expected,
        }],
    }
    row.update(extra)
    return row


def test_intake_is_on_and_bc_write_stays_off():
    assert Settings.model_fields["SUPPLIER_CONFIRM_INTAKE_ENABLED"].default is True
    assert Settings.model_fields["SUPPLIER_CONFIRM_BC_WRITE"].default is False


def test_emailed_draft_is_tracked_and_an_unsent_draft_is_not():
    emailed = [
        _po(number, "Janus", sent_at="2026-11-16")
        for number in ("PO-001103", "PO-001104", "PO-001085", "PO-001108", "PO-001114")
    ]
    unsent = _po("PO-009999", "Janus")
    released = _po("PO-001200", "Upwardor", status="Open", orderDate="2026-11-16")
    flagged = {row["po_number"] for row in confirm.po_flags(emailed + [unsent, released], today=TODAY)}
    assert flagged == {
        "PO-001103", "PO-001104", "PO-001085", "PO-001108", "PO-001114", "PO-001200",
    }
    recent = _po("PO-001103", "Janus", sent_at="2026-11-20")
    assert confirm.po_flags([recent], today=TODAY) == []


def test_portal_sent_date_flags_a_draft_and_mail_stores_the_ack(monkeypatch):
    def _boom(*args, **kwargs):
        raise AssertionError("Business Central was written")

    monkeypatch.setattr(confirm.bc_client, "update_purchase_order_line", _boom)
    db = _db()
    db.add(OpsTrackedPo(po_number="PO-001103", sent_at=datetime(2026, 11, 16, 9, 0), status="Draft"))
    db.commit()
    flagged = confirm.flags_for_purchase_orders(db, [_po("PO-001103", "Janus")], today=TODAY)
    assert [row["po_number"] for row in flagged] == ["PO-001103"]
    assert "no supplier confirmation" in flagged[0]["reason"]

    stored = confirm.store_mail_acknowledgement(
        db,
        po_number="PO-001103",
        vendor_name="Janus",
        supplier_order_no="JAN-4491",
        expected_date=date(2026, 12, 4),
        sender_email="orders@janus.example",
        subject="PO-001103 confirmation",
        source_email_id="msg-1",
    )
    db.commit()
    assert stored
    row = db.query(SupplierConfirmation).one()
    assert row.supplier_order_no == "JAN-4491"
    assert row.expected_receipt_date == date(2026, 12, 4)
    assert row.our_po_number == "PO-001103"
    tracked = db.query(OpsTrackedPo).one()
    assert tracked.vendor_order_no == "JAN-4491"
    assert tracked.expected_date == date(2026, 12, 4)
    assert tracked.ack_status == "acknowledged"
    cleared = confirm.flags_for_purchase_orders(db, [_po("PO-001103", "Janus")], today=TODAY)
    assert cleared == []


def test_past_due_draft_gets_a_recipient_and_is_not_sent(monkeypatch):
    sent = []
    monkeypatch.setattr(confirm.graph_client, "send_mail", lambda *a, **k: sent.append(1))
    db = _db()
    confirm.ensure_oregan_seed(db)
    db.commit()
    assert db.query(OpsOutboundMessage).one().to_email is None

    orders = [
        _so(
            "SO-001295", "O'Regan", "2026-11-01",
            customerNumber="OREGAN",
            sellToContact={"name": "Pat", "email": "buyer@oregan.example"},
        ),
        _so("SO-001300", "No Mail Co", "2026-11-01", customerNumber="NOMAIL"),
    ]
    directory = {"NOMAIL": {"email": "desk@nomail.example", "contacts": []}}
    result = sync_past_due_customer_drafts(db, orders, today=TODAY, directory=directory)
    db.commit()
    assert sent == []
    assert result["created"] == 1
    assert result["recipients_filled"] >= 1
    drafts = {row.so_number: row for row in db.query(OpsOutboundMessage).all()}
    assert drafts["SO-001295"].status == "pending"
    assert drafts["SO-001295"].to_email == "buyer@oregan.example"
    assert drafts["SO-001295"].context_json["auto_send"] is False
    assert drafts["SO-001300"].to_email == "desk@nomail.example"
    assert drafts["SO-001300"].status == "pending"
    again = sync_past_due_customer_drafts(db, orders, today=TODAY, directory=directory)
    db.commit()
    assert again["created"] == 0
    assert db.query(OpsOutboundMessage).count() == 2


def test_contact_email_beats_the_customer_card():
    order = {"customerNumber": "OREGAN", "sellToContact": {"email": "pat@site.example"}}
    directory = {"OREGAN": {"email": "office@oregan.example", "contacts": []}}
    assert recipient_for_order(order, directory) == "pat@site.example"
    assert recipient_for_order({"customerNumber": "OREGAN"}, directory) == "office@oregan.example"


def test_threads_and_overdue_receipts_wait_a_business_day():
    mailbox = "joey@opendc.ca"
    inbox = [
        {
            "id": "unique",
            "conversationId": "unique",
            "receivedDateTime": "2026-11-18T15:00:00",
            "from": {"emailAddress": {"address": "pat@uniquedoor.example", "name": "Unique Door"}},
            "subject": "ETA on our order",
        },
        {
            "id": "elton",
            "conversationId": "elton",
            "receivedDateTime": "2026-11-18T16:00:00",
            "from": {"emailAddress": {"address": "dispatch@eltonmfg.com", "name": "Elton"}},
            "subject": "When will you pick up the ready orders?",
        },
        {
            "id": "fresh",
            "conversationId": "fresh",
            "receivedDateTime": "2026-11-20T16:00:00",
            "from": {"emailAddress": {"address": "pat@uniquedoor.example", "name": "Unique Door"}},
            "subject": "One more thing",
        },
    ]
    sent = [{
        "id": "reply-elton",
        "conversationId": "elton-old",
        "sentDateTime": "2026-11-19T12:00:00",
        "from": {"emailAddress": {"address": mailbox}},
        "subject": "Re: old",
    }]
    threads = waiting_threads(inbox, sent, today=TODAY, mailbox=mailbox)
    by_id = {row["message_id"]: row for row in threads}
    assert set(by_id) == {"unique", "elton"}
    assert by_id["unique"]["side"] == "customer"
    assert by_id["elton"]["side"] == "supplier"
    assert by_id["unique"]["business_days"] > 1

    promised = _po("PO-001031", "Janus", status="Draft", expected="2026-11-10", sent_at="2026-11-01")
    received = _po("PO-001032", "Janus", status="Open", expected="2026-11-10", received=1)
    rows = overdue_receipts([promised, received], today=TODAY)
    assert [row["po_number"] for row in rows] == ["PO-001031"]
    html = email_followup_section({"threads": threads, "overdue_receipts": rows})
    assert "Unique Door" in html
    assert "PO-001031" in html


def test_unlinked_order_suggests_the_matching_po_and_skips_a_real_link():
    babe = _so("SO-001336", "Babe Builders", "2026-12-01", order_date="2026-11-18", item="JAN-DOOR")
    linked = _so("SO-001337", "Other Builder", "2026-12-01", order_date="2026-11-18", item="JAN-DOOR")
    fresh = _so("SO-001338", "Fresh Co", "2026-12-01", order_date="2026-11-23", item="JAN-DOOR")
    covered = _so("SO-001339", "Stock Co", "2026-12-01", order_date="2026-11-18", item="STOCK-1")
    janus = _po("PO-001031", "Janus", item="JAN-DOOR", status="Draft")
    named = _po("PO-001040", "Janus", item="JAN-DOOR", yourReference="SO-001337")
    on_hand = {"JAN-DOOR": 0, "STOCK-1": 5}
    rows = unlinked_sales_orders(
        [babe, linked, fresh, covered],
        [janus, named],
        today=TODAY,
        on_hand=on_hand,
        stock_checked=True,
    )
    assert [row["so_number"] for row in rows] == ["SO-001336"]
    assert rows[0]["suggested_po"] == "PO-001031"
    assert rows[0]["suggested_vendor"] == "Janus"
    assert "Babe Builders" in rows[0]["customer"]
    html = email_unlinked_section({"unlinked_orders": rows})
    assert "SO-001336" in html
    assert "PO-001031" in html


def test_review_payload_does_not_send(monkeypatch):
    monkeypatch.setattr(confirm.graph_client, "send_mail", lambda *a, **k: (_ for _ in ()).throw(AssertionError("sent")))
    review = build_daily_review(
        None,
        [_so("SO-001336", "Babe Builders", "2026-11-01", item="JAN-DOOR")],
        [_po("PO-001031", "Janus", item="JAN-DOOR", sent_at="2026-11-01", expected="2026-11-10")],
        today=TODAY,
        on_hand={"JAN-DOOR": 0},
        stock_checked=True,
        read_mail=False,
    )
    assert review["unlinked_orders"][0]["so_number"] == "SO-001336"
    assert review["overdue_receipts"][0]["po_number"] == "PO-001031"


def test_staff_posts_to_ops_dispatch_stay_admin_only(monkeypatch):
    """Purchasing can read Planning Flags. They cannot send a slip or write BC."""
    posts = (
        ("post", "/api/admin/ops-dispatch/supplier-confirmations/run?write_bc=true", None),
        ("post", "/api/admin/ops-dispatch/supplier-confirmations/ingest", {"messages": [], "write_bc": True}),
        ("post", "/api/admin/ops-dispatch/packing-slips/run?auto_send=true", None),
        ("post", "/api/admin/ops-dispatch/packing-slips/1/approve", {"to_email": "buyer@example.com"}),
        ("post", "/api/admin/ops-dispatch/packing-slips/1/reject", None),
        ("patch", "/api/admin/ops-dispatch/packing-slips/1", {"to_email": "buyer@example.com"}),
    )
    for method, path, _body in posts:
        assert permission_for(method.upper(), path.split("?", 1)[0]) == ("perm", "users.manage")
    assert permission_for("GET", "/api/admin/ops-dispatch") == (
        "any", "production.view", "purchase_orders.view", "sales_orders.view",
    )

    def _ran(*args, **kwargs):
        raise AssertionError("ops-dispatch write ran without users.manage")

    import app.api.ops_dispatch as dispatch_api
    monkeypatch.setattr(dispatch_api, "process_inbox", _ran)
    monkeypatch.setattr(dispatch_api, "ingest_messages", _ran)
    monkeypatch.setattr(dispatch_api, "process_recent", _ran)
    monkeypatch.setattr(dispatch_api, "approve_slip", _ran)
    monkeypatch.setattr(dispatch_api, "reject_slip", _ran)
    monkeypatch.setattr(dispatch_api, "update_recipient", _ran)
    monkeypatch.setattr(dispatch_api, "list_slips", lambda db: [])
    monkeypatch.setattr(dispatch_api, "dispatch_summary", lambda db: {"flags_enabled": {}})

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    User.__table__.create(engine)
    for model in (SupplierConfirmation, OpsOutboundMessage, OpsActionItem):
        model.__table__.create(engine)
    db = sessionmaker(bind=engine)()
    buyer = User(
        email="buyer@opendc.ca",
        password_hash="x",
        name="Buyer",
        role=UserRole.PURCHASING,
        is_active=True,
        user_type="INTERNAL",
        permissions={
            "production.edit": True,
            "purchase_orders.edit": True,
            "purchase_orders.send": True,
            "users.manage": False,
        },
    )
    db.add(buyer)
    db.commit()
    token = AuthService.create_access_token({"sub": str(buyer.id), "user_type": "INTERNAL"})
    app = FastAPI()
    app.include_router(dispatch_router)

    def _override_db():
        yield db

    app.dependency_overrides[get_db] = _override_db
    client = TestClient(app)
    headers = {"Authorization": f"Bearer {token}"}

    listed = client.get("/api/admin/ops-dispatch", headers=headers)
    assert listed.status_code == 200, listed.text

    for method, path, body in posts:
        response = getattr(client, method)(path, headers=headers, json=body)
        assert response.status_code == 403, (method, path, response.text)
        assert response.json()["detail"] == "Admin access required"


def test_purchasing_service_key_can_read_the_review_routes():
    granted = {PURCHASING_READ}
    assert route_allowed("GET", "/api/ops/tracker", b"", granted)[0] is True
    assert route_allowed("GET", "/api/ops/messages", b"", granted)[0] is True
    assert route_allowed("GET", "/api/ops/weekly-summary", b"", granted)[0] is True
    assert route_allowed("GET", "/api/admin/ops-dispatch", b"", granted)[0] is True
    assert route_allowed("POST", "/api/ops/messages/4/approve", b"", granted)[0] is False
    assert route_allowed("POST", "/api/ops/sync", b"", granted)[0] is False
    assert route_allowed("POST", "/api/admin/ops-dispatch/supplier-confirmations/run", b"", granted)[0] is False
