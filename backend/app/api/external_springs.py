"""
External spring calculator (Service.AI tech app → OpenDC).

One spring calculator for the portal and the Elevated Doors tech app.
The tech app's Copilot, Pilot and spring screen call these routes instead
of carrying their own copy of the calculator, so a door gets the same
turns, wire, nests and tandem warning everywhere.

Auth: the same `X-Service-AI-Key` as the rest of `/api/external/*`.

Routes:
    POST /api/external/springs/calculate   portal Spring Builder result
    POST /api/external/springs/measure     tech measure contract (SKUs)
    GET  /api/external/springs/drums       drum models for a lift type

No prices, costs or catalog ids leave these routes. The tech app prices
SKUs through the supplier bridge (`/api/external/price-items`).
"""
from __future__ import annotations

import logging
import os
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.auth import get_db
from app.api.external_auth import require_external_key
from app.db.models import ExternalApiKey

router = APIRouter(prefix="/api/external/springs", tags=["external"])
logger = logging.getLogger(__name__)

# Fields that carry money or internal catalog ids. Stripped recursively.
_PRIVATE_KEYS = {
    "price",
    "portal_price",
    "unit_price",
    "unit_cost",
    "cost",
    "total_cone_cost",
    "catalog_id",
}

CALCULATOR_NAME = "opendc-spring-builder"


def calculator_version() -> str:
    """Deployed commit when the deploy sets one, else 'unknown'."""
    for name in ("GIT_SHA", "APP_VERSION", "RELEASE_SHA"):
        value = os.environ.get(name, "").strip()
        if value:
            return value[:40]
    return "unknown"


def _scrub(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _scrub(v) for k, v in value.items() if k not in _PRIVATE_KEYS}
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    return value


class SpringCalculateIn(BaseModel):
    """Same fields as the portal Spring Builder (`/spring-builder/calculate`)."""

    door_weight: float = Field(..., gt=0, le=5000)
    door_height: int = Field(..., gt=0, le=400)
    door_width: float = Field(..., gt=0, le=400)
    lift_type: Literal["standard_12", "standard_15", "high_lift", "vertical", "low_headroom"] = "standard_15"
    high_lift_inches: int = Field(0, ge=0, le=300)
    drum_model: str = Field(..., min_length=1, max_length=40)
    target_cycles: int = Field(10000, ge=10000, le=100000)
    spring_qty: int = Field(2, ge=1, le=12)
    track_radius: int = Field(15, ge=10, le=32)
    coil_diameter: float = 2.0
    assembly: Literal["standard", "single"] = "standard"


def _bad_request(message: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail={"ok": False, "error": {"code": "VALIDATION_ERROR", "message": message}},
    )


@router.post("/calculate")
def calculate(
    body: SpringCalculateIn,
    api_key: ExternalApiKey = Depends(require_external_key),
    db: Session = Depends(get_db),
) -> dict:
    """Spring Builder result for one door, exactly as the portal computes it."""
    from app.services.spring_builder_service import spring_builder_service

    if body.lift_type == "high_lift" and body.high_lift_inches <= 0:
        raise _bad_request("high_lift_inches is required for a high-lift door")
    result = spring_builder_service.calculate_request(db=db, **body.model_dump())
    data = _scrub(result)
    # Inputs echoed so the caller can show exactly what was sized.
    data["inputs"] = body.model_dump()
    data["calculator"] = {"name": CALCULATOR_NAME, "version": calculator_version()}
    return {"ok": True, "data": data}


@router.post("/measure")
def measure(
    payload: dict,
    api_key: ExternalApiKey = Depends(require_external_key),
    db: Session = Depends(get_db),
) -> dict:
    """Tech measure contract (existing spring or door spec) → BC spring SKUs."""
    from app.services.spring_measure.measure import measure as run_measure

    if not isinstance(payload, dict):
        raise _bad_request("JSON object is required")
    try:
        result = run_measure(payload, db=db)
    except ValueError as exc:
        raise _bad_request(str(exc)) from exc
    data = _scrub(result)
    data["calculator"] = {"name": CALCULATOR_NAME, "version": calculator_version()}
    return {"ok": True, "data": data}


@router.get("/drums")
def drums(
    lift_type: str = Query("standard_15", max_length=20),
    api_key: ExternalApiKey = Depends(require_external_key),
) -> dict:
    from app.services.spring_builder_service import spring_builder_service

    return {"ok": True, "data": spring_builder_service.get_drum_list(lift_type)}
