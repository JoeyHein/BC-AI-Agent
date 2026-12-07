"""Weekly late-order customer drafts.

One email per customer, queued for approval. Business Central is read-only.
Nothing in these tests sends mail.
"""

from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.ops_tracker import get_current_admin, get_db, router as ops_router
from app.db.models import (
    OpsActivity,
    OpsFieldAudit,
    OpsOutboundMessage,
    OpsTrackedOrder,
    OpsTrackedPo,
    SupplierConfirmation,
)
from app.services.ops_tracker_service import Actor, approve_message, reject_message, update_message
from app.services.scheduler_service import SchedulerService
from app.services.staff_permissions import permission_for
from app.services.staff_service_keys_service import ORDERS_READ, route_allowed
from app.services.weekly_late_updates import (
    FROM_EMAIL,
    KIND,
    ReadOnlyBC,
    build_groups,
    run_weekly_late_updates,
    week_start,
)

TODAY = date(2026, 12, 7)  # Monday


def _db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    for model in (
        OpsOutboundMessage,
        OpsActivity,
        OpsFieldAudit,
        OpsTrackedOrder,
        OpsTrackedPo,
        SupplierConfirmation,
    ):
        model.__table__.create(engine)
    return sessionmaker(bind=engine)()


def _line(description, item="PN10", qty=1, shipped=0):
    return {
        "lineType": "Item",
        "lineObjectNumber": item,
        "description": description,
        "quantity": qty,
        "shippedQuantity": shipped,
    }


def _so(number, customer, requested, *, email=None, reference=None, description=None, number_code=None, **extra):
    row = {
        "number": number,
        "customerName": customer,
        "customerNumber": number_code or "",
        "status": "Open",
        "requestedDeliveryDate": requested,
        "salesOrderLines": [_line(description or customer)],
    }
    if email:
        row["email"] = email
    if reference:
        row["externalDocumentNumber"] = reference
    row.update(extra)
    return row


def _review_orders():
    """The shapes called out in the weekly ops review. Amounts stay off the email."""
    return [
        _so(
            "SO-001295", "O'Regan", "2026-11-15",
            email="orders@oregan.example", reference="PO-45921",
            description="16x7 insulated residential door", number_code="OREGAN",
        ),
        _so(
            "SO-001318", "O'Regan", "2026-11-18",
            email="orders@oregan.example", reference="PO-46002",
            description="Commercial frame and panels", number_code="OREGAN",
        ),
        _so("SO-001220", "Bakke", "2026-11-10", email="ap@bakke.example", reference="BAK-88", description="Commercial sectional door", number_code="BAKKE"),
        _so("SO-001240", "Band City", "2026-11-02", email="orders@bandcity.example", reference="BC-100", description="Insulated door", number_code="BAND"),
        _so("SO-001241", "Band City", "2026-11-09", email="orders@bandcity.example", reference="BC-101", description="Operator and rail", number_code="BAND"),
        *[
            _so(
                f"SO-00130{index}", "JW Overhead", "2026-11-01",
                email="office@jwoverhead.example", reference=f"JW-{index}",
                description=f"Door {index}", number_code="JWOH",
            )
            for index in range(1, 8)
        ],
        _so("SO-001400", "Silver Spray", "2026-11-01", description="Silver spray door"),
        _so("SO-001401", "Ken Nagel", "2026-11-03", description="Residential door"),
        _so("SO-001402", "Neu-Build", "2026-11-04", description="Commercial panels"),
        _so("SO-001403", "GNB Manitoba", "2026-11-05", description="Frame kit"),
    ]


def _oregan_tracker():
    return {
        "tracked_pos": [
            {
                "po_number": "PO-000959",
                "vendor_name": "Upwardor",
                "so_numbers": ["SO-001295"],
                "ack_status": "acknowledged",
                "vendor_order_no": "S-ORD100",
            },
            {
                "po_number": "PO-001049",
                "vendor_name": "Upwardor",
                "so_numbers": ["SO-001318"],
                "ack_status": "none",
            },
        ],
        "confirmations": [{
            "our_po_number": "PO-000959",
            "vendor_key": "upwardor",
            "expected_receipt_date": date(2026, 12, 4),
            "our_so_numbers": ["SO-001295"],
        }],
    }


OREGAN_BODY = (
    "Hello O'Regan,\n"
    "\n"
    "These orders are past the date you asked for.\n"
    "\n"
    "SO-001295, your reference PO-45921. 16x7 insulated residential door.\n"
    "You asked for November 15, 2026. Upwardor confirmed December 4, 2026.\n"
    "\n"
    "SO-001318, your reference PO-46002. Commercial frame and panels.\n"
    "You asked for November 18, 2026. We do not have a new date yet.\n"
    "\n"
    "Sorry for the delay. I will write again when a date changes.\n"
    "\n"
    "Joey\n"
    "Open Distribution\n"
)


def test_week_starts_monday():
    assert week_start(date(2026, 12, 7)) == date(2026, 12, 7)
    assert week_start(date(2026, 12, 13)) == date(2026, 12, 7)


def test_review_examples_group_by_customer_and_flag_missing_email():
    groups = build_groups(_review_orders(), today=TODAY, **_oregan_tracker())
    by_name = {group["customer_name"]: group for group in groups}
    assert set(by_name) == {
        "O'Regan", "Bakke", "Band City", "JW Overhead",
        "Silver Spray", "Ken Nagel", "Neu-Build", "GNB Manitoba",
    }
    oregan = by_name["O'Regan"]
    assert oregan["subject"] == "Update on your open orders"
    assert oregan["to_email"] == "orders@oregan.example"
    assert oregan["body_text"] == OREGAN_BODY
    assert [order["so_number"] for order in oregan["orders"]] == ["SO-001295", "SO-001318"]
    assert oregan["orders"][0]["expected_date"] == "2026-12-04"
    assert oregan["orders"][1]["expected_date"] is None
    assert "PO-000959" in oregan["orders"][0]["internal"]
    assert by_name["Band City"]["subject"] == "Update on your open orders"
    assert len(by_name["Band City"]["orders"]) == 2
    assert len(by_name["JW Overhead"]["orders"]) == 7
    assert by_name["Bakke"]["subject"] == "Update on SO-001220"
    missing = [name for name, group in by_name.items() if group["missing_customer_email"]]
    assert missing == ["GNB Manitoba", "Ken Nagel", "Neu-Build", "Silver Spray"]
    for name in missing:
        assert by_name[name]["to_email"] is None
        assert by_name[name]["orders"][0]["missing_order_email"] is True
        assert "We do not have a new date yet." in by_name[name]["body_text"]


def test_past_requested_only_open_unshipped_orders_are_included():
    orders = [
        _so("SO-000001", "Future Co", "2026-12-20", email="a@example.com"),
        _so("SO-000002", "Due Today", TODAY.isoformat(), email="a@example.com"),
        _so("SO-000003", "Shipped Co", "2026-11-01", email="a@example.com", description="Door"),
        _so("SO-000004", "Draft Co", "2026-11-01", email="a@example.com", status="Draft"),
        _so("SO-000005", "Promised Co", None, email="a@example.com", promisedDeliveryDate="2026-11-01"),
        _so("SO-000006", "Freight Co", "2026-11-01", email="a@example.com"),
        _so("SO-000007", "Late Co", "2026-11-01", email="late@example.com", description="Real door"),
    ]
    orders[2]["salesOrderLines"] = [_line("Door", qty=2, shipped=2)]
    orders[5]["salesOrderLines"] = [_line("Freight", item="FREIGHT")]
    groups = build_groups(orders, today=TODAY)
    assert [group["customer_name"] for group in groups] == ["Late Co"]
    assert "Real door" in groups[0]["body_text"]


def test_placeholder_date_is_not_told_to_the_customer_and_a_confirmation_is():
    shared = date(2026, 11, 3)
    tracked_pos = [
        {"po_number": f"PO-00096{index}", "vendor_name": "Upwardor", "expected_date": shared, "so_numbers": []}
        for index in range(3)
    ]
    tracked_pos[0]["so_numbers"] = ["SO-001295"]
    unknown = build_groups(
        [_so("SO-001295", "O'Regan", "2026-11-01", email="orders@oregan.example", number_code="OREGAN")],
        today=TODAY,
        tracked_pos=tracked_pos,
    )
    assert "November 3" not in unknown[0]["body_text"]
    assert "We do not have a new date yet." in unknown[0]["body_text"]

    confirmed = build_groups(
        [_so("SO-001295", "O'Regan", "2026-11-01", email="orders@oregan.example", number_code="OREGAN")],
        today=TODAY,
        tracked_pos=tracked_pos,
        confirmations=[{
            "our_po_number": "PO-000960",
            "vendor_key": "upwardor",
            "expected_receipt_date": date(2026, 12, 4),
            "our_so_numbers": ["SO-001295"],
        }],
    )
    assert "Upwardor confirmed December 4, 2026." in confirmed[0]["body_text"]


def test_partial_supply_date_stays_unknown_for_the_whole_order():
    groups = build_groups(
        [_so("SO-001295", "O'Regan", "2026-11-01", email="orders@oregan.example")],
        today=TODAY,
        tracked_pos=[
            {"po_number": "PO-000959", "vendor_name": "Upwardor", "so_numbers": ["SO-001295"], "ack_status": "acknowledged", "vendor_order_no": "S-1", "expected_date": date(2026, 12, 4)},
            {"po_number": "PO-001049", "vendor_name": "Elton", "so_numbers": ["SO-001295"]},
        ],
    )
    body = groups[0]["body_text"]
    assert "for part of this order" in body
    assert "I cannot give you a date for the whole order" in body
    assert groups[0]["orders"][0]["expected_date"] is None


def test_purchase_order_on_the_sales_order_text_supplies_the_date():
    groups = build_groups(
        [_so("SO-001220", "Bakke", "2026-11-10", email="ap@bakke.example")],
        today=TODAY,
        purchase_orders=[{
            "number": "PO-000970",
            "vendorName": "Elton Manufacturing",
            "status": "Open",
            "externalDocumentNumber": "SO-001220",
            "purchaseOrderLines": [{
                "lineType": "Item",
                "lineObjectNumber": "PN10",
                "description": "For SO-001220",
                "quantity": 1,
                "receivedQuantity": 0,
                "expectedReceiptDate": "2026-12-18",
            }],
        }],
    )
    assert "Elton Manufacturing's expected date is December 18, 2026." in groups[0]["body_text"]


def test_customer_card_email_fills_the_draft_and_still_flags_the_sales_order():
    groups = build_groups(
        [_so("SO-001400", "Silver Spray", "2026-11-01", number_code="SILVER", description="Silver spray door")],
        today=TODAY,
        directory={"SILVER": {"email": "ap@silverspray.example", "contacts": []}},
    )
    assert groups[0]["to_email"] == "ap@silverspray.example"
    assert groups[0]["missing_customer_email"] is False
    assert groups[0]["orders"][0]["missing_order_email"] is True


def test_queue_is_one_draft_per_customer_and_does_not_send(monkeypatch):
    sent = []
    monkeypatch.setattr(
        "app.integrations.email.client.graph_client.send_mail",
        lambda **kwargs: sent.append(kwargs),
    )
    db = _db()
    orders = _review_orders()
    tracker = _oregan_tracker()
    db.add(OpsTrackedPo(
        po_number="PO-000959",
        vendor_name="Upwardor",
        so_numbers_json=["SO-001295"],
        ack_status="acknowledged",
        vendor_order_no="S-ORD100",
    ))
    db.add(OpsTrackedPo(
        po_number="PO-001049",
        vendor_name="Upwardor",
        so_numbers_json=["SO-001318"],
        ack_status="none",
    ))
    db.add(SupplierConfirmation(
        dedupe_key="upw:PO-000959",
        vendor_key="upwardor",
        our_po_number="PO-000959",
        our_so_numbers=["SO-001295"],
        expected_receipt_date=date(2026, 12, 4),
    ))
    db.commit()
    first = run_weekly_late_updates(db, today=TODAY, sales_orders=orders, purchase_orders=[])
    assert first["sent"] == 0
    assert first["bc_writes"] == 0
    assert first["created"] == 8
    assert first["missing_customer_email"] == 4
    assert sent == []
    pending = db.query(OpsOutboundMessage).filter_by(kind=KIND, status="pending").all()
    assert len(pending) == 8
    oregan = next(row for row in pending if (row.context_json or {}).get("customer_name") == "O'Regan")
    assert oregan.body_text == OREGAN_BODY
    assert oregan.context_json["from_email"] == FROM_EMAIL
    assert oregan.context_json["auto_send"] is False
    assert oregan.to_email == "orders@oregan.example"

    again = run_weekly_late_updates(db, today=TODAY, sales_orders=orders, purchase_orders=[])
    assert again["created"] == 0
    assert again["updated"] == 8
    assert db.query(OpsOutboundMessage).filter_by(kind=KIND, status="pending").count() == 8
    assert sent == []


def test_an_edited_draft_is_kept_and_skip_or_send_is_explicit():
    from app.services.ops_tracker_service import OpsTrackerError

    db = _db()
    actor = Actor(user_id=1, email="joey@opendc.ca")
    sent = []
    orders = [_so("SO-001220", "Bakke", "2026-11-10", email="ap@bakke.example", description="Commercial sectional door")]
    run_weekly_late_updates(db, today=TODAY, sales_orders=orders, purchase_orders=[])
    message = db.query(OpsOutboundMessage).one()
    update_message(db, message.id, {"body_text": "Hello Bakke,\n\nCustom note.\n"}, actor)
    db.commit()
    run_weekly_late_updates(db, today=TODAY, sales_orders=orders, purchase_orders=[])
    message = db.query(OpsOutboundMessage).filter_by(id=message.id).one()
    assert message.body_text == "Hello Bakke,\n\nCustom note.\n"
    assert message.status == "pending"

    no_email = OpsOutboundMessage(
        kind=KIND,
        status="pending",
        dedupe_key="weekly-late:2026-12-07:no-email",
        to_email=None,
        subject="Update on SO-001400",
        body_text="Hello Silver Spray,\n",
        so_number="SO-001400",
        context_json={"from_email": FROM_EMAIL, "orders": [{"so_number": "SO-001400"}], "auto_send": False},
    )
    db.add(no_email)
    db.commit()
    with pytest.raises(OpsTrackerError):
        approve_message(db, no_email.id, actor, lambda payload: sent.append(payload))
    assert sent == []
    assert no_email.status == "pending"

    approve_message(db, message.id, actor, lambda payload: sent.append(payload))
    assert message.status == "sent"
    assert len(sent) == 1
    assert sent[0]["to_email"] == "ap@bakke.example"
    assert sent[0]["context"]["from_email"] == FROM_EMAIL
    assert db.query(OpsActivity).filter_by(event_type="weekly_late_sent", so_number="SO-001220").count() == 1

    run_weekly_late_updates(db, today=TODAY, sales_orders=orders, purchase_orders=[])
    assert db.query(OpsOutboundMessage).filter_by(id=message.id).one().status == "sent"

    silver = [_so("SO-001400", "Silver Spray", "2026-11-01", email="ap@silverspray.example")]
    run_weekly_late_updates(db, today=TODAY, sales_orders=silver, purchase_orders=[])
    refreshed = next(
        row for row in db.query(OpsOutboundMessage).filter_by(kind=KIND, status="pending")
        if (row.context_json or {}).get("customer_name") == "Silver Spray"
    )
    assert refreshed.to_email == "ap@silverspray.example"
    reject_message(db, refreshed.id, actor)
    assert refreshed.status == "rejected"
    assert len(sent) == 1
    assert db.query(OpsActivity).filter_by(event_type="weekly_late_skipped", so_number="SO-001400").count() == 1
    run_weekly_late_updates(db, today=TODAY, sales_orders=silver, purchase_orders=[])
    assert refreshed.status == "rejected"


def test_stale_pending_draft_is_withdrawn_when_the_order_is_no_longer_late():
    db = _db()
    orders = [_so("SO-001220", "Bakke", "2026-11-10", email="ap@bakke.example")]
    run_weekly_late_updates(db, today=TODAY, sales_orders=orders, purchase_orders=[])
    run_weekly_late_updates(db, today=TODAY, sales_orders=[], purchase_orders=[])
    row = db.query(OpsOutboundMessage).one()
    assert row.status == "withdrawn"


def test_business_central_stays_read_only():
    class Hostile:
        def __init__(self):
            self.calls = []
            self.writes = []

        def get_open_sales_orders_with_lines(self):
            self.calls.append("get_open_sales_orders_with_lines")
            return [_so("SO-001400", "Silver Spray", "2026-11-01", number_code="SILVER")]

        def get_open_purchase_orders_with_lines(self):
            self.calls.append("get_open_purchase_orders_with_lines")
            return []

        def get_customer_by_number(self, number):
            self.calls.append(f"get_customer_by_number:{number}")
            return {"email": "ap@silverspray.example"}

        def create_sales_order(self, *args, **kwargs):
            self.writes.append("create_sales_order")

        def update_sales_order(self, *args, **kwargs):
            self.writes.append("update_sales_order")

    bc = Hostile()
    with pytest.raises(RuntimeError, match="read-only"):
        ReadOnlyBC(bc).create_sales_order({})
    with pytest.raises(RuntimeError, match="read-only"):
        ReadOnlyBC(bc).update_sales_order("SO-001400", {})

    db = _db()
    result = run_weekly_late_updates(db, today=TODAY, bc=bc)
    assert bc.writes == []
    assert bc.calls == [
        "get_open_sales_orders_with_lines",
        "get_open_purchase_orders_with_lines",
        "get_customer_by_number:SILVER",
    ]
    assert result["sent"] == 0
    assert result["bc_writes"] == 0
    draft = db.query(OpsOutboundMessage).one()
    assert draft.to_email == "ap@silverspray.example"
    assert draft.context_json["orders"][0]["missing_order_email"] is True
    assert draft.status == "pending"


def test_default_sender_uses_joey_when_the_draft_says_so(monkeypatch):
    from app.services.ops_tracker_service import default_sender

    sent = {}

    class Graph:
        app = object()

        def send_mail(self, **kwargs):
            sent["mail"] = kwargs

        def send_reply(self, *args, **kwargs):
            sent["reply"] = args

    import app.integrations.email.client as email_client
    monkeypatch.setattr(email_client, "graph_client", Graph())
    monkeypatch.setattr(
        "app.services.ops_tracker_service.tracker_mailbox",
        lambda: "other@opendc.ca",
    )
    default_sender({
        "to_email": "orders@oregan.example",
        "subject": "Update on your open orders",
        "body_text": "Hello O'Regan,\n",
        "context": {"from_email": FROM_EMAIL, "mailbox": FROM_EMAIL},
    })
    assert sent["mail"]["from_email"] == "joey@opendc.ca"
    assert sent["mail"]["to"] == "orders@oregan.example"
    assert "reply" not in sent


def test_scheduler_is_monday_morning_edmonton_and_does_not_send(monkeypatch):
    monkeypatch.setattr(SchedulerService, "_check_emails_job", lambda self: None)
    monkeypatch.setattr(SchedulerService, "_schedule_kpi_catchup", lambda self: None)
    service = SchedulerService()
    service.start()
    try:
        job = service.scheduler.get_job("weekly_late_updates")
        assert job is not None
        assert "America/Edmonton" in repr(job.trigger)
        fields = {field.name: str(field) for field in job.trigger.fields}
        assert fields["day_of_week"] == "mon"
        assert fields["hour"] == "7"
        assert fields["minute"] == "30"
    finally:
        service.stop()

    db = _db()
    seen = {}

    def _run(session, bc=None, today=None):
        seen["session"] = session
        seen["bc"] = bc
        return {"created": 1, "sent": 0, "bc_writes": 0}

    monkeypatch.setattr("app.services.weekly_late_updates.run_weekly_late_updates", _run)
    monkeypatch.setattr("app.services.scheduler_service.SessionLocal", lambda: db)
    sent = []
    monkeypatch.setattr(
        "app.integrations.email.client.graph_client.send_mail",
        lambda **kwargs: sent.append(kwargs),
    )
    SchedulerService()._weekly_late_updates_job()
    assert seen["session"] is db
    assert seen["bc"] is not None
    assert sent == []


def test_permissions_and_service_key_cannot_send():
    assert permission_for("GET", "/api/ops/weekly-late-updates") == (
        "any", "production.view", "purchase_orders.view", "sales_orders.view",
    )
    assert permission_for("POST", "/api/ops/weekly-late-updates/run") == ("perm", "production.edit")
    granted = {ORDERS_READ}
    assert route_allowed("GET", "/api/ops/weekly-late-updates", b"", granted)[0] is True
    assert route_allowed("POST", "/api/ops/weekly-late-updates/run", b"", granted)[0] is False
    assert route_allowed("POST", "/api/ops/messages/4/approve", b"", granted)[0] is False


def test_api_queues_a_draft_and_approve_is_the_only_send(monkeypatch):
    db = _db()
    sent = []
    app = FastAPI()
    app.include_router(ops_router)

    def _override_db():
        yield db

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_admin] = lambda: type("User", (), {
        "id": 7,
        "email": "joey@opendc.ca",
        "is_active": True,
        "role": "owner",
        "user_type": "INTERNAL",
        "permissions": None,
    })()
    import app.api.ops_tracker as api_mod

    class FakeBC:
        def get_open_sales_orders_with_lines(self):
            return [
                _so("SO-001295", "O'Regan", "2026-11-15", email="orders@oregan.example", reference="PO-45921", description="16x7 insulated residential door", number_code="OREGAN"),
                _so("SO-001400", "Silver Spray", "2026-11-01", description="Silver spray door"),
            ]

        def get_open_purchase_orders_with_lines(self):
            return []

        def get_customer_by_number(self, number):
            return None

    monkeypatch.setattr(api_mod, "bc_client", FakeBC())
    monkeypatch.setattr(api_mod, "default_sender", lambda message: sent.append(message))
    client = TestClient(app)
    drafted = client.post("/api/ops/weekly-late-updates/run")
    assert drafted.status_code == 200, drafted.text
    assert drafted.json()["sent"] == 0
    assert drafted.json()["created"] == 2
    assert sent == []

    listed = client.get("/api/ops/weekly-late-updates")
    assert listed.status_code == 200
    body = listed.json()
    assert body["sends_automatically"] is False
    assert body["from_email"] == "joey@opendc.ca"
    assert body["counts"]["drafts"] == 2
    names = sorted(row["customer_name"] for row in body["missing_contacts"])
    assert names == ["Silver Spray"]
    oregan = next(row for row in body["drafts"] if row["context"]["customer_name"] == "O'Regan")
    approved = client.post(f"/api/ops/messages/{oregan['id']}/approve")
    assert approved.status_code == 200, approved.text
    assert len(sent) == 1
    assert sent[0]["to_email"] == "orders@oregan.example"
    assert sent[0]["context"]["from_email"] == "joey@opendc.ca"

    silver = next(row for row in body["drafts"] if row["context"]["customer_name"] == "Silver Spray")
    refused = client.post(f"/api/ops/messages/{silver['id']}/approve")
    assert refused.status_code == 400
    assert len(sent) == 1
    skipped = client.post(f"/api/ops/messages/{silver['id']}/reject")
    assert skipped.status_code == 200
    assert skipped.json()["status"] == "rejected"
    assert len(sent) == 1
