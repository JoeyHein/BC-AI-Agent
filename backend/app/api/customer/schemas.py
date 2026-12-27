"""Pydantic models for the customer portal API."""
import base64
import binascii
import re
from datetime import datetime
from typing import Optional, List, Any, Dict

from pydantic import BaseModel, Field, field_validator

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


class SavedQuoteConfigCreate(BaseModel):
    """Create saved quote config"""
    name: str
    description: Optional[str] = None
    config_data: dict


class SavedQuoteConfigUpdate(BaseModel):
    """Update saved quote config"""
    name: Optional[str] = None
    description: Optional[str] = None
    config_data: Optional[dict] = None


class SavedQuoteConfigResponse(BaseModel):
    """Saved quote config response"""
    id: int
    name: Optional[str]
    description: Optional[str]
    config_data: dict
    is_submitted: bool
    bc_quote_number: Optional[str]
    bc_quote_id: Optional[str]
    created_at: datetime
    updated_at: Optional[datetime]
    submitted_at: Optional[datetime]
    # True once a SalesOrder has been placed against this quote.
    # Clients should treat this as the true edit lock — not is_submitted.
    order_placed: bool = False
    # Multi-user accounts: who built this quote (the user the BC customer link
    # is shared across). Lets staff at the same dealership see each other's work.
    created_by_name: Optional[str] = None
    created_by_email: Optional[str] = None
    # What My Quotes shows as the card title: job name / tag, then description,
    # then PO / reference, then the SQ number. Never "No description".
    display_title: str = "Quote"

    class Config:
        from_attributes = True


class BCQuoteResponse(BaseModel):
    """BC Quote response"""
    id: str
    number: str
    customer_id: Optional[str]
    customer_name: Optional[str]
    document_date: Optional[str]
    due_date: Optional[str]
    status: Optional[str]
    total_amount: Optional[float]
    currency_code: Optional[str]


class BCQuoteLineResponse(BaseModel):
    """BC Quote line response"""
    id: str
    line_number: int
    item_id: Optional[str]
    description: Optional[str]
    quantity: float
    unit_price: float
    line_amount: float


class OrderResponse(BaseModel):
    """Order response for customer — sourced from BC live"""
    id: str  # BC GUID
    number: Optional[str] = None
    status: str
    total_amount: Optional[float] = None
    currency: Optional[str] = None
    order_date: Optional[str] = None
    requested_delivery_date: Optional[str] = None
    stage: Optional[str] = None
    stage_label: Optional[str] = None
    stage_at: Optional[str] = None
    eta: Optional[str] = None
    flow: Optional[str] = None


class OrderLineResponse(BaseModel):
    """Order line from BC"""
    line_number: Optional[int] = None
    item_number: Optional[str] = None
    description: Optional[str] = None
    quantity: Optional[float] = None
    unit_price: Optional[float] = None
    line_amount: Optional[float] = None


class ShipmentResponse(BaseModel):
    """Shipment from BC"""
    id: str
    number: Optional[str] = None
    shipment_date: Optional[str] = None
    ship_to_name: Optional[str] = None


class InvoiceResponse(BaseModel):
    """Invoice from BC"""
    id: str
    number: Optional[str] = None
    status: Optional[str] = None
    total_amount: Optional[float] = None
    due_date: Optional[str] = None
    invoice_date: Optional[str] = None


class OrderDetailResponse(BaseModel):
    """Full order detail with lines, shipments and invoices"""
    order: OrderResponse
    lines: List[OrderLineResponse] = []
    shipments: List[ShipmentResponse] = []
    invoices: List[InvoiceResponse] = []


class TrackingEvent(BaseModel):
    """Tracking event in timeline"""
    event_type: str
    description: str
    timestamp: Optional[str] = None
    status: str  # completed, current, pending
    detail: Optional[str] = None


class OrderTrackingResponse(BaseModel):
    """Order tracking timeline"""
    order_number: Optional[str]
    current_status: str
    timeline: List[TrackingEvent]
    shipments: List[ShipmentResponse] = []
    stage: Optional[str] = None
    stage_label: Optional[str] = None
    stage_at: Optional[str] = None
    eta: Optional[str] = None
    flow: Optional[str] = None
    detail: Optional[Dict[str, Any]] = None
    groups: List[Dict[str, Any]] = []


# ============================================================================
# INSTALL PRICING ENDPOINTS
# ============================================================================

class InstallPriceCalculateRequest(BaseModel):
    door_width_inches: float
    door_height_inches: float
    door_type: str  # 'residential' or 'commercial'
    town: Optional[str] = None  # for travel calc


class PricePreviewRequest(BaseModel):
    """Door configuration for a running estimate. Nothing is saved."""
    doors: List[Dict[str, Any]] = Field(..., min_length=1, max_length=30)
    deliveryType: str = "delivery"

    @field_validator("deliveryType")
    @classmethod
    def _delivery_type(cls, value: str) -> str:
        if value not in {"delivery", "pickup"}:
            raise ValueError("deliveryType must be delivery or pickup")
        return value


class ConvertQuoteRequest(BaseModel):
    customer_po: Optional[str] = None

class ReplacementPanelPackageRequest(BaseModel):
    item_number: str
    quantity: int = 1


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

