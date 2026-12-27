"""Customer portal CX upgrades: documents, reorder, operator fit, defaults, install hand-off."""
from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.customer_auth import get_current_customer
from app.api import customer_cx
from app.api.admin_customers import get_current_admin
from app.db.models import (
    BCCustomer,
    CustomerProfile,
    CustomerQuoteHistory,
    InstallHandoff,
    Invoice,
    InvoiceStatus,
    OrderStatus,
    PackingSlip,
    SalesOrder,
    SalesOrderLineItem,
    SavedQuoteConfig,
    User,
)
from app.services.customer_account_defaults import (
    apply_defaults_to_door,
    get_customer_defaults,
    save_customer_defaults,
)
from app.services.customer_order_documents import download_order_document, list_order_documents
from app.services.customer_reorder import duplicate_history_quote, reorder_from_order
from app.services.install_handoff_service import create_handoff, list_admin_handoffs
from app.services.operator_sizing import fit_operators_for_door, operator_fits_door
from app.services.operator_service import _load_catalog


def _session():
    engine = create_engine(
        "sqlite://",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    for table in (
        User.__table__,
        BCCustomer.__table__,
        SavedQuoteConfig.__table__,
        SalesOrder.__table__,
        SalesOrderLineItem.__table__,
        Invoice.__table__,
        PackingSlip.__table__,
        CustomerQuoteHistory.__table__,
        CustomerProfile.__table__,
        InstallHandoff.__table__,
    ):
        table.create(engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    return Session()


def _user(**extra):
    data = dict(
        id=7,
        email="dealer@example.com",
        name="Jayco",
        phone="403-555-0100",
        bc_customer_id="guid-1",
        is_active=True,
        user_type="CUSTOMER",
    )
    data.update(extra)
    return SimpleNamespace(**data)


def _seed(db, *, other=False):
    db.add(BCCustomer(bc_customer_id="guid-1", company_name="Jayco", customer_number="C-100"))
    db.add(User(
        id=7,
        email="dealer@example.com",
        password_hash="x",
        name="Jayco",
        user_type="CUSTOMER",
        bc_customer_id="guid-1",
        is_active=True,
    ))
    db.add(SalesOrder(
        id=1,
        bc_id="order-guid-1",
        bc_order_id="order-guid-1",
        bc_order_number="SO-001410",
        bc_quote_number="SQ-1001",
        bc_customer_id="guid-1",
        customer_id="guid-1",
        customer_number="C-100",
        customer_name="Jayco",
        status=OrderStatus.CONFIRMED,
        total_amount=4200,
        currency="CAD",
        order_date=datetime(2026, 12, 1),
        external_document_number="PO 4471",
    ))
    db.add(SalesOrderLineItem(
        sales_order_id=1,
        bc_line_no=10000,
        item_no="PN-100",
        description="KANATA 192 x 84 White",
        quantity=1,
        unit_price=4200,
        line_amount=4200,
        line_type="Item",
    ))
    db.add(CustomerQuoteHistory(
        bc_quote_id="quote-guid-1",
        number="SQ-1001",
        bc_customer_id="guid-1",
        customer_number="C-100",
        document_date=date(2026, 11, 20),
        status="converted",
        total=4200,
        converted_so="SO-001410",
        source="portal",
        lines_json=[{"description": "KANATA 192 x 84 White", "quantity": 1, "line_total": 4200}],
    ))
    db.add(SavedQuoteConfig(
        id=11,
        user_id=7,
        name="Smith garage",
        config_data={
            "doors": [{
                "door_uid": "old-uid",
                "doorType": "residential",
                "doorSeries": "KANATA",
                "doorWidth": 192,
                "doorHeight": 84,
                "trackMount": "angle",
                "astragalSize": "3",
            }],
            "poNumber": "PO 4471",
            "deliveryType": "delivery",
        },
        bc_quote_id="quote-guid-1",
        bc_quote_number="SQ-1001",
        is_submitted=True,
    ))
    db.add(PackingSlip(
        shipment_number="SH-100",
        so_number="SO-001410",
        customer_name="Jayco",
        customer_po="PO 4471",
        posting_date=date(2026, 12, 10),
        status="draft",
        line_count=1,
    ))
    db.add(Invoice(
        sales_order_id=1,
        bc_invoice_id="inv-guid-1",
        invoice_number="SI-100",
        status=InvoiceStatus.POSTED,
        total_amount=4200,
        posted_at=datetime(2026, 12, 12),
    ))
    if other:
        db.add(BCCustomer(bc_customer_id="guid-2", company_name="Other", customer_number="C-200"))
        db.add(SalesOrder(
            id=2,
            bc_id="order-guid-2",
            bc_order_id="order-guid-2",
            bc_order_number="SO-009999",
            bc_customer_id="guid-2",
            customer_number="C-200",
            customer_name="Other",
            status=OrderStatus.CONFIRMED,
        ))
    db.commit()


def _client(db, user=None, admin=False):
    app = FastAPI()
    app.include_router(customer_cx.router)
    app.include_router(customer_cx.admin_router)

    def _db():
        yield db

    app.dependency_overrides[customer_cx.get_db] = _db
    if admin:
        app.dependency_overrides[get_current_admin] = lambda: SimpleNamespace(id=1, email="joey@opendc.ca")
    else:
        app.dependency_overrides[get_current_customer] = lambda: user or _user()
    return TestClient(app)


def test_documents_list_scopes_to_owner_and_hides_internal_fields():
    db = _session()
    _seed(db, other=True)
    with patch("app.services.customer_order_lookup.bc_client") as bc:
        bc.get_customer_order_details.side_effect = Exception("offline")
        payload = list_order_documents(db, _user(), "SO-001410")
    types = [row["type"] for row in payload["documents"]]
    assert types == ["quote", "acknowledgement", "packing_slip", "invoice"]
    blob = str(payload).lower()
    assert "unit cost" not in blob
    assert "margin" not in blob
    assert "upwardor" not in blob
    with patch("app.services.customer_order_lookup.bc_client") as bc:
        bc.get_customer_order_details.return_value = None
        try:
            list_order_documents(db, _user(), "SO-009999")
            assert False, "other customer order should 404"
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 404


def test_documents_download_and_bc_busy_retry():
    db = _session()
    _seed(db)
    with patch("app.services.customer_order_lookup.bc_client") as bc:
        bc.get_customer_order_details.side_effect = Exception("offline")
        pdf, name = download_order_document(db, _user(), "order-guid-1", "packing_slip")
    assert pdf.startswith(b"%PDF")
    assert "Packing_Slip" in name
    client = _client(db)
    with patch("app.services.customer_order_lookup.bc_client") as bc:
        bc.get_customer_order_details.side_effect = Exception("offline")
        response = client.get("/api/customer/portal/orders/SO-001410/documents")
    assert response.status_code == 200
    missing = client.get("/api/customer/portal/orders/SO-MISSING/documents")
    assert missing.status_code in {404, 503}


def test_reorder_history_and_order_leave_originals_and_clear_po():
    db = _session()
    _seed(db)
    original = db.query(SavedQuoteConfig).filter_by(id=11).one()
    draft = duplicate_history_quote(db, _user(), "quote-guid-1")
    assert draft.id != original.id
    assert draft.bc_quote_id is None
    assert draft.config_data["doors"][0]["doorWidth"] == 192
    assert draft.config_data["doors"][0]["door_uid"] != "old-uid"
    assert not draft.config_data.get("poNumber")
    db.refresh(original)
    assert original.config_data["poNumber"] == "PO 4471"
    with patch("app.services.customer_order_lookup.bc_client") as bc:
        bc.get_customer_order_details.side_effect = Exception("offline")
        order_draft = reorder_from_order(db, _user(), "SO-001410")
    assert order_draft.config_data["doors"][0]["doorSeries"] == "KANATA"
    assert not order_draft.config_data.get("poNumber")
    client = _client(db)
    with patch("app.services.customer_order_lookup.bc_client") as bc:
        bc.get_customer_order_details.side_effect = Exception("offline")
        response = client.post("/api/customer/portal/orders/SO-001410/reorder")
    assert response.status_code == 200
    assert response.json()["is_submitted"] is False


def test_operator_fit_keeps_liftmaster_and_micanan_and_drops_oversize():
    catalog = _load_catalog()
    icontrols = next(item for item in catalog if item["brand"] == "iControls" and item["type"] == "Commercial")
    fits, _reason = operator_fits_door(icontrols, {"doorType": "commercial", "doorWidth": 144, "doorHeight": 120})
    assert fits is False

    residential = fit_operators_for_door({
        "doorType": "residential",
        "doorSeries": "KANATA",
        "doorWidth": 192,
        "doorHeight": 84,
        "liftType": "standard",
    })
    brands = set(residential["operators"])
    assert brands <= {"LiftMaster", "Nice / Micanan"}
    assert "iControls" not in brands
    assert "unitCost" not in str(residential)
    tall = fit_operators_for_door({
        "doorType": "residential",
        "doorWidth": 192,
        "doorHeight": 132,
        "liftType": "standard",
    })
    names = " ".join(row["name"] for row in tall["fitted"]).lower()
    assert "chain drive" not in names
    high = fit_operators_for_door({
        "doorType": "residential",
        "doorWidth": 108,
        "doorHeight": 84,
        "liftType": "high_lift",
    })
    assert all("jackshaft" in row["name"].lower() or "rjo" in row["name"].lower() for row in high["fitted"])
    heavy = fit_operators_for_door({
        "doorType": "commercial",
        "doorWidth": 192,
        "doorHeight": 168,
        "doorWeight": 1300,
        "liftType": "standard",
    })
    assert all("700" not in row["name"] for row in heavy["fitted"])
    client = _client(_session())
    response = client.post("/api/customer/portal/operators/fit", json={
        "doorType": "commercial",
        "doorWidth": 144,
        "doorHeight": 120,
        "liftType": "vertical",
    })
    assert response.status_code == 200
    body = response.json()
    assert "unitCost" not in str(body)
    assert set(body["operators"]) <= {"LiftMaster", "Nice / Micanan"}


def test_account_defaults_persist_and_preapply():
    db = _session()
    _seed(db)
    saved = save_customer_defaults(db, _user(), {
        "fields": {
            "track_mount": "angle",
            "astragal_size": "3",
            "track_size": "2",
        }
    })
    assert saved["fields"]["track_mount"] == "angle"
    assert saved["door"]["trackMount"] == "angle"
    assert saved["door"]["astragalSize"] == "3"
    loaded = get_customer_defaults(db, _user())
    assert loaded["fields"]["track_mount"] == "angle"
    door = apply_defaults_to_door({"doorType": "residential", "trackMount": ""}, loaded["fields"])
    assert door["trackMount"] == "angle"
    client = _client(db)
    response = client.put("/api/customer/portal/account-defaults", json={"fields": {"track_mount": "angle", "astragal_size": "3"}})
    assert response.status_code == 200
    assert response.json()["fields"]["astragal_size"] == "3"
    other = _client(db, user=_user(id=8, bc_customer_id="guid-2", email="other@example.com"))
    # Other customer has no profile; defaults stay empty and do not leak Jayco's angle mount.
    empty = other.get("/api/customer/portal/account-defaults")
    assert empty.status_code == 200
    assert empty.json()["fields"] == {}


def test_install_handoff_records_internally_without_email():
    db = _session()
    _seed(db)
    with patch("app.services.notification_service.notification_service.send_email") as send:
        row = create_handoff(
            db,
            _user(),
            source_type="quote",
            source_id="11",
            site_address="12 Main",
        )
        send.assert_not_called()
    assert row.status == "new"
    assert row.source_type == "quote"
    listed = list_admin_handoffs(db)
    assert listed[0].id == row.id
    client = _client(db)
    with patch("app.services.customer_order_lookup.bc_client") as bc:
        bc.get_customer_order_details.side_effect = Exception("offline")
        created = client.post("/api/customer/portal/install-handoffs", json={
            "source_type": "order",
            "source_id": "SO-001410",
            "notes": "Need install",
        })
    assert created.status_code == 201
    assert "Elevated Doors" in created.json()["message"]
    admin = _client(db, admin=True)
    listing = admin.get("/api/admin/install-handoffs")
    assert listing.status_code == 200
    assert len(listing.json()["handoffs"]) >= 1
    blocked = create_handoff
    try:
        blocked(db, _user(email="jobnw66@gmail.com"), source_type="quote", source_id="11")
        assert False, "blocked email should not create a hand-off"
    except Exception as exc:
        assert getattr(exc, "status_code", None) == 403
