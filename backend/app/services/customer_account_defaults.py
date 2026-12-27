"""Per-customer Quote Builder defaults.

Staff edit these on the ordering profile. The signed-in customer can
also save them from Account. New quotes pre-apply the stored values.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from app.db.models import BCCustomer, CustomerProfile, User
from app.services.customer_profile_service import get_or_create_profile, get_profile

# Profile key -> configurator door/quote key, with allowed values.
DEFAULT_SPECS = (
    ("track_mount", "trackMount", ("bracket", "angle"), "Track mount"),
    ("track_size", "trackThickness", ("2", "3"), "Track size"),
    ("track_radius", "trackRadius", ("12", "15", "20"), "Track radius"),
    ("lift_type", "liftType", ("standard", "low_headroom", "high_lift", "vertical"), "Lift"),
    ("astragal_size", "astragalSize", ("3", "4", "6.5"), "Bottom rubber"),
    ("lhr_mount", "lhrMount", ("front", "rear"), "Low-headroom mount"),
    ("delivery_type", "deliveryType", ("pickup", "delivery"), "Pickup / delivery"),
)

PROFILE_KEYS = tuple(spec[0] for spec in DEFAULT_SPECS)
DOOR_KEYS = {spec[0]: spec[1] for spec in DEFAULT_SPECS if spec[1] != "deliveryType"}


def _choice(value: Any, allowed: tuple[str, ...]) -> Optional[str]:
    text = str(value or "").strip()
    if not text:
        return None
    if text in allowed:
        return text
    lowered = text.lower()
    for option in allowed:
        if option.lower() == lowered:
            return option
    return None


def defaults_from_profile(profile: Optional[CustomerProfile]) -> Dict[str, str]:
    stored = (profile.fields or {}) if profile else {}
    out: Dict[str, str] = {}
    for key, _door, allowed, _label in DEFAULT_SPECS:
        spec = stored.get(key) if isinstance(stored.get(key), dict) else None
        raw = spec.get("value") if spec else stored.get(key)
        chosen = _choice(raw, allowed)
        if chosen:
            out[key] = chosen
    return out


def door_defaults(profile_defaults: Dict[str, str]) -> Dict[str, str]:
    applied = {}
    for key, door_key in DOOR_KEYS.items():
        if key in profile_defaults:
            applied[door_key] = profile_defaults[key]
    return applied


def catalog_for_editor() -> list[dict]:
    return [
        {"key": key, "label": label, "choices": list(allowed), "door_key": door_key}
        for key, door_key, allowed, label in DEFAULT_SPECS
    ]


def get_customer_defaults(db: Session, user: User) -> dict:
    profile = get_profile(db, user.bc_customer_id) if user.bc_customer_id else None
    values = defaults_from_profile(profile)
    return {
        "fields": values,
        "door": door_defaults(values),
        "delivery_type": values.get("delivery_type"),
        "catalog": catalog_for_editor(),
    }


def save_customer_defaults(db: Session, user: User, payload: dict) -> dict:
    if not user.bc_customer_id:
        raise ValueError("Your account is not yet linked to our business system.")
    customer = db.query(BCCustomer).filter(BCCustomer.bc_customer_id == user.bc_customer_id).first()
    number = None
    if customer and isinstance(customer.customer_metadata, dict):
        number = customer.customer_metadata.get("number")
    row = get_or_create_profile(db, user.bc_customer_id, number)
    fields = dict(row.fields or {})
    incoming = payload.get("fields") if isinstance(payload.get("fields"), dict) else payload
    for key, _door, allowed, _label in DEFAULT_SPECS:
        if key not in incoming and key not in (payload.get("door") or {}):
            continue
        raw = incoming.get(key)
        if raw in (None, "") and isinstance(payload.get("door"), dict):
            raw = payload["door"].get(_door)
        chosen = _choice(raw, allowed)
        current = dict(fields.get(key) or {})
        if chosen is None:
            if key in fields:
                current["value"] = None
                fields[key] = current
            continue
        current.update({
            "value": chosen,
            "locked": True,
            "confidence": 1.0,
            "source": "customer_portal",
        })
        fields[key] = current
    row.fields = fields
    db.add(row)
    db.commit()
    db.refresh(row)
    return get_customer_defaults(db, user)


def apply_defaults_to_door(door: dict, defaults: Dict[str, str]) -> dict:
    """Fill blank door fields. Explicit door values stay."""
    updated = dict(door or {})
    mapping = door_defaults(defaults)
    for door_key, value in mapping.items():
        current = updated.get(door_key)
        if current in (None, ""):
            updated[door_key] = value
    return updated
