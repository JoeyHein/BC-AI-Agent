"""Customer-specific operator pricing.

For a customer with a rule, operator heads on a portal quote are sold at
``cost / (1 - margin / 100)`` instead of the customer's BC price list.

* Data driven. The rule and its cost table live in ``app_settings`` under
  ``customer_operator_pricing``. Until someone saves one, the seed file
  ``backend/data/customer_operator_pricing.json`` is used. The monthly
  vendor-sheet review updates the costs with
  ``PUT /api/admin/customers/operator-pricing/{customer}`` or by editing the
  seed file.
* Margin is by part-number prefix (``OP19`` LiftMaster, ``OP20`` Nice /
  Micanan). Only part numbers in the cost table are priced. Accessories and
  every other line stay on the BC price lists.
* Uses the portal's existing per-line override: the price is set as
  ``fixed_unit_price`` on the part, and the quote builders PATCH it onto the
  BC quote line after BC adds it. The BC quote and its PDF match the portal.
* Prints no note on the quote. The ``operator_price_rule`` key on the part is
  internal and is never turned into a quote line.
* Other customers are untouched.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, Iterable, Optional

from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

SETTING_KEY = "customer_operator_pricing"
_SEED_PATH = os.path.normpath(os.path.join(
    os.path.dirname(__file__), "..", "..", "data", "customer_operator_pricing.json"
))
_PREFIX_RE = re.compile(r"^(OP\d{2})-", re.I)


@dataclass(frozen=True)
class OperatorPricingRule:
    key: str
    name: str
    enabled: bool
    match: tuple
    margins: Dict[str, float]
    costs: Dict[str, float] = field(default_factory=dict)

    def price_for(self, part_number: str) -> Optional[float]:
        """Selling price for a listed operator, or None if it is not priced here."""
        pn = (part_number or "").strip().upper()
        cost = self.costs.get(pn)
        if cost is None or cost <= 0:
            return None
        m = _PREFIX_RE.match(pn)
        margin = self.margins.get(m.group(1).upper()) if m else None
        if margin is None or not (0 <= margin < 100):
            return None
        price = Decimal(str(cost)) / (Decimal(1) - Decimal(str(margin)) / Decimal(100))
        return float(price.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _seed() -> dict:
    try:
        with open(_SEED_PATH, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        logger.warning("Operator pricing seed file missing or unreadable", exc_info=True)
        return {"version": 1, "customers": {}}


def _read_setting(db: Optional[Session]) -> Optional[dict]:
    if db is None:
        return None
    nested = None
    try:
        from app.db.models import AppSettings
        nested = db.begin_nested()
        row = db.query(AppSettings).filter(AppSettings.setting_key == SETTING_KEY).first()
        value = None if row is None else row.setting_value
        nested.commit()
        return value if isinstance(value, dict) else None
    except Exception:
        logger.warning("Could not read %s; using the seed file", SETTING_KEY, exc_info=True)
        if nested is not None:
            try:
                nested.rollback()
            except Exception:
                pass
        return None


def load_config(db: Optional[Session]) -> dict:
    """Saved setting if there is one, otherwise the seed file."""
    stored = _read_setting(db)
    if stored is not None and isinstance(stored.get("customers"), dict):
        return stored
    return _seed()


def _clean_costs(raw: Any) -> Dict[str, float]:
    out: Dict[str, float] = {}
    if not isinstance(raw, dict):
        return out
    for pn, entry in raw.items():
        value = entry.get("cost") if isinstance(entry, dict) else entry
        try:
            cost = float(value)
        except (TypeError, ValueError):
            continue
        if cost > 0:
            out[str(pn).strip().upper()] = cost
    return out


def _clean_margins(raw: Any) -> Dict[str, float]:
    out: Dict[str, float] = {}
    if not isinstance(raw, dict):
        return out
    for prefix, value in raw.items():
        try:
            margin = float(value)
        except (TypeError, ValueError):
            continue
        if 0 <= margin < 100:
            out[str(prefix).strip().upper()] = margin
    return out


def _build_rule(key: str, entry: Any) -> Optional[OperatorPricingRule]:
    if not isinstance(entry, dict):
        return None
    match = {str(key).strip().upper()}
    for ref in entry.get("match") or []:
        match.add(str(ref).strip().upper())
    return OperatorPricingRule(
        key=str(key),
        name=str(entry.get("name") or key),
        enabled=bool(entry.get("enabled", True)),
        match=tuple(sorted(match)),
        margins=_clean_margins(entry.get("margins")),
        costs=_clean_costs(entry.get("costs")),
    )


def get_rule(db: Optional[Session], customer_ref: Optional[str]) -> Optional[OperatorPricingRule]:
    """The enabled rule for a BC customer number or BC customer GUID, else None."""
    ref = str(customer_ref or "").strip().upper()
    if not ref or ref.startswith("TEMP-"):
        return None
    for key, entry in (load_config(db).get("customers") or {}).items():
        rule = _build_rule(key, entry)
        if rule and rule.enabled and ref in rule.match:
            return rule
    return None


def apply_customer_operator_pricing(
    parts: Iterable[dict],
    db: Optional[Session],
    customer_ref: Optional[str],
) -> int:
    """Set ``fixed_unit_price`` on listed operator parts. Returns lines priced.

    The part list is mutated. No comment line is added, so nothing prints on
    the quote. A part that already has a fixed price keeps it.
    """
    rule = get_rule(db, customer_ref)
    if rule is None or not isinstance(parts, list):
        return 0
    priced = 0
    for part in parts:
        if not isinstance(part, dict) or part.get("lineType") == "Comment":
            continue
        if part.get("fixed_unit_price") is not None:
            continue
        price = rule.price_for(part.get("part_number") or "")
        if price is None:
            continue
        part["fixed_unit_price"] = price
        part["operator_price_rule"] = rule.key
        priced += 1
        logger.info(
            "Operator pricing [%s]: %s fixed at $%.2f", rule.key, part.get("part_number"), price,
        )
    return priced


def describe(db: Optional[Session], customer_ref: str) -> Optional[dict]:
    """Rule, cost table and computed prices for the admin view."""
    ref = str(customer_ref or "").strip().upper()
    for key, entry in (load_config(db).get("customers") or {}).items():
        rule = _build_rule(key, entry)
        if rule and ref in rule.match:
            items = {}
            for pn, raw in (entry.get("costs") or {}).items():
                pn_u = str(pn).strip().upper()
                items[pn_u] = {
                    **(raw if isinstance(raw, dict) else {"cost": raw}),
                    "price": rule.price_for(pn_u),
                }
            return {
                "customer": rule.key,
                "name": rule.name,
                "enabled": rule.enabled,
                "match": list(rule.match),
                "margins": rule.margins,
                "updated": entry.get("updated"),
                "cost_basis": entry.get("cost_basis"),
                "costs": items,
            }
    return None


def save_customer_rule(
    db: Session,
    customer_ref: str,
    *,
    enabled: Optional[bool] = None,
    margins: Optional[dict] = None,
    costs: Optional[dict] = None,
    name: Optional[str] = None,
    cost_basis: Optional[str] = None,
    user_id: Optional[int] = None,
) -> dict:
    """Replace the saved rule for one customer. Costs, when given, replace the table."""
    from app.db.models import AppSettings

    ref = str(customer_ref or "").strip()
    if not ref:
        raise ValueError("customer is required")
    config = copy.deepcopy(load_config(db))
    customers = config.setdefault("customers", {})
    key = next(
        (k for k, e in customers.items()
         if ref.upper() == str(k).upper()
         or ref.upper() in {str(m).upper() for m in (e.get("match") or [])}),
        ref,
    )
    entry = customers.setdefault(key, {"enabled": True, "match": [key], "margins": {}, "costs": {}})
    if enabled is not None:
        entry["enabled"] = bool(enabled)
    if name is not None:
        entry["name"] = name
    if cost_basis is not None:
        entry["cost_basis"] = cost_basis
    if margins is not None:
        cleaned = _clean_margins(margins)
        if len(cleaned) != len(margins):
            raise ValueError("margins must be numbers from 0 to under 100, by OPxx prefix")
        entry["margins"] = cleaned
    if costs is not None:
        if _clean_costs(costs).keys() != {str(k).strip().upper() for k in costs}:
            raise ValueError("every cost must be a positive number")
        entry["costs"] = {
            str(pn).strip().upper(): (v if isinstance(v, dict) else {"cost": v})
            for pn, v in costs.items()
        }
    entry["updated"] = datetime.utcnow().strftime("%Y-%m-%d")

    row = db.query(AppSettings).filter(AppSettings.setting_key == SETTING_KEY).first()
    description = "Customer-specific operator pricing (cost table and margins by prefix)"
    if row is None:
        db.add(AppSettings(
            setting_key=SETTING_KEY, setting_value=config,
            description=description, updated_by=user_id,
        ))
    else:
        row.setting_value = config
        row.description = description
        row.updated_by = user_id
        row.updated_at = datetime.utcnow()
    db.flush()
    return describe(db, key) or {}
