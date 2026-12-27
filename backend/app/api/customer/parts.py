"""Customer portal catalog, spring builder, cart, and section-finder routes."""
import base64
import binascii
import re
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import Response
from sqlalchemy.orm import Session
from pydantic import BaseModel, Field, field_validator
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

# ============================================================================
# PARTS CATALOG (Customer storefront — live inventory)
# ============================================================================

def _raise_storefront_error(exc) -> None:
    from app.services.storefront_service import StorefrontError
    if isinstance(exc, StorefrontError):
        raise HTTPException(status_code=exc.status_code, detail=str(exc))
    raise exc


def _raise_history_error(exc) -> None:
    from app.services.customer_quote_history import QuoteHistoryError
    if isinstance(exc, QuoteHistoryError):
        raise HTTPException(status_code=exc.status_code, detail=str(exc))
    raise exc


@router.get("/catalog/categories")
def catalog_categories(
    current_user: User = Depends(get_current_customer),
):
    """Storefront categories dealers can browse."""
    from app.services.storefront_service import list_categories
    return {"categories": list_categories()}


@router.get("/catalog")
def browse_catalog(
    category: Optional[str] = None,
    search: Optional[str] = None,
    panel_position: Optional[str] = None,
    skip: int = 0,
    limit: int = 50,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """Browse live inventory priced at the logged-in customer's portal tier."""
    from app.services.storefront_service import browse_catalog as storefront_browse
    try:
        return storefront_browse(
            db,
            bc_customer_id=current_user.bc_customer_id,
            category=category,
            search=search,
            panel_position_filter=panel_position,
            skip=skip,
            limit=min(max(limit, 1), 200),
        )
    except Exception as exc:
        _raise_storefront_error(exc)


@router.get("/catalog/search")
def search_catalog(
    q: str,
    category: Optional[str] = None,
    panel_position: Optional[str] = None,
    skip: int = 0,
    limit: int = 50,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """Keyword search across live storefront inventory."""
    from app.services.storefront_service import browse_catalog as storefront_browse
    try:
        return storefront_browse(
            db,
            bc_customer_id=current_user.bc_customer_id,
            category=category,
            search=q,
            panel_position_filter=panel_position,
            skip=skip,
            limit=min(max(limit, 1), 200),
        )
    except Exception as exc:
        _raise_storefront_error(exc)


class ReplacementPanelPackageRequest(BaseModel):
    item_number: str
    quantity: int = 1


@router.post("/catalog/replacement-panel-package")
def replacement_panel_package(
    body: ReplacementPanelPackageRequest,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """Price a standalone replacement panel with WRAP as one package."""
    from app.services.storefront_service import build_replacement_panel_package
    try:
        return build_replacement_panel_package(
            db,
            bc_customer_id=current_user.bc_customer_id,
            item_number=body.item_number,
            quantity=body.quantity,
        )
    except Exception as exc:
        _raise_storefront_error(exc)


# ============================================================================
# SPRING BUILDER (Customer Portal)
# ============================================================================

class SpringBuilderRequest(BaseModel):
    door_weight: float
    door_height: int
    door_width: Optional[float] = None
    track_radius: int = 15
    spring_qty: int = 2
    target_cycles: int = 10000
    coil_diameter: float = 2.0
    drum_model: str
    high_lift_inches: int = 0
    lift_type: str = "standard_15"   # standard_12, standard_15, high_lift, vertical, low_headroom
    assembly: str = "standard"        # standard, single
    include_cones: bool = True


class SpringLookupRequest(BaseModel):
    wire_diameter: float
    coil_diameter: float
    spring_length: Optional[float] = None


class SpringConversionRequest(BaseModel):
    current_wire: float
    current_coil: float
    current_length: float
    current_spring_qty: int = 1
    replacement_spring_qty: int = 1
    replacement_coil: Optional[float] = None
    replacement_wire: Optional[float] = None
    # Existing-spring mode. 10k unless the caller asks for another rating.
    target_cycles: int = 10000
    cycleLife: Optional[int] = None


class SpecialOrderSubmit(BaseModel):
    wire_diameter: float
    coil_diameter: float
    spring_length: float
    wind_direction: str
    quantity: int = 1
    spring_type: str = "SP11"
    door_width: Optional[float] = None
    door_height: Optional[float] = None
    door_weight: Optional[float] = None
    calculation_data: Optional[dict] = None


@router.post("/spring-builder/calculate")
def spring_builder_calculate(
    body: SpringBuilderRequest,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """Calculate spring specs and match to catalog SKUs."""
    from app.services.spring_builder_service import spring_builder_service

    # Derive track_radius and high_lift_inches from lift_type
    lift_type = body.lift_type
    track_radius = body.track_radius
    high_lift_inches = body.high_lift_inches
    drum_model = body.drum_model

    if lift_type == "standard_12":
        track_radius = 12
        high_lift_inches = 0
    elif lift_type == "standard_15":
        track_radius = 15
        high_lift_inches = 0
    elif lift_type == "high_lift":
        track_radius = 15
        # high_lift_inches comes from body
    elif lift_type == "vertical":
        track_radius = 15
        high_lift_inches = 0
    elif lift_type == "low_headroom":
        track_radius = 12
        high_lift_inches = 0

    # Map assembly to spring_qty (body.spring_qty still overrides if not default)
    spring_qty = body.spring_qty
    if body.assembly == "single" and body.spring_qty == 2:
        spring_qty = 1

    result = spring_builder_service.calculate_and_match(
        db=db,
        door_weight=body.door_weight,
        door_height=body.door_height,
        door_width=body.door_width,
        track_radius=track_radius,
        spring_qty=spring_qty,
        target_cycles=body.target_cycles,
        coil_diameter=body.coil_diameter,
        drum_model=drum_model,
        high_lift_inches=high_lift_inches,
        lift_type=lift_type,
    )
    from app.services.storefront_service import apply_portal_prices_to_spring_result
    return apply_portal_prices_to_spring_result(
        result,
        db=db,
        bc_customer_id=current_user.bc_customer_id,
        include_cones=body.include_cones,
    )


@router.get("/spring-builder/drums")
def get_available_drums(
    lift_type: str = "standard",
    current_user: User = Depends(get_current_customer),
):
    """Return available drum models for a given lift type."""
    from app.services.spring_builder_service import spring_builder_service

    return spring_builder_service.get_drum_list(lift_type)


@router.post("/spring-builder/convert")
def spring_builder_convert(
    body: SpringConversionRequest,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """Convert current spring specs to replacement spring specs."""
    from app.services.spring_builder_service import spring_builder_service

    result = spring_builder_service.convert_spring(
        db=db,
        current_wire=body.current_wire,
        current_coil=body.current_coil,
        current_length=body.current_length,
        current_spring_qty=body.current_spring_qty,
        replacement_spring_qty=body.replacement_spring_qty,
        replacement_coil=body.replacement_coil,
        replacement_wire=body.replacement_wire,
        target_cycles=body.cycleLife or body.target_cycles,
    )
    from app.services.storefront_service import apply_portal_prices_to_spring_result
    return apply_portal_prices_to_spring_result(
        result,
        db=db,
        bc_customer_id=current_user.bc_customer_id,
        include_cones=True,
    )


@router.post("/spring-builder/lookup")
def spring_builder_lookup(
    body: SpringLookupRequest,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """Look up a spring by direct specs (wire, coil diameter) and match to catalog."""
    from app.services.spring_builder_service import spring_builder_service

    result = spring_builder_service.lookup_by_specs(
        db=db,
        wire_diameter=body.wire_diameter,
        coil_diameter=body.coil_diameter,
        spring_length=body.spring_length,
    )
    from app.services.storefront_service import apply_portal_prices_to_spring_result
    return apply_portal_prices_to_spring_result(
        result,
        db=db,
        bc_customer_id=current_user.bc_customer_id,
        include_cones=True,
    )


@router.post("/spring-builder/special-order")
def submit_special_order(
    body: SpecialOrderSubmit,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """Submit a special order for a spring that can't be fulfilled from catalog."""
    from app.services.spring_builder_service import spring_builder_service

    order = spring_builder_service.submit_special_order(
        db=db,
        user=current_user,
        wire_diameter=body.wire_diameter,
        coil_diameter=body.coil_diameter,
        spring_length=body.spring_length,
        wind_direction=body.wind_direction,
        quantity=body.quantity,
        spring_type=body.spring_type,
        door_width=body.door_width,
        door_height=body.door_height,
        door_weight=body.door_weight,
        calculation_data=body.calculation_data,
    )
    db.commit()
    return {
        "success": True,
        "order_id": order.id,
        "status": order.status,
    }


@router.get("/special-orders")
def list_special_orders(
    skip: int = 0,
    limit: int = 50,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """List customer's special orders."""
    from app.services.spring_builder_service import spring_builder_service

    orders = spring_builder_service.get_customer_special_orders(
        db, current_user.id, skip=skip, limit=limit
    )
    return {
        "items": [
            {
                "id": o.id,
                "wire_diameter": o.wire_diameter,
                "coil_diameter": o.coil_diameter,
                "spring_length": o.spring_length,
                "wind_direction": o.wind_direction,
                "quantity": o.quantity,
                "status": o.status,
                "quoted_price": float(o.quoted_price) if o.quoted_price else None,
                "quoted_lead_time_days": o.quoted_lead_time_days,
                "admin_notes": o.admin_notes,
                "created_at": o.created_at.isoformat() if o.created_at else None,
            }
            for o in orders
        ],
        "count": len(orders),
    }


# ============================================================================
# REPLACEMENT SECTION FINDER
# ============================================================================

_PHOTO_PREFIX = re.compile(r"^data:image/(jpeg|png|webp|heic);base64,", re.IGNORECASE)
_PHOTO_MAX_BYTES = int(2.8 * 1024 * 1024)


def _photo_is_image(raw: bytes, kind: str) -> bool:
    kind = kind.lower()
    if kind == "jpeg":
        return raw.startswith(b"\xff\xd8\xff")
    if kind == "png":
        return raw.startswith(b"\x89PNG\r\n\x1a\n")
    if kind == "webp":
        return len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
    if kind == "heic":
        if len(raw) < 12 or raw[4:8] != b"ftyp":
            return False
        brand = raw[8:12]
        return brand in {b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1"}
    return False


def _checked_photo(value: Optional[str]) -> Optional[str]:
    if value is None or value == "":
        return None
    if len(value) > _PHOTO_MAX_BYTES:
        raise ValueError("Photo must be about 2.8 MB or smaller.")
    match = _PHOTO_PREFIX.match(value)
    if match is None or "," not in value:
        raise ValueError("Photo must be a jpeg, png, webp, or heic data URL.")
    try:
        raw = base64.b64decode(value.split(",", 1)[1], validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Photo is not valid base64.") from exc
    if not raw or len(raw) > _PHOTO_MAX_BYTES:
        raise ValueError("Photo must be about 2.8 MB or smaller.")
    if not _photo_is_image(raw, match.group(1)):
        raise ValueError("Photo could not be read as that image type.")
    return value


class SectionFinderRequest(BaseModel):
    application: Optional[str] = None
    series: Optional[str] = None
    thickness: Optional[str] = None
    gauge: Optional[str] = None
    section_height: Optional[int] = None
    width_feet: Optional[int] = None
    width_inches: Optional[int] = None
    color: Optional[str] = None
    design: Optional[str] = None
    position: Optional[str] = None
    windows: Optional[bool] = None
    end_caps: Optional[str] = None
    quantity: int = Field(..., ge=1, le=100)
    notes: Optional[str] = Field(default=None, max_length=2000)
    photo: Optional[str] = None

    @field_validator("photo")
    @classmethod
    def photo_is_a_small_image(cls, value):
        return _checked_photo(value)


def _finder_mode(db: Session) -> str:
    from app.services.quote_price_overrides import load_price_overrides
    return load_price_overrides(db).finder_mode


@router.get("/section-finder")
def section_finder_status(
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """Portal switch for the replacement section finder. Off hides it."""
    from app.services.section_finder import finder_options
    mode = _finder_mode(db)
    if mode == "off":
        return {"mode": "off", "options": None}
    return {"mode": mode, "options": finder_options()}


@router.post("/section-finder/resolve")
def section_finder_resolve(
    body: SectionFinderRequest,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """Resolve one section, or say why it has to be reviewed. Nothing is saved."""
    from app.services.section_finder import resolve_section
    mode = _finder_mode(db)
    if mode == "off":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Section finder is off.")
    result = resolve_section(body.model_dump())
    result["mode"] = mode
    if mode == "shadow":
        logger.info(
            "SHADOW quote_section_finder: %s %s",
            result.get("status"),
            result.get("part_number") or result.get("reasons"),
        )
    return result


@router.post("/section-finder/review")
def section_finder_review(
    body: SectionFinderRequest,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """Save an unresolved section request for staff. Shadow only logs it."""
    from app.db.models import PublicQuoteRequest
    from app.services.section_finder import resolve_section
    mode = _finder_mode(db)
    if mode == "off":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Section finder is off.")
    answers = body.model_dump()
    photo = answers.pop("photo", None)
    result = resolve_section(answers)
    if mode == "shadow":
        logger.info(
            "SHADOW quote_section_finder: would file a staff review for %s (%s)",
            current_user.email,
            result.get("reasons"),
        )
        return {"status": "shadow", "saved": False, "reasons": result.get("reasons") or []}
    record = PublicQuoteRequest(
        name=current_user.name or current_user.company_name or current_user.email,
        email=current_user.email,
        phone=current_user.phone,
        notes=(body.notes or "").strip() or "Replacement section request. Needs staff review.",
        door_config={
            "kind": "replacement_section_review",
            "needs_staff_review": True,
            "user_id": current_user.id,
            "bc_customer_id": current_user.bc_customer_id,
            "answers": answers,
            "resolution": result,
        },
        door_image=photo,
        source="section_finder",
        status="new",
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return {"status": "review", "saved": True, "id": record.id, "reasons": result.get("reasons") or []}


# ============================================================================
# PARTS CART ENDPOINTS
# ============================================================================

class CartItem(BaseModel):
    item_number: str
    description: Optional[str] = None
    quantity: float = 1
    unit_price_estimate: Optional[float] = None
    source: Optional[str] = None
    package_id: Optional[str] = None
    package_kind: Optional[str] = None
    package_title: Optional[str] = None
    panel_position: Optional[str] = None

class CartQuoteRequest(BaseModel):
    items: List[CartItem]
    delivery_type: str = "delivery"

class CartPlaceOrderRequest(BaseModel):
    bc_quote_id: str
    customer_po: Optional[str] = None


@router.post("/cart/quote")
def create_cart_quote(
    body: CartQuoteRequest,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """
    Create a BC sales quote from parts cart items.
    Applies customer's pricing tier to each line.
    """
    if not current_user.bc_customer_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Your account is not linked to a Business Central customer."
        )

    if not body.items:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cart is empty."
        )

    from app.services.storefront_service import (
        StorefrontError,
        bc_is_configured,
        local_quote_from_cart,
        price_cart_lines,
        redact_customer_payload,
    )

    cart_items = [item.model_dump() if hasattr(item, "model_dump") else item.dict() for item in body.items]

    try:
        priced = price_cart_lines(
            db,
            bc_customer_id=current_user.bc_customer_id,
            items=cart_items,
            delivery_type=body.delivery_type,
        )
    except StorefrontError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))

    try:
        quote_data = {
            "customerId": current_user.bc_customer_id,
            "externalDocumentNumber": f"CART-{current_user.id}",
        }
        try:
            bc_quote = bc_client.create_sales_quote(quote_data)
        except Exception as exc:
            if not bc_is_configured():
                return local_quote_from_cart(
                    db,
                    user_id=current_user.id,
                    bc_customer_id=current_user.bc_customer_id,
                    items=cart_items,
                )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Business Central is busy — retry",
            ) from exc
        if not bc_quote:
            if not bc_is_configured():
                return local_quote_from_cart(
                    db,
                    user_id=current_user.id,
                    bc_customer_id=current_user.bc_customer_id,
                    items=cart_items,
                )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Business Central is busy — retry",
            )

        bc_quote_id = bc_quote.get("id")
        bc_quote_number = bc_quote.get("number")
        logger.info(f"Created cart BC quote: {bc_quote_number} (ID: {bc_quote_id})")

        lines_failed = []
        written_lines = []
        package_headers = set()
        for line in priced["line_pricing"]:
            kind = line.get("package_kind")
            header = None
            if kind == "replacement_panel" and "replacement_panel" not in package_headers:
                header = "(1) Replacement panels"
                package_headers.add("replacement_panel")
            elif kind in {"spring-builder", "spring_assembly"} and "spring" not in package_headers:
                header = "(1) Complete spring assembly"
                package_headers.add("spring")
            if header:
                try:
                    bc_client.add_quote_line(bc_quote_id, {
                        "lineType": "Comment",
                        "description": header,
                    })
                except Exception:
                    pass
            try:
                added_line = bc_client.add_quote_line(bc_quote_id, {
                    "lineType": "Item",
                    "lineObjectNumber": line["item_number"],
                    "description": line.get("description") or "",
                    "quantity": line.get("quantity") or 1,
                })
                unit_price = line.get("unit_price") or 0
                try:
                    bc_client.update_quote_line(
                        bc_quote_id,
                        added_line["id"],
                        added_line.get("@odata.etag", "*"),
                        {
                            "unitPrice": float(unit_price),
                            "discountPercent": 0,
                            "discountAmount": 0,
                        },
                    )
                except Exception as price_err:
                    logger.warning("Cart storefront price was not written for %s: %s", line["item_number"], price_err)
                written_lines.append({
                    "item_number": line["item_number"],
                    "description": added_line.get("description", line.get("description") or ""),
                    "quantity": line.get("quantity") or 1,
                    "unit_price": unit_price,
                    "line_total": line.get("line_total"),
                    "package_id": line.get("package_id"),
                    "package_kind": line.get("package_kind"),
                    "panel_position": line.get("panel_position"),
                })
            except Exception as line_err:
                logger.warning(f"Cart: failed to add line {line['item_number']}: {line_err}")
                try:
                    bc_client.add_quote_line(bc_quote_id, {
                        "lineType": "Comment",
                        "description": f"{line['item_number']} - {line.get('description') or 'N/A'} (x{line.get('quantity') or 1}) [item not found]",
                    })
                except Exception:
                    pass
                lines_failed.append(line["item_number"])

        freight = priced.get("freight")
        if freight:
            try:
                added = bc_client.add_quote_line(bc_quote_id, {
                    "lineType": "Item",
                    "lineObjectNumber": "FREIGHT",
                    "description": freight.get("description") or "Freight",
                    "quantity": 1,
                })
                bc_client.update_quote_line(
                    bc_quote_id,
                    added["id"],
                    added.get("@odata.etag", "*"),
                    {"unitPrice": float(freight.get("unit_price") or 0), "discountPercent": 0, "discountAmount": 0},
                )
            except Exception as freight_err:
                logger.warning("Cart freight line was not written: %s", freight_err)

        try:
            final_quote = bc_client.get_sales_quote(bc_quote_id)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Business Central is busy — retry",
            ) from exc

        subtotal = priced["pricing"]["subtotal"]
        freight_amount = priced["pricing"].get("freight") or 0
        tax = 0
        if final_quote:
            bc_subtotal = final_quote.get("totalAmountExcludingTax")
            bc_total = final_quote.get("totalAmountIncludingTax")
            if bc_subtotal:
                subtotal = bc_subtotal
            if bc_total and bc_subtotal:
                tax = round(bc_total - bc_subtotal, 2)
        total = round(float(subtotal or 0) + float(tax or 0), 2) if tax else priced["pricing"]["total"]

        return redact_customer_payload({
            "bc_quote_id": bc_quote_id,
            "bc_quote_number": bc_quote_number,
            "pricing": {
                "subtotal": subtotal,
                "tax": tax,
                "freight": freight_amount,
                "total": total if tax else priced["pricing"]["total"],
            },
            "line_pricing": written_lines or priced["line_pricing"],
            "packages": priced.get("packages") or [],
            "freight_note": "Freight extra",
            "lines_failed": lines_failed,
        })

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error creating cart quote: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Business Central is busy — retry",
        )


@router.post("/cart/place-order")
def place_order_from_cart(
    body: CartPlaceOrderRequest,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """
    Convert a cart BC quote to a sales order.
    A customer PO or job tag is required.
    """
    from app.services.customer_quote_history import convert_quote_with_po

    if not body.bc_quote_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No quote ID provided."
        )

    from app.services.customer_quote_history import require_customer_po, QuoteHistoryError
    try:
        require_customer_po(body.customer_po)
    except QuoteHistoryError as exc:
        _raise_history_error(exc)

    if str(body.bc_quote_id).startswith("local-"):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Business Central is busy — retry",
        )

    try:
        return convert_quote_with_po(db, current_user, body.bc_quote_id, body.customer_po)
    except Exception as exc:
        _raise_history_error(exc)
