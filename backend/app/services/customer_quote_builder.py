"""Customer portal quote building, pricing, and BC quote mutation helpers.

Extracted from the customer_portal API monolith so route modules stay thin.
Existing imports from app.api.customer_portal continue to re-export these names.
"""
import base64
import binascii
import logging
import re
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import Response
from sqlalchemy.orm import Session
from pydantic import BaseModel, Field, field_validator
from typing import Optional, List, Any, Dict, Tuple

from app.db.database import SessionLocal
from app.db.models import User, SavedQuoteConfig, SalesOrder, OrderStatus, Shipment, Invoice, BCCustomer, Part, SpecialOrderRequest, AppSettings
from app.api.customer_auth import get_current_customer
from app.integrations.bc.client import bc_client
from app.integrations.ai.client import ai_client
from app.services.part_number_service import get_parts_for_door_config
from app.services.pricing_service import calculate_selling_price, warm_bc_cost_cache
from app.services.spring_data_service import get_bc_spring_inventory
from app.services.quote_review_service import save_quote_snapshot
from app.services.freight_service import (
    allocate_freight_across_doors,
    apply_freight_to_line_pricing,
    calculate_freight,
    customer_freight_policy,
    door_freight_amounts,
    get_freight_config,
    remember_added_door_line,
    sum_line_amounts,
)
from app.services.quote_line_layout import apply_quote_line_layout, line_needs_output
from app.services.customer_quote_presentation import (
    annotate_customer_groups,
    build_customer_quote_pdf,
    collapse_customer_line_pricing,
    present_customer_pricing,
)
from app.services.quote_adjustments import (
    StaffAdjustmentError,
    add_freight_estimate_note,
    apply_freight_override,
    freight_note_pricing_row,
    is_freight_note_text,
    line_price_override,
    normalize_line_price_overrides,
    parse_freight_amount,
    parse_staff_price_overrides,
    price_change_warnings,
    snapshot_priced_items,
)
from app.services.install_pricing_service import install_pricing_service
from app.services.saved_quote_title import quote_display_title, quote_matches_search
from app.services.track_defaults import resolve_track_thickness

from app.api.customer.deps import bc_client, logger


class _PortalCallable:
    """Look up a helper on the customer_portal facade so tests can still patch it."""

    def __init__(self, name, default):
        self._name = name
        self._default = default

    def __call__(self, *args, **kwargs):
        fn = self._default
        portal = __import__("sys").modules.get("app.api.customer_portal")
        if portal is not None:
            candidate = getattr(portal, self._name, self._default)
            if candidate is not self:
                fn = candidate
        return fn(*args, **kwargs)


get_parts_for_door_config = _PortalCallable("get_parts_for_door_config", get_parts_for_door_config)
calculate_selling_price = _PortalCallable("calculate_selling_price", calculate_selling_price)
warm_bc_cost_cache = _PortalCallable("warm_bc_cost_cache", warm_bc_cost_cache)
get_bc_spring_inventory = _PortalCallable("get_bc_spring_inventory", get_bc_spring_inventory)
calculate_freight = _PortalCallable("calculate_freight", calculate_freight)

def _door_track_thickness(door: dict) -> str:
    """Track size for a portal door dict.

    A missing or blank trackThickness follows the series default (3\" for
    aluminum, 2\" for steel). An explicit \"2\" or \"3\" is kept.
    """
    raw = door.get("trackThickness") if "trackThickness" in door else None
    return resolve_track_thickness(raw, door.get("doorSeries"), door.get("doorType"))


def _mount_surface_note(door: dict) -> Optional[str]:
    """Shop install note for the door's mount surface, or None for a plain wood
    mount. Steel (reverse-angle) and concrete are harder mounts that carry a
    builder install premium; the door product price is unaffected by mount."""
    mount = str(door.get("mountSurface", "wood") or "wood").lower()
    if mount == "steel":
        return "** STEEL MOUNT / REVERSE ANGLE INSTALL **"
    if mount == "concrete":
        return "** CONCRETE MOUNT INSTALL **"
    return None


def _account_provides_install(customer_user_id: Optional[int], db: Optional[Session]) -> bool:
    """True when the customer is a home-builder account.

    Home-builder quotes carry an INSTALLATION line whose total already includes
    per-km crew travel from Medicine Hat. Freight (a % of product) bills the same
    trip a second time, so we suppress freight whenever we're providing install.
    """
    if not customer_user_id or not db:
        return False
    from app.db.models import User as UserModel
    customer_user = db.query(UserModel).filter(UserModel.id == customer_user_id).first()
    return getattr(customer_user, "account_type", None) == "home_builder" if customer_user else False

# Part number prefix → BC search keyword for AI substitute lookup
_CATEGORY_SEARCH_TERMS = {
    "SP": "spring",
    "PN": "panel",
    "TR": "track",
    "SH": "shaft",
    "HK": "hardware kit",
    "FH": "hardware",
    "PL": "weather",
    "AL": "aluminum",
}


def _company_user_ids(current_user: User, db: Session) -> List[int]:
    """All user IDs that share `current_user`'s BC customer link.

    Multi-user company accounts: two staff at e.g. Global Overhead Doors each
    have their own login, both linked to the same `bc_customer_id`. This helper
    drives the company-scoped saved-quotes queries so each can see the other's
    drafts. Falls back to just the current user when there's no BC link
    (legacy / pre-approval / one-off accounts).
    """
    if not current_user.bc_customer_id:
        return [current_user.id]
    rows = db.query(User.id).filter(
        User.bc_customer_id == current_user.bc_customer_id,
        User.user_type == "CUSTOMER",
    ).all()
    ids = [r[0] for r in rows]
    if current_user.id not in ids:
        ids.append(current_user.id)
    return ids


def _display_title(config: SavedQuoteConfig) -> str:
    return quote_display_title(
        config.name,
        config.description,
        config.bc_quote_number,
        config.config_data,
    )


def _config_to_response(config: SavedQuoteConfig, db: Session) -> dict:
    """Serialize one SavedQuoteConfig to the response shape, hydrating order_placed."""
    creator = db.query(User).filter(User.id == config.user_id).first() if config.user_id else None
    return {
        "id": config.id,
        "name": config.name,
        "description": config.description,
        "config_data": config.config_data,
        "is_submitted": config.is_submitted,
        "bc_quote_number": config.bc_quote_number,
        "bc_quote_id": config.bc_quote_id,
        "created_at": config.created_at,
        "updated_at": config.updated_at,
        "submitted_at": config.submitted_at,
        "order_placed": _has_sales_order_for_quote(config, db),
        "created_by_name": creator.name if creator else None,
        "created_by_email": creator.email if creator else None,
        "display_title": _display_title(config),
    }


def _hydrate_order_placed(configs: List[SavedQuoteConfig], db: Session) -> List[dict]:
    """Hydrate order_placed + creator fields in one round-trip per dimension.
    Returns list of dicts ready for SavedQuoteConfigResponse."""
    quote_nums = [c.bc_quote_number for c in configs if c.bc_quote_number]
    ordered_nums = set()
    if quote_nums:
        rows = db.query(SalesOrder.bc_quote_number).filter(
            SalesOrder.bc_quote_number.in_(quote_nums)
        ).all()
        ordered_nums = {r[0] for r in rows if r[0]}

    user_ids = list({c.user_id for c in configs if c.user_id})
    creators_by_id: Dict[int, User] = {}
    if user_ids:
        for u in db.query(User).filter(User.id.in_(user_ids)).all():
            creators_by_id[u.id] = u

    result = []
    for c in configs:
        creator = creators_by_id.get(c.user_id) if c.user_id else None
        result.append({
            "id": c.id,
            "name": c.name,
            "description": c.description,
            "config_data": c.config_data,
            "is_submitted": c.is_submitted,
            "bc_quote_number": c.bc_quote_number,
            "bc_quote_id": c.bc_quote_id,
            "created_at": c.created_at,
            "updated_at": c.updated_at,
            "submitted_at": c.submitted_at,
            "order_placed": bool(c.bc_quote_number and c.bc_quote_number in ordered_nums),
            "created_by_name": creator.name if creator else None,
            "created_by_email": creator.email if creator else None,
            "display_title": _display_title(c),
        })
    return result

# ============================================================================
# QUOTE PRICING HELPERS (mirrors admin door_configurator.py generate-quote logic)
# ============================================================================

# Standard line item ordering for BC quotes (same as door_configurator.py)
LINE_ORDER = [
    "comment", "panel", "v130g_section", "v130g_glass",
    "aluminum_section", "aluminum_glazing", "aluminum_glass", "glazing_comment", "commercial_window",
    "retainer", "astragal", "top_seal", "strut", "window",
    "track", "highlift_comment", "highlift_track", "hardware", "spring_comment", "spring", "spring_accessory",
    "shaft", "weather_stripping", "accessory", "operator",
]


def _portal_price_overrides(db):
    """Shared with the email and staff configurator quote builders."""
    from app.services.quote_price_overrides import load_price_overrides
    return load_price_overrides(db)


def _apply_portal_price_overrides(parts, door, settings, bc_customer_id=None, db=None):
    from app.services.quote_price_overrides import apply_door_price_overrides
    apply_door_price_overrides(parts, door, settings)
    # Customer-specific operator prices (data driven; no note on the quote).
    from app.services.customer_operator_pricing import apply_customer_operator_pricing
    apply_customer_operator_pricing(parts, db, bc_customer_id)


def _sort_parts_by_category(parts: List[dict]) -> List[dict]:
    """Sort parts list according to BC quote line ordering standard.

    Uses a stable sort so items sharing the same category priority keep their
    original relative order.  spring_accessory (cone sets) shares the same
    priority as spring so that cones stay paired with their springs rather than
    being grouped at the end of all spring lines.
    """
    def sort_key(part):
        category = part.get("category", "other").lower()
        # Cone sets should stay inline with their spring pair, not sort separately
        if category == "spring_accessory":
            category = "spring"
        # WRAP is the last line of each door package, immediately above that
        # door's freight line. WRAPALU stays aluminum_wrapping.
        if category == "wrapping":
            return 10_000
        try:
            return LINE_ORDER.index(category)
        except ValueError:
            return len(LINE_ORDER)
    return sorted(parts, key=sort_key)


def _format_door_description(door: dict) -> str:
    """Format door description for BC quote comment line."""
    from app.api.door_configurator import (
        _format_lift_label, _format_mount_label, _format_design_for_comment,
        _format_scope_label,
    )
    width_ft, width_in = divmod(door.get("doorWidth", 0), 12)
    height_ft, height_in = divmod(door.get("doorHeight", 0), 12)
    width_str = f"{width_ft}'{width_in}\""
    height_str = f"{height_ft}'{height_in}\""

    track_display = _format_mount_label(door.get("trackMount", "bracket"), _door_track_thickness(door))
    lift_type = _format_lift_label(
        door.get("liftType", "standard"),
        door.get("highLiftInches"),
        door.get("lhrMount"),
    )

    door_type = door.get("doorType", "")
    design_display = _format_design_for_comment(
        door_type,
        door.get("panelDesign", ""),
        door.get("glazingType", ""),
        door.get("glassPaneType", ""),
    )

    pocket_info = ""
    glass_pockets = door.get("glassPocketsPerSection")
    if door_type == "aluminium" and glass_pockets:
        pocket_counts = [str(glass_pockets.get(str(i), glass_pockets.get(i, ''))) for i in sorted(glass_pockets.keys(), key=lambda x: int(x))]
        if pocket_counts:
            pocket_info = f", POCKETS: {'/'.join(pocket_counts)}"

    scope_label = _format_scope_label(door.get("hardware", {}) or {}, door_type)
    face_only = scope_label in ("DOOR FACE ONLY", "PANELS ONLY")

    segments = [
        f"({door.get('doorCount', 1)}) {width_str} x {height_str} {door.get('doorSeries', '')}",
        door.get('panelColor', ''),
    ]
    if design_display:
        segments.append(design_display)
    # Track/mount + lift only apply when the door ships with hardware; a
    # face/panels-only order has no tracks, so omit those segments.
    if not face_only:
        segments.extend([track_display, lift_type])
    if scope_label:
        segments.append(scope_label)
    return ", ".join(segments) + pocket_info


_EPHEMERAL_DOOR_KEYS = ("_touched", "explicitFields")

# Customers can put anything in config_data. These names change what Business
# Central is charged, so they are never stored and never read back from a
# customer payload. Staff overrides live on SavedQuoteConfig.staff_price_adjustments.
_CUSTOMER_PRICE_CONTROL_KEYS = frozenset({
    "linePriceOverrides",
    "freightAmount",
    "line_price_overrides",
    "freight_amount",
})


def _strip_customer_price_controls(config_data):
    """Drop price and freight overrides from a customer-saved quote payload."""
    if not isinstance(config_data, dict):
        return config_data
    data = {
        key: value for key, value in config_data.items()
        if key not in _CUSTOMER_PRICE_CONTROL_KEYS
    }
    doors = data.get("doors")
    if isinstance(doors, list):
        cleaned_doors = []
        for door in doors:
            if isinstance(door, dict):
                door = {
                    key: value for key, value in door.items()
                    if key not in _CUSTOMER_PRICE_CONTROL_KEYS
                }
            cleaned_doors.append(door)
        data["doors"] = cleaned_doors
    return data


def _strip_ephemeral_door_keys(config_data):
    """Drop configurator UI state before a door config is stored."""
    if not isinstance(config_data, dict):
        return config_data
    data = dict(config_data)
    doors = data.get("doors")
    if isinstance(doors, list):
        cleaned = []
        for door in doors:
            if isinstance(door, dict):
                door = {key: value for key, value in door.items() if key not in _EPHEMERAL_DOOR_KEYS}
            cleaned.append(door)
        data["doors"] = cleaned
    return _strip_customer_price_controls(data)


def customer_quote_adjustments(config) -> tuple:
    """Price and freight overrides for a customer pricing run.

    Only the staff-written column is read. Keys on config_data are ignored,
    including a payload a customer just submitted.
    """
    raw = getattr(config, "staff_price_adjustments", None)
    if not isinstance(raw, dict):
        return [], None
    try:
        overrides = parse_staff_price_overrides(raw.get("linePriceOverrides"))
        if "freightAmount" in raw:
            freight_amount = parse_freight_amount(raw.get("freightAmount"))
        else:
            freight_amount = None
    except StaffAdjustmentError:
        logger.warning(
            "Ignoring invalid staff price adjustments on saved quote %s",
            getattr(config, "id", None),
        )
        return [], None
    return overrides, freight_amount


def _apply_portal_profile(db, bc_customer_id, doors, delivery_type, config_id):
    """Fill silent door defaults from the customer profile and remember them.

    Pickup vs delivery is not overwritten. The portal already asked.
    Replacing ``config_data`` (not mutating a nested door) is what makes
    SQLAlchemy persist the filled values.
    """
    if not db or not bc_customer_id or str(bc_customer_id).startswith("TEMP-"):
        return doors, delivery_type
    from app.services.customer_profile_service import apply_profile_for_customer, quoting_mode
    mode = quoting_mode(db)
    if mode == "off":
        return doors, delivery_type
    payloads = []
    explicit = []
    for door in doors:
        door = dict(door)
        names = door.get("explicitFields")
        if names is None:
            names = list((door.get("_touched") or {}).keys())
        explicit.append(names)
        payloads.append(door)
    applied = apply_profile_for_customer(
        db,
        bc_customer_id,
        payloads,
        delivery_type=delivery_type or "delivery",
        delivery_explicit=True,
        explicit_fields=explicit,
    )
    config = db.query(SavedQuoteConfig).filter(SavedQuoteConfig.id == config_id).first()
    sources = {**applied["field_sources"], "mode": mode}
    if config is not None and mode in {"shadow", "on"}:
        data = dict(config.config_data or {})
        data["field_sources"] = sources
        data["deviations"] = applied["deviations"]
        if mode == "on":
            cleaned = []
            for door in applied["doors"]:
                door = dict(door)
                for key in _EPHEMERAL_DOOR_KEYS:
                    door.pop(key, None)
                cleaned.append(door)
            data["doors"] = cleaned
        config.config_data = data
        logger.info(
            "Portal profile mode=%s customer=%s config=%s deviations=%s",
            mode, bc_customer_id, config_id, len(applied["deviations"]),
        )
    if mode != "on":
        return doors, delivery_type
    return applied["doors"], delivery_type


def _validate_doors_config(config_data: dict) -> List[dict]:
    """Validate and extract doors from config_data. Raises HTTPException on failure."""
    from app.api.door_configurator import collect_dimension_validation

    doors = config_data.get("doors", [])
    if not doors:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No doors found in configuration. Please add at least one door."
        )
    for i, door in enumerate(doors):
        missing = []
        if not door.get("doorSeries"):
            missing.append("series")
        if not door.get("doorWidth"):
            missing.append("width")
        if not door.get("doorHeight"):
            missing.append("height")
        if missing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Door {i + 1} is missing required fields: {', '.join(missing)}"
            )
        dim_errors, _ = collect_dimension_validation(
            door.get("doorType"),
            door.get("doorSeries"),
            door.get("doorWidth"),
            door.get("doorHeight"),
        )
        if dim_errors:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Door {i + 1}: {' '.join(dim_errors)}"
            )
    return doors


def _find_ai_substitute(
    part_number: str,
    description: str,
    bc_items_cache: dict,
) -> Optional[dict]:
    """
    Search BC for items similar to the missing part and use Claude to pick the
    closest match.  Uses an in-memory cache (bc_items_cache) so each category
    is only fetched once per quote generation call.
    """
    if not part_number or not ai_client.client:
        return None

    category = part_number[:2].upper() if len(part_number) >= 2 else ""

    if category not in bc_items_cache:
        search_term = _CATEGORY_SEARCH_TERMS.get(category, part_number[:4])
        try:
            items = bc_client.search_items_by_name(search_term)
            bc_items_cache[category] = items[:60]
            logger.info(f"Fetched {len(bc_items_cache[category])} BC items for category '{category}' (search: '{search_term}')")
        except Exception as e:
            logger.warning(f"BC item search failed for '{search_term}': {e}")
            bc_items_cache[category] = []

    available = bc_items_cache.get(category, [])
    if not available:
        return None

    match = ai_client.find_closest_bc_item(
        part_number=part_number,
        description=description,
        available_items=available,
    )
    if match:
        logger.info(f"AI substitute: {part_number} → {match.get('number')} ({match.get('displayName')})")
    return match


def _equalize_cone_prices(bc_quote_id: str) -> None:
    """Give each LH/RH winder pair one unit price on a BC quote.

    The price is the higher of the two item-card prices BC already put on
    the lines (SP12-00231-00 vs SP12-00237-00, and the other coil sizes).
    Retired universal -01 cones are ignored so their inflated card price
    cannot raise the LH/RH lines. A single-spring quote (LH only) is left
    on its own card price.
    """
    from app.services.bc_part_number_mapper import BCPartNumberMapper

    quote_lines = bc_client.get_quote_lines(bc_quote_id)

    groups: Dict[str, list] = {}
    for ql in quote_lines:
        if ql.get("lineType") != "Item":
            continue
        pair_key = BCPartNumberMapper.cone_price_pair_key(ql.get("lineObjectNumber", ""))
        if not pair_key:
            continue
        groups.setdefault(pair_key, []).append(ql)

    for pair in groups.values():
        part_numbers = {p.get("lineObjectNumber") for p in pair}
        if len(part_numbers) < 2:
            continue
        prices = [p.get("unitPrice", 0) or 0 for p in pair]
        max_price = max(prices)
        if max_price <= 0:
            continue
        for line in pair:
            if (line.get("unitPrice", 0) or 0) < max_price:
                etag = line.get("@odata.etag", "*")
                try:
                    bc_client.update_quote_line(
                        bc_quote_id,
                        line["id"],
                        etag,
                        {"unitPrice": max_price},
                    )
                    logger.info(
                        f"Equalized cone price: {line.get('lineObjectNumber')} "
                        f"${line.get('unitPrice', 0):.2f} → ${max_price:.2f}"
                    )
                except Exception as e:
                    logger.warning(
                        f"Failed to equalize cone price for {line.get('lineObjectNumber')}: {e}"
                    )


def _generate_bc_quote_with_items(
    doors: List[dict],
    bc_customer_id: str,
    config_id: int,
    pricing_tier: Optional[str] = None,
    db: Optional[Session] = None,
    po_number: Optional[str] = None,
    delivery_type: str = "delivery",
    customer_user_id: Optional[int] = None,
    line_price_overrides=None,
    freight_amount=None,
) -> Dict[str, Any]:
    """
    Create a BC sales quote with real item lines for all doors.

    Returns dict with: bc_quote_id, bc_quote_number, lines_added, lines_failed,
    pricing, line_pricing, door_results
    """
    # Guard: users not yet linked to a real BC customer carry a "TEMP-<email>"
    # placeholder in bc_customer_id. Passing that to BC's salesQuotes endpoint
    # yields a cryptic "Cannot convert literal to Edm.Guid" 400. Fail early
    # with a friendly message so the customer sees actionable guidance.
    if not bc_customer_id or str(bc_customer_id).startswith("TEMP-"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Your account is not yet linked to our business system. "
                "Please contact OPENDC support to finish setting up your account."
            ),
        )

    # Profile defaults (angle mount, usual series, and so on) for fields
    # the saved door still has at the system default. Delivery is left
    # alone: the portal makes the customer pick pickup or delivery.
    doors, delivery_type = _apply_portal_profile(
        db, bc_customer_id, doors, delivery_type, config_id
    )

    # Load spring inventory so quotes use the same stocked springs as the specs tab
    spring_inventory = get_bc_spring_inventory()

    # Builder accounts get perforated back-hang angle on every door, because we
    # install those doors. Resolved once here — the freight and install steps
    # further down ask the same question.
    provides_install = _account_provides_install(customer_user_id, db)

    # Step 1: Build all ordered lines from door configs
    all_lines = []
    door_results = []
    price_overrides = _portal_price_overrides(db)

    for i, door in enumerate(doors):
        door_index = i + 1
        door_desc = _format_door_description(door)

        # Comment line for this door (is_door_desc triggers Output=True in BC)
        all_lines.append({
            "lineType": "Comment",
            "description": door_desc,
            "category": "COMMENT",
            "door_index": door_index,
            "is_door_desc": True,
        })

        # Mount-surface install note for the shop.
        _mount_note = _mount_surface_note(door)
        if _mount_note:
            all_lines.append({
                "lineType": "Comment",
                "description": _mount_note,
                "category": "COMMENT",
                "door_index": door_index,
                "is_note": True,
            })

        # Sections + glass-pockets comment for aluminium doors
        if door.get("doorType") == "aluminium":
            from app.services.part_number_service import format_aluminum_section_comment
            all_lines.append({
                "lineType": "Comment",
                "description": format_aluminum_section_comment(
                    door.get("doorHeight", 84),
                    door.get("doorWidth", 96),
                    door.get("glassPocketsPerSection"),
                ),
                "category": "COMMENT",
                "door_index": door_index,
                "is_note": True,
            })

        # Get parts for this door configuration
        config_dict = {
            "includePerforatedAngle": provides_install,
            "doorType": door.get("doorType", "residential"),
            "doorSeries": door.get("doorSeries"),
            "doorWidth": door.get("doorWidth"),
            "doorHeight": door.get("doorHeight"),
            "doorCount": door.get("doorCount", 1),
            "panelColor": door.get("panelColor", "WHITE"),
            "panelDesign": door.get("panelDesign", "SHXL"),
            "windowInsert": door.get("windowInsert") if door.get("hasWindows") else None,
            "windowSize": door.get("windowSize", "long"),
            "windowPositions": door.get("windowPositions", []),
            "windowCount": (door.get("windowCount") or (
                len(door.get("windowPositions", [])) if door.get("windowPositions")
                else (door.get("windowQty", 0) if door.get("windowQty")
                      else (1 if (door.get("hasWindows") and door.get("windowSection")) else 0))
            )) if door.get("hasWindows") else 0,
            "windowSection": door.get("windowSection"),
            "windowQty": door.get("windowQty", 0) if door.get("hasWindows") else 0,
            "windowPanels": door.get("windowPanels") if door.get("hasWindows") else None,
            "windowFrameColor": door.get("windowFrameColor", "BLACK"),
            "glazingType": door.get("glazingType"),
            "glassPaneType": door.get("glassPaneType"),
            "glassType": door.get("glassType", "ANNEALED"),
            "glassColor": door.get("glassColor"),
            "trackRadius": door.get("trackRadius", "15"),
            "trackThickness": _door_track_thickness(door),
            "trackMount": door.get("trackMount", "bracket"),
            "mountSurface": door.get("mountSurface", "wood"),
            "liftType": door.get("liftType", "standard"),
            "highLiftInches": door.get("highLiftInches"),
            "lhrMount": door.get("lhrMount", "front"),
            "hardware": door.get("hardware", {}),
            "operator": door.get("operator"),
            "operatorAccessories": door.get("operatorAccessories", []),
            "chainHoist": door.get("chainHoist"),
            "targetCycles": door.get("targetCycles", 10000),
            "shaftType": door.get("shaftType", "auto"),
        }

        try:
            door_parts = get_parts_for_door_config(config_dict, spring_inventory=spring_inventory)
            parts_list = door_parts.get("parts_list", [])
            sorted_parts = _sort_parts_by_category(parts_list)
            _apply_portal_price_overrides(sorted_parts, door, price_overrides, bc_customer_id, db)
            part_door_type = config_dict.get("doorType", "residential")

            # For aluminum doors, use commercial pricing on everything EXCEPT
            # aluminum sections and glazing (which keep aluminium pricing)
            aluminum_panel_categories = {
                "aluminum_section", "aluminum_glazing", "aluminum_glass",
                "v130g_section", "v130g_glass",
            }

            # Track whether we've emitted window placement comment
            window_note_emitted = False

            for part in sorted_parts:
                part["door_index"] = door_index
                cat = part.get("category", "")

                if cat in aluminum_panel_categories:
                    # V130G/AL976 frames and glazing ALWAYS use aluminium pricing
                    part["door_type"] = "aluminium"
                elif part_door_type == "aluminium" and cat not in aluminum_panel_categories:
                    # Non-panel parts on aluminium doors use commercial pricing
                    part["door_type"] = "commercial"
                else:
                    part["door_type"] = part_door_type

                # Info comments → BC Comment line (not an item)
                # The "comment" category is the legacy duplicate door-header
                # note generated by part_number_service. customer_portal /
                # door_configurator already render the canonical
                # _format_door_description header; skip the duplicate.
                if part.get("category") == "comment":
                    continue
                if part.get("category") in ("spring_comment", "spring_warning", "highlift_comment", "glazing_comment", "sizing_warning"):
                    part["lineType"] = "Comment"
                    part["is_note"] = True

                all_lines.append(part)

                # After window parts, emit a placement comment if notes exist
                if not window_note_emitted and part.get("notes") and part.get("category") in ("window", "commercial_window"):
                    window_note_emitted = True
                    all_lines.append({
                        "lineType": "Comment",
                        "description": part["notes"],
                        "category": "COMMENT",
                        "door_index": door_index,
                        "is_note": True,  # Not a door delimiter — don't split pricing groups
                    })

            door_results.append({
                "door_index": door_index,
                "door_description": door_desc,
                "parts_count": len(parts_list),
                "success": True,
            })
        except Exception as e:
            logger.warning(f"Failed to get parts for door {door_index}: {e}")
            door_results.append({
                "door_index": door_index,
                "door_description": door_desc,
                "parts_count": 0,
                "success": False,
                "error": str(e),
            })

        # No trailing dash. WRAP has to be the last line of this door, and
        # the freight placeholder (added below for delivery) sits immediately
        # under it. The next door's header comment is the break between doors.

    # Step 2: Create BC Quote
    # Note: requestedDeliveryDate is not available on the v2.0 salesQuotes entity.
    # It gets set during order creation in convert_quote_to_order (6 weeks out).
    quote_data = {
        "customerId": bc_customer_id,
    }
    cleaned_po = (po_number or "").strip()
    if cleaned_po and not cleaned_po.upper().startswith("PORTAL-"):
        quote_data["externalDocumentNumber"] = cleaned_po[:35]
    bc_quote = bc_client.create_sales_quote(quote_data)
    if not bc_quote:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create quote in Business Central"
        )
    bc_quote_id = bc_quote.get("id")
    bc_quote_number = bc_quote.get("number")
    logger.info(f"Created BC quote: {bc_quote_number} (ID: {bc_quote_id})")

    # Flag pickup orders at the top of the BC quote so production sees it
    # without scrolling. Delivery quotes don't need a marker — that's the default.
    if (delivery_type or "").lower() == "pickup":
        try:
            bc_client.add_quote_line(bc_quote_id, {
                "lineType": "Comment",
                "description": "** PICKUP: This order is quoted for customer pickup **",
            })
            logger.info(f"Added pickup comment to BC quote {bc_quote_number}")
        except Exception as pickup_err:
            logger.warning(f"Failed to add pickup comment to {bc_quote_number}: {pickup_err}")

    # Step 3: Warm the BC cost cache so pricing uses live production costs
    if pricing_tier and db:
        item_pns = [l["part_number"] for l in all_lines if l.get("part_number")]
        warm_bc_cost_cache(item_pns)

    # BC SalesPriceLists is the single source of truth for unit prices.
    # The portal does NOT patch unitPrice on quote lines — BC resolves the
    # right price natively (Customer → Customer Price Group → All Customers
    # → Item.unitPrice). The legacy margin engine and volume curve are
    # disabled in the live path until BC costing is proven; once that's
    # done, discount logic can be re-enabled via the feature flag below.
    #
    # AppSettings.pricing_enable_volume_curve (default False) gates the
    # GNB-style escalating margin. While False the curve is skipped
    # entirely; while True it applies to BC's resolved prices.
    enable_volume_curve = False
    if db:
        flag_setting = db.query(AppSettings).filter(
            AppSettings.setting_key == "pricing_enable_volume_curve"
        ).first()
        enable_volume_curve = bool(flag_setting and flag_setting.setting_value)
    logger.info(
        f"PRICING MODE: trust_bc=True, enable_volume_curve={enable_volume_curve}"
    )
    staff_overrides = normalize_line_price_overrides(line_price_overrides)

    # Delivery quotes charge one freight line for the whole order, after
    # every door. Home-builder quotes do not. WRAP stays with its door.
    # quote_line_layout_v2 still lifts operators out of the door packages.
    include_freight = (delivery_type or "").lower() != "pickup" and not provides_install
    freight_item = "FREIGHT"
    if include_freight and db:
        try:
            freight_item = get_freight_config(db).get("freight_item_number", "FREIGHT")
        except Exception:
            freight_item = "FREIGHT"
    all_lines, layout_v2 = apply_quote_line_layout(
        all_lines,
        db=db,
        include_freight=include_freight,
        freight_item=freight_item,
    )

    # Step 4: Add line items
    lines_added = 0
    lines_failed = []
    door_freight_slots = []
    door_product_ids = {}
    door_order = []
    bc_items_cache: dict = {}  # category prefix → list of BC items (populated lazily)
    tier_prices_by_line_id = {}  # Track per-line metadata for escalating margin

    # Per-door + shared BC line ID map (persisted on SavedQuoteConfig.bc_line_map).
    # Enables surgical per-door edits later without recreating the BC quote.
    line_map: Dict[str, Dict[str, List[str]]] = {"doors": {}, "shared": {}}

    def _track_door_line(door_index: Optional[int], bc_line: Optional[Dict[str, Any]]) -> None:
        if not bc_line or not bc_line.get("id") or not door_index:
            return
        line_map["doors"].setdefault(str(door_index), []).append(bc_line["id"])

    def _track_shared_line(bucket: str, bc_line: Optional[Dict[str, Any]]) -> None:
        if not bc_line or not bc_line.get("id"):
            return
        line_map["shared"].setdefault(bucket, []).append(bc_line["id"])

    from app.services.part_number_service import hold_missing_light_wire_line
    for line in all_lines:
        hold_missing_light_wire_line(line)

    for line in all_lines:
        try:
            if line.get("lineType") == "Comment":
                line_data = {
                    "lineType": "Comment",
                    "description": line["description"],
                }
            else:
                line_data = {
                    "lineType": "Item",
                    "lineObjectNumber": line["part_number"],
                    "description": line.get("description", ""),
                    "quantity": line["quantity"],
                }

            added_line = bc_client.add_quote_line(bc_quote_id, line_data)
            lines_added += 1
            remember_added_door_line(
                line, added_line, door_order, door_product_ids, door_freight_slots,
            )
            if line.get("is_door_freight"):
                _track_shared_line("freight", added_line)
            else:
                _track_door_line(line.get("door_index"), added_line)

            # Output check mark starts a BC subtotal of the lines below it.
            # Layout v2 leaves the chain/belt rail unchecked so it stays in
            # the operator head's group.
            needs_output = line_needs_output(line, layout_v2=layout_v2)
            if needs_output and added_line.get("sequence"):
                try:
                    bc_client.set_quote_line_output(
                        bc_quote_number, added_line["sequence"], output=True
                    )
                except Exception as out_err:
                    logger.warning(f"Failed to set Output flag on line: {out_err}")

            # BC auto-populates description and unitPrice from the item card
            # on POST, overriding what we send. PATCH afterward to restore
            # our description. Catalog prices stay on BC's SalesPriceLists;
            # fixed_unit_price lines (wrapping) are overwritten below.
            if line.get("lineType") != "Comment":
                patch_data = {}

                # Always restore our description (BC overwrites it with item card displayName)
                intended_desc = line.get("description", "")
                if intended_desc:
                    bc_desc = added_line.get("description", "")
                    if bc_desc != intended_desc:
                        patch_data["description"] = intended_desc[:100]

                # Catalog lines trust BC SalesPriceLists. A line with
                # fixed_unit_price (door wrapping) is PATCHed to that rate —
                # the WRAP item card is $2.50 — and left out of the volume
                # curve so a discount cannot move it.
                fixed_price = line.get("fixed_unit_price")
                if fixed_price is not None:
                    patch_data["unitPrice"] = float(fixed_price)
                    logger.info(
                        "PRICING [%s]: portal fixed unit price $%.2f",
                        line.get("part_number"), float(fixed_price),
                    )
                elif line.get("lineType") != "Comment" and db:
                    part_num = line["part_number"]
                    from app.services.pricing_service import _get_live_item
                    live = _get_live_item(part_num) or {}
                    posting_group = live.get("generalProductPostingGroupCode", "")
                    tier_prices_by_line_id[added_line["id"]] = {
                        "qty": line.get("quantity", 1),
                        "posting_group": posting_group,
                    }
                    logger.info(
                        f"PRICING [{part_num}]: trust BC SalesPriceLists "
                        f"(no portal-side override)"
                    )
                staff_price = line_price_override(staff_overrides, line)
                if staff_price is not None:
                    patch_data["unitPrice"] = staff_price
                    tier_prices_by_line_id.pop(added_line.get("id"), None)
                    logger.info(
                        "PRICE OVERRIDE [%s]: $%.2f",
                        line.get("part_number"), staff_price,
                    )

                if patch_data:
                    etag = added_line.get("@odata.etag", "*")
                    try:
                        bc_client.update_quote_line(
                            bc_quote_id,
                            added_line["id"],
                            etag,
                            patch_data,
                        )
                        logger.info(f"PATCH SUCCESS [{line['part_number']}]: {list(patch_data.keys())}")
                    except Exception as patch_err:
                        logger.error(f"PATCH FAILED [{line['part_number']}]: {patch_err}")

        except Exception as line_error:
            part_id = line.get("part_number", line.get("description", "unknown"))
            logger.warning(f"Failed to add line {part_id}: {line_error}")

            # ── PANEL: try stepping up to next biggest width in BC.
            line_category = line.get("category", "")
            if line_category == "panel":
                from app.services.bc_part_number_mapper import get_bc_mapper
                panel_mapper = get_bc_mapper()
                pn_parts = part_id.rsplit("-", 1)
                stepped_up = False
                if len(pn_parts) == 2:
                    pn_prefix = pn_parts[0]
                    width_code = pn_parts[1]
                    try:
                        orig_feet = int(width_code[:2])
                    except (ValueError, IndexError):
                        orig_feet = 0

                    for try_feet in range(orig_feet + 1, 31):
                        for try_inches in [0, 2]:
                            try_pn = f"{pn_prefix}-{try_feet:02d}{try_inches:02d}"
                            if try_pn in panel_mapper.bc_items:
                                logger.info(f"Panel {part_id} not in BC — stepped up to {try_pn}")
                                try:
                                    sub_data = {
                                        "lineType": "Item",
                                        "lineObjectNumber": try_pn,
                                        "description": line.get("description", ""),
                                        "quantity": line["quantity"],
                                    }
                                    added_sub = bc_client.add_quote_line(bc_quote_id, sub_data)
                                    lines_added += 1
                                    _track_door_line(line.get("door_index"), added_sub)
                                    stepped_up = True
                                except Exception:
                                    pass
                                break
                        if stepped_up:
                            break

                if not stepped_up:
                    # Don't delete the quote. A legal width with no stocked
                    # section (TX450 36'2") should keep the rest of the BOM
                    # and tell the office to add the section by hand.
                    desc = (line.get("description") or "").strip()
                    qty = line.get("quantity", 1)
                    logger.warning(
                        f"PANEL {part_id} not in BC and no larger size — "
                        f"keeping quote {bc_quote_number} with a MANUAL ENTRY comment"
                    )
                    try:
                        added_note = bc_client.add_quote_line(bc_quote_id, {
                            "lineType": "Comment",
                            "description": (
                                f"** MANUAL ENTRY REQUIRED: {desc} — part {part_id} "
                                f"(Qty {qty}) is not stocked in BC and no larger size exists. "
                                f"Office to add the section line. **"
                            ),
                        })
                        lines_added += 1
                        _track_door_line(line.get("door_index"), added_note)
                    except Exception as note_err:
                        logger.warning(
                            f"Could not add manual-entry comment for {part_id}: {note_err}"
                        )
                    lines_failed.append({
                        "part_number": part_id,
                        "error": str(line_error),
                        "category": "panel",
                        "manual_entry_required": True,
                    })
                    continue

            # ── Substitute lookup ──────────────────────────────────────────
            # 1) Deterministic step-up: if the SKU ends in a 4-digit width
            #    code, pick the smallest BC SKU with the same prefix and a
            #    LARGER width — never a smaller one. Catches PN80, PN10/12,
            #    PN20, PN70, PN97 and anything else size-keyed.
            # 2) Fallback to Claude for non-size-keyed parts (e.g. shafts,
            #    accessory items where AI similarity matching makes sense).
            ai_used = False
            substitute = None
            if line.get("lineType") != "Comment" and line.get("part_number"):
                from app.services.bc_part_number_mapper import get_bc_mapper
                from app.api.door_configurator import _next_bigger_width_skus
                mapper = get_bc_mapper()
                bigger_pn = _next_bigger_width_skus(line["part_number"], mapper.bc_items)
                if bigger_pn:
                    substitute = mapper.bc_items.get(bigger_pn) or {"number": bigger_pn}
                    if "number" not in substitute:
                        substitute = dict(substitute, number=bigger_pn)
                    logger.info(f"Step-up substitute: {line['part_number']} → {bigger_pn}")
                else:
                    from app.services.part_number_service import is_missing_light_wire_spring
                    if is_missing_light_wire_spring(line.get("part_number") or ""):
                        substitute = None
                    else:
                        substitute = _find_ai_substitute(
                            part_number=line["part_number"],
                            description=line.get("description", ""),
                            bc_items_cache=bc_items_cache,
                        )
                if substitute and substitute.get("number"):
                    try:
                        original_desc = line.get("description", "") or substitute.get('displayName', substitute['number'])
                        sub_line_data = {
                            "lineType": "Item",
                            "lineObjectNumber": substitute["number"],
                            "description": original_desc,
                            "quantity": line["quantity"],
                        }
                        added_sub = bc_client.add_quote_line(bc_quote_id, sub_line_data)
                        lines_added += 1
                        _track_door_line(line.get("door_index"), added_sub)
                        ai_used = True

                        # BC overwrites description with substitute's item card.
                        # PATCH to restore intended description + apply tier pricing.
                        sub_patch = {}
                        bc_sub_desc = added_sub.get("description", "")
                        if original_desc and bc_sub_desc != original_desc:
                            sub_patch["description"] = original_desc[:100]

                        # Trust BC for the substitute's price — it's a real BC
                        # SKU, so BC resolves it natively on POST (Customer →
                        # Price Group → All → Item card). Never override with the
                        # legacy margin engine; matches the rest of this path.
                        if sub_patch:
                            etag = added_sub.get("@odata.etag", "*")
                            bc_client.update_quote_line(
                                bc_quote_id,
                                added_sub["id"],
                                etag,
                                sub_patch,
                            )

                        logger.info(
                            f"AI substitute added: {line['part_number']} → "
                            f"{substitute['number']} ({substitute.get('displayName')})"
                        )
                    except Exception as sub_err:
                        logger.warning(
                            f"AI substitute {substitute['number']} also failed: {sub_err}"
                        )

            # ── Comment fallback (only if AI matching didn't succeed) ────────
            if not ai_used and line.get("lineType") != "Comment" and line.get("part_number"):
                try:
                    comment_line = {
                        "lineType": "Comment",
                        "description": f"{line['part_number']} - {line.get('description', '')} (Qty: {line['quantity']})",
                    }
                    added_fallback = bc_client.add_quote_line(bc_quote_id, comment_line)
                    lines_added += 1
                    _track_door_line(line.get("door_index"), added_fallback)
                    lines_failed.append({
                        "part_number": line.get("part_number"),
                        "description": line.get("description", ""),
                        "error": str(line_error),
                        "fallback": "comment",
                    })
                except Exception:
                    lines_failed.append({
                        "part_number": line.get("part_number"),
                        "description": line.get("description", ""),
                        "error": str(line_error),
                        "fallback": "failed",
                    })
            elif not ai_used:
                lines_failed.append({
                    "part_number": part_id,
                    "error": str(line_error),
                })

    # Step 4a: Equalize LH/RH cone prices to the higher of the two item-card
    # prices. Retired universal -01 prices are not part of the pair.
    try:
        _equalize_cone_prices(bc_quote_id)
    except Exception as cone_err:
        logger.warning(f"Could not equalize cone prices: {cone_err}")

    # Step 4b: Fetch pricing back from BC
    pricing = None
    line_pricing = []
    try:
        updated_quote = bc_client.get_sales_quote(bc_quote_id)
        quote_lines = bc_client.get_quote_lines(bc_quote_id)

        subtotal = updated_quote.get("totalAmountExcludingTax", 0)
        total_with_tax = updated_quote.get("totalAmountIncludingTax", 0)
        tax_amount = total_with_tax - subtotal

        pricing = {
            "subtotal": round(subtotal, 2),
            "tax": round(tax_amount, 2),
            "total": round(total_with_tax, 2),
            "currency": "CAD",
        }

        # Build a price lookup from BC's returned lines keyed by part number.
        # BC may not return Comment-type lines in salesQuoteLines, so we rebuild
        # line_pricing from all_lines (which preserves Comment delimiters) and
        # enrich Item lines with the actual BC prices.
        bc_price_lookup = {}
        for ql in quote_lines:
            obj_num = ql.get("lineObjectNumber", "")
            if obj_num and obj_num not in bc_price_lookup:
                bc_price_lookup[obj_num] = {
                    "unit_price": ql.get("unitPrice", 0),
                }

        for line in all_lines:
            if line.get("lineType") == "Comment":
                # Window/note comments stay inside the current door group;
                # only door description comments act as group delimiters.
                ltype = "Note" if line.get("is_note") else "Comment"
                held = bool(line.get("_held_for_review"))
                line_pricing.append({
                    "line_type": ltype,
                    "part_number": "",
                    "description": line["description"],
                    "quantity": line.get("quantity", 0) if held else 0,
                    "unit_price": None if held else 0,
                    "line_total": None if held else 0,
                    **({"unpriced": True, "held_for_review": True} if held else {}),
                })
            else:
                part_num = line.get("part_number", "")
                qty = line.get("quantity", 1)
                from app.services.part_number_service import unpriced_light_wire_row
                held = unpriced_light_wire_row(line)
                if held is not None:
                    line_pricing.append(held)
                    continue
                unit_price = bc_price_lookup.get(part_num, {}).get("unit_price", 0)
                line_pricing.append({
                    "line_type": "Item",
                    "part_number": part_num,
                    "description": line.get("description", ""),
                    "quantity": qty,
                    "unit_price": unit_price,
                    "line_total": round(unit_price * qty, 2),
                })

    except Exception as pricing_error:
        logger.warning(f"Could not fetch pricing for quote {bc_quote_number}: {pricing_error}")

    # Step 4c: Escalating margin (client-specific volume discount).
    # DISABLED by default — set AppSettings.pricing_enable_volume_curve = True
    # to re-enable once BC costing is reconciled. Until then BC's resolved
    # Sales Price stands as-is and we don't apply any portal-side discount.
    escalating_result = None
    if enable_volume_curve and tier_prices_by_line_id and db:
        try:
            from app.services.escalating_margin_service import get_escalating_margin
            bc_cust_for_esc = db.query(BCCustomer).filter(
                BCCustomer.bc_customer_id == bc_customer_id
            ).first()
            customer_display_name = bc_cust_for_esc.company_name if bc_cust_for_esc else ""
            esc_profile = get_escalating_margin(customer_display_name)

            if esc_profile:
                # Re-fetch lines so we read BC's resolved unitPrice (post-
                # SalesPriceLists). Aluminum lines bypass the curve entirely.
                esc_quote_lines = bc_client.get_quote_lines(bc_quote_id)
                # Index by line_id for split + multiplier application
                lines_indexed = {}
                for ql in esc_quote_lines:
                    line_id = ql.get("id")
                    if line_id and line_id in tier_prices_by_line_id:
                        lines_indexed[line_id] = {
                            "price": ql.get("unitPrice") or 0,
                            "qty": tier_prices_by_line_id[line_id]["qty"],
                            "posting_group": tier_prices_by_line_id[line_id]["posting_group"],
                            "etag": ql.get("@odata.etag", "*"),
                            "part_num": ql.get("lineObjectNumber", ""),
                        }
                curve_lines, excluded_lines = esc_profile.split_lines(lines_indexed)
                tier_subtotal = sum(lp["price"] * lp["qty"] for lp in curve_lines.values())
                esc_calc = esc_profile.calculate(tier_subtotal)
                multiplier = esc_calc["multiplier"]

                if multiplier < 1.0:
                    logger.info(
                        f"Applying escalating margin [{esc_profile.name}]: "
                        f"BC-resolved subtotal ${tier_subtotal:,.0f} × {multiplier:.4f} "
                        f"({len(excluded_lines)} aluminum line(s) excluded)"
                    )

                    for line_id, lp in curve_lines.items():
                        bc_price = lp["price"]
                        adj_price = round(bc_price * multiplier, 2)
                        try:
                            bc_client.update_quote_line(
                                bc_quote_id, line_id, lp["etag"],
                                {"unitPrice": adj_price},
                            )
                        except Exception as esc_patch_err:
                            logger.warning(
                                f"Escalating margin PATCH failed for "
                                f"{lp['part_num']}: {esc_patch_err}"
                            )

                    # Add a comment noting the volume discount
                    try:
                        added_vol_comment = bc_client.add_quote_line(bc_quote_id, {
                            "lineType": "Comment",
                            "description": (
                                f"** VOLUME PRICING: {esc_profile.name} — "
                                f"{esc_calc['discount_pct']:.1f}% volume discount applied **"
                            ),
                        })
                        _track_shared_line("volume_discount", added_vol_comment)
                    except Exception:
                        pass

                    # Re-fetch pricing totals after adjustment
                    try:
                        updated = bc_client.get_sales_quote(bc_quote_id)
                        pricing["subtotal"] = round(updated.get("totalAmountExcludingTax", 0), 2)
                        pricing["total"] = round(updated.get("totalAmountIncludingTax", 0), 2)
                        pricing["tax"] = round(pricing["total"] - pricing["subtotal"], 2)
                    except Exception:
                        pass

                    escalating_result = esc_calc
        except Exception as esc_err:
            logger.warning(f"Escalating margin check failed: {esc_err}")

    # Step 5: Add freight line if delivery.
    # Skip entirely for home-builder accounts — their INSTALLATION line already
    # bills per-km crew travel, so freight would charge the same trip twice.
    freight_info = None
    charge_freight = bool(door_freight_slots) or (
        db and not _account_provides_install(customer_user_id, db)
    )
    if pricing and charge_freight:
        try:
            # Get customer province
            customer_province = None
            bc_cust = None
            if db:
                bc_cust = db.query(BCCustomer).filter(
                    BCCustomer.bc_customer_id == bc_customer_id
                ).first()
                if bc_cust and bc_cust.address:
                    customer_province = bc_cust.address.get("province")

            freight = apply_freight_override(
                calculate_freight(
                    product_subtotal=pricing["subtotal"],
                    province=customer_province,
                    delivery_type=delivery_type,
                    db=db,
                    freight_policy=customer_freight_policy(bc_cust),
                ),
                freight_amount,
            )
            freight_info = freight
            freight_added = False
            if freight.get("skip") and door_freight_slots:
                for slot in door_freight_slots:
                    try:
                        bc_client.delete_quote_line(bc_quote_id, slot["id"])
                    except Exception as del_err:
                        logger.warning(f"Could not drop waived freight line: {del_err}")
                door_freight_slots = []

            if not freight["skip"] and freight["amount"] > 0 and door_freight_slots:
                try:
                    priced_lines = bc_client.get_quote_lines(bc_quote_id)
                except Exception:
                    priced_lines = []
                amounts = door_freight_amounts(
                    priced_lines, door_freight_slots, door_product_ids, freight["amount"],
                )
                for slot, amount in zip(door_freight_slots, amounts):
                    if amount <= 0:
                        try:
                            bc_client.delete_quote_line(bc_quote_id, slot["id"])
                        except Exception as del_err:
                            logger.warning(f"Could not drop zero freight line: {del_err}")
                        continue
                    try:
                        bc_client.update_quote_line(
                            bc_quote_id, slot["id"], "*",
                            {
                                "unitPrice": amount,
                                "description": freight["description"][:100],
                            },
                        )
                        freight_added = True
                        logger.info(
                            f"Door freight ${amount:.2f} under door {slot.get('door_index')}"
                        )
                        if slot.get("sequence"):
                            _set_output_true(
                                bc_quote_number,
                                {"sequence": slot["sequence"]},
                                label="freight",
                            )
                    except Exception as patch_err:
                        logger.warning(f"Could not price door freight: {patch_err}")
                line_pricing = apply_freight_to_line_pricing(
                    line_pricing, amounts, freight["description"],
                )
            elif not freight["skip"] and freight["amount"] > 0:
                freight_config = get_freight_config(db)
                freight_item = freight_config.get("freight_item_number", "FREIGHT")
                freight_added = False

                # Try adding as Item line
                try:
                    freight_line_data = {
                        "lineType": "Item",
                        "lineObjectNumber": freight_item,
                        "description": freight["description"],
                        "quantity": 1,
                    }
                    added_freight = bc_client.add_quote_line(bc_quote_id, freight_line_data)
                    etag = added_freight.get("@odata.etag", "*")
                    bc_client.update_quote_line(
                        bc_quote_id,
                        added_freight["id"],
                        etag,
                        {"unitPrice": freight["amount"]},
                    )
                    _track_shared_line("freight", added_freight)
                    _set_output_true(bc_quote_number, added_freight, label="freight")
                    freight_added = True
                    logger.info(f"Added freight line: ${freight['amount']:.2f} ({freight['description']})")
                except Exception as freight_item_err:
                    logger.warning(f"Could not add freight as Item '{freight_item}': {freight_item_err}")

                    if freight_config.get("fallback_to_comment", True):
                        try:
                            comment_data = {
                                "lineType": "Comment",
                                "description": f"{freight['description']}: ${freight['amount']:.2f}",
                            }
                            added_freight_comment = bc_client.add_quote_line(bc_quote_id, comment_data)
                            _track_shared_line("freight", added_freight_comment)
                            freight_added = True
                            logger.info(f"Added freight as comment fallback: ${freight['amount']:.2f}")
                        except Exception as comment_err:
                            logger.warning(f"Could not add freight as comment: {comment_err}")

                # Re-fetch totals if freight was added
                if freight_added:
                    try:
                        updated_quote = bc_client.get_sales_quote(bc_quote_id)
                        subtotal = updated_quote.get("totalAmountExcludingTax", 0)
                        total_with_tax = updated_quote.get("totalAmountIncludingTax", 0)
                        tax_amount = total_with_tax - subtotal
                        pricing = {
                            "subtotal": round(subtotal, 2),
                            "tax": round(tax_amount, 2),
                            "total": round(total_with_tax, 2),
                            "currency": "CAD",
                        }
                    except Exception as refetch_err:
                        logger.warning(f"Could not re-fetch totals after freight: {refetch_err}")

            if freight_added:
                note = add_freight_estimate_note(bc_client, bc_quote_id)
                if note:
                    lines_added += 1
                    _track_shared_line("freight", note)
                try:
                    updated_quote = bc_client.get_sales_quote(bc_quote_id)
                    subtotal = updated_quote.get("totalAmountExcludingTax", 0)
                    total_with_tax = updated_quote.get("totalAmountIncludingTax", 0)
                    pricing = {
                        "subtotal": round(subtotal, 2),
                        "tax": round(total_with_tax - subtotal, 2),
                        "total": round(total_with_tax, 2),
                        "currency": "CAD",
                    }
                except Exception as refetch_err:
                    logger.warning(f"Could not re-fetch totals after freight: {refetch_err}")

        except Exception as freight_err:
            logger.warning(f"Could not calculate/add freight: {freight_err}")

    # Step 6: Add installation block for home builder customers.
    # Builder install pricing is a single sum-total across the quote,
    # not a per-door breakdown — see install_pricing_service for the model.
    install_info = None
    if customer_user_id and db:
        try:
            from app.services.install_pricing_service import install_pricing_service
            from app.db.models import User as UserModel

            customer_user = db.query(UserModel).filter(UserModel.id == customer_user_id).first()
            account_type = getattr(customer_user, 'account_type', None) if customer_user else None

            if account_type == 'home_builder':
                install_town = doors[0].get("installTown") if doors else None
                install_result = install_pricing_service.calculate_total_install_price(
                    customer_id=customer_user_id,
                    doors=doors,
                    town=install_town,
                    db=db,
                )
                _add_install_block(
                    bc_quote_id=bc_quote_id,
                    bc_quote_number=bc_quote_number,
                    install_result=install_result,
                    track_shared=_track_shared_line,
                )
                install_info = install_result

                # Re-fetch totals so the response reflects the install block.
                try:
                    updated_quote = bc_client.get_sales_quote(bc_quote_id)
                    subtotal = updated_quote.get("totalAmountExcludingTax", 0)
                    total_with_tax = updated_quote.get("totalAmountIncludingTax", 0)
                    pricing = {
                        "subtotal": round(subtotal, 2),
                        "tax": round(total_with_tax - subtotal, 2),
                        "total": round(total_with_tax, 2),
                        "currency": "CAD",
                    }
                except Exception:
                    pass
                logger.info(
                    f"Install block added to quote {bc_quote_number}: "
                    f"${install_result['grand_total']:.2f} "
                    f"({install_result['total_sqft']:.0f} sqft, town={install_town!r})"
                )

        except Exception as install_err:
            logger.warning(f"Could not add installation pricing: {install_err}")

    # Save snapshot for quote review system
    try:
        door_configs_summary = [
            {
                "series": d.get("doorSeries"), "type": d.get("doorType"),
                "width": d.get("doorWidth"), "height": d.get("doorHeight"),
                "count": d.get("doorCount", 1), "color": d.get("panelColor"),
            }
            for d in doors
        ]
        save_quote_snapshot(
            db=db,
            bc_quote_id=bc_quote_id,
            bc_quote_number=bc_quote_number,
            source="customer",
            all_lines=all_lines,
            line_pricing=line_pricing if line_pricing else None,
            pricing_totals=pricing,
            door_configs=door_configs_summary,
            bc_customer_id=bc_customer_id,
            pricing_tier=pricing_tier,
            saved_config_id=config_id,
        )
    except Exception as snap_err:
        logger.warning(f"Could not save quote snapshot: {snap_err}")

    # Log pricing failures for admin visibility (not shown to customers)
    if lines_failed:
        failed_parts = [f"{f.get('part_number', '?')} ({f.get('fallback', 'failed')})" for f in lines_failed]
        logger.warning(
            f"Quote {bc_quote_number}: {len(lines_failed)} item(s) could not be priced: "
            f"{', '.join(failed_parts)}"
        )

    annotate_customer_groups(line_pricing, all_lines)

    return {
        "bc_quote_id": bc_quote_id,
        "bc_quote_number": bc_quote_number,
        "lines_added": lines_added,
        "lines_failed": lines_failed if lines_failed else None,
        "pricing": pricing,
        "line_pricing": line_pricing if line_pricing else None,
        "door_results": door_results,
        "freight": freight_info,
        "escalating_margin": escalating_result,
        "line_map": line_map,
    }


def _has_sales_order_for_quote(config: SavedQuoteConfig, db: Session) -> bool:
    """Returns True if a SalesOrder has been placed against this quote. Order placement
    is the true edit lock — a quote can be freely edited until it becomes an order."""
    if not config.bc_quote_number:
        return False
    return db.query(SalesOrder).filter(
        SalesOrder.bc_quote_number == config.bc_quote_number
    ).first() is not None


def _diff_doors(old_doors: List[dict], new_doors: List[dict]) -> Dict[str, Any]:
    """Diff old vs new door configs.

    Identity-based when every door carries a `door_uid` — so reordering or
    inserting a door doesn't trigger spurious BC line regeneration.
    Falls back to position-based (legacy) when any uid is missing.

    Returns a dict with 1-based positions:
      changed: NEW positions whose uid existed in old but content differs
      added:   NEW positions whose uid is new
      removed: OLD positions whose uid is no longer present
      moved:   list of (old_pos, new_pos) — uid unchanged, content unchanged,
               but the door shifted position; pure line_map remap, no BC writes
    """
    def _content_only(d: dict) -> dict:
        # Compare door content WITHOUT the uid (the uid is identity, not content).
        return {k: v for k, v in d.items() if k != "door_uid"}

    have_all_uids = (
        bool(old_doors) and bool(new_doors)
        and all(d.get("door_uid") for d in old_doors)
        and all(d.get("door_uid") for d in new_doors)
    )

    if not have_all_uids:
        # Legacy positional diff
        changed: List[int] = []
        added: List[int] = []
        removed: List[int] = []
        max_len = max(len(old_doors), len(new_doors))
        for i in range(max_len):
            old = old_doors[i] if i < len(old_doors) else None
            new = new_doors[i] if i < len(new_doors) else None
            idx = i + 1
            if old is None:
                added.append(idx)
            elif new is None:
                removed.append(idx)
            elif _content_only(old) != _content_only(new):
                changed.append(idx)
        return {"changed": changed, "added": added, "removed": removed, "moved": []}

    # Identity-based diff
    old_by_uid = {d["door_uid"]: (i + 1, d) for i, d in enumerate(old_doors)}
    new_by_uid = {d["door_uid"]: (i + 1, d) for i, d in enumerate(new_doors)}

    changed = []
    added = []
    removed = []
    moved: List[Tuple[int, int]] = []

    for uid, (new_pos, new_d) in new_by_uid.items():
        if uid not in old_by_uid:
            added.append(new_pos)
        else:
            old_pos, old_d = old_by_uid[uid]
            if _content_only(old_d) != _content_only(new_d):
                changed.append(new_pos)
            elif old_pos != new_pos:
                moved.append((old_pos, new_pos))

    for uid, (old_pos, _) in old_by_uid.items():
        if uid not in new_by_uid:
            removed.append(old_pos)

    return {"changed": changed, "added": added, "removed": removed, "moved": moved}


def _set_output_true(bc_quote_number: str, added_line: dict, label: str = "line") -> None:
    """Flip BC's Output flag on so the line shows on printed quotes.
    Silent on failure — Output is cosmetic, never abort the quote over it."""
    seq = (added_line or {}).get("sequence")
    if not seq:
        return
    try:
        bc_client.set_quote_line_output(bc_quote_number, seq, output=True)
    except Exception as e:
        logger.warning(f"Failed to set Output flag on {label}: {e}")


def _add_install_block(
    *,
    bc_quote_id: str,
    bc_quote_number: str,
    install_result: dict,
    track_shared: callable,
) -> List[str]:
    """
    Append the installation as a SINGLE consolidated line on the BC quote.
    One Item INSTALLATION line carrying the grand total (base install + lift
    fee + per diem + operator add-on + travel) — no breakdown lines, no
    header comment. Output=True so it prints on the customer-facing quote.

    Returns the list of BC line IDs created so the caller can store them
    in line_map.shared.install.
    """
    added_ids: List[str] = []
    if not install_result or install_result.get("grand_total", 0) <= 0:
        return added_ids

    total = install_result["grand_total"]

    desc = install_pricing_service.build_install_description(install_result)

    travel_warn = install_pricing_service.travel_warning(install_result)
    if travel_warn:
        try:
            warn = bc_client.add_quote_line(bc_quote_id, {
                "lineType": "Comment", "description": travel_warn,
            })
            if warn.get("id"):
                added_ids.append(warn["id"])
                track_shared("install", warn)
        except Exception as warn_err:
            logger.warning(f"Could not add travel warning comment: {warn_err}")

    try:
        line = bc_client.add_quote_line(bc_quote_id, {
            "lineType": "Item",
            "lineObjectNumber": "INSTALLATION",
            "description": desc[:100],
            "quantity": 1,
        })
        etag = line.get("@odata.etag", "*")
        bc_client.update_quote_line(bc_quote_id, line["id"], etag, {"unitPrice": total})
        if line.get("id"):
            added_ids.append(line["id"])
            track_shared("install", line)
        _set_output_true(bc_quote_number, line, label="installation")
    except Exception as e:
        logger.warning(f"Could not add INSTALLATION item: {e}")
        try:
            fb = bc_client.add_quote_line(bc_quote_id, {
                "lineType": "Comment",
                "description": f"{desc}: ${total:.2f}",
            })
            if fb.get("id"):
                added_ids.append(fb["id"])
                track_shared("install", fb)
            _set_output_true(bc_quote_number, fb, label="installation (comment fallback)")
        except Exception:
            pass

    return added_ids


def _delete_bc_lines(bc_quote_id: str, line_ids: List[str]) -> int:
    """Best-effort delete of BC lines. Logs failures, doesn't raise."""
    deleted = 0
    for line_id in line_ids:
        try:
            bc_client.delete_quote_line(bc_quote_id, line_id)
            deleted += 1
        except Exception as e:
            logger.warning(f"Could not delete BC line {line_id}: {e}")
    return deleted


def _sweep_freight_lines(bc_quote_id: str, freight_item: str = "FREIGHT") -> int:
    """
    Delete every freight line currently on the BC quote, regardless of whether
    it's tracked in line_map. Catches stale freight from a delivery→pickup flip,
    repeated edits where line_map missed the previous freight, or freight added
    by a code path that didn't update line_map. Required because the freight
    recompute reads `totalAmountExcludingTax` and would compound any leftover
    freight into the new freight amount (× 1.05 per round).
    """
    try:
        existing = bc_client.get_quote_lines(bc_quote_id)
    except Exception as e:
        logger.warning(f"Freight sweep — could not list quote lines: {e}")
        return 0
    stale_ids = []
    for ln in existing:
        if (ln.get("lineObjectNumber") or "").strip().upper() == freight_item.upper():
            stale_ids.append(ln["id"])
            continue
        # Catch the comment-fallback variant too: descriptions added by the
        # fallback path begin with "Freight (".
        desc = (ln.get("description") or "").strip()
        if ln.get("lineType") == "Comment" and (
            desc.lower().startswith("freight (") or is_freight_note_text(desc)
        ):
            stale_ids.append(ln["id"])
    if stale_ids:
        deleted = _delete_bc_lines(bc_quote_id, stale_ids)
        logger.info(f"Freight sweep on quote {bc_quote_id}: deleted {deleted}/{len(stale_ids)} freight line(s)")
        return deleted
    return 0


def _build_door_config_dict(door: dict, is_home_builder: bool = False) -> dict:
    """Build the config_dict passed to get_parts_for_door_config. Matches the shape
    used in _generate_bc_quote_with_items step 1.

    is_home_builder comes from the account, not the door — it gates the
    perforated back-hang angle the same way it gates install and freight."""
    return {
        "includePerforatedAngle": is_home_builder,
        "doorType": door.get("doorType", "residential"),
        "doorSeries": door.get("doorSeries"),
        "doorWidth": door.get("doorWidth"),
        "doorHeight": door.get("doorHeight"),
        "doorCount": door.get("doorCount", 1),
        "panelColor": door.get("panelColor", "WHITE"),
        "panelDesign": door.get("panelDesign", "SHXL"),
        "windowInsert": door.get("windowInsert") if door.get("hasWindows") else None,
        "windowSize": door.get("windowSize", "long"),
        "windowPositions": door.get("windowPositions", []),
        "windowCount": (door.get("windowCount") or (
            len(door.get("windowPositions", [])) if door.get("windowPositions")
            else (door.get("windowQty", 0) if door.get("windowQty")
                  else (1 if (door.get("hasWindows") and door.get("windowSection")) else 0))
        )) if door.get("hasWindows") else 0,
        "windowSection": door.get("windowSection"),
        "windowQty": door.get("windowQty", 0) if door.get("hasWindows") else 0,
        "windowPanels": door.get("windowPanels") if door.get("hasWindows") else None,
        "windowFrameColor": door.get("windowFrameColor", "BLACK"),
        "glazingType": door.get("glazingType"),
        "glassPaneType": door.get("glassPaneType"),
        "glassType": door.get("glassType", "ANNEALED"),
        "glassColor": door.get("glassColor"),
        "trackRadius": door.get("trackRadius", "15"),
        "trackThickness": _door_track_thickness(door),
        "trackMount": door.get("trackMount", "bracket"),
        "mountSurface": door.get("mountSurface", "wood"),
        "liftType": door.get("liftType", "standard"),
        "highLiftInches": door.get("highLiftInches"),
        "lhrMount": door.get("lhrMount", "front"),
        "hardware": door.get("hardware", {}),
        "operator": door.get("operator"),
        "operatorAccessories": door.get("operatorAccessories", []),
        "chainHoist": door.get("chainHoist"),
        "targetCycles": door.get("targetCycles", 10000),
        "shaftType": door.get("shaftType", "auto"),
        "astragalSize": door.get("astragalSize", door.get("astragal_size")),
    }


def _edit_bc_quote_lines(
    config: SavedQuoteConfig,
    new_config_data: dict,
    bc_customer_id: str,
    pricing_tier: str,
    db: Session,
    customer_user_id: int,
    delivery_type: str = "delivery",
) -> Dict[str, Any]:
    """
    Edit an existing BC sales quote, keeping the same quote id and number.

    Any add, remove, resize, or reorder rebuilds every remaining door and
    posts one freight line after the last door. WRAP stays with its door.
    ``quote_line_layout_v2`` also lifts operators out of the door packages.
    Pickup quotes are rebuilt without freight lines. A PO-only edit does not
    touch lines.

    Escalating margin is NOT recomputed here (customer clicks "Refresh Pricing"
    for that — which rebuilds the whole quote from scratch).
    """
    if not bc_customer_id or str(bc_customer_id).startswith("TEMP-"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Your account is not yet linked to our business system. "
                "Please contact OPENDC support to finish setting up your account."
            ),
        )

    if isinstance(new_config_data, dict):
        new_config_data = _strip_customer_price_controls(new_config_data)
    staff_overrides, freight_amount = customer_quote_adjustments(config)
    previous_item_prices = []

    bc_quote_id = config.bc_quote_id
    bc_quote_number = config.bc_quote_number
    if not bc_quote_id:
        raise HTTPException(400, "Quote has no BC reference to edit")

    # Keep External Document No. in sync with the customer's PO. The PO is
    # stamped when the customer types one. PORTAL-<id> is never written.
    # Non-fatal: never fail an edit over it.
    new_po = str((new_config_data or {}).get("poNumber") or "").strip()
    old_po = str((config.config_data or {}).get("poNumber") or "").strip()
    if new_po and new_po != old_po and not new_po.upper().startswith("PORTAL-"):
        try:
            bc_client.update_sales_quote(bc_quote_id, {"externalDocumentNumber": new_po[:35]})
            logger.info(f"Updated External Document No. on {bc_quote_number} to '{new_po}'")
        except Exception as po_err:
            logger.warning(f"Could not update External Document No. on {bc_quote_number}: {po_err}")

    old_doors = (config.config_data or {}).get("doors", [])
    new_doors = _validate_doors_config(new_config_data)
    # Saved quotes carry an id. Unit-test stand-ins do not, and they keep
    # the doors they posted.
    if getattr(config, "id", None) is not None:
        new_doors, delivery_type = _apply_portal_profile(
            db, bc_customer_id, new_doors, delivery_type, config.id
        )
    if isinstance(new_config_data, dict):
        new_config_data["doors"] = new_doors
        saved = config.config_data or {}
        if saved.get("field_sources") is not None:
            new_config_data["field_sources"] = saved.get("field_sources")
        if saved.get("deviations") is not None:
            new_config_data["deviations"] = saved.get("deviations")

    diff = _diff_doors(old_doors, new_doors)
    logger.info(f"Edit diff for quote {bc_quote_number}: {diff}")

    # Load existing line_map (tolerate legacy configs without one)
    line_map = config.bc_line_map or {"doors": {}, "shared": {}}
    line_map.setdefault("doors", {})
    line_map.setdefault("shared", {})

    indices_to_regenerate = sorted(set(diff["changed"] + diff["added"]))
    indices_to_delete = sorted(set(diff["changed"] + diff["removed"]))
    moves = diff.get("moved") or []
    # Rebuild every remaining door when the package set changes. Appending
    # only the edited door would leave the other doors' freight behind and
    # put a single freight line at the bottom.
    rebuild_all = bool(indices_to_regenerate or indices_to_delete or moves)

    # Same builder gate the create path uses, so an edit can't silently drop
    # (or add) the perforated back-hang angle on regenerated doors.
    provides_install = _account_provides_install(customer_user_id, db)

    # ── Step 1 (precompute): Build new line dicts BEFORE touching BC ────────
    # Doing precompute first means a failure here (bad part numbers, BC
    # spring-inventory fetch error, etc.) raises cleanly without leaving the
    # BC quote in a half-deleted state. Only after precompute succeeds do we
    # commit to the destructive delete-then-recreate sequence below.
    try:
        spring_inventory = get_bc_spring_inventory()
    except Exception as inv_err:
        logger.error(f"Pre-edit spring inventory fetch failed: {inv_err}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not reach BC to validate edit. No changes were made — please try again.",
        )

    all_new_lines: List[dict] = []
    door_results: List[dict] = []
    aluminum_panel_categories = {
        "aluminum_section", "aluminum_glazing", "aluminum_glass",
        "v130g_section", "v130g_glass",
    }

    build_indices = list(range(1, len(new_doors) + 1)) if rebuild_all else []
    price_overrides = _portal_price_overrides(db)
    for door_index in build_indices:
        door = new_doors[door_index - 1]
        door_desc = _format_door_description(door)

        all_new_lines.append({
            "lineType": "Comment", "description": door_desc, "category": "COMMENT",
            "door_index": door_index, "is_door_desc": True,
        })

        _mount_note = _mount_surface_note(door)
        if _mount_note:
            all_new_lines.append({
                "lineType": "Comment",
                "description": _mount_note,
                "category": "COMMENT", "door_index": door_index, "is_note": True,
            })

        if door.get("doorType") == "aluminium":
            from app.services.part_number_service import format_aluminum_section_comment
            all_new_lines.append({
                "lineType": "Comment",
                "description": format_aluminum_section_comment(
                    door.get("doorHeight", 84),
                    door.get("doorWidth", 96),
                    door.get("glassPocketsPerSection"),
                ),
                "category": "COMMENT", "door_index": door_index, "is_note": True,
            })

        config_dict = _build_door_config_dict(door, is_home_builder=provides_install)
        try:
            door_parts = get_parts_for_door_config(config_dict, spring_inventory=spring_inventory)
            parts_list = door_parts.get("parts_list", [])
            sorted_parts = _sort_parts_by_category(parts_list)
            _apply_portal_price_overrides(sorted_parts, door, price_overrides, bc_customer_id, db)
            part_door_type = config_dict.get("doorType", "residential")
            window_note_emitted = False

            for part in sorted_parts:
                part["door_index"] = door_index
                cat = part.get("category", "")
                if cat in aluminum_panel_categories:
                    part["door_type"] = "aluminium"
                elif part_door_type == "aluminium" and cat not in aluminum_panel_categories:
                    part["door_type"] = "commercial"
                else:
                    part["door_type"] = part_door_type
                # The "comment" category is the legacy duplicate door-header
                # note generated by part_number_service. customer_portal /
                # door_configurator already render the canonical
                # _format_door_description header; skip the duplicate.
                if part.get("category") == "comment":
                    continue
                if part.get("category") in ("spring_comment", "spring_warning", "highlift_comment", "glazing_comment", "sizing_warning"):
                    part["lineType"] = "Comment"
                    part["is_note"] = True
                all_new_lines.append(part)
                if not window_note_emitted and part.get("notes") and part.get("category") in ("window", "commercial_window"):
                    window_note_emitted = True
                    all_new_lines.append({
                        "lineType": "Comment", "description": part["notes"],
                        "category": "COMMENT", "door_index": door_index, "is_note": True,
                    })

            door_results.append({
                "door_index": door_index, "door_description": door_desc,
                "parts_count": len(parts_list), "success": True,
            })
        except Exception as e:
            logger.warning(f"Failed to get parts for door {door_index}: {e}")
            door_results.append({
                "door_index": door_index, "door_description": door_desc,
                "parts_count": 0, "success": False, "error": str(e),
            })

        # WRAP stays inside the door. Freight placement depends on the layout
        # flag and is applied once the door list is complete.

    layout_v2 = False
    if rebuild_all:
        include_freight = (delivery_type or "").lower() != "pickup" and not provides_install
        freight_item = "FREIGHT"
        if include_freight and db:
            try:
                freight_item = get_freight_config(db).get("freight_item_number", "FREIGHT")
            except Exception:
                freight_item = "FREIGHT"
        all_new_lines, layout_v2 = apply_quote_line_layout(
            all_new_lines,
            db=db,
            include_freight=include_freight,
            freight_item=freight_item,
        )

    # Missing .192/.207 springs are review comments, same as a first create.
    # Posting them as items fails in BC and the generic fallback hides the SKU.
    from app.services.part_number_service import hold_missing_light_wire_line
    for line in all_new_lines:
        hold_missing_light_wire_line(line)

    # Warm BC cost cache for regenerated parts
    item_pns = [l["part_number"] for l in all_new_lines if l.get("part_number") and not l.get("is_door_freight") and not l.get("_held_for_review")]
    if item_pns:
        warm_bc_cost_cache(item_pns)

    lines_added = 0
    lines_failed: List[dict] = []
    door_freight_slots: List[dict] = []
    door_product_ids: Dict[Any, List[str]] = {}
    door_order: List[Any] = []

    if rebuild_all:
        # Delete every door's lines, then shared freight/install, then any
        # freight the line map missed. The rebuild posts one freight line
        # after the last door. WRAP stays at the end of each door package.
        try:
            previous_item_prices = snapshot_priced_items(bc_client.get_quote_lines(bc_quote_id))
        except Exception as snap_err:
            logger.warning(f"Could not read prices before edit: {snap_err}")
            previous_item_prices = []
        stale_ids: List[str] = []
        for ids in line_map["doors"].values():
            stale_ids.extend(ids)
        if stale_ids:
            _delete_bc_lines(bc_quote_id, stale_ids)
        line_map["doors"] = {}
        for bucket, line_ids in list(line_map["shared"].items()):
            _delete_bc_lines(bc_quote_id, line_ids)
        line_map["shared"] = {}
        try:
            freight_item_no = get_freight_config(db).get("freight_item_number", "FREIGHT") if db else "FREIGHT"
        except Exception:
            freight_item_no = "FREIGHT"
        _sweep_freight_lines(bc_quote_id, freight_item=freight_item_no)
    elif (delivery_type or "").lower() == "pickup":
        # Same doors, now pickup: drop the per-door freight lines. WRAP is
        # already the last line of each door, so the packages stay intact.
        try:
            freight_item_no = get_freight_config(db).get("freight_item_number", "FREIGHT") if db else "FREIGHT"
        except Exception:
            freight_item_no = "FREIGHT"
        _sweep_freight_lines(bc_quote_id, freight_item=freight_item_no)
        line_map["shared"].pop("freight", None)

    # ── Push rebuilt lines. A no-op edit (PO only) posts nothing. ───────────
    for line in all_new_lines:
        try:
            if line.get("lineType") == "Comment":
                line_data = {"lineType": "Comment", "description": line["description"]}
            else:
                line_data = {
                    "lineType": "Item",
                    "lineObjectNumber": line["part_number"],
                    "description": line.get("description", ""),
                    "quantity": line["quantity"],
                }
            added_line = bc_client.add_quote_line(bc_quote_id, line_data)
            lines_added += 1
            remember_added_door_line(
                line, added_line, door_order, door_product_ids, door_freight_slots,
            )
            di = line.get("door_index")
            if line.get("is_door_freight"):
                if added_line and added_line.get("id"):
                    line_map["shared"].setdefault("freight", []).append(added_line["id"])
            elif di and added_line and added_line.get("id"):
                line_map["doors"].setdefault(str(di), []).append(added_line["id"])

            needs_output = line_needs_output(line, layout_v2=layout_v2)
            if needs_output and added_line.get("sequence"):
                try:
                    bc_client.set_quote_line_output(bc_quote_number, added_line["sequence"], output=True)
                except Exception as out_err:
                    logger.warning(f"Failed to set Output flag on line: {out_err}")

            if line.get("lineType") != "Comment":
                patch_data = {}
                intended_desc = line.get("description", "")
                if intended_desc and added_line.get("description", "") != intended_desc:
                    patch_data["description"] = intended_desc[:100]
                # Catalog lines keep the price BC resolved. Wrapping carries
                # fixed_unit_price because the WRAP card is $2.50; an edit
                # must re-apply $0.95 or the line snaps back to the card.
                fixed_price = line.get("fixed_unit_price")
                if fixed_price is not None:
                    patch_data["unitPrice"] = float(fixed_price)
                staff_price = line_price_override(staff_overrides, line)
                if staff_price is not None:
                    patch_data["unitPrice"] = staff_price
                if patch_data:
                    etag = added_line.get("@odata.etag", "*")
                    try:
                        bc_client.update_quote_line(bc_quote_id, added_line["id"], etag, patch_data)
                    except Exception as patch_err:
                        logger.error(f"PATCH FAILED [{line['part_number']}]: {patch_err}")
        except Exception as line_error:
            part_id = line.get("part_number", line.get("description", "unknown"))
            logger.warning(f"Failed to add line {part_id} during edit: {line_error}")
            if line.get("lineType") != "Comment" and line.get("part_number"):
                try:
                    from app.services.part_number_service import (
                        hold_missing_light_wire_line,
                        is_missing_light_wire_spring,
                    )
                    if is_missing_light_wire_spring(line.get("part_number") or ""):
                        hold_missing_light_wire_line(line)
                        fb_description = line["description"]
                        record_failure = False
                    else:
                        fb_description = (
                            f"{line['part_number']} - {line.get('description', '')} "
                            f"(Qty: {line['quantity']})"
                        )
                        record_failure = True
                    fb_line = bc_client.add_quote_line(bc_quote_id, {
                        "lineType": "Comment",
                        "description": fb_description,
                    })
                    lines_added += 1
                    di = line.get("door_index")
                    if di and fb_line and fb_line.get("id"):
                        line_map["doors"].setdefault(str(di), []).append(fb_line["id"])
                    if record_failure:
                        lines_failed.append({
                            "part_number": line.get("part_number"),
                            "error": str(line_error), "fallback": "comment",
                        })
                except Exception:
                    lines_failed.append({
                        "part_number": line.get("part_number"),
                        "error": str(line_error), "fallback": "failed",
                    })

    # Equalize cone prices across whole quote
    try:
        _equalize_cone_prices(bc_quote_id)
    except Exception as cone_err:
        logger.warning(f"Could not equalize cone prices: {cone_err}")

    # ── Step 5: Fetch pricing subtotal for freight calc ─────────────────────
    pricing = None
    try:
        updated_quote = bc_client.get_sales_quote(bc_quote_id)
        subtotal = updated_quote.get("totalAmountExcludingTax", 0)
        total_with_tax = updated_quote.get("totalAmountIncludingTax", 0)
        pricing = {
            "subtotal": round(subtotal, 2),
            "tax": round(total_with_tax - subtotal, 2),
            "total": round(total_with_tax, 2),
            "currency": "CAD",
        }
    except Exception as e:
        logger.warning(f"Could not fetch pricing after edit: {e}")

    # ── Step 6: Price the single freight line at the bottom of the quote ──
    # Home-builder accounts get an installation line instead. Pickup quotes
    # have no placeholder. A PO-only edit leaves the existing lines alone.
    freight_info = None
    if rebuild_all and pricing and not provides_install:
        try:
            customer_province = None
            bc_cust = None
            if db:
                bc_cust = db.query(BCCustomer).filter(BCCustomer.bc_customer_id == bc_customer_id).first()
                if bc_cust and bc_cust.address:
                    customer_province = bc_cust.address.get("province")
            freight = apply_freight_override(
                calculate_freight(
                    product_subtotal=pricing["subtotal"],
                    province=customer_province,
                    delivery_type=delivery_type, db=db,
                    freight_policy=customer_freight_policy(bc_cust),
                ),
                freight_amount,
            )
            freight_info = freight
            if freight.get("skip") and door_freight_slots:
                for slot in door_freight_slots:
                    try:
                        bc_client.delete_quote_line(bc_quote_id, slot["id"])
                    except Exception as del_err:
                        logger.warning(f"Could not drop waived freight line: {del_err}")
                door_freight_slots = []
            if door_freight_slots and not freight["skip"] and freight["amount"] > 0:
                try:
                    priced_lines = bc_client.get_quote_lines(bc_quote_id)
                except Exception:
                    priced_lines = []
                amounts = door_freight_amounts(
                    priced_lines, door_freight_slots, door_product_ids, freight["amount"],
                )
                kept_ids = []
                for slot, amount in zip(door_freight_slots, amounts):
                    if amount <= 0:
                        try:
                            bc_client.delete_quote_line(bc_quote_id, slot["id"])
                        except Exception as del_err:
                            logger.warning(f"Could not drop zero freight line: {del_err}")
                        continue
                    try:
                        bc_client.update_quote_line(
                            bc_quote_id, slot["id"], "*",
                            {
                                "unitPrice": amount,
                                "description": freight["description"][:100],
                            },
                        )
                        kept_ids.append(slot["id"])
                        if slot.get("sequence"):
                            _set_output_true(
                                bc_quote_number,
                                {"sequence": slot["sequence"]},
                                label="freight",
                            )
                    except Exception as patch_err:
                        logger.warning(f"Could not price door freight on edit: {patch_err}")
                        kept_ids.append(slot["id"])
                if kept_ids:
                    note = add_freight_estimate_note(bc_client, bc_quote_id)
                    if note and note.get("id"):
                        kept_ids.append(note["id"])
                        lines_added += 1
                line_map["shared"]["freight"] = kept_ids
        except Exception as freight_err:
            logger.warning(f"Could not price freight during edit: {freight_err}")

    # ── Step 7: Re-add install block for home builder customers ─────────────
    if customer_user_id:
        try:
            customer_user = db.query(User).filter(User.id == customer_user_id).first()
            account_type = getattr(customer_user, 'account_type', None) if customer_user else None
            if account_type == 'home_builder':
                install_town = new_doors[0].get("installTown") if new_doors else None
                install_result = install_pricing_service.calculate_total_install_price(
                    customer_id=customer_user_id,
                    doors=new_doors,
                    town=install_town,
                    db=db,
                )

                def _track_shared_during_edit(bucket: str, bc_line: Optional[Dict[str, Any]]) -> None:
                    if bc_line and bc_line.get("id"):
                        line_map["shared"].setdefault(bucket, []).append(bc_line["id"])

                _add_install_block(
                    bc_quote_id=bc_quote_id,
                    bc_quote_number=bc_quote_number,
                    install_result=install_result,
                    track_shared=_track_shared_during_edit,
                )
                logger.info(
                    f"Install regen on edit {bc_quote_number}: "
                    f"${install_result['grand_total']:.2f}"
                )
        except Exception as install_err:
            logger.warning(f"Install regen failed during edit: {install_err}")

    # Final pricing after shared lines added
    try:
        updated_quote = bc_client.get_sales_quote(bc_quote_id)
        subtotal = updated_quote.get("totalAmountExcludingTax", 0)
        total_with_tax = updated_quote.get("totalAmountIncludingTax", 0)
        pricing = {
            "subtotal": round(subtotal, 2),
            "tax": round(total_with_tax - subtotal, 2),
            "total": round(total_with_tax, 2),
            "currency": "CAD",
        }
    except Exception:
        pass

    logger.info(
        f"Edited BC quote {bc_quote_number}: "
        f"deleted={len(indices_to_delete)} door(s), "
        f"regenerated={len(indices_to_regenerate)} door(s), "
        f"lines_added={lines_added}"
    )

    price_warnings = []
    if rebuild_all and previous_item_prices:
        try:
            final_lines = bc_client.get_quote_lines(bc_quote_id)
        except Exception:
            final_lines = []
        price_warnings = price_change_warnings(
            previous_item_prices,
            [
                {
                    "part_number": ln.get("lineObjectNumber"),
                    "unit_price": ln.get("unitPrice"),
                }
                for ln in final_lines
                if (ln.get("lineType") or "") == "Item"
            ],
            staff_overrides,
        )

    return {
        "bc_quote_id": bc_quote_id,
        "bc_quote_number": bc_quote_number,
        "line_map": line_map,
        "pricing": pricing,
        "lines_added": lines_added,
        "lines_failed": lines_failed if lines_failed else None,
        "door_results": door_results,
        "freight": freight_info,
        "diff": diff,
        "price_override_warnings": price_warnings or None,
    }


def _get_customer_pricing_tier(bc_customer_id: str, db: Session) -> str:
    """Look up the pricing tier for a BC customer. Returns 'retail' if not set."""
    bc_customer = db.query(BCCustomer).filter(
        BCCustomer.bc_customer_id == bc_customer_id
    ).first()
    if bc_customer and bc_customer.pricing_tier:
        tier = bc_customer.pricing_tier.lower().strip()
        if tier in {"gold", "silver", "bronze", "retail"}:
            return tier
    return "retail"


def _customer_province(db: Session, bc_customer_id: Optional[str]) -> Optional[str]:
    """Province stored on the BC customer. Freight uses the same field as a real quote."""
    if not db or not bc_customer_id:
        return None
    bc_customer = db.query(BCCustomer).filter(
        BCCustomer.bc_customer_id == bc_customer_id
    ).first()
    address = bc_customer.address if bc_customer else None
    if isinstance(address, dict):
        return address.get("province")
    return None


def _estimate_pricing_locally(
    doors: List[dict],
    pricing_tier: str,
    config_id: int,
    db: Session,
    delivery_type: str = "delivery",
    line_price_overrides=None,
    freight_amount=None,
    province: Optional[str] = None,
    freight_policy: Optional[dict] = None,
    bc_customer_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Calculate pricing locally without creating a BC quote.
    Used for customers who have no BC account link.
    Returns the same shape as _generate_bc_quote_with_items but with
    bc_quote_id=None and is_estimate=True in the pricing dict.
    """
    all_lines = []
    door_results = []
    spring_inventory = get_bc_spring_inventory()
    price_overrides = _portal_price_overrides(db)
    staff_overrides = normalize_line_price_overrides(line_price_overrides)

    for i, door in enumerate(doors):
        door_index = i + 1
        door_desc = _format_door_description(door)

        all_lines.append({
            "lineType": "Comment",
            "description": door_desc,
            "door_index": door_index,
            # Same package marker the BC builders use. Layout v2 splits
            # subtotal groups on it; without it the estimate would leave
            # operators inside the door lines.
            "is_door_desc": True,
        })

        # Mount-surface install note for the shop.
        _mount_note = _mount_surface_note(door)
        if _mount_note:
            all_lines.append({
                "lineType": "Comment",
                "description": _mount_note,
                "door_index": door_index,
            })

        # Sections + glass-pockets comment for aluminium doors
        if door.get("doorType") == "aluminium":
            from app.services.part_number_service import format_aluminum_section_comment
            all_lines.append({
                "lineType": "Comment",
                "description": format_aluminum_section_comment(
                    door.get("doorHeight", 84),
                    door.get("doorWidth", 96),
                    door.get("glassPocketsPerSection"),
                ),
                "door_index": door_index,
            })

        config_dict = {
            "doorType": door.get("doorType", "residential"),
            "doorSeries": door.get("doorSeries"),
            "doorWidth": door.get("doorWidth"),
            "doorHeight": door.get("doorHeight"),
            "doorCount": door.get("doorCount", 1),
            "panelColor": door.get("panelColor", "WHITE"),
            "panelDesign": door.get("panelDesign", "SHXL"),
            "windowInsert": door.get("windowInsert") if door.get("hasWindows") else None,
            "windowSize": door.get("windowSize", "long"),
            "windowPositions": door.get("windowPositions", []),
            "windowCount": (door.get("windowCount") or (
                len(door.get("windowPositions", [])) if door.get("windowPositions")
                else (door.get("windowQty", 0) if door.get("windowQty")
                      else (1 if (door.get("hasWindows") and door.get("windowSection")) else 0))
            )) if door.get("hasWindows") else 0,
            "windowSection": door.get("windowSection"),
            "windowQty": door.get("windowQty", 0) if door.get("hasWindows") else 0,
            "windowPanels": door.get("windowPanels") if door.get("hasWindows") else None,
            "windowFrameColor": door.get("windowFrameColor", "BLACK"),
            "glazingType": door.get("glazingType"),
            "glassPaneType": door.get("glassPaneType"),
            "glassType": door.get("glassType", "ANNEALED"),
            "glassColor": door.get("glassColor"),
            "trackRadius": door.get("trackRadius", "15"),
            "trackThickness": _door_track_thickness(door),
            "trackMount": door.get("trackMount", "bracket"),
            "mountSurface": door.get("mountSurface", "wood"),
            "liftType": door.get("liftType", "standard"),
            "highLiftInches": door.get("highLiftInches"),
            "lhrMount": door.get("lhrMount", "front"),
            "hardware": door.get("hardware", {}),
            "operator": door.get("operator"),
            "operatorAccessories": door.get("operatorAccessories", []),
            "chainHoist": door.get("chainHoist"),
            "targetCycles": door.get("targetCycles", 10000),
            "shaftType": door.get("shaftType", "auto"),
        }

        try:
            door_parts = get_parts_for_door_config(config_dict, spring_inventory=spring_inventory)
            parts_list = door_parts.get("parts_list", [])
            sorted_parts = _sort_parts_by_category(parts_list)
            _apply_portal_price_overrides(sorted_parts, door, price_overrides, bc_customer_id, db)
            part_door_type = config_dict.get("doorType", "residential")

            # For aluminum doors, use commercial pricing on everything EXCEPT
            # aluminum sections and glazing (which keep aluminium pricing)
            aluminum_panel_categories = {
                "aluminum_section", "aluminum_glazing", "aluminum_glass",
                "v130g_section", "v130g_glass",
            }

            # Track whether we've emitted window placement comment
            window_note_emitted = False

            for part in sorted_parts:
                part["door_index"] = door_index
                cat = part.get("category", "")

                if cat in aluminum_panel_categories:
                    # V130G/AL976 frames and glazing ALWAYS use aluminium pricing
                    part["door_type"] = "aluminium"
                elif part_door_type == "aluminium" and cat not in aluminum_panel_categories:
                    # Non-panel parts on aluminium doors use commercial pricing
                    part["door_type"] = "commercial"
                else:
                    part["door_type"] = part_door_type

                # Info comments → BC Comment line (not an item)
                # The "comment" category is the legacy duplicate door-header
                # note generated by part_number_service. customer_portal /
                # door_configurator already render the canonical
                # _format_door_description header; skip the duplicate.
                if part.get("category") == "comment":
                    continue
                if part.get("category") in ("spring_comment", "spring_warning", "highlift_comment", "glazing_comment", "sizing_warning"):
                    part["lineType"] = "Comment"
                    part["is_note"] = True

                all_lines.append(part)

                # After window parts, emit a placement comment if notes exist
                if not window_note_emitted and part.get("notes") and part.get("category") in ("window", "commercial_window"):
                    window_note_emitted = True
                    all_lines.append({
                        "lineType": "Comment",
                        "description": part["notes"],
                        "category": "COMMENT",
                        "door_index": door_index,
                        "is_note": True,  # Not a door delimiter — don't split pricing groups
                    })

            door_results.append({
                "door_index": door_index,
                "door_description": door_desc,
                "parts_count": len(parts_list),
                "success": True,
            })
        except Exception as e:
            logger.warning(f"Failed to get parts for door {door_index}: {e}")
            door_results.append({
                "door_index": door_index,
                "door_description": door_desc,
                "parts_count": 0,
                "success": False,
                "error": str(e),
            })

        # WRAP stays inside the door. Freight placement follows the layout flag.

    # Warm the BC cost cache so pricing uses live production costs
    all_lines, _layout_v2 = apply_quote_line_layout(
        all_lines,
        db=db,
        include_freight=(delivery_type or "").lower() != "pickup",
    )
    from app.services.part_number_service import (
        hold_missing_light_wire_line,
        unpriced_light_wire_row,
    )
    for line in all_lines:
        hold_missing_light_wire_line(line)
    item_pns = [
        l["part_number"] for l in all_lines
        if l.get("part_number") and not l.get("is_door_freight") and not l.get("_held_for_review")
    ]
    warm_bc_cost_cache(item_pns)

    # Build line pricing locally using calculate_selling_price
    line_pricing = []
    subtotal = 0.0

    for line in all_lines:
        if line.get("lineType") == "Comment":
            ltype = "Note" if line.get("is_note") else "Comment"
            held = bool(line.get("_held_for_review"))
            line_pricing.append({
                "line_type": ltype,
                "part_number": "",
                "description": line["description"],
                "quantity": line.get("quantity", 0) if held else 0,
                "unit_price": None if held else 0,
                "line_total": None if held else 0,
                **({"unpriced": True, "held_for_review": True} if held else {}),
            })
        else:
            held_row = unpriced_light_wire_row(line)
            if held_row is not None:
                line_pricing.append(held_row)
                continue
            part_number = line.get("part_number", "")
            quantity = line.get("quantity", 1)
            door_type = line.get("door_type", "residential")

            # Same portal-fixed rate the BC quote paths PATCH onto the line.
            # Margin math on the WRAP card ($2.50 sell / ~$0.66 cost) is not
            # the wrapping price.
            staff_price = line_price_override(staff_overrides, line)
            if staff_price is not None:
                unit_price = staff_price
            elif line.get("fixed_unit_price") is not None:
                unit_price = float(line["fixed_unit_price"])
            else:
                unit_price = calculate_selling_price(
                    part_number=part_number,
                    door_type=door_type,
                    tier=pricing_tier,
                    db=db,
                ) or 0.0

            line_total = round(unit_price * quantity, 2)
            subtotal += line_total

            line_pricing.append({
                "line_type": "Item",
                "part_number": part_number,
                "description": line.get("description", ""),
                "quantity": quantity,
                "unit_price": unit_price,
                "line_total": line_total,
            })

    subtotal = round(subtotal, 2)

    # Calculate freight for local estimate
    freight_info = None
    try:
        freight = apply_freight_override(
            calculate_freight(
                product_subtotal=subtotal,
                province=province,
                delivery_type=delivery_type,
                db=db,
                freight_policy=freight_policy,
            ),
            freight_amount,
        )
        freight_info = freight

        if not freight["skip"] and freight["amount"] > 0:
            # One trailing freight line carries the whole charge.
            line_pricing = apply_freight_to_line_pricing(
                line_pricing, [freight["amount"]], freight["description"],
            )
            line_pricing.append(freight_note_pricing_row())
            subtotal_with_freight = round(subtotal + freight["amount"], 2)
        else:
            line_pricing = [row for row in line_pricing if row.get("part_number") != "FREIGHT"]
            subtotal_with_freight = subtotal
    except Exception as freight_err:
        logger.warning(f"Could not calculate freight for local estimate: {freight_err}")
        line_pricing = [row for row in line_pricing if row.get("part_number") != "FREIGHT"]
        subtotal_with_freight = subtotal

    annotate_customer_groups(line_pricing, all_lines)

    return {
        "bc_quote_id": None,
        "bc_quote_number": None,
        "lines_added": len([l for l in all_lines if l.get("lineType") != "Comment"]),
        "lines_failed": None,
        "pricing": {
            "subtotal": subtotal_with_freight,
            "tax": 0,
            "total": subtotal_with_freight,
            "currency": "CAD",
            "is_estimate": True,
        },
        "line_pricing": line_pricing if line_pricing else None,
        "door_results": door_results,
        "freight": freight_info,
    }


_find_ai_substitute = _PortalCallable("_find_ai_substitute", _find_ai_substitute)
_has_sales_order_for_quote = _PortalCallable("_has_sales_order_for_quote", _has_sales_order_for_quote)
_diff_doors = _PortalCallable("_diff_doors", _diff_doors)


# ============================================================================
