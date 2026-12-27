"""Winter storefront relaunch: live catalog, panels, springs, cart PO gate."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.models import (
    AppSettings,
    BCCustomer,
    CustomerOrderEvent,
    CustomerOrderStatus,
    CustomerQuoteHistory,
    Part,
    SalesOrder,
    SavedQuoteConfig,
    User,
)
from app.services.customer_quote_history import convert_quote_with_po, require_customer_po
from app.services.part_number_service import WRAP_ITEM_NUMBER, WRAP_UNIT_PRICE
from app.services.storefront_service import (
    apply_portal_prices_to_spring_result,
    browse_catalog,
    build_replacement_panel_package,
    panel_position,
    price_cart_lines,
    set_inventory_override,
)


INVENTORY = [
    {
        "number": "PL11-08000-00",
        "displayName": "WEATHER STRIP, DUAL FIN, WHITE",
        "type": "Inventory",
        "unitCost": 1.10,
        "unitPrice": 2.40,
        "inventory": 40,
        "blocked": False,
        "generalProductPostingGroupCode": "PLAS",
        "baseUnitOfMeasureCode": "LF",
    },
    {
        "number": "GK15-10110-00",
        "displayName": "GLASS KIT, 1-3/4\" KANATA, SHORT, SINGLE - CLEAR, NEW BROWN",
        "type": "Inventory",
        "unitCost": 73.03,
        "unitPrice": 89.65,
        "inventory": 6,
        "blocked": False,
        "generalProductPostingGroupCode": "GLAZ",
    },
    {
        "number": "OP19-01050-00",
        "displayName": "LIFT MASTER, 8500C, RESIDENTIAL JACKSHAFT OPERATOR",
        "type": "Inventory",
        "unitCost": 557.87,
        "unitPrice": 858.26,
        "inventory": 3,
        "blocked": False,
        "generalProductPostingGroupCode": "OPER",
    },
    {
        "number": "SH11-22000-00",
        "displayName": "SHAFT, 1\" TUBE, 20'",
        "type": "Inventory",
        "unitCost": 40.0,
        "unitPrice": 0,
        "inventory": 8,
        "blocked": False,
        "generalProductPostingGroupCode": "HARD",
    },
    {
        "number": "FH17-00001-00",
        "displayName": "STRUT, 20 GA, 2-1/4 X 12'",
        "type": "Inventory",
        "unitCost": 25.11,
        "unitPrice": 35.87,
        "inventory": 12,
        "blocked": False,
        "generalProductPostingGroupCode": "HARD",
    },
    {
        "number": "TR02-EXT10-00",
        "displayName": "TRACK ASSEMBLY, 2\" HIGH LIFT EXTENSION 10' KIT",
        "type": "Inventory",
        "unitCost": 133.14,
        "unitPrice": 221.9,
        "inventory": 4,
        "blocked": False,
        "generalProductPostingGroupCode": "TRAC",
    },
    {
        "number": "TR13-00053-00",
        "displayName": "TRACK HARDWARE, PUNCHED ANGLE, 1 1/4 X 13GA X 10 PERFORATED",
        "type": "Inventory",
        "unitCost": 8.0,
        "unitPrice": 10.0,
        "inventory": 20,
        "blocked": False,
        "generalProductPostingGroupCode": "HARD",
    },
    {
        "number": "PN80-21210-0802",
        "displayName": "SECTION, PANORAMA, [08' 02\"] X 21\", BOTTOM SEF, WHITE",
        "type": "Inventory",
        "unitCost": 100.0,
        "unitPrice": 140.0,
        "inventory": 2,
        "blocked": False,
        "generalProductPostingGroupCode": "HARD",
    },
    {
        "number": "PN80-21200-0802",
        "displayName": "SECTION, PANORAMA, [08' 02\"] X 21\", INTERMEDIATE, WHITE",
        "type": "Inventory",
        "unitCost": 90.0,
        "unitPrice": 120.0,
        "inventory": 2,
        "blocked": False,
        "generalProductPostingGroupCode": "HARD",
    },
    {
        "number": "SP11-21820-01",
        "displayName": "SPRING, .218 x 2\" LH",
        "type": "Inventory",
        "unitCost": 0.40,
        "unitPrice": 0.85,
        "inventory": 100,
        "blocked": False,
        "generalProductPostingGroupCode": "SPRI",
    },
    {
        "number": "SP11-21820-02",
        "displayName": "SPRING, .218 x 2\" RH",
        "type": "Inventory",
        "unitCost": 0.40,
        "unitPrice": 0.85,
        "inventory": 100,
        "blocked": False,
        "generalProductPostingGroupCode": "SPRI",
    },
    {
        "number": "SP12-00010-00",
        "displayName": "WINDING CONE SET, 2\" LH",
        "type": "Inventory",
        "unitCost": 4.0,
        "unitPrice": 9.5,
        "inventory": 15,
        "blocked": False,
        "generalProductPostingGroupCode": "HARD",
    },
]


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
        AppSettings.__table__,
        Part.__table__,
        CustomerQuoteHistory.__table__,
        CustomerOrderStatus.__table__,
        CustomerOrderEvent.__table__,
    ):
        table.create(engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    return Session()


def _seed(db, tier="gold", province="Alberta"):
    db.add(BCCustomer(
        bc_customer_id="guid-1",
        company_name="Jayco",
        customer_number="C-100",
        pricing_tier=tier,
        address={"province": province},
        customer_metadata={"number": "C-100"},
    ))
    db.commit()


def _user():
    return SimpleNamespace(
        id=7,
        email="dealer@example.com",
        name="Jayco",
        bc_customer_id="guid-1",
        is_active=True,
        user_type="CUSTOMER",
    )


@pytest.fixture(autouse=True)
def _inventory():
    set_inventory_override(INVENTORY)
    yield
    set_inventory_override(None)


def _client(db, user):
    from app.api import customer_portal as portal
    from app.api.customer_auth import get_current_customer

    app = FastAPI()
    app.include_router(portal.router)

    def _db():
        try:
            yield db
        finally:
            pass

    app.dependency_overrides[portal.get_db] = _db
    app.dependency_overrides[get_current_customer] = lambda: user
    return TestClient(app)


def _no_leak(payload):
    blob = str(payload).lower()
    assert "unitcost" not in blob
    assert "unit_cost" not in blob
    assert "gross_margin" not in blob
    assert "margin_pct" not in blob
    assert "vendor_name" not in blob


def test_panel_position_identifies_bottom_panels():
    assert panel_position("SECTION, PANORAMA, BOTTOM SEF, WHITE") == "bottom"
    assert panel_position("MUSKOKA BOTTOM, WHITE") == "bottom"
    assert panel_position("SECTION, INT SEF") == "intermediate"
    assert panel_position("SECTION, TOP SEF") == "top"


def test_catalog_lists_live_categories_at_customer_tier():
    db = _session()
    _seed(db, tier="gold")
    payload = browse_catalog(db, bc_customer_id="guid-1", limit=200)
    labels = {row["label"] for row in payload["categories"]}
    assert labels == {
        "Weather stripping",
        "Windows",
        "Operators",
        "Shafts",
        "Struts",
        "Tracks",
        "Replacement panels",
    }
    cats = {item["category"] for item in payload["items"]}
    assert "weather_stripping" in cats
    assert "windows" in cats
    assert "operators" in cats
    assert "shafts" in cats
    assert "struts" in cats
    assert "tracks" in cats
    assert "replacement_panels" in cats
    assert payload["pricing_tier"] == "gold"
    weather = next(item for item in payload["items"] if item["item_number"] == "PL11-08000-00")
    assert weather["unit_price"] is not None
    _no_leak(payload)


def test_catalog_bottom_panel_filter():
    db = _session()
    _seed(db)
    payload = browse_catalog(
        db,
        bc_customer_id="guid-1",
        category="replacement_panels",
        panel_position_filter="bottom",
        limit=50,
    )
    assert payload["items"]
    assert all(item["is_bottom_panel"] for item in payload["items"])
    assert all(item["panel_position"] == "bottom" for item in payload["items"])
    _no_leak(payload)


def test_bc_busy_returns_retry_instead_of_empty_catalog():
    db = _session()
    _seed(db)
    set_inventory_override(None)
    client = _client(db, _user())
    with patch("app.services.storefront_service.bc_is_configured", return_value=True), patch(
        "app.services.storefront_service._fetch_live_prefix",
        side_effect=Exception("timeout"),
    ):
        # _fetch_live_prefix is wrapped; call browse through the API after
        # forcing configured BC and a failing live fetch.
        with patch(
            "app.services.storefront_service.load_inventory",
            side_effect=__import__("app.services.storefront_service", fromlist=["StorefrontError"]).StorefrontError(
                "Business Central is busy — retry", 503
            ),
        ):
            response = client.get("/api/customer/portal/catalog")
    assert response.status_code == 503
    assert response.json()["detail"] == "Business Central is busy — retry"


def test_replacement_panel_package_uses_half_margin_wrap_and_hides_cost():
    db = _session()
    _seed(db)
    package = build_replacement_panel_package(
        db,
        bc_customer_id="guid-1",
        item_number="PN80-21210-0802",
        quantity=2,
    )
    assert package["is_bottom_panel"] is True
    assert package["panel_position"] == "bottom"
    parts = [line["item_number"] for line in package["lines"]]
    assert "PN80-21210-0802" in parts
    assert WRAP_ITEM_NUMBER in parts
    wrap = next(line for line in package["lines"] if line["item_number"] == WRAP_ITEM_NUMBER)
    assert wrap["unit_price"] == WRAP_UNIT_PRICE
    panel = next(line for line in package["lines"] if line["item_number"] == "PN80-21210-0802")
    # 50% gross margin on $100 cost is $200, which beats the $140 card price.
    assert panel["unit_price"] >= 200.0
    assert package["package_subtotal"] == round(panel["line_total"] + wrap["line_total"], 2)
    assert package["freight_note"] == "Freight extra"
    _no_leak(package)


def test_spring_builder_defaults_to_10k_and_prices_complete_springs_with_cones():
    db = _session()
    _seed(db)
    client = _client(db, _user())
    drums = client.get("/api/customer/portal/spring-builder/drums", params={"lift_type": "standard_15"})
    assert drums.status_code == 200
    drum = (drums.json() or ["D400-96"])[0]
    response = client.post("/api/customer/portal/spring-builder/calculate", json={
        "door_weight": 150,
        "door_height": 84,
        "door_width": 108,
        "spring_qty": 2,
        "coil_diameter": 2.0,
        "drum_model": drum,
        "lift_type": "standard_15",
        "assembly": "standard",
        "include_cones": True,
    })
    assert response.status_code == 200
    body = response.json()
    assert body.get("default_cycles") == 10000
    if body.get("success"):
        assert body.get("include_cones") is True
        assert body.get("cone_sets")
        assert body.get("packages")
        assert body.get("package_subtotal") is not None
        _no_leak(body)


def test_spring_result_strips_cost_and_adds_cone_package():
    db = _session()
    _seed(db)
    raw = {
        "success": True,
        "calculation": {"length": 30, "wire_diameter": 0.218, "coil_diameter": 2.0},
        "springs": {
            "lh": {"part_number": "SP11-21820-01", "description": "LH spring", "matched": True, "price": 0.85},
            "rh": {"part_number": "SP11-21820-02", "description": "RH spring", "matched": True, "price": 0.85},
        },
        "cone_sets": {
            "lh": {"part_number": "SP12-00010-00", "description": "LH cones", "unit_cost": 4.0, "unit_price": 9.5},
            "rh": {"part_number": "SP12-00010-00", "description": "RH cones", "unit_cost": 4.0, "unit_price": 9.5},
        },
        "duplex_options": [{
            "outer": {"unit_cost": 1.2, "unit_price": 2.0},
            "inner": {"unit_cost": 1.1, "unit_price": 1.8},
            "total_cone_cost": 12.0,
        }],
    }
    priced = apply_portal_prices_to_spring_result(
        raw, db=db, bc_customer_id="guid-1", include_cones=True
    )
    assert priced["include_cones"] is True
    assert priced["packages"]
    assert all(pkg["include_cones"] for pkg in priced["packages"])
    assert any(
        line["item_number"] == "SP12-00010-00"
        for pkg in priced["packages"]
        for line in pkg["lines"]
    )
    _no_leak(priced)


def test_catalog_browse_does_not_price_every_panel_before_paging():
    db = _session()
    _seed(db)
    payload = browse_catalog(db, bc_customer_id="guid-1", category="replacement_panels", limit=1)
    assert payload["count"] >= 2
    assert len(payload["items"]) == 1
    _no_leak(payload)


def test_spring_fitment_keeps_clearance_inches():
    db = _session()
    _seed(db)
    priced = apply_portal_prices_to_spring_result(
        {
            "success": True,
            "calculation": {"length": 24, "wire_diameter": 0.218, "coil_diameter": 2.0},
            "springs": {
                "lh": {"part_number": "SP11-21820-01", "matched": True, "price": 0.85},
                "rh": {"part_number": "SP11-21820-02", "matched": True, "price": 0.85},
            },
            "shaft_fitment": {"fits": True, "required_width": 70.58, "door_width": 108, "margin": 37.42},
        },
        db=db,
        bc_customer_id="guid-1",
        include_cones=True,
    )
    assert priced["shaft_fitment"]["margin"] == 37.42


def test_cart_accepts_fractional_spring_lengths():
    db = _session()
    _seed(db)
    priced = price_cart_lines(
        db,
        bc_customer_id="guid-1",
        items=[{
            "item_number": "SP11-21820-01",
            "description": "LH spring",
            "quantity": 23.93,
            "package_kind": "spring_assembly",
        }],
    )
    spring = next(line for line in priced["line_pricing"] if line["item_number"] == "SP11-21820-01")
    assert spring["quantity"] == 23.93
    _no_leak(priced)


def test_cart_prices_packages_floors_freight_and_hides_cost():
    db = _session()
    _seed(db, province="Alberta")
    priced = price_cart_lines(
        db,
        bc_customer_id="guid-1",
        items=[
            {"item_number": "PN80-21210-0802", "description": "BOTTOM SEF panel", "quantity": 1},
            {"item_number": "TR13-00053-00", "description": "PUNCHED ANGLE", "quantity": 2},
        ],
    )
    parts = [line["item_number"] for line in priced["line_pricing"]]
    assert "WRAP" in parts
    panel = next(line for line in priced["line_pricing"] if line["item_number"] == "PN80-21210-0802")
    angle = next(line for line in priced["line_pricing"] if line["item_number"] == "TR13-00053-00")
    assert panel["unit_price"] >= 200.0
    # 25% floor on $8 cost is about $10.67, above the $10 card.
    assert angle["unit_price"] >= 10.67
    assert priced["packages"]
    assert priced["freight"]["item_number"] == "FREIGHT"
    # Alberta freight is 7% of product, one line.
    product = priced["pricing"]["subtotal"]
    assert priced["pricing"]["freight"] == round(product * 0.07, 2)
    _no_leak(priced)


def test_cart_quote_and_po_gate_seed_pending_status():
    db = _session()
    _seed(db)
    user = _user()
    client = _client(db, user)

    class FakeBC:
        def __init__(self):
            self.quotes = {}
            self.lines = {}
            self.updated = []

        def create_sales_quote(self, data, company_id=None):
            self.quotes["q-cart"] = {
                "id": "q-cart",
                "number": "SQ-4400",
                "customerId": "guid-1",
                **data,
            }
            self.lines["q-cart"] = []
            return self.quotes["q-cart"]

        def add_quote_line(self, quote_id, line_data, company_id=None):
            added = {"id": f"line-{len(self.lines[quote_id])+1}", **line_data, "@odata.etag": "*"}
            self.lines[quote_id].append(added)
            return added

        def update_quote_line(self, quote_id, line_id, etag, patch):
            return {"id": line_id, **patch}

        def get_sales_quote(self, quote_id, company_id=None):
            return {
                "id": quote_id,
                "number": "SQ-4400",
                "customerId": "guid-1",
                "totalAmountExcludingTax": 250,
                "totalAmountIncludingTax": 250,
            }

        def update_sales_quote(self, quote_id, quote_data, etag="*", company_id=None):
            self.updated.append(quote_data)
            self.quotes[quote_id].update(quote_data)
            return self.quotes[quote_id]

        def convert_quote_to_order(self, quote_id, company_id=None):
            return {"id": "so-1", "number": "SO-009900", "totalAmountIncludingTax": 250}

    fake = FakeBC()
    with patch("app.api.customer_portal.bc_client", fake), patch(
        "app.services.customer_quote_history.bc_client", fake
    ):
        quote = client.post("/api/customer/portal/cart/quote", json={
            "items": [
                {
                    "item_number": "PN80-21210-0802",
                    "description": "BOTTOM SEF panel",
                    "quantity": 1,
                    "package_kind": "replacement_panel",
                    "package_id": "panel-1",
                    "panel_position": "bottom",
                }
            ]
        })
        assert quote.status_code == 200
        body = quote.json()
        assert body["bc_quote_id"] == "q-cart"
        assert any(line["item_number"] == "WRAP" for line in body["line_pricing"])
        _no_leak(body)

        blank = client.post("/api/customer/portal/cart/place-order", json={
            "bc_quote_id": "q-cart",
            "customer_po": "   ",
        })
        assert blank.status_code == 400

        portal_po = client.post("/api/customer/portal/cart/place-order", json={
            "bc_quote_id": "q-cart",
            "customer_po": "PORTAL-99",
        })
        assert portal_po.status_code == 400

        placed = client.post("/api/customer/portal/cart/place-order", json={
            "bc_quote_id": "q-cart",
            "customer_po": "PO 4471",
        })
        assert placed.status_code == 200
        assert placed.json()["bc_order_number"] == "SO-009900"
        assert placed.json()["stage_label"] == "Pending"
        assert fake.updated[-1]["externalDocumentNumber"] == "PO 4471"
        status = db.query(CustomerOrderStatus).filter_by(so_number="SO-009900").one()
        assert status.stage == "pending"


def test_require_customer_po_rejects_blank_whitespace_and_portal():
    with pytest.raises(Exception):
        require_customer_po("")
    with pytest.raises(Exception):
        require_customer_po("   ")
    with pytest.raises(Exception):
        require_customer_po("PORTAL-12")
    assert require_customer_po("Smith garage") == "Smith garage"
