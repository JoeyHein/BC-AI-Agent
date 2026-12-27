"""Six-month quote history, live reprice, and PO-gated conversion."""

from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import patch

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
    QuoteRepriceRun,
    QuoteSnapshot,
    SalesOrder,
    SavedQuoteConfig,
    User,
)
from app.integrations.bc.client import BCClientError, BusinessCentralClient
from app.services.customer_quote_history import (
    BC_BUSY_MESSAGE,
    accept_reprice,
    convert_quote_with_po,
    history_cutoff,
    list_quote_history,
    preview_reprice,
    reprice_staff_lines,
    require_customer_po,
    sync_customer_quote_history,
)
from app.services.part_number_service import PERFORATED_ANGLE_LIGHT


TODAY = date(2026, 12, 24)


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
        QuoteSnapshot.__table__,
        SalesOrder.__table__,
        AppSettings.__table__,
        CustomerQuoteHistory.__table__,
        QuoteRepriceRun.__table__,
        CustomerOrderStatus.__table__,
        CustomerOrderEvent.__table__,
    ):
        table.create(engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    return Session()


def _user(**extra):
    data = dict(id=7, email="dealer@example.com", name="Jayco", bc_customer_id="guid-1", is_active=True)
    data.update(extra)
    return SimpleNamespace(**data)


def _seed_customer(db, province="Alberta"):
    db.add(BCCustomer(
        bc_customer_id="guid-1",
        company_name="Jayco",
        customer_number="C-100",
        pricing_tier="gold",
        address={"province": province},
        customer_metadata={"number": "C-100"},
    ))
    db.commit()


def _history_row(**extra):
    data = dict(
        bc_quote_id="q-recent",
        number="SQ-1001",
        bc_customer_id="guid-1",
        customer_number="C-100",
        document_date=date(2026, 11, 1),
        due_date=date(2026, 12, 1),
        status="expired",
        total=1000,
        source="staff",
        lines_json=[
            {
                "lineType": "Comment",
                "description": "(1) 9x7 Door",
            },
            {
                "lineType": "Item",
                "lineObjectNumber": "PN-PANEL",
                "description": "Door panel",
                "quantity": 1,
                "unitPrice": 800,
                "netAmount": 800,
            },
            {
                "lineType": "Item",
                "lineObjectNumber": "FREIGHT",
                "description": "Freight",
                "quantity": 1,
                "unitPrice": 72,
                "netAmount": 72,
            },
        ],
        synced_at=datetime(2026, 12, 24, 8, 0),
    )
    data.update(extra)
    return CustomerQuoteHistory(**data)


class FakeBC:
    def __init__(self):
        self.quotes = {
            "q-recent": {
                "id": "q-recent",
                "number": "SQ-1001",
                "customerId": "guid-1",
                "customerNumber": "C-100",
                "documentDate": "2026-11-01",
                "dueDate": "2026-12-01",
                "status": "Open",
                "totalAmountIncludingTax": 1000,
                "externalDocumentNumber": "",
            }
        }
        self.lines = {
            "q-recent": [
                {"lineType": "Comment", "description": "(1) 9x7 Door", "sequence": 10000},
                {"lineType": "Item", "lineObjectNumber": "PN-PANEL", "description": "Door panel", "quantity": 1, "unitPrice": 800, "netAmount": 800, "sequence": 20000},
                {"lineType": "Item", "lineObjectNumber": "FREIGHT", "description": "Freight", "quantity": 1, "unitPrice": 72, "netAmount": 72, "sequence": 30000},
            ]
        }
        self.created = []
        self.updated = []
        self.added = []
        self.converted = []
        self.deleted = []
        self.next_id = 1

    def list_all_sales_quotes(self, document_date_from=None):
        return list(self.quotes.values())

    def get_customer_quotes(self, bc_customer_id, company_id=None, top=100):
        return [q for q in self.quotes.values() if q.get("customerId") == bc_customer_id]

    def get_document_lines(self, relative_path, company_id=None, page_size=200):
        quote_id = relative_path.split("salesQuotes(")[1].split(")")[0]
        return list(self.lines.get(quote_id, []))

    def get_quote_lines(self, quote_id, company_id=None):
        return list(self.lines.get(quote_id, []))

    def get_sales_quote(self, quote_id, company_id=None):
        return dict(self.quotes[quote_id])

    def create_sales_quote(self, quote_data, company_id=None):
        self.next_id += 1
        quote_id = f"q-new-{self.next_id}"
        number = f"SQ-200{self.next_id}"
        row = {"id": quote_id, "number": number, **quote_data, "documentDate": TODAY.isoformat()}
        self.quotes[quote_id] = row
        self.created.append(row)
        self.lines[quote_id] = []
        return row

    def update_sales_quote(self, quote_id, quote_data, etag="*", company_id=None):
        self.updated.append({"id": quote_id, "data": dict(quote_data)})
        self.quotes.setdefault(quote_id, {"id": quote_id}).update(quote_data)
        return self.quotes[quote_id]

    def add_quote_line(self, quote_id, line_data, company_id=None):
        added = {"id": f"line-{len(self.added)+1}", **line_data, "@odata.etag": "*"}
        self.added.append(added)
        self.lines.setdefault(quote_id, []).append(added)
        return added

    def update_quote_line(self, quote_id, line_id, etag, patch):
        return {"id": line_id, **patch}

    def delete_sales_quote(self, quote_id, company_id=None):
        self.deleted.append(quote_id)
        self.quotes.pop(quote_id, None)
        return True

    def convert_quote_to_order(self, quote_id, company_id=None, allow_manual_fallback=True):
        self.converted.append(quote_id)
        return {
            "id": "so-guid",
            "number": "SO-009001",
            "totalAmountIncludingTax": 1100,
        }


def test_history_cutoff_is_six_calendar_months():
    assert history_cutoff(TODAY, 6) == date(2026, 6, 24)


def test_require_customer_po_rejects_blank_whitespace_and_portal():
    for value in (None, "", "   ", "PORTAL-12", "portal-99"):
        try:
            require_customer_po(value)
            assert False, f"expected rejection for {value!r}"
        except Exception as exc:
            assert exc.status_code == 400
    assert require_customer_po("PO 4471") == "PO 4471"
    assert require_customer_po("Smith garage") == "Smith garage"


def test_get_customer_quotes_follows_next_link_and_raises_on_error():
    client = BusinessCentralClient.__new__(BusinessCentralClient)
    client.base_url = "https://bc.example/v2"
    client.company_id = "co-1"
    pages = {
        "https://bc.example/v2/companies(co-1)/salesQuotes?$filter=customerId eq guid-1&$orderby=documentDate desc": {
            "value": [{"id": "q1"}],
            "@odata.nextLink": "https://bc.example/page-2",
        },
        "https://bc.example/page-2": {"value": [{"id": "q2"}]},
    }

    def fake_get(url, headers=None, timeout=None):
        payload = pages[url]
        return SimpleNamespace(status_code=200, json=lambda: payload, text="")

    with patch.object(BusinessCentralClient, "_get_access_token", return_value="token"), patch(
        "app.integrations.bc.client.requests.get", side_effect=fake_get
    ):
        rows = client.get_customer_quotes("guid-1")
    assert [row["id"] for row in rows] == ["q1", "q2"]

    def boom(url, headers=None, timeout=None):
        return SimpleNamespace(status_code=503, json=lambda: {}, text="busy")

    with patch.object(BusinessCentralClient, "_get_access_token", return_value="token"), patch(
        "app.integrations.bc.client.requests.get", side_effect=boom
    ):
        try:
            client.get_customer_quotes("guid-1")
            assert False, "expected BCClientError"
        except BCClientError:
            pass


def test_history_hides_quotes_older_than_six_months_and_scopes_customer():
    db = _session()
    _seed_customer(db)
    db.add(_history_row())
    db.add(_history_row(
        bc_quote_id="q-old",
        number="SQ-0001",
        document_date=date(2026, 6, 1),
        due_date=date(2026, 6, 15),
    ))
    db.add(_history_row(
        bc_quote_id="q-other",
        number="SQ-9999",
        bc_customer_id="other-guid",
        customer_number="C-999",
    ))
    db.commit()

    payload = list_quote_history(db, _user(), months=6, today=TODAY, refresh=False)
    numbers = [row["number"] for row in payload["quotes"]]
    assert numbers == ["SQ-1001"]
    assert payload["quotes"][0]["past_due"] is True


def test_history_endpoint_returns_busy_instead_of_empty_list():
    from app.api import customer_portal as portal
    from app.api.customer_auth import get_current_customer

    db = _session()
    _seed_customer(db)
    user = _user()

    def _db():
        yield db

    app = FastAPI()
    app.include_router(portal.router)
    app.dependency_overrides[portal.get_db] = _db
    app.dependency_overrides[get_current_customer] = lambda: user
    client = TestClient(app)

    with patch("app.services.customer_quote_history.bc_client") as bc:
        bc.get_customer_quotes.side_effect = BCClientError("down")
        response = client.get("/api/customer/portal/quotes/history?months=6")
    assert response.status_code == 503
    assert response.json()["detail"] == BC_BUSY_MESSAGE


def test_sync_pages_portal_and_staff_quotes_and_links_converted_so():
    db = _session()
    _seed_customer(db)
    db.add(SavedQuoteConfig(
        user_id=7,
        name="Portal door",
        config_data={"doors": []},
        bc_quote_id="q-portal",
        bc_quote_number="SQ-1002",
    ))
    db.add(SalesOrder(
        bc_order_id="so-1",
        bc_order_number="SO-008800",
        bc_quote_number="SQ-1002",
        bc_customer_id="guid-1",
    ))
    db.commit()

    fake = FakeBC()
    fake.quotes["q-portal"] = {
        "id": "q-portal",
        "number": "SQ-1002",
        "customerId": "guid-1",
        "documentDate": "2026-10-02",
        "dueDate": "2026-11-02",
        "totalAmountIncludingTax": 2200,
    }
    fake.quotes["q-staff"] = {
        "id": "q-staff",
        "number": "SQ-1003",
        "customerId": "guid-1",
        "documentDate": "2026-09-15",
        "dueDate": "2026-10-15",
        "totalAmountIncludingTax": 900,
    }
    fake.lines["q-portal"] = []
    fake.lines["q-staff"] = []

    with patch("app.services.customer_quote_history.bc_client", fake):
        summary = sync_customer_quote_history(db, today=TODAY, fetch_lines=True)
    assert summary["upserted"] == 3
    portal = db.query(CustomerQuoteHistory).filter_by(bc_quote_id="q-portal").one()
    staff = db.query(CustomerQuoteHistory).filter_by(bc_quote_id="q-staff").one()
    assert portal.source == "portal"
    assert staff.source == "staff"
    assert portal.converted_so == "SO-008800"
    assert portal.status == "converted"


def test_reprice_preview_and_accept_creates_new_quote_and_keeps_original():
    db = _session()
    _seed_customer(db)
    db.add(_history_row())
    db.commit()
    fake = FakeBC()
    user = _user()

    with patch("app.services.customer_quote_history.bc_client", fake), patch(
        "app.services.customer_quote_history.calculate_selling_price", return_value=850
    ), patch(
        "app.services.customer_quote_history.calculate_selling_price_at_margin", return_value=850
    ), patch(
        "app.services.customer_quote_history.warm_bc_cost_cache"
    ):
        preview = preview_reprice(db, user, "q-recent", today=TODAY)
        assert preview["creates_new_quote"] is True
        assert preview["past_due"] is True
        assert "unitCost" not in str(preview)
        assert "margin" not in str(preview).lower()
        accepted = accept_reprice(db, user, "q-recent", today=TODAY)

    assert accepted["original_quote_id"] == "q-recent"
    assert accepted["bc_quote_id"] != "q-recent"
    assert fake.quotes["q-recent"]["number"] == "SQ-1001"
    assert "q-recent" not in fake.deleted
    validity = [row for row in fake.updated if row["id"] == accepted["bc_quote_id"]]
    assert validity
    assert validity[-1]["data"]["dueDate"] == "2027-01-23"
    assert validity[-1]["data"]["validUntilDate"] == "2027-01-23"
    run = db.query(QuoteRepriceRun).one()
    assert run.bc_quote_id == "q-recent"
    assert run.accepted_quote_id == accepted["bc_quote_id"]
    original = db.query(CustomerQuoteHistory).filter_by(bc_quote_id="q-recent").one()
    assert original.number == "SQ-1001"


def test_reprice_enforces_floors_freight_and_hides_margin():
    db = _session()
    _seed_customer(db, province="Alberta")
    lines = [
        {"lineType": "Item", "lineObjectNumber": PERFORATED_ANGLE_LIGHT[0], "description": PERFORATED_ANGLE_LIGHT[1], "quantity": 2, "unitPrice": 10},
        {"lineType": "Item", "lineObjectNumber": "PN-REPL", "description": "Replacement panel 9x7", "quantity": 1, "unitPrice": 40},
        {"lineType": "Item", "lineObjectNumber": "GL-LOWE", "description": "Low-E glass", "quantity": 10, "unitPrice": 12, "unitOfMeasureCode": "SQFT"},
        {"lineType": "Item", "lineObjectNumber": "FREIGHT", "description": "Freight", "quantity": 1, "unitPrice": 1},
    ]

    def tier_price(part, door_type, tier, db_):
        return {"TR13-00053-00": 12.0, "PN-REPL": 50.0, "GL-LOWE": 20.0, "GL-TMP": 20.0}.get(part, 10.0)

    def margin_price(part, margin, db_):
        if part == PERFORATED_ANGLE_LIGHT[0]:
            assert margin == 25.0
            return 18.0
        if part == "PN-REPL":
            assert margin == 50.0
            return 80.0
        return 10.0

    with patch("app.services.customer_quote_history.calculate_selling_price", side_effect=tier_price), patch(
        "app.services.customer_quote_history.calculate_selling_price_at_margin", side_effect=margin_price
    ), patch("app.services.customer_quote_history.warm_bc_cost_cache"):
        priced = reprice_staff_lines(lines, db=db, bc_customer_id="guid-1")

    angle = next(row for row in priced if row.get("lineObjectNumber") == PERFORATED_ANGLE_LIGHT[0])
    panel = next(row for row in priced if row.get("lineObjectNumber") == "PN-REPL")
    lowe = next(row for row in priced if row.get("lineObjectNumber") == "GL-LOWE")
    freight = [row for row in priced if row.get("lineObjectNumber") == "FREIGHT"]
    assert angle["unitPrice"] >= 18.0
    assert panel["unitPrice"] >= 80.0
    assert any(row.get("description") == "(1) Replacement panels" for row in priced)
    assert any(row.get("lineObjectNumber") == "WRAP" for row in priced)
    # Low-E without a kit: tempered-equivalent (tier) plus $4/sq ft rolled into the unit price.
    assert lowe["unitPrice"] == 24.0
    assert len(freight) == 1
    product = sum(float(row.get("netAmount") or 0) for row in priced if row.get("lineObjectNumber") not in {None, "FREIGHT"} and str(row.get("lineType")) != "Comment")
    assert freight[0]["unitPrice"] == round(product * 0.07, 2)
    blob = str(priced).lower()
    assert "unitcost" not in blob
    assert "margin" not in blob
    assert "$4" not in blob


def test_convert_rejects_bad_po_and_seeds_pending_status():
    db = _session()
    _seed_customer(db)
    db.add(_history_row(status="open", due_date=date(2027, 1, 15)))
    db.commit()
    fake = FakeBC()
    user = _user()

    with patch("app.services.customer_quote_history.bc_client", fake):
        for bad in ("", "  ", "PORTAL-44"):
            try:
                convert_quote_with_po(db, user, "q-recent", bad)
                assert False, "expected PO rejection"
            except Exception as exc:
                assert exc.status_code == 400
        result = convert_quote_with_po(db, user, "q-recent", "Smith garage")

    assert result["bc_order_number"] == "SO-009001"
    assert fake.updated[0]["data"]["externalDocumentNumber"] == "Smith garage"
    assert fake.converted == ["q-recent"]
    history = db.query(CustomerQuoteHistory).filter_by(bc_quote_id="q-recent").one()
    assert history.converted_so == "SO-009001"
    assert history.status == "converted"
    status = db.query(CustomerOrderStatus).filter_by(so_number="SO-009001").one()
    assert status.stage == "pending"
    assert status.bc_customer_id == "guid-1"


def test_convert_endpoint_requires_po():
    from app.api import customer_portal as portal
    from app.api.customer_auth import get_current_customer

    db = _session()
    _seed_customer(db)
    db.add(_history_row(status="open"))
    db.commit()
    user = _user()

    def _db():
        yield db

    app = FastAPI()
    app.include_router(portal.router)
    app.dependency_overrides[portal.get_db] = _db
    app.dependency_overrides[get_current_customer] = lambda: user
    client = TestClient(app)

    blank = client.post("/api/customer/portal/quotes/q-recent/convert", json={"customer_po": "  "})
    portal_po = client.post("/api/customer/portal/quotes/q-recent/convert", json={"customer_po": "PORTAL-9"})
    assert blank.status_code == 400
    assert portal_po.status_code == 400
