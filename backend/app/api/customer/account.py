"""Customer portal account profile and install-pricing routes."""
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import Response
from sqlalchemy.orm import Session
from typing import Optional, List, Any, Dict

from app.db.models import User, SavedQuoteConfig, SalesOrder, OrderStatus, Shipment, Invoice, BCCustomer, Part, SpecialOrderRequest, AppSettings
from app.api.customer_auth import get_current_customer
from app.api.customer.deps import get_db, bc_client, logger, raise_bc_http, BC_BUSY_DETAIL
from app.api.customer import schemas as _schemas
from app.services import customer_quote_builder as _quote_builder


def _pull(module):
    for name in dir(module):
        if not name.startswith("__"):
            globals()[name] = getattr(module, name)


_pull(_schemas)
_pull(_quote_builder)

from app.services.customer_quote_presentation import (
    annotate_customer_groups,
    build_customer_quote_pdf,
    collapse_customer_line_pricing,
    present_customer_pricing,
)
from app.services.install_pricing_service import install_pricing_service
from app.integrations.ai.client import ai_client

router = APIRouter(prefix="/api/customer/portal", tags=["customer-portal"])

@router.get("/ordering-profile")
def get_ordering_profile(
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """Read-only profile for the signed-in customer.

    The portal uses it to prefill a quote only when quoting mode is on.
    Shadow and off return the profile for display and do not change quotes.
    """
    from app.services.customer_account_defaults import get_customer_defaults
    from app.services.customer_profile_service import get_profile, quoting_mode
    mode = quoting_mode(db)
    profile = get_profile(db, current_user.bc_customer_id) if current_user.bc_customer_id else None
    stored = (profile.fields or {}) if profile else {}
    # Prefill values only. Evidence, locks, contacts, and price group stay on the staff profile.
    fields = {}
    for key in (
        "track_mount", "track_size", "track_radius", "lift_type",
        "door_series", "panel_color", "panel_design", "delivery_type",
        "astragal_size", "lhr_mount",
    ):
        spec = stored.get(key) if isinstance(stored.get(key), dict) else None
        if spec and spec.get("value") not in (None, ""):
            fields[key] = spec.get("value")
    defaults = get_customer_defaults(db, current_user)
    # Quote Builder always pre-applies saved account defaults. Email quoting
    # mode still decides whether staff quoting uses the rest of the profile.
    return {
        "quoting_mode": mode,
        "apply": True,
        "fields": {**fields, **(defaults.get("fields") or {})},
        "door": defaults.get("door") or {},
        "delivery_type": defaults.get("delivery_type"),
    }


@router.post("/install-pricing/calculate")
def calculate_install_price(
    data: InstallPriceCalculateRequest,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db)
):
    """Calculate installation price for a door based on the current customer's rates"""
    result = install_pricing_service.calculate_install_price(
        customer_id=current_user.id,
        door_width_inches=data.door_width_inches,
        door_height_inches=data.door_height_inches,
        door_type=data.door_type,
        db=db,
        town=data.town,
    )
    return result


@router.get("/install-travel-quote")
def install_travel_quote(
    town: str,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """
    Resolve a town to road-km from Medicine Hat and return the travel cost
    at the current builder rate. Used by the configurator to show travel
    cost inline as the customer types their installation town. Hits the
    cached/static distance dict first, then Google Distance Matrix; caches
    the result so each unique town is paid for at most once.
    """
    if not town or not town.strip():
        return {"town": None, "distance_km": None, "travel_price": 0.0, "source": "unknown"}

    km, source = install_pricing_service.lookup_distance_km(town, db)

    # Use the customer's per-km rate override if configured, else default.
    pricing = install_pricing_service.get_customer_pricing(current_user.id, db)
    from app.services.install_pricing_service import BUILDER_TRAVEL_RATE_PER_KM
    rate = float(pricing.travel_rate_per_km) if pricing and pricing.travel_rate_per_km is not None else BUILDER_TRAVEL_RATE_PER_KM
    travel_price = round(km * rate, 2) if km is not None else 0.0

    return {
        "town": town,
        "distance_km": km,
        "travel_rate_per_km": rate,
        "travel_price": travel_price,
        "source": source,  # "static" | "google" | "unknown"
    }


# ============================================================================
# SAVED QUOTE CONFIG ENDPOINTS
# ============================================================================
