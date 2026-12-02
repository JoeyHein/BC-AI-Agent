"""Customer-specific operator pricing (We Build Your Shop, C00130).

LiftMaster (OP19) is cost / 0.90 and Nice / Micanan (OP20) is cost / 0.80,
set as the line's fixed price so the BC quote line matches the portal.
Nothing prints on the quote, and other customers keep the BC price lists.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services import customer_operator_pricing as cop
from app.services.customer_operator_pricing import (
    apply_customer_operator_pricing,
    get_rule,
)
from tests.test_door_wrapping import _RecordingBC, _tx450_door, _final_unit_prices

WBYS_GUID = "4636cba3-9cea-f111-84e4-70a8a50c0ce1"


def _part(pn, qty=1, **extra):
    return {"lineType": "Item", "part_number": pn, "quantity": qty, "category": "operator", **extra}


class TestRuleMath:
    def test_wbys_prices(self):
        rule = get_rule(None, "C00130")
        assert rule is not None
        assert rule.price_for("OP19-01118-00") == 426.89   # 2220L: 384.20 / 0.90
        assert rule.price_for("OP19-01122-00") == 835.51   # 4690L: 751.96 / 0.90
        assert rule.price_for("OP19-01108-00") == 1327.78  # JHDC12: 1195 / 0.90
        assert rule.price_for("OP20-01002-00") == 864.88   # PRO-HE: 691.90 / 0.80
        assert rule.price_for("OP20-01066-00") == 1034.88  # PRO-HBHE 5011: 827.90 / 0.80

    def test_matches_number_or_guid_case_insensitively(self):
        assert get_rule(None, "c00130") is not None
        assert get_rule(None, WBYS_GUID) is not None
        assert get_rule(None, WBYS_GUID.upper()) is not None

    def test_other_customers_and_blank_have_no_rule(self):
        assert get_rule(None, "C00131") is None
        assert get_rule(None, "") is None
        assert get_rule(None, None) is None
        assert get_rule(None, "TEMP-dealer@example.com") is None

    def test_unlisted_and_accessory_numbers_are_not_priced(self):
        rule = get_rule(None, "C00130")
        assert rule.price_for("OP19-02025-00") is None  # remote, not in the table
        assert rule.price_for("PN45-00001-00") is None
        assert rule.price_for("") is None

    def test_seed_table_is_listed_operators_only(self):
        seed = json.loads(Path(cop._SEED_PATH).read_text())
        costs = seed["customers"]["C00130"]["costs"]
        assert len(costs) == 42
        assert all(pn.startswith(("OP19-", "OP20-")) for pn in costs)
        assert all(entry["cost"] > 0 and entry["source"] for entry in costs.values())
        # RBH501L5R-MC uses the Ultralight sheet cost, not the stale BC card.
        assert costs["OP19-01071-00"]["cost"] == 1250.0
        assert get_rule(None, "C00130").price_for("OP19-01071-00") == 1388.89


class TestApply:
    def test_sets_fixed_price_and_adds_no_note(self):
        parts = [_part("OP19-01118-00"), _part("OP20-01002-00", 2), {"lineType": "Item", "part_number": "PN45-1", "quantity": 3}]
        before = len(parts)
        assert apply_customer_operator_pricing(parts, None, "C00130") == 2
        assert len(parts) == before  # no comment line added
        assert parts[0]["fixed_unit_price"] == 426.89
        assert parts[1]["fixed_unit_price"] == 864.88
        assert "fixed_unit_price" not in parts[2]
        assert not any(p.get("lineType") == "Comment" for p in parts)

    def test_other_customer_untouched(self):
        parts = [_part("OP19-01118-00")]
        assert apply_customer_operator_pricing(parts, None, "C00131") == 0
        assert "fixed_unit_price" not in parts[0]

    def test_existing_fixed_price_is_kept(self):
        parts = [_part("OP19-01118-00", fixed_unit_price=1.0)]
        assert apply_customer_operator_pricing(parts, None, "C00130") == 0
        assert parts[0]["fixed_unit_price"] == 1.0


class _Row:
    def __init__(self, value):
        self.setting_value = value


class _SettingDB:
    """Reads one saved AppSettings value."""

    def __init__(self, value):
        self.value = value

    def begin_nested(self):
        return SimpleNamespace(commit=lambda: None, rollback=lambda: None)

    def query(self, model):
        return self

    def filter(self, *a, **k):
        return self

    def first(self):
        return None if self.value is None else _Row(self.value)


class TestSavedSettingWins:
    def test_saved_table_replaces_the_seed(self):
        saved = {"customers": {"C00130": {
            "enabled": True, "match": ["C00130"],
            "margins": {"OP19": 12, "OP20": 25},
            "costs": {"OP19-01118-00": {"cost": 400.0}, "OP20-01002-00": 700.0},
        }}}
        rule = get_rule(_SettingDB(saved), "C00130")
        assert rule.price_for("OP19-01118-00") == 454.55   # 400 / 0.88
        assert rule.price_for("OP20-01002-00") == 933.33   # 700 / 0.75
        assert rule.price_for("OP19-01108-00") is None      # not in the saved table

    def test_disabled_rule_does_nothing(self):
        saved = {"customers": {"C00130": {"enabled": False, "match": ["C00130"],
                 "margins": {"OP19": 10}, "costs": {"OP19-01118-00": 384.2}}}}
        parts = [_part("OP19-01118-00")]
        assert apply_customer_operator_pricing(parts, _SettingDB(saved), "C00130") == 0

    def test_bad_margin_or_cost_is_ignored(self):
        saved = {"customers": {"C00130": {"enabled": True, "match": ["C00130"],
                 "margins": {"OP19": 100, "OP20": "x"},
                 "costs": {"OP19-01118-00": 384.2, "OP20-01002-00": -5}}}}
        rule = get_rule(_SettingDB(saved), "C00130")
        assert rule.price_for("OP19-01118-00") is None
        assert rule.price_for("OP20-01002-00") is None


class TestPortalQuote:
    def _quote(self, monkeypatch, customer, operator):
        import app.api.customer_portal as portal
        from app.api.customer_portal import _generate_bc_quote_with_items

        monkeypatch.setattr(portal, "get_bc_spring_inventory", lambda: {})
        bc = _RecordingBC()
        monkeypatch.setattr(portal, "bc_client", bc)
        result = _generate_bc_quote_with_items(
            doors=[_tx450_door(operator=operator)],
            bc_customer_id=customer,
            config_id=1,
            db=None,
            delivery_type="pickup",
        )
        return bc, result

    def test_wbys_operator_price_lands_on_the_bc_line_and_quote(self, monkeypatch):
        bc, result = self._quote(monkeypatch, WBYS_GUID, "OP19-01108-00")
        line = next(r for r in bc.added if r.get("lineObjectNumber") == "OP19-01108-00")
        assert _final_unit_prices(bc)[line["id"]] == 1327.78
        priced = next(r for r in result["line_pricing"] if r["part_number"] == "OP19-01108-00")
        assert priced["unit_price"] == 1327.78
        # Nothing about the override is written onto the BC quote.
        texts = " ".join(str(r.get("description", "")) for r in bc.added if r.get("lineType") == "Comment")
        assert "PRICE NOTE" not in texts and "operator" not in texts.lower().replace("(1)", "")

    def test_nice_operator_uses_twenty_percent(self, monkeypatch):
        bc, result = self._quote(monkeypatch, WBYS_GUID, "OP20-01002-00")
        line = next(r for r in bc.added if r.get("lineObjectNumber") == "OP20-01002-00")
        assert _final_unit_prices(bc)[line["id"]] == 864.88

    def test_other_customer_keeps_the_bc_price_list(self, monkeypatch):
        bc, result = self._quote(monkeypatch, "C-OTHER", "OP19-01108-00")
        line = next(r for r in bc.added if r.get("lineObjectNumber") == "OP19-01108-00")
        assert line["id"] not in _final_unit_prices(bc)


class TestSaveAndAdmin:
    def _db(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from sqlalchemy.pool import StaticPool
        from app.db.models import AppSettings

        engine = create_engine("sqlite://", future=True, connect_args={"check_same_thread": False}, poolclass=StaticPool)
        AppSettings.__table__.create(engine, checkfirst=True)
        return sessionmaker(bind=engine, autoflush=False, autocommit=False)()

    def test_monthly_update_replaces_costs_and_is_read_back(self):
        db = self._db()
        saved = cop.save_customer_rule(
            db, "C00130",
            costs={"OP19-01118-00": {"cost": 400.0, "source": "Ultralight June sheet"}},
        )
        db.commit()
        assert saved["costs"]["OP19-01118-00"]["price"] == 444.44
        assert list(saved["costs"]) == ["OP19-01118-00"]
        # Margins and identifiers carried over from the seed.
        assert saved["margins"] == {"OP19": 10.0, "OP20": 20.0}
        assert get_rule(db, WBYS_GUID).price_for("OP19-01118-00") == 444.44
        assert get_rule(db, "C00130").price_for("OP20-01002-00") is None

    def test_bad_cost_is_rejected(self):
        db = self._db()
        with pytest.raises(ValueError):
            cop.save_customer_rule(db, "C00130", costs={"OP19-01118-00": 0})
        with pytest.raises(ValueError):
            cop.save_customer_rule(db, "C00130", margins={"OP19": 100})

    def test_admin_endpoints(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.api import admin_customers as admin

        db = self._db()
        app = FastAPI()
        app.include_router(admin.router)
        app.dependency_overrides[admin.get_db] = lambda: db
        app.dependency_overrides[admin.get_current_admin] = lambda: SimpleNamespace(id=1, email="a@x.ca")
        client = TestClient(app)
        got = client.get("/api/admin/customers/operator-pricing/C00130")
        assert got.status_code == 200, got.text
        assert got.json()["costs"]["OP20-01002-00"]["price"] == 864.88
        assert client.get("/api/admin/customers/operator-pricing/C99999").status_code == 404
        put = client.put("/api/admin/customers/operator-pricing/C00130", json={"margins": {"OP19": 12, "OP20": 20}})
        assert put.status_code == 200, put.text
        assert put.json()["costs"]["OP19-01118-00"]["price"] == 436.59  # 384.20 / 0.88
        assert client.put("/api/admin/customers/operator-pricing/C00130", json={"margins": {"OP19": 150}}).status_code == 400
