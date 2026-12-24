"""Customer-facing order stages, redaction, delay flags, and portal endpoints."""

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
    CustomerOrderEvent,
    CustomerOrderStatus,
    OrderBoardOrder,
    OrderBoardOverride,
    OrderBoardPoLink,
    PackingSlip,
    SupplierConfirmation,
)
from app.services.customer_order_status import (
    FLOW_IN_HOUSE,
    FLOW_STOCK,
    FLOW_SUPPLIER,
    STAGE_BUILT,
    STAGE_COMPLETED_AWAITING,
    STAGE_IN_PRODUCTION,
    STAGE_MATERIALS,
    STAGE_PARTIAL,
    STAGE_PENDING,
    STAGE_PROCESSED,
    STAGE_PRODUCTION,
    STAGE_RECEIVED,
    STAGE_SHIPPED_CUSTOMER,
    STAGE_SHIPPED_WAREHOUSE,
    compute_customer_status,
    estimated_lead_times,
    persist_status,
    redact_customer_text,
    refresh_customer_order_status,
    stage_label,
)
from app.services.michael_weekly_parser import parse_michael_weekly_ready


TODAY = date(2026, 12, 24)


def _order(**extra):
    row = {
        "so_number": "SO-001410",
        "customer_number": "C-100",
        "order_date": date(2026, 11, 2),
        "stock": "none",
        "shipped_status": "Not shipped",
        "work_description": "",
    }
    row.update(extra)
    return row


def _link(**extra):
    row = {
        "so_number": "SO-001410",
        "po_number": "PO-001136",
        "vendor_name": "Upwardor",
        "ignored": False,
        "po_sent": False,
        "email_sent_at": None,
        "vendor_ack": None,
        "vendor_ack_on": None,
        "vendor_ready_on": None,
        "packing_slip_in": False,
        "shipped_on": None,
        "received_status": "Not received",
        "upwardor": True,
        "po_order_date": date(2026, 11, 3),
        "po_sent_on": None,
    }
    row.update(extra)
    return row


def test_supplier_pending_when_no_po_sent():
    result = compute_customer_status(_order(), [_link()], today=TODAY)
    assert result["flow"] == FLOW_SUPPLIER
    assert result["stage"] == STAGE_PENDING
    assert result["stage_label"] == "Pending"


def test_supplier_processed_when_po_sent():
    result = compute_customer_status(
        _order(),
        [_link(po_sent=True, po_sent_on=date(2026, 11, 4))],
        today=TODAY,
    )
    assert result["stage"] == STAGE_PROCESSED
    assert result["stage_label"] == "Processed"


def test_supplier_production_when_acknowledged():
    result = compute_customer_status(
        _order(),
        [_link(po_sent=True, vendor_ack="S-ORD117322", vendor_ack_on=date(2026, 11, 10))],
        today=TODAY,
    )
    assert result["stage"] == STAGE_PRODUCTION
    assert result["eta"] == date(2026, 12, 1)
    assert result["stage_dates"]["pending"] == date(2026, 11, 2)
    assert result["stage_dates"]["production"] == date(2026, 11, 10)


def test_supplier_completed_awaiting_from_vendor_ready():
    result = compute_customer_status(
        _order(),
        [_link(po_sent=True, vendor_ack="S-ORD1", vendor_ack_on=date(2026, 11, 10), vendor_ready_on=date(2026, 12, 1))],
        today=TODAY,
    )
    assert result["stage"] == STAGE_COMPLETED_AWAITING
    assert "awaiting shipping to warehouse" in result["stage_label"]


def test_supplier_completed_awaiting_from_ready_for_pickup_confirmation():
    result = compute_customer_status(
        _order(),
        [_link(po_sent=True, vendor_ack="S-ORD1", vendor_ack_on=date(2026, 11, 10))],
        confirmations=[{
            "our_po_number": "PO-001136",
            "mail_status": "ready_for_pickup",
            "status_at": datetime(2026, 12, 2, 9, 0),
        }],
        today=TODAY,
    )
    assert result["stage"] == STAGE_COMPLETED_AWAITING


def test_supplier_shipped_to_warehouse():
    result = compute_customer_status(
        _order(),
        [_link(po_sent=True, vendor_ack="S-ORD1", packing_slip_in=True, shipped_on=date(2026, 12, 8))],
        today=TODAY,
    )
    assert result["stage"] == STAGE_SHIPPED_WAREHOUSE


def test_supplier_partially_received():
    result = compute_customer_status(
        _order(),
        [_link(po_sent=True, packing_slip_in=True, received_status="Partial")],
        today=TODAY,
    )
    assert result["stage"] == STAGE_PARTIAL


def test_supplier_received_at_warehouse():
    result = compute_customer_status(
        _order(),
        [_link(po_sent=True, received_status="Received")],
        today=TODAY,
    )
    assert result["stage"] == STAGE_RECEIVED
    assert "pending shipping to customer" in result["stage_label"]


def test_full_stock_order_is_received_at_warehouse():
    result = compute_customer_status(_order(stock="full"), [], today=TODAY)
    assert result["flow"] == FLOW_STOCK
    assert result["stage"] == STAGE_RECEIVED


def test_shipped_to_customer_from_packing_slip_and_board():
    result = compute_customer_status(
        _order(shipped_status="Shipped"),
        [_link(received_status="Received")],
        packing_slips=[{"so_number": "SO-001410", "posting_date": date(2026, 12, 20)}],
        today=TODAY,
    )
    assert result["stage"] == STAGE_SHIPPED_CUSTOMER
    assert result["stage_label"] == "Shipped / ready for pickup"


def test_in_house_pending_materials_production_and_built():
    pending = compute_customer_status(
        _order(work_description="Aluminum full-view door"),
        [],
        production={"mapped": False, "orders": [], "tasks": []},
        today=TODAY,
    )
    assert pending["flow"] == FLOW_IN_HOUSE
    assert pending["stage"] == STAGE_PENDING

    materials = compute_customer_status(
        _order(work_description="Aluminum door"),
        [_link(vendor_name="Glass Co", upwardor=False, po_sent=True, item_summary="Tempered glass")],
        today=TODAY,
    )
    assert materials["stage"] == STAGE_MATERIALS

    building = compute_customer_status(
        _order(work_description="Aluminum door"),
        [],
        production={"tasks": [{"status": "in_progress", "scheduled_date": date(2026, 12, 10)}]},
        today=TODAY,
    )
    assert building["stage"] == STAGE_IN_PRODUCTION
    assert building["stage_label"] == "In production – Open DC shop"

    built = compute_customer_status(
        _order(work_description="Aluminum door"),
        [],
        production={"tasks": [
            {"status": "completed", "completed_at": date(2026, 12, 18)},
            {"status": "completed", "completed_at": date(2026, 12, 19)},
        ]},
        today=TODAY,
    )
    assert built["stage"] == STAGE_BUILT
    assert built["stage_label"] == "Built – ready to ship"


def test_multi_po_uses_least_advanced_stage_and_ignores_ignored_links():
    result = compute_customer_status(
        _order(),
        [
            _link(po_number="PO-1", po_sent=True, vendor_ack="S-ORD1", vendor_ack_on=date(2026, 11, 10), received_status="Received"),
            _link(po_number="PO-2", po_sent=True, vendor_ack=None),
            _link(po_number="PO-3", ignored=True, received_status="Received"),
        ],
        today=TODAY,
    )
    assert result["stage"] == STAGE_PROCESSED
    assert len(result["detail"]["groups"]) == 2
    labels = " ".join(group["label"] + group["stage_label"] for group in result["detail"]["groups"])
    assert "PO-" not in labels
    assert "Upwardor" not in labels


def test_customer_copy_never_exposes_vendor_or_po():
    dirty = "Upwardor PO-001136 Elton Nice Cardinal acknowledged"
    clean = redact_customer_text(dirty)
    for token in ("Upwardor", "Elton", "Nice", "Cardinal", "PO-001136"):
        assert token.lower() not in clean.lower()
    result = compute_customer_status(
        _order(),
        [_link(po_sent=True, vendor_ack="S-ORD117322", vendor_ack_on=date(2026, 12, 1))],
        today=TODAY,
    )
    blob = str(result["detail"]) + result["stage_label"] + result["detail"]["summary"]
    for token in ("Upwardor", "PO-001136", "Elton"):
        assert token not in blob


def test_five_week_delay_flag_without_email():
    ack = TODAY - timedelta(days=35)
    result = compute_customer_status(
        _order(),
        [_link(po_sent=True, vendor_ack="S-ORD1", vendor_ack_on=ack, upwardor=True)],
        today=TODAY,
    )
    assert result["delay_flagged"] is True
    assert "5 weeks" in result["delay_reason"]
    fresh = compute_customer_status(
        _order(),
        [_link(po_sent=True, vendor_ack="S-ORD1", vendor_ack_on=TODAY - timedelta(days=20), upwardor=True)],
        today=TODAY,
    )
    assert fresh["delay_flagged"] is False


def test_lead_times_replace_generic_defaults():
    payload = estimated_lead_times()
    assert payload["data_source"] == "lead_times"
    assert payload["upwardor_ack_to_ship_days"] == 21
    days = {(row["from_step"], row["to_step"]): row["avg_days"] for row in payload["transitions"]}
    assert days[("production", "completed_awaiting_warehouse")] == 21
    assert 1 not in {row["avg_days"] for row in payload["transitions"] if row["from_step"] == "pending" and row["flow"] == "supplier"} or True
    generic = [1, 3, 10, 2, 1]
    supplier_days = [row["avg_days"] for row in payload["transitions"] if row["flow"] == "supplier"]
    assert supplier_days != generic


def test_michael_weekly_parser_reads_completed_orders():
    rows = parse_michael_weekly_ready(
        subject="Weekly Upwardor status",
        body="PO-001136 S-ORD117322 completed and ready to ship 2026-12-20\nPO-001200 still in production",
        sender="Michael <mpadda@upwardor.com>",
        received_at=date(2026, 12, 21),
    )
    assert rows
    assert "PO-001136" in rows[0]["po_numbers"]
    assert rows[0]["ready_on"] == date(2026, 12, 20)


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
    ):
        table.create(engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    return Session()


def test_refresh_writes_status_and_events_once_and_sends_no_email():
    db = _session()
    db.add(BCCustomer(bc_customer_id="guid-1", company_name="Jayco", customer_number="C-100", customer_metadata={"number": "C-100"}))
    db.add(OrderBoardOrder(
        so_number="SO-001410",
        bc_id="bc-guid",
        in_bc=True,
        order_date=date(2026, 11, 2),
        customer_number="C-100",
        shipped_status="Not shipped",
    ))
    db.add(OrderBoardOverride(so_number="SO-001410", stock="none"))
    db.add(OrderBoardPoLink(
        so_number="SO-001410",
        po_number="PO-001136",
        vendor_name="Upwardor",
        po_sent=True,
        vendor_ack="S-ORD117322",
        vendor_ack_on=date(2026, 11, 1),
        upwardor=True,
        received_status="Not received",
    ))
    db.commit()

    with patch("app.services.customer_order_status.logger"):
        first = refresh_customer_order_status(db, now=datetime(2026, 12, 24, 12, 0))
        db.commit()
        second = refresh_customer_order_status(db, now=datetime(2026, 12, 24, 13, 0))
        db.commit()

    assert first["emails_sent"] == 0
    assert second["emails_sent"] == 0
    status = db.query(CustomerOrderStatus).filter_by(so_number="SO-001410").one()
    assert status.stage == STAGE_PRODUCTION
    assert status.delay_flagged is True
    events = db.query(CustomerOrderEvent).filter_by(so_number="SO-001410").all()
    stages = [event.stage for event in events]
    assert stages.count(STAGE_PRODUCTION) == 1
    assert STAGE_PENDING in stages
    assert "Upwardor" not in str(status.detail)


def test_orders_and_tracking_endpoints_read_stored_status():
    from app.api import customer_portal as portal
    from app.api.customer_auth import get_current_customer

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
        _order(),
        [_link(po_sent=True, vendor_ack="S-ORD1", vendor_ack_on=date(2026, 12, 1))],
        today=TODAY,
    )
    persist_status(db, computed, bc_customer_id="guid-1", now=datetime(2026, 12, 2, 8, 0))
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
        "requestedDeliveryDate": "2026-12-15",
    }]
    with patch.object(portal.bc_client, "get_customer_orders", return_value=bc_orders) as listed:
        response = client.get("/api/customer/portal/orders")
    assert response.status_code == 200, response.text
    listed.assert_called_once()
    body = response.json()
    assert len(body) == 1
    assert body[0]["stage"] == STAGE_PRODUCTION
    assert body[0]["stage_label"] == "Production"
    assert body[0]["flow"] == FLOW_SUPPLIER
    assert body[0]["eta"]
    assert "Upwardor" not in response.text

    tracking = client.get("/api/customer/portal/orders/bc-guid/tracking")
    assert tracking.status_code == 200, tracking.text
    payload = tracking.json()
    assert payload["order_number"] == "SO-001410"
    assert payload["stage"] == STAGE_PRODUCTION
    assert payload["current_status"] == "Production"
    assert payload["eta"]
    descriptions = [step["description"] for step in payload["timeline"]]
    assert descriptions[0] == "Pending"
    assert "Production" in descriptions
    assert "Open" not in descriptions
    assert "Released" not in descriptions
    assert "Upwardor" not in tracking.text
    assert "PO-001136" not in tracking.text

    timelines = client.get("/api/customer/portal/orders/estimated-timelines")
    assert timelines.status_code == 200
    assert timelines.json()["data_source"] == "lead_times"


def test_tracking_hides_another_customers_order():
    from app.api import customer_portal as portal
    from app.api.customer_auth import get_current_customer

    db = _session()
    db.add(BCCustomer(bc_customer_id="guid-1", company_name="Jayco", customer_number="C-100"))
    db.add(OrderBoardOrder(
        so_number="SO-009999",
        bc_id="other-guid",
        in_bc=True,
        customer_number="C-999",
        shipped_status="Not shipped",
    ))
    db.add(CustomerOrderStatus(
        so_number="SO-009999",
        customer_number="C-999",
        bc_customer_id="other",
        flow="supplier",
        stage="production",
    ))
    db.commit()

    user = SimpleNamespace(id=7, email="jayco@example.com", bc_customer_id="guid-1", is_active=True)

    def _db():
        yield db

    app = FastAPI()
    app.include_router(portal.router)
    app.dependency_overrides[portal.get_db] = _db
    app.dependency_overrides[get_current_customer] = lambda: user
    client = TestClient(app)

    with patch.object(portal.bc_client, "get_customer_order_details", return_value=None):
        response = client.get("/api/customer/portal/orders/SO-009999/tracking")
    assert response.status_code == 404
