"""External spring calculator (/api/external/springs/*).

The tech app calls these instead of its own calculator copy. A door must
get the same answer here as on the portal Spring Builder.

    - 401 without / with a bad X-Service-AI-Key
    - door 2 (14x14 TX450, 448 lb, HL72, D575-120): 13.1 turns
    - 28x20 (1900.9 lb, HL72, D800-120): 6 duplex nests, single shaft
    - calculate == portal Spring Builder entry point, field for field
    - measure (tech contract) recommends the same spring and turns
    - no prices, costs or catalog ids in any response
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import external_springs
from app.api.auth import get_db
from app.db.models import ExternalApiKey, Part, User, UserRole
from app.services.external_api_keys_service import create_key
from app.services.spring_builder_service import spring_builder_service

DOOR_2 = dict(
    door_weight=448, door_height=168, door_width=168, lift_type="high_lift",
    high_lift_inches=72, drum_model="D575-120", target_cycles=10000,
)
DOOR_28X20 = dict(
    door_weight=1900.9, door_height=240, door_width=336, lift_type="high_lift",
    high_lift_inches=72, drum_model="D800-120", target_cycles=10000,
)


@pytest.fixture
def db_factory():
    engine = create_engine(
        "sqlite://", future=True,
        connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    User.__table__.create(engine, checkfirst=True)
    ExternalApiKey.__table__.create(engine, checkfirst=True)
    Part.__table__.create(engine, checkfirst=True)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False)


@pytest.fixture
def session(db_factory):
    db = db_factory()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture
def api_key(session):
    admin = User(email="admin@test.local", password_hash="x", role=UserRole.ADMIN, is_active=True)
    session.add(admin)
    session.commit()
    _row, plaintext = create_key(
        session, name="tech app springs", supplier_account_code="ED-001",
        created_by_user_id=admin.id,
    )
    return plaintext


@pytest.fixture
def client(db_factory):
    app = FastAPI()
    app.include_router(external_springs.router)

    def _db():
        db = db_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _db
    return TestClient(app)


def _post(client, key, path, body):
    return client.post(path, json=body, headers={"X-Service-AI-Key": key})


def test_requires_key(client):
    assert client.post("/api/external/springs/calculate", json=DOOR_2).status_code == 401
    bad = client.post("/api/external/springs/calculate", json=DOOR_2, headers={"X-Service-AI-Key": "nope"})
    assert bad.status_code == 401
    assert client.get("/api/external/springs/drums").status_code == 401


def test_door_2_is_13_1_turns(client, api_key):
    res = _post(client, api_key, "/api/external/springs/calculate", DOOR_2)
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    calc = data["calculation"]
    assert calc["turns"] == 13.1
    assert calc["drum_model"] == "D575-120"
    assert data["inputs"]["high_lift_inches"] == 72
    assert data["inputs"]["drum_model"] == "D575-120"
    assert data["calculator"]["name"] == "opendc-spring-builder"


def test_28x20_is_six_nests_on_one_shaft(client, api_key):
    res = _post(client, api_key, "/api/external/springs/calculate", DOOR_28X20)
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    calc = data["calculation"]
    assert calc["is_duplex"] is True
    assert calc["is_tandem"] is False
    assert calc["nests"] == 6
    assert data["duplex"]["outer"]["wire_diameter"] == 0.3625
    assert data["duplex"]["outer"]["coil_diameter"] == 6.0
    assert data["duplex"]["inner"]["coil_diameter"] == 3.75
    assert abs(data["duplex"]["inner"]["wire_diameter"] - 0.2955) < 0.001
    # SSC 38.25 / 37.25; Canimex lengths kept (~1" gap accepted, Joey 2026-12-04).
    assert abs(data["duplex"]["outer"]["length"] - 38.25) < 1.0
    assert data["shaft_fitment"]["fits"] is True
    assert not any(w.startswith("TANDEM") for w in data["warnings"])
    assert data["springs"]["inner_lh"]["part_number"].startswith("SP11-")


def test_calculate_matches_the_portal_entry_point(client, api_key, session):
    for door in (DOOR_2, DOOR_28X20):
        ext = _post(client, api_key, "/api/external/springs/calculate", door).json()["data"]
        ext.pop("inputs")
        ext.pop("calculator")
        portal = spring_builder_service.calculate_request(db=session, **door)
        assert ext == external_springs._scrub(portal)


def test_measure_door_mode_recommends_the_same_spring(client, api_key, session):
    for door in (DOOR_2, DOOR_28X20):
        payload = {
            "mode": "door",
            "widthInches": int(door["door_width"]),
            "heightInches": door["door_height"],
            "weightPounds": door["door_weight"],
            "liftType": "high_lift",
            "highLiftInches": door["high_lift_inches"],
            "drum": door["drum_model"],
            "doorType": "commercial",
        }
        res = _post(client, api_key, "/api/external/springs/measure", payload)
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        top = data["options"][0]
        portal = spring_builder_service.calculate_request(db=session, **door)["calculation"]
        assert top["turns"] == portal["turns"]
        assert top["ippt"] == portal["ippt"]
        assert top["springQuantity"] == portal["spring_quantity"]
        assert top["isDuplex"] == portal["is_duplex"]
        assert top["isTandem"] is False
        if portal["is_duplex"]:
            assert top["nests"] == portal["nests"] == 6
        assert data["drum"] == door["drum_model"]


def test_no_money_leaves_the_routes(client, api_key):
    for path, body in (
        ("/api/external/springs/calculate", DOOR_2),
        ("/api/external/springs/calculate", DOOR_28X20),
    ):
        blob = json.dumps(_post(client, api_key, path, body).json()).lower()
        for key in ('"price"', '"portal_price"', '"unit_price"', '"unit_cost"', '"catalog_id"'):
            assert key not in blob


def test_high_lift_needs_inches(client, api_key):
    res = _post(client, api_key, "/api/external/springs/calculate", {**DOOR_2, "high_lift_inches": 0})
    assert res.status_code == 400


def test_drums(client, api_key):
    res = client.get("/api/external/springs/drums?lift_type=high_lift", headers={"X-Service-AI-Key": api_key})
    assert res.status_code == 200
    assert "D575-120" in res.json()["data"]
