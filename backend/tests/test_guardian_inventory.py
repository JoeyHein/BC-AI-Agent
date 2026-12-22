"""Guardian 3PL ledger math, idempotency, counts, reconciliation, and reports.

Guardian-owned on-hand never includes OD-owned Business Central stock.
A transfer to OD deducts the 3PL ledger and is listed on its own.
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.guardian_inventory import router
from app.db.database import get_db as database_get_db
from app.db.models import (
    GuardianCountLine,
    GuardianCountSession,
    GuardianKioskToken,
    GuardianLedgerEntry,
    GuardianSku,
    ItemVendorMap,
    User,
    UserRole,
)
from app.services.auth_service import AuthService
from app.services.guardian_inventory_kiosk import create_token
from app.services.guardian_inventory_service import (
    inventory_report,
    on_hand_map,
    post_movement,
    reconcile,
    report_csv,
    sync_skus_from_bc,
    upsert_sku,
)
from app.services.staff_permissions import permission_for


class FakeBC:
    def search_items_for_read(self, term, top=50):
        return [
            {
                "number": "928V",
                "displayName": "Guardian 928V operator",
                "inventory": 2,
                "baseUnitOfMeasureCode": "EA",
                "itemCategoryCode": "OPERATOR",
            },
            {
                "number": "GR-RAIL8",
                "displayName": "Guardian 8 ft rail",
                "inventory": 6,
                "baseUnitOfMeasureCode": "EA",
                "itemCategoryCode": "RAIL",
            },
        ]

    def get_items_by_numbers(self, numbers, errors=None):
        catalog = {
            "928V": {"number": "928V", "displayName": "Guardian 928V operator", "inventory": 2, "baseUnitOfMeasureCode": "EA"},
            "GR-RAIL8": {"number": "GR-RAIL8", "displayName": "Guardian 8 ft rail", "inventory": 6, "baseUnitOfMeasureCode": "EA"},
        }
        return {number: catalog[number] for number in numbers if number in catalog}


@pytest.fixture
def db_session():
    engine = create_engine(
        "sqlite://",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    for table in (
        User.__table__,
        ItemVendorMap.__table__,
        GuardianSku.__table__,
        GuardianCountSession.__table__,
        GuardianLedgerEntry.__table__,
        GuardianCountLine.__table__,
        GuardianKioskToken.__table__,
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
    db.commit()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture
def client(db_session):
    Session = sessionmaker(bind=db_session.get_bind(), autoflush=False, autocommit=False)

    def _override():
        scoped = Session()
        try:
            yield scoped
        finally:
            scoped.close()

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[database_get_db] = _override
    test_client = TestClient(app)
    test_client.session_factory = Session
    return test_client


def _auth(email="joey@opendc.ca"):
    db_user_id = 1 if email.startswith("joey") else 2
    token = AuthService.create_access_token({"sub": str(db_user_id)})
    return {"Authorization": f"Bearer {token}"}


def _seed(db, sku="928V"):
    return upsert_sku(db, {
        "sku": sku,
        "bc_item_number": sku,
        "description": f"Guardian {sku}",
        "category": "Operator",
        "track_serials": True,
    })


class TestLedgerMath:
    def test_on_hand_is_sum_of_signed_deltas(self, db_session):
        sku = _seed(db_session)
        post_movement(db_session, {"sku": "928V", "movement_type": "opening_count", "quantity": 10, "event_date": "2026-12-01"})
        post_movement(db_session, {"sku": "928V", "movement_type": "container_receive", "quantity": 4, "event_date": "2026-12-02"})
        post_movement(db_session, {"sku": "928V", "movement_type": "3pl_ship_out", "quantity": 3, "event_date": "2026-12-03"})
        post_movement(db_session, {
            "sku": "928V",
            "movement_type": "od_purchase_from_3pl",
            "quantity": 2,
            "od_po": "PO-001200",
            "event_date": "2026-12-04",
        })
        assert on_hand_map(db_session)[sku.id] == 9

    def test_transfer_requires_od_po_and_records_ownership_change(self, db_session):
        _seed(db_session)
        post_movement(db_session, {"sku": "928V", "movement_type": "opening_count", "quantity": 5})
        with pytest.raises(Exception):
            post_movement(db_session, {"sku": "928V", "movement_type": "od_purchase_from_3pl", "quantity": 1})
        row, duplicate = post_movement(db_session, {
            "sku": "928V",
            "movement_type": "od_purchase_from_3pl",
            "quantity": 1,
            "od_po": "PO-001201",
            "serial_numbers": ["SN-1"],
        })
        assert duplicate is False
        assert row.quantity_delta == -1
        assert row.ownership_from == "guardian_3pl"
        assert row.ownership_to == "od_bc"
        assert row.od_po == "PO-001201"


class TestIdempotency:
    def test_same_key_does_not_double_post(self, db_session):
        sku = _seed(db_session)
        first, dup1 = post_movement(db_session, {
            "sku": "928V",
            "movement_type": "container_receive",
            "quantity": 8,
            "idempotency_key": "inbox-container-77",
        })
        second, dup2 = post_movement(db_session, {
            "sku": "928V",
            "movement_type": "container_receive",
            "quantity": 8,
            "idempotency_key": "inbox-container-77",
        })
        assert dup1 is False
        assert dup2 is True
        assert first.id == second.id
        assert on_hand_map(db_session)[sku.id] == 8


class TestCountsAndReports:
    def test_physical_count_posts_variance(self, client, db_session):
        _seed(db_session)
        post_movement(db_session, {"sku": "928V", "movement_type": "opening_count", "quantity": 10})
        started = client.post("/api/guardian-inventory/counts", json={"notes": "week"}, headers=_auth())
        assert started.status_code == 201
        session_id = started.json()["id"]
        saved = client.put(
            f"/api/guardian-inventory/counts/{session_id}/lines",
            json={"lines": [{"sku": "928V", "counted_qty": 7}]},
            headers=_auth(),
        )
        assert saved.status_code == 200
        assert saved.json()["lines"][0]["variance"] == -3
        posted = client.post(f"/api/guardian-inventory/counts/{session_id}/post", headers=_auth())
        assert posted.status_code == 200
        assert posted.json()["adjustments"][0]["quantity_delta"] == -3
        dash = client.get("/api/guardian-inventory/on-hand", headers=_auth())
        item = next(row for row in dash.json()["items"] if row["sku"] == "928V")
        assert item["guardian_owned_3pl"] == 7

    def test_reconcile_highlights_mismatch(self, db_session):
        _seed(db_session)
        post_movement(db_session, {"sku": "928V", "movement_type": "opening_count", "quantity": 4})
        result = reconcile(db_session, "sku,on_hand\n928V,6\nMISSING,1\n")
        assert result["mismatched"] >= 1
        statuses = {row["sku"]: row["status"] for row in result["mismatches"]}
        assert statuses["928V"] == "mismatch"
        assert statuses["MISSING"] == "missing_from_portal"

    def test_report_covers_opening_receipts_transfers_and_closing(self, db_session):
        _seed(db_session)
        post_movement(db_session, {"sku": "928V", "movement_type": "opening_count", "quantity": 10, "event_date": "2026-12-01"})
        post_movement(db_session, {"sku": "928V", "movement_type": "container_receive", "quantity": 5, "event_date": "2026-12-10"})
        post_movement(db_session, {"sku": "928V", "movement_type": "3pl_ship_out", "quantity": 2, "event_date": "2026-12-11"})
        post_movement(db_session, {
            "sku": "928V",
            "movement_type": "od_purchase_from_3pl",
            "quantity": 3,
            "od_po": "PO-001210",
            "event_date": "2026-12-12",
        })
        report = inventory_report(db_session, "2026-12-08", "2026-12-14")
        row = report["items"][0]
        assert row["opening"] == 10
        assert row["receipts"] == 5
        assert row["shipments_3pl"] == -2
        assert row["od_purchases"] == -3
        assert row["closing"] == 10
        assert report["transfers_to_od"][0]["od_po"] == "PO-001210"
        csv_text = report_csv(report)
        assert "closing_guardian_owned" in csv_text
        assert "OD Owned (BC) stock is not included" in report["summary_text"]


class TestCatalogAndBc:
    def test_sync_from_bc_adds_guardian_items_and_keeps_staff_edits(self, db_session):
        result = sync_skus_from_bc(db_session, client=FakeBC())
        assert result["created"] == 2
        upsert_sku(db_session, {"sku": "928V", "description": "Staff name for 928V"}, staff_edited=True)
        again = sync_skus_from_bc(db_session, client=FakeBC())
        row = db_session.query(GuardianSku).filter(GuardianSku.sku == "928V").one()
        assert row.description == "Staff name for 928V"
        assert again["created"] == 0

    def test_manual_sku_can_be_added_and_archived(self, client):
        created = client.post("/api/guardian-inventory/skus", json={
            "sku": "LOCAL-ONLY",
            "description": "Not in BC yet",
            "category": "Parts",
        }, headers=_auth())
        assert created.status_code == 201
        assert created.json()["active"] is True
        archived = client.delete("/api/guardian-inventory/skus/LOCAL-ONLY", headers=_auth())
        assert archived.status_code == 200
        assert archived.json()["archived"] is True
        listed = client.get("/api/guardian-inventory/skus", headers=_auth())
        assert listed.json()["items"] == []


class TestApiAuthAndTv:
    def test_viewer_cannot_post_movement(self, client, db_session):
        _seed(db_session)
        response = client.post("/api/guardian-inventory/movements", json={
            "sku": "928V",
            "movement_type": "container_receive",
            "quantity": 1,
        }, headers=_auth("view@opendc.ca"))
        assert response.status_code == 403

    def test_duplicate_batch_key_is_safe(self, client, db_session):
        _seed(db_session)
        body = {"movements": [{
            "sku": "928V",
            "movement_type": "container_receive",
            "quantity": 2,
            "idempotency_key": "watch-1",
        }]}
        first = client.post("/api/guardian-inventory/movements/batch", json=body, headers=_auth())
        second = client.post("/api/guardian-inventory/movements/batch", json=body, headers=_auth())
        assert first.json()["posted_count"] == 1
        assert second.json()["duplicate_count"] == 1
        dash = client.get("/api/guardian-inventory/dashboard", headers=_auth())
        item = next(row for row in dash.json()["items"] if row["sku"] == "928V")
        assert item["guardian_owned_3pl"] == 2
        assert "OD Owned (BC)" in dash.json()["ownership_note"] or "OD Owned" in dash.json()["ownership_note"]

    def test_tv_accepts_kiosk_token(self, client, db_session):
        _seed(db_session)
        _row, plaintext = create_token(db_session, name="Warehouse TV", created_by_user_id=1)
        denied = client.get("/api/guardian-inventory/tv-summary")
        assert denied.status_code == 401
        ok = client.get("/api/guardian-inventory/tv-summary", headers={"X-Guardian-Inventory-Token": plaintext})
        assert ok.status_code == 200
        assert ok.json()["site"] == "GUAB – Alberta"

    def test_transfers_endpoint_lists_only_od_moves(self, client, db_session):
        _seed(db_session)
        post_movement(db_session, {"sku": "928V", "movement_type": "opening_count", "quantity": 5})
        post_movement(db_session, {
            "sku": "928V",
            "movement_type": "od_purchase_from_3pl",
            "quantity": 2,
            "od_po": "PO-001222",
        })
        response = client.get("/api/guardian-inventory/transfers", headers=_auth())
        assert response.status_code == 200
        items = response.json()["items"]
        assert len(items) == 1
        assert items[0]["od_po"] == "PO-001222"
        assert items[0]["ownership_to"] == "od_bc"


class TestPermissions:
    def test_tv_summary_skips_staff_permission_gate(self):
        assert permission_for("GET", "/api/guardian-inventory/tv-summary") is None

    def test_dashboard_needs_inventory_or_receiving_view(self):
        assert permission_for("GET", "/api/guardian-inventory/dashboard") == (
            "any", "inventory.view", "receiving.view"
        )
