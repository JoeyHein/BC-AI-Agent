"""Delay-only customer alerts: drafts, approval gate, and no routine mail."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.models import (
    BCCustomer,
    CustomerDelayAlert,
    CustomerOrderEvent,
    CustomerOrderStatus,
    OrderBoardOrder,
    OrderBoardOverride,
    OrderBoardPoLink,
    PackingSlip,
    SupplierConfirmation,
)
from app.services.customer_order_status import persist_status, refresh_customer_order_status
from app.services.delay_alert_service import (
    JW_OVERHEAD_EMAIL,
    ROUTINE_STAGE_CHANGE_EMAILS_ENABLED,
    approve_and_send,
    detect_delay,
    dismiss_alert,
    rewrite_customer_email,
    snooze_alert,
    sync_delay_alerts,
)


TODAY = date(2026, 12, 27)


def _session():
    engine = create_engine(
        "sqlite://",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    for table in (
        BCCustomer.__table__,
        OrderBoardOrder.__table__,
        OrderBoardOverride.__table__,
        OrderBoardPoLink.__table__,
        SupplierConfirmation.__table__,
        PackingSlip.__table__,
        CustomerOrderStatus.__table__,
        CustomerOrderEvent.__table__,
        CustomerDelayAlert.__table__,
    ):
        table.create(engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    return Session()


def _seed(
    db,
    *,
    so="SO-001410",
    customer_name="Jayco",
    customer_number="C-100",
    email="jayco@example.com",
    ack_on=None,
    po_sent_on=None,
    days_ago=36,
    upwardor=True,
    ignored=False,
    packing_slip_in=False,
    received_status="Not received",
    shipped_status="Not shipped",
    in_bc=True,
    po="PO-001136",
    ack="S-ORD117322",
):
    start = TODAY - timedelta(days=days_ago)
    db.add(BCCustomer(
        bc_customer_id=f"guid-{so}",
        company_name=customer_name,
        customer_number=customer_number,
        email=email,
        customer_metadata={"number": customer_number},
    ))
    db.add(OrderBoardOrder(
        so_number=so,
        bc_id=f"bc-{so}",
        in_bc=in_bc,
        order_date=start,
        customer_name=customer_name,
        customer_number=customer_number,
        shipped_status=shipped_status,
    ))
    db.add(OrderBoardOverride(so_number=so, stock="none"))
    db.add(OrderBoardPoLink(
        so_number=so,
        po_number=po,
        vendor_name="Upwardor" if upwardor else "Elton",
        po_sent=True,
        po_sent_on=po_sent_on or start,
        po_order_date=start,
        vendor_ack=ack if upwardor else None,
        vendor_ack_on=ack_on if ack_on is not None else (start if upwardor else None),
        upwardor=upwardor,
        ignored=ignored,
        packing_slip_in=packing_slip_in,
        received_status=received_status,
    ))
    db.commit()


def test_routine_stage_change_emails_stay_disabled():
    assert ROUTINE_STAGE_CHANGE_EMAILS_ENABLED is False


def test_thirty_four_day_order_creates_no_alert():
    db = _session()
    _seed(db, days_ago=34)
    with patch("app.services.notification_service.notification_service.send_email") as send:
        summary = sync_delay_alerts(db, today=TODAY)
        db.commit()
    assert summary["created"] == 0
    assert summary["emails_sent"] == 0
    assert db.query(CustomerDelayAlert).count() == 0
    send.assert_not_called()


def test_thirty_five_and_thirty_six_day_unshipped_creates_pending_draft_never_sends():
    db = _session()
    _seed(db, so="SO-001435", days_ago=35, customer_number="C-135")
    _seed(db, so="SO-001436", days_ago=36, customer_number="C-136", po="PO-001200")
    with patch("app.services.notification_service.notification_service.send_email") as send:
        first = sync_delay_alerts(db, today=TODAY)
        db.commit()
        second = sync_delay_alerts(db, today=TODAY)
        db.commit()
    assert first["created"] == 2
    assert first["emails_sent"] == 0
    assert second["created"] == 0
    send.assert_not_called()
    rows = {row.so_number: row for row in db.query(CustomerDelayAlert).all()}
    assert set(rows) == {"SO-001435", "SO-001436"}
    assert rows["SO-001435"].status == "pending"
    assert rows["SO-001435"].days_waiting == 35
    assert rows["SO-001435"].days_past_threshold == 0
    assert rows["SO-001436"].days_past_threshold == 1
    assert "cost" not in rows["SO-001436"].body.lower()
    assert "margin" not in rows["SO-001436"].body.lower()
    assert "brian" not in rows["SO-001436"].body.lower()
    assert rows["SO-001436"].po_number == "PO-001200"
    assert rows["SO-001436"].upwardor_ack == "S-ORD117322"


def test_shipped_received_ignored_and_canceled_orders_create_no_alert():
    db = _session()
    _seed(db, so="SO-SHIP", days_ago=40, packing_slip_in=True, customer_number="C-1")
    _seed(db, so="SO-RECV", days_ago=40, received_status="Received", customer_number="C-2", po="PO-2")
    _seed(db, so="SO-IGN", days_ago=40, ignored=True, customer_number="C-3", po="PO-3")
    _seed(db, so="SO-CANC", days_ago=40, in_bc=False, customer_number="C-4", po="PO-4")
    _seed(db, so="SO-DONE", days_ago=40, shipped_status="Shipped", customer_number="C-5", po="PO-5")
    summary = sync_delay_alerts(db, today=TODAY)
    db.commit()
    assert summary["created"] == 0
    assert db.query(CustomerDelayAlert).count() == 0


def test_dedup_dismiss_snooze_and_sent_do_not_recreate():
    db = _session()
    _seed(db, days_ago=40)
    sync_delay_alerts(db, today=TODAY)
    db.commit()
    row = db.query(CustomerDelayAlert).one()
    dismiss_alert(db, row.id)
    db.commit()
    again = sync_delay_alerts(db, today=TODAY)
    db.commit()
    assert again["created"] == 0
    assert db.query(CustomerDelayAlert).count() == 1
    assert db.query(CustomerDelayAlert).one().status == "dismissed"

    row = db.query(CustomerDelayAlert).one()
    row.status = "pending"
    db.commit()
    snooze_alert(db, row.id, days=7, today=TODAY)
    db.commit()
    snoozed = sync_delay_alerts(db, today=TODAY)
    db.commit()
    assert snoozed["created"] == 0
    assert db.query(CustomerDelayAlert).one().status == "snoozed"

    later = sync_delay_alerts(db, today=TODAY + timedelta(days=8))
    db.commit()
    assert later["created"] == 0
    assert later["reopened"] == 1
    assert db.query(CustomerDelayAlert).one().status == "pending"

    row = db.query(CustomerDelayAlert).one()
    sent = []
    approve_and_send(db, row.id, sender=lambda payload: sent.append(payload))
    db.commit()
    assert len(sent) == 1
    assert sent[0]["cc"] is None
    after_send = sync_delay_alerts(db, today=TODAY + timedelta(days=9))
    db.commit()
    assert after_send["created"] == 0
    assert db.query(CustomerDelayAlert).one().status == "sent"


def test_jw_overhead_never_uses_blocked_email():
    assert rewrite_customer_email("jobnw66@gmail.com", "JW Overhead Door Service") == JW_OVERHEAD_EMAIL
    db = _session()
    _seed(
        db,
        customer_name="JW Overhead Door Service",
        email="jobnw66@gmail.com",
        days_ago=40,
    )
    sync_delay_alerts(db, today=TODAY)
    db.commit()
    row = db.query(CustomerDelayAlert).one()
    assert row.customer_email == JW_OVERHEAD_EMAIL
    assert row.customer_email != "jobnw66@gmail.com"


def test_refresh_stage_changes_send_zero_emails():
    db = _session()
    _seed(db, days_ago=20)
    with patch("app.services.notification_service.notification_service.send_email") as send:
        first = refresh_customer_order_status(db, now=datetime(2026, 12, 10, 12, 0))
        db.commit()
        link = db.query(OrderBoardPoLink).one()
        link.vendor_ack = "S-ORD1"
        link.vendor_ack_on = date(2026, 12, 11)
        db.commit()
        second = refresh_customer_order_status(db, now=datetime(2026, 12, 12, 12, 0))
        db.commit()
        link.packing_slip_in = True
        link.shipped_on = date(2026, 12, 13)
        db.commit()
        third = refresh_customer_order_status(db, now=datetime(2026, 12, 14, 12, 0))
        db.commit()
    assert first["emails_sent"] == 0
    assert second["emails_sent"] == 0
    assert third["emails_sent"] == 0
    assert first.get("routine_stage_emails", 0) == 0
    send.assert_not_called()
    assert db.query(CustomerDelayAlert).count() == 0


def test_detect_delay_uses_ack_or_po_date():
    order = {
        "so_number": "SO-001410",
        "customer_name": "Jayco",
        "shipped_status": "Not shipped",
        "in_bc": True,
    }
    fresh = detect_delay(
        order,
        [{
            "upwardor": True,
            "ignored": False,
            "vendor_ack_on": TODAY - timedelta(days=34),
            "received_status": "Not received",
            "packing_slip_in": False,
        }],
        today=TODAY,
    )
    assert fresh is None
    late = detect_delay(
        order,
        [{
            "upwardor": True,
            "ignored": False,
            "po_sent_on": TODAY - timedelta(days=36),
            "po_number": "PO-001136",
            "received_status": "Not received",
            "packing_slip_in": False,
        }],
        today=TODAY,
        stage="processed",
    )
    assert late["days_waiting"] == 36
    assert late["po_number"] == "PO-001136"


def _client(db):
    from app.api import delay_alerts as api

    user = SimpleNamespace(id=1, email="joey@opendc.ca", is_active=True)

    def _db():
        yield db

    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[api.get_db] = _db
    app.dependency_overrides[api.get_current_admin] = lambda: user
    return TestClient(app)


def test_admin_queue_approve_dismiss_snooze_and_unconfigured_mail():
    db = _session()
    _seed(db, so="SO-00A", days_ago=40, customer_number="C-A", po="PO-A")
    _seed(db, so="SO-00B", days_ago=41, customer_number="C-B", po="PO-B")
    _seed(db, so="SO-00C", days_ago=42, customer_number="C-C", po="PO-C")
    client = _client(db)

    listed = client.get("/api/admin/delay-alerts")
    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert body["auto_send"] is False
    assert body["pending_count"] == 3
    assert body["routine_stage_change_emails"] is False
    first = body["alerts"][0]
    assert first["so_number"]
    assert first["customer_email"]
    assert "subject" in first and "body" in first

    patched = client.patch(
        f"/api/admin/delay-alerts/{first['id']}",
        json={"subject": "Update on your order", "body": first["body"]},
    )
    assert patched.status_code == 200

    with patch("app.services.delay_alert_service.mail_configuration", return_value={
        "configured": False,
        "sender": None,
        "reason": "Mail is not configured. The draft was not sent.",
    }):
        approve = client.post(f"/api/admin/delay-alerts/{first['id']}/approve")
    assert approve.status_code == 200, approve.text
    assert approve.json()["sent"] is False
    assert approve.json()["mail_configured"] is False
    still = db.query(CustomerDelayAlert).filter_by(id=first["id"]).one()
    assert still.status == "pending"

    other = [row for row in body["alerts"] if row["id"] != first["id"]]
    dismissed = client.post(f"/api/admin/delay-alerts/{other[0]['id']}/dismiss")
    assert dismissed.status_code == 200
    assert dismissed.json()["status"] == "dismissed"

    snoozed = client.post(f"/api/admin/delay-alerts/{other[1]['id']}/snooze", json={"days": 7})
    assert snoozed.status_code == 200
    assert snoozed.json()["status"] == "snoozed"

    pending = client.get("/api/admin/delay-alerts").json()
    assert pending["pending_count"] == 1

    scan = client.post("/api/admin/delay-alerts/scan")
    assert scan.status_code == 200
    assert scan.json()["emails_sent"] == 0
    assert scan.json()["created"] == 0


def test_approve_sends_only_on_explicit_click():
    db = _session()
    _seed(db, days_ago=40)
    client = _client(db)
    listed = client.get("/api/admin/delay-alerts").json()
    alert_id = listed["alerts"][0]["id"]
    sent = []

    def fake_send(payload):
        sent.append(payload)

    with patch("app.services.delay_alert_service.mail_configuration", return_value={
        "configured": True,
        "sender": "graph",
        "reason": None,
    }), patch("app.services.delay_alert_service.default_sender", side_effect=fake_send):
        scan = client.post("/api/admin/delay-alerts/scan")
        assert scan.json()["emails_sent"] == 0
        assert sent == []
        approve = client.post(f"/api/admin/delay-alerts/{alert_id}/approve")
    assert approve.status_code == 200, approve.text
    assert approve.json()["sent"] is True
    assert len(sent) == 1
    assert sent[0]["cc"] is None
    assert sent[0]["to_email"] == "jayco@example.com"
    marked = client.post(f"/api/admin/delay-alerts/{alert_id}/mark-sent")
    assert marked.status_code == 200


def test_customer_orders_payload_hides_delay_flags():
    from app.api import customer_portal as portal
    from app.api.customer_auth import get_current_customer
    from app.services.customer_order_status import compute_customer_status

    db = _session()
    db.add(BCCustomer(bc_customer_id="guid-1", company_name="Jayco", customer_number="C-100"))
    db.add(OrderBoardOrder(
        so_number="SO-001410",
        bc_id="bc-guid",
        in_bc=True,
        order_date=date(2026, 11, 2),
        customer_number="C-100",
        shipped_status="Not shipped",
    ))
    computed = compute_customer_status(
        {
            "so_number": "SO-001410",
            "customer_number": "C-100",
            "order_date": date(2026, 11, 2),
            "stock": "none",
            "shipped_status": "Not shipped",
        },
        [{
            "so_number": "SO-001410",
            "po_number": "PO-001136",
            "vendor_name": "Upwardor",
            "ignored": False,
            "po_sent": True,
            "vendor_ack": "S-ORD1",
            "vendor_ack_on": TODAY - timedelta(days=40),
            "packing_slip_in": False,
            "received_status": "Not received",
            "upwardor": True,
        }],
        today=TODAY,
    )
    persist_status(db, computed, bc_customer_id="guid-1", now=datetime(2026, 12, 27, 8, 0))
    db.commit()

    user = SimpleNamespace(id=7, email="jayco@example.com", bc_customer_id="guid-1", is_active=True)

    def _db():
        yield db

    app = FastAPI()
    app.include_router(portal.router)
    app.dependency_overrides[portal.get_db] = _db
    app.dependency_overrides[get_current_customer] = lambda: user
    client = TestClient(app)
    bc_orders = [{
        "id": "bc-guid",
        "number": "SO-001410",
        "status": "Open",
        "totalAmountIncludingTax": 1200,
        "currencyCode": "CAD",
        "orderDate": "2026-11-02",
    }]
    with patch.object(portal.bc_client, "get_customer_orders", return_value=bc_orders):
        response = client.get("/api/customer/portal/orders")
    assert response.status_code == 200, response.text
    payload = response.json()[0]
    assert "delay_flagged" not in payload
    assert "delay_reason" not in payload
    assert "Upwardor" not in response.text
    assert payload["stage_label"]
