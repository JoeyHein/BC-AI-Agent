"""Copy a past quote or order into a fresh draft. Originals stay intact."""
from __future__ import annotations

import logging
import re
import uuid
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.db.models import CustomerQuoteHistory, QuoteSnapshot, SavedQuoteConfig, User
from app.services.customer_order_lookup import OrderLookupError, resolve_customer_order
from app.services.customer_order_status import redact_customer_text
from app.services.late_orders import normalize_so

logger = logging.getLogger(__name__)

_SIZE = re.compile(
    r"(\d+)\s*['′]?\s*[x×]\s*(\d+)\s*['′]?",
    re.IGNORECASE,
)
_INCH_SIZE = re.compile(r"(\d{2,3})\s*[x×]\s*(\d{2,3})")


class ReorderError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _company_ids(db: Session, user: User) -> list[int]:
    if not user.bc_customer_id:
        return [user.id]
    rows = db.query(User.id).filter(
        User.bc_customer_id == user.bc_customer_id,
        User.user_type == "CUSTOMER",
    ).all()
    ids = [row[0] for row in rows]
    if user.id not in ids:
        ids.append(user.id)
    return ids


def _fresh_doors(doors: list) -> list[dict]:
    cloned = []
    for door in doors or []:
        if not isinstance(door, dict):
            continue
        copy = {**_empty_door(), **dict(door)}
        copy["door_uid"] = str(uuid.uuid4())
        if not isinstance(copy.get("hardware"), dict):
            copy["hardware"] = {
                "panels": True,
                "tracks": True,
                "springs": True,
                "struts": True,
                "hardwareKits": True,
                "weatherStripping": True,
                "bottomRetainer": True,
                "shafts": True,
            }
        cloned.append(copy)
    return cloned


def _strip_conversion_fields(config: dict) -> dict:
    data = dict(config or {})
    data.pop("poNumber", None)
    data.pop("customer_po", None)
    data.pop("linePriceOverrides", None)
    data.pop("freightAmount", None)
    data.pop("staff_price_adjustments", None)
    data["poNumber"] = ""
    return data


def _empty_door() -> dict:
    return {
        "door_uid": str(uuid.uuid4()),
        "doorType": "",
        "doorSeries": "",
        "doorWidth": 96,
        "doorHeight": 84,
        "doorCount": 1,
        "panelColor": "",
        "panelDesign": "",
        "hasWindows": False,
        "windowPositions": [],
        "operator": "NONE",
        "operatorAccessories": [],
        "astragalSize": "3",
        "trackMount": "bracket",
        "trackThickness": "2",
        "trackRadius": "15",
        "liftType": "standard",
        "hardware": {
            "panels": True,
            "tracks": True,
            "springs": True,
            "struts": True,
            "hardwareKits": True,
            "weatherStripping": True,
            "bottomRetainer": True,
            "shafts": True,
        },
        "operatorAccessories": [],
        "chainHoist": "none",
        "lhrMount": "front",
        "operatorSide": "right",
    }


def _door_from_snapshot(raw: Any) -> Optional[dict]:
    if not isinstance(raw, dict):
        return None
    door = _empty_door()
    mapping = {
        "doorType": ("doorType", "door_type"),
        "doorSeries": ("doorSeries", "door_series", "series"),
        "doorWidth": ("doorWidth", "door_width", "width"),
        "doorHeight": ("doorHeight", "door_height", "height"),
        "doorCount": ("doorCount", "door_count", "quantity"),
        "panelColor": ("panelColor", "panel_color", "color"),
        "panelDesign": ("panelDesign", "panel_design"),
        "liftType": ("liftType", "lift_type"),
        "trackMount": ("trackMount", "track_mount"),
        "trackThickness": ("trackThickness", "track_size"),
        "trackRadius": ("trackRadius", "track_radius"),
        "astragalSize": ("astragalSize", "astragal_size"),
        "operator": ("operator",),
    }
    for dest, keys in mapping.items():
        for key in keys:
            if raw.get(key) not in (None, ""):
                door[dest] = raw.get(key)
                break
    return door


def _doors_from_lines(lines: list) -> list[dict]:
    doors = []
    for line in lines or []:
        description = ""
        if isinstance(line, dict):
            description = str(line.get("description") or "")
        else:
            description = str(line or "")
        match = _INCH_SIZE.search(description) or _SIZE.search(description)
        if not match:
            continue
        width = int(match.group(1))
        height = int(match.group(2))
        if width < 24:
            width *= 12
        if height < 24:
            height *= 12
        door = _empty_door()
        door["doorWidth"] = width
        door["doorHeight"] = height
        door["doorType"] = "commercial" if width >= 120 or height >= 120 else "residential"
        doors.append(door)
    return doors


def _save_draft(db: Session, user: User, *, name: str, description: str, config: dict) -> SavedQuoteConfig:
    draft = SavedQuoteConfig(
        user_id=user.id,
        name=name,
        description=description,
        config_data=config,
        is_submitted=False,
    )
    db.add(draft)
    db.commit()
    db.refresh(draft)
    return draft


def duplicate_history_quote(db: Session, user: User, quote_id: str) -> SavedQuoteConfig:
    if not user.bc_customer_id:
        raise ReorderError("Your account is not yet linked to our business system.", 400)
    row = db.query(CustomerQuoteHistory).filter(CustomerQuoteHistory.bc_quote_id == quote_id).one_or_none()
    if row is None:
        row = db.query(CustomerQuoteHistory).filter(CustomerQuoteHistory.number == quote_id).one_or_none()
    if row is None or row.bc_customer_id != user.bc_customer_id:
        raise ReorderError("Quote not found", 404)

    saved = db.query(SavedQuoteConfig).filter(
        SavedQuoteConfig.bc_quote_id == row.bc_quote_id,
        SavedQuoteConfig.user_id.in_(_company_ids(db, user)),
    ).first()
    doors = []
    source_config = {}
    if saved and isinstance(saved.config_data, dict):
        source_config = dict(saved.config_data)
        doors = _fresh_doors(source_config.get("doors") or [])
    if not doors:
        snapshot = db.query(QuoteSnapshot).filter(QuoteSnapshot.bc_quote_id == row.bc_quote_id).first()
        if snapshot and snapshot.door_configs:
            raw_doors = snapshot.door_configs if isinstance(snapshot.door_configs, list) else snapshot.door_configs.get("doors")
            doors = [d for d in (_door_from_snapshot(item) for item in (raw_doors or [])) if d]
            doors = _fresh_doors(doors)
    if not doors:
        doors = _doors_from_lines(row.lines_json or [])
    if not doors:
        doors = [_empty_door()]

    config = _strip_conversion_fields({**source_config, "doors": doors})
    config["reordered_from_quote"] = row.number or row.bc_quote_id
    name = f"Reorder of {row.number or 'quote'}"
    line_bits = [
        redact_customer_text(line.get("description") or "")
        for line in (row.lines_json or [])
        if isinstance(line, dict) and line.get("description")
    ]
    description = "Copied from quote history. Original quote is unchanged."
    if line_bits:
        description += " Lines: " + "; ".join(line_bits[:8])
    return _save_draft(db, user, name=name, description=description, config=config)


def reorder_from_order(db: Session, user: User, order_id: str) -> SavedQuoteConfig:
    try:
        resolved = resolve_customer_order(db, user, order_id)
    except OrderLookupError as exc:
        raise ReorderError(exc.message, exc.status_code) from exc

    number = resolved.get("number") or order_id
    history = None
    if number:
        history = (
            db.query(CustomerQuoteHistory)
            .filter(
                CustomerQuoteHistory.bc_customer_id == user.bc_customer_id,
                CustomerQuoteHistory.converted_so == normalize_so(str(number)),
            )
            .first()
        )
    local = resolved.get("local")
    if history is None and local and local.bc_quote_number:
        history = (
            db.query(CustomerQuoteHistory)
            .filter(
                CustomerQuoteHistory.bc_customer_id == user.bc_customer_id,
                CustomerQuoteHistory.number == local.bc_quote_number,
            )
            .first()
        )
    if history is not None:
        draft = duplicate_history_quote(db, user, history.bc_quote_id)
        draft.name = f"Reorder of {number}"
        data = dict(draft.config_data or {})
        data["reordered_from_order"] = number
        data["poNumber"] = ""
        draft.config_data = data
        db.commit()
        db.refresh(draft)
        return draft

    lines = []
    bc = resolved.get("bc") or {}
    if bc.get("lines"):
        lines = bc.get("lines")
    elif local:
        lines = [
            {"description": item.description, "quantity": item.quantity}
            for item in (local.line_items or [])
        ]
    doors = _doors_from_lines(lines) or [_empty_door()]
    config = _strip_conversion_fields({"doors": _fresh_doors(doors), "reordered_from_order": number})
    line_bits = [
        redact_customer_text((line.get("description") if isinstance(line, dict) else str(line)) or "")
        for line in lines
    ]
    description = "Copied from a past order. Original order is unchanged."
    if line_bits:
        description += " Lines: " + "; ".join(bit for bit in line_bits[:8] if bit)
    return _save_draft(
        db,
        user,
        name=f"Reorder of {number}",
        description=description,
        config=config,
    )
