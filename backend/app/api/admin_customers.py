"""
Admin Customer Management API Endpoints
Manage customer portal accounts from the admin interface
"""

import logging
import secrets
from datetime import datetime, timedelta
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy import or_
from sqlalchemy.orm import Session
from pydantic import BaseModel, EmailStr
from typing import Optional, List

from app.api.staff_principal import service_user_if_key
from app.db.database import SessionLocal
from app.db.models import (
    User, UserRole, BCCustomer, SavedQuoteConfig, SalesOrder,
    CustomerInstallPricing, CustomerNote, QuoteSnapshot,
)
from app.services.customer_profile_service import (
    apply_staff_edit,
    documents_from_bc,
    get_profile,
    profile_to_dict,
    quoting_mode,
    mark_seed_started,
    reset_seed_job,
    seed_job_status,
    seed_profiles,
    set_quoting_mode,
    start_background_seed,
)
from app.services.auth_service import auth_service
from app.services.freight_service import FreightOverrideError, assign_freight_override, customer_freight_policy
from app.services.staff_permissions import (
    enforce_staff_permission,
    has_permission,
    redact_customer_search,
)
from app.services.bc_sync_service import bc_sync_service
from app.integrations.bc.client import bc_client
from app.services.notification_service import notification_service
from app.services.install_pricing_service import install_pricing_service
from app.config import settings

router = APIRouter(prefix="/api/admin/customers", tags=["admin-customers"])
logger = logging.getLogger(__name__)

# Security
security = HTTPBearer()


# Dependency to get DB session
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# Dependency to get current admin user
def get_current_admin(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
) -> User:
    """Get current authenticated admin user from JWT token or a staff service key."""
    service_user = service_user_if_key(request, credentials, db)
    if service_user is not None:
        return service_user
    token = credentials.credentials

    payload = auth_service.decode_token(token)
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Check that this is NOT a customer token (admin only)
    user_type = payload.get("user_type")
    if user_type == "customer":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required",
        )

    user_id_str = payload.get("sub")
    if user_id_str is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials",
        )

    try:
        user_id: int = int(user_id_str)
    except (ValueError, TypeError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials",
        )

    user = auth_service.get_user_by_id(db, user_id=user_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found",
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User is inactive",
        )

    enforce_staff_permission(request, user)
    return user


# ============================================================================
# REQUEST/RESPONSE MODELS
# ============================================================================

class CustomerListResponse(BaseModel):
    id: int
    email: str
    name: Optional[str]
    is_active: bool
    email_verified: bool
    account_type: Optional[str] = None
    account_status: Optional[str] = None
    bc_customer_id: Optional[str]
    bc_company_name: Optional[str]
    bc_price_multiplier: Optional[float]
    pricing_tier: Optional[str]
    created_at: datetime
    last_login_at: Optional[datetime]
    saved_quotes_count: int

    class Config:
        from_attributes = True


class CustomerDetailResponse(BaseModel):
    id: int
    email: str
    name: Optional[str]
    is_active: bool
    email_verified: bool
    account_type: Optional[str] = None
    account_status: Optional[str] = None
    company_name: Optional[str] = None
    phone: Optional[str] = None
    bc_customer_id: Optional[str]
    bc_company_name: Optional[str]
    bc_price_multiplier: Optional[float]
    pricing_tier: Optional[str]
    freight_override: Optional[str] = None
    freight_percent: Optional[float] = None
    bc_contact_name: Optional[str]
    bc_email: Optional[str]
    bc_phone: Optional[str]
    created_at: datetime
    last_login_at: Optional[datetime]
    saved_quotes_count: int
    submitted_quotes_count: int

    class Config:
        from_attributes = True


class UpdatePricingTierRequest(BaseModel):
    pricing_tier: Optional[str]  # gold, silver, bronze, retail, or null to clear


class UpdateFreightOverrideRequest(BaseModel):
    freight_override: str  # default, waive, or percent
    freight_percent: Optional[float] = None


class LinkCustomerRequest(BaseModel):
    bc_customer_id: str


class CreateCustomerRequest(BaseModel):
    email: EmailStr
    name: str
    password: str
    bc_customer_id: Optional[str] = None


class UpdateCustomerRequest(BaseModel):
    name: Optional[str] = None
    is_active: Optional[bool] = None
    email_verified: Optional[bool] = None


class BCCustomerSearchResponse(BaseModel):
    bc_customer_id: str
    company_name: Optional[str]
    contact_name: Optional[str]
    email: Optional[str]
    phone: Optional[str]
    already_linked: bool
    is_home_builder: bool = False
    bc_price_group: Optional[str] = None
    pricing_tier: Optional[str] = None
    customer_number: Optional[str] = None
    freight_override: Optional[str] = None
    freight_percent: Optional[float] = None


class PendingCustomerResponse(BaseModel):
    id: int
    email: str
    name: Optional[str]
    company_name: Optional[str]
    phone: Optional[str]
    account_type: Optional[str]
    created_at: datetime

    class Config:
        from_attributes = True


class ApproveCustomerRequest(BaseModel):
    account_type: str  # 'dealer' or 'home_builder'


class UpdateAccountTypeRequest(BaseModel):
    account_type: str  # 'dealer' or 'home_builder'


# ============================================================================
# ENDPOINTS
# ============================================================================

@router.get("", response_model=List[CustomerListResponse])
def list_customers(
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    """List all customer portal accounts"""
    customers = db.query(User).filter(User.user_type == 'CUSTOMER').all()

    result = []
    for customer in customers:
        # Get BC company name, multiplier, and pricing tier if linked
        bc_company_name = None
        bc_price_multiplier = None
        pricing_tier = None
        if customer.bc_customer_id:
            bc_customer = db.query(BCCustomer).filter(
                BCCustomer.bc_customer_id == customer.bc_customer_id
            ).first()
            if bc_customer:
                bc_company_name = bc_customer.company_name
                bc_price_multiplier = bc_customer.price_multiplier
                pricing_tier = bc_customer.pricing_tier

        # Count saved quotes
        saved_quotes_count = db.query(SavedQuoteConfig).filter(
            SavedQuoteConfig.user_id == customer.id
        ).count()

        result.append(CustomerListResponse(
            id=customer.id,
            email=customer.email,
            name=customer.name,
            is_active=customer.is_active,
            email_verified=customer.email_verified or False,
            account_type=getattr(customer, 'account_type', None) or 'dealer',
            account_status=getattr(customer, 'account_status', None) or 'active',
            bc_customer_id=customer.bc_customer_id,
            bc_company_name=bc_company_name,
            bc_price_multiplier=bc_price_multiplier,
            pricing_tier=pricing_tier,
            created_at=customer.created_at,
            last_login_at=customer.last_login_at,
            saved_quotes_count=saved_quotes_count
        ))

    return result


def is_quotable_bc_customer(c: BCCustomer) -> bool:
    meta = c.customer_metadata or {}
    return not meta.get("removed_from_bc") and meta.get("blocked") != "All"


@router.get("/bc-customers", response_model=List[BCCustomerSearchResponse])
def search_bc_customers(
    q: Optional[str] = None,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    """Search BC customers for linking to portal accounts"""
    # Get all BC customers from cache. Exclude "TEMP-<email>" placeholders: these
    # are stand-ins the legacy email-quote path writes for users not yet linked to
    # a real BC customer. They are not valid BC accounts (quote generation rejects
    # any TEMP- id), so they must never appear in the link dropdown.
    bc_customers = (
        db.query(BCCustomer)
        .filter(~BCCustomer.bc_customer_id.like("TEMP-%"))
        .all()
    )
    # Also hide customers deleted in BC (kept only for linked users / notes)
    # and customers BC blocks outright: neither can be quoted.
    bc_customers = [c for c in bc_customers if is_quotable_bc_customer(c)]

    # Filter by search query if provided. A configurator login can pick a
    # company to price. Contact details and the price group stay off that search.
    see_directory = has_permission(current_admin, "customers.view")
    see_cost = has_permission(current_admin, "pricing.edit")
    if q:
        q_lower = q.lower()

        def _matches(c: BCCustomer) -> bool:
            fields = [c.company_name, c.bc_customer_id]
            if see_directory:
                fields.extend([
                    c.contact_name,
                    c.email,
                    c.phone,
                    str((c.customer_metadata or {}).get("number") or ""),
                ])
            if see_directory or see_cost:
                fields.append(c.bc_price_group)
            return any(value and q_lower in str(value).lower() for value in fields)

        bc_customers = [c for c in bc_customers if _matches(c)]

    # Check which are already linked, and which are home-builder accounts (so
    # the configurator can collect an install town + add the install line).
    linked_ids = set()
    hb_ids = set()
    for u in db.query(User).filter(User.bc_customer_id.isnot(None)).all():
        linked_ids.add(u.bc_customer_id)
        if u.account_type == "home_builder":
            hb_ids.add(u.bc_customer_id)

    result = []
    for bc in bc_customers[:50]:  # Limit results
        result.append(BCCustomerSearchResponse(**redact_customer_search(current_admin, {
            "bc_customer_id": bc.bc_customer_id,
            "company_name": bc.company_name,
            "contact_name": bc.contact_name,
            "email": bc.email,
            "phone": bc.phone,
            "already_linked": bc.bc_customer_id in linked_ids,
            "is_home_builder": bc.bc_customer_id in hb_ids,
            "bc_price_group": bc.bc_price_group,
            "pricing_tier": bc.pricing_tier,
            "customer_number": (bc.customer_metadata or {}).get("number"),
            "freight_override": bc.freight_override,
            "freight_percent": bc.freight_percent,
        })))

    return result


@router.post("/sync-bc-customers")
async def sync_bc_customers(
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    """Trigger a sync of all BC customers to local cache, including price multipliers"""
    logger.info(f"Admin {current_admin.email} triggered BC customer sync")

    results = await bc_sync_service.sync_customers(db=db)

    return {
        "message": "BC customer sync complete",
        "customers_synced": results.get("customers_synced", 0),
        "customers_updated": results.get("customers_updated", 0),
        "errors": results.get("errors", [])
    }


@router.post("/bulk-create-from-bc")
def bulk_create_from_bc(
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    """
    Bulk-create customer portal accounts from BC customer data.
    Skips Amazon customers, customers without email, and already-linked customers.
    Creates accounts silently (no welcome emails).
    """
    logger.info(f"Admin {current_admin.email} triggered bulk create from BC")

    # Load all BC customers
    bc_customers = db.query(BCCustomer).all()

    # Pre-load existing emails and linked bc_customer_ids for O(1) lookup
    existing_emails = set(
        u.email.lower() for u in db.query(User.email).all()
    )
    linked_bc_ids = set(
        u.bc_customer_id for u in
        db.query(User.bc_customer_id).filter(User.bc_customer_id.isnot(None)).all()
    )

    created = 0
    skipped_existing = 0
    skipped_no_email = 0
    skipped_amazon = 0
    created_customers = []
    errors = []

    for bc in bc_customers:
        try:
            # Skip Amazon customers
            if bc.company_name and "amazon" in bc.company_name.lower():
                skipped_amazon += 1
                continue

            # Skip if no email
            if not bc.email:
                skipped_no_email += 1
                continue

            # Skip if email already exists
            if bc.email.lower() in existing_emails:
                skipped_existing += 1
                continue

            # Skip if bc_customer_id already linked
            if bc.bc_customer_id in linked_bc_ids:
                skipped_existing += 1
                continue

            # Create user with unusable random password
            random_password = secrets.token_urlsafe(32)
            password_hash = auth_service.get_password_hash(random_password)

            user = User(
                email=bc.email.lower(),
                password_hash=password_hash,
                name=bc.contact_name or bc.company_name,
                role=UserRole.VIEWER,
                user_type='CUSTOMER',
                is_active=True,
                email_verified=True,
                bc_customer_id=bc.bc_customer_id
            )
            db.add(user)

            # Track for O(1) duplicate prevention within this batch
            existing_emails.add(bc.email.lower())
            linked_bc_ids.add(bc.bc_customer_id)

            created += 1
            created_customers.append({
                "email": bc.email,
                "name": bc.contact_name or bc.company_name,
                "company": bc.company_name,
                "bc_customer_id": bc.bc_customer_id
            })

        except Exception as e:
            errors.append({
                "bc_customer_id": bc.bc_customer_id,
                "company": bc.company_name,
                "error": str(e)
            })

    # Single commit for atomicity
    if created > 0:
        db.commit()

    logger.info(
        f"Bulk create complete: {created} created, {skipped_existing} existing, "
        f"{skipped_no_email} no email, {skipped_amazon} Amazon, {len(errors)} errors"
    )

    return {
        "created": created,
        "skipped_existing": skipped_existing,
        "skipped_no_email": skipped_no_email,
        "skipped_amazon": skipped_amazon,
        "created_customers": created_customers,
        "errors": errors
    }


@router.get("/pending", response_model=List[PendingCustomerResponse])
def list_pending_customers(
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    """List all customers with pending account status"""
    pending = db.query(User).filter(
        User.user_type == 'CUSTOMER',
        User.account_status == 'pending'
    ).order_by(User.created_at.desc()).all()

    return [
        PendingCustomerResponse(
            id=c.id,
            email=c.email,
            name=c.name,
            company_name=c.company_name,
            phone=c.phone,
            account_type=c.account_type,
            created_at=c.created_at
        )
        for c in pending
    ]


@router.get("/install-travel-distances", name="get_install_travel_distances")
def get_install_travel_distances(
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    """Get the town distance lookup table for install travel pricing"""
    distances = install_pricing_service.get_travel_distances(db)
    return {"distances": distances}


@router.put("/install-travel-distances", name="put_install_travel_distances")
def set_install_travel_distances(
    data: dict,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    """Update the town distance lookup table for install travel pricing"""
    distances = data.get("distances", data)
    # If the payload is wrapped in {"distances": {...}}, unwrap it
    if isinstance(distances, dict) and "distances" in distances:
        distances = distances["distances"]

    saved = install_pricing_service.set_travel_distances(
        db=db,
        distances=distances,
        updated_by=current_admin.id,
    )

    logger.info(f"Admin {current_admin.email} updated install travel distances ({len(saved)} towns)")
    return {"distances": saved}


@router.post("/{customer_id}/approve")
def approve_customer(
    customer_id: int,
    approve_data: ApproveCustomerRequest,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    """Approve a pending customer registration"""
    customer = db.query(User).filter(
        User.id == customer_id,
        User.user_type == 'CUSTOMER'
    ).first()

    if not customer:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Customer not found"
        )

    if customer.account_status != 'pending':
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Customer account is already '{customer.account_status}', not pending"
        )

    # Validate account_type
    if approve_data.account_type not in ('dealer', 'home_builder'):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid account type. Must be 'dealer' or 'home_builder'"
        )

    customer.account_status = 'active'
    customer.account_type = approve_data.account_type
    customer.approved_by = current_admin.id
    customer.approved_at = datetime.utcnow()
    db.commit()
    db.refresh(customer)

    logger.info(f"Admin {current_admin.email} approved customer {customer.email} as {approve_data.account_type}")

    # Send welcome email to customer
    try:
        verification_link = None
        if not customer.email_verified and customer.email_verification_token:
            verification_link = f"{settings.CUSTOMER_PORTAL_URL}#/verify-email/{customer.email_verification_token}"

        notification_service.send_customer_welcome_email(
            customer_email=customer.email,
            customer_name=customer.name or "Customer",
            verification_link=verification_link
        )
    except Exception as e:
        logger.error(f"Failed to send welcome email to {customer.email}: {e}")

    return {
        "message": f"Customer {customer.email} approved successfully",
        "customer_id": customer.id,
        "account_type": customer.account_type,
        "account_status": customer.account_status
    }


@router.post("/{customer_id}/decline")
def decline_customer(
    customer_id: int,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    """Decline a pending customer registration"""
    customer = db.query(User).filter(
        User.id == customer_id,
        User.user_type == 'CUSTOMER'
    ).first()

    if not customer:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Customer not found"
        )

    if customer.account_status != 'pending':
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Customer account is already '{customer.account_status}', not pending"
        )

    customer.account_status = 'declined'
    db.commit()
    db.refresh(customer)

    logger.info(f"Admin {current_admin.email} declined customer {customer.email}")

    # Optionally send decline notification
    try:
        notification_service.send_email(
            to_emails=[customer.email],
            subject="OPENDC Portal - Account Application Update",
            body=f"""
            <html>
            <body style="font-family: Arial, sans-serif; line-height: 1.6; max-width: 600px; margin: 0 auto;">
                <div style="background-color: #2563eb; color: white; padding: 20px; text-align: center;">
                    <h1 style="margin: 0;">OPENDC</h1>
                    <p style="margin: 5px 0 0 0;">Customer Portal</p>
                </div>
                <div style="padding: 30px;">
                    <h2 style="color: #1f2937;">Account Application Update</h2>
                    <p>Hi {customer.name or 'Customer'},</p>
                    <p>Thank you for your interest in the OPENDC Customer Portal. Unfortunately, we are unable to approve your account at this time.</p>
                    <p>If you believe this is an error or would like more information, please contact us at support@opendc.com.</p>
                    <hr style="border: none; border-top: 1px solid #e5e7eb; margin: 30px 0;">
                    <p style="color: #6b7280; font-size: 14px;">
                        If you have any questions, please contact us at support@opendc.com
                    </p>
                </div>
            </body>
            </html>
            """
        )
    except Exception as e:
        logger.error(f"Failed to send decline notification to {customer.email}: {e}")

    return {
        "message": f"Customer {customer.email} declined",
        "customer_id": customer.id,
        "account_status": customer.account_status
    }


@router.patch("/{customer_id}/account-type")
def update_customer_account_type(
    customer_id: int,
    update_data: UpdateAccountTypeRequest,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    """Update the account type for a customer (admin only)"""
    customer = db.query(User).filter(
        User.id == customer_id,
        User.user_type == 'CUSTOMER'
    ).first()

    if not customer:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Customer not found"
        )

    # Validate account_type
    if update_data.account_type not in ('dealer', 'home_builder'):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid account type. Must be 'dealer' or 'home_builder'"
        )

    old_type = customer.account_type
    customer.account_type = update_data.account_type
    db.commit()
    db.refresh(customer)

    logger.info(
        f"Admin {current_admin.email} changed account type for "
        f"{customer.email} from '{old_type}' to '{update_data.account_type}'"
    )

    return {
        "message": f"Account type updated to '{update_data.account_type}'",
        "customer_id": customer.id,
        "account_type": customer.account_type
    }


class ProfileQuotingMode(BaseModel):
    mode: str  # off | shadow | on


class ProfileFieldEdit(BaseModel):
    value: Optional[object] = None
    locked: bool = False


class CustomerProfileUpdate(BaseModel):
    fields: dict = {}
    contacts: Optional[List[dict]] = None
    email_domains: Optional[List[str]] = None
    ship_to: Optional[dict] = None
    contacts_locked: Optional[bool] = None
    domains_locked: Optional[bool] = None
    ship_to_locked: Optional[bool] = None


class ProfileSeedRequest(BaseModel):
    bc_customer_id: Optional[str] = None
    documents: Optional[List[dict]] = None


def _profile_payload(db: Session, bc_customer_id: str) -> dict:
    customer = db.query(BCCustomer).filter(BCCustomer.bc_customer_id == bc_customer_id).first()
    if customer is None and get_profile(db, bc_customer_id) is None:
        raise HTTPException(status_code=404, detail="BC customer not found")
    payload = profile_to_dict(get_profile(db, bc_customer_id), customer)
    payload["quoting_mode"] = quoting_mode(db)
    return payload


@router.get("/profile-quoting")
def get_profile_quoting_mode(
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """off, shadow, or on. Missing setting is off."""
    return {"mode": quoting_mode(db)}


@router.put("/profile-quoting")
def update_profile_quoting_mode(
    body: ProfileQuotingMode,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """Turn profile quoting off, leave it in shadow, or turn it on.

    off is the production default. shadow computes and stores the result
    without changing the quote that is sent to Business Central.
    """
    try:
        mode = set_quoting_mode(db, body.mode, user_id=current_admin.id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    db.commit()
    logger.info("Customer profile quoting set to %s by %s", mode, current_admin.email)
    return {"mode": mode}


class ShopDrawingFlagUpdate(BaseModel):
    shop_drawing_real_profiles: Optional[str] = None


class InboxAutomationUpdate(BaseModel):
    email_attachment_reading: Optional[str] = None
    missing_info_reply: Optional[str] = None
    quote_send_draft: Optional[str] = None
    customer_approval_detection: Optional[str] = None
    quote_po_auto_convert: Optional[str] = None
    quote_window_patterns: Optional[str] = None
    quote_opener_mapping: Optional[str] = None
    quote_struts_per_section: Optional[str] = None
    quote_crating_history: Optional[str] = None
    quote_kanata_series_history: Optional[str] = None
    quote_adjustable_prep: Optional[str] = None
    quote_series_fallback: Optional[str] = None


class QuotePriceOverridesUpdate(BaseModel):
    quote_replacement_section_pricing: Optional[str] = None
    quote_section_finder: Optional[str] = None
    quote_flat_residential_windows: Optional[str] = None
    residential_window_long_price: Optional[float] = None
    residential_window_short_price: Optional[float] = None


@router.get("/shop-drawing-flags")
def get_shop_drawing_flags(
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """Shop-drawing switches. Each one is off until someone turns it on."""
    from app.services.shop_drawing_settings import shop_drawing_modes
    return {"modes": shop_drawing_modes(db)}


@router.put("/shop-drawing-flags")
def update_shop_drawing_flags(
    body: ShopDrawingFlagUpdate,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    from app.services.shop_drawing_settings import (
        SHOP_DRAWING_SETTING_KEYS,
        set_shop_drawing_mode,
        shop_drawing_modes,
    )
    updates = body.model_dump(exclude_unset=True)
    unknown = [key for key in updates if key not in SHOP_DRAWING_SETTING_KEYS]
    if unknown:
        raise HTTPException(status_code=400, detail=f"Unknown setting {unknown[0]}")
    try:
        for key, mode in updates.items():
            set_shop_drawing_mode(db, key, mode, user_id=current_admin.id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    db.commit()
    logger.info("Shop drawing flags updated by %s: %s", current_admin.email, updates)
    return {"modes": shop_drawing_modes(db)}


@router.get("/inbox-automation")
def get_inbox_automation(
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """Quote-inbox switches. Each one is off until someone turns it on."""
    from app.services.inbox_settings import inbox_modes
    return {"modes": inbox_modes(db)}


@router.put("/inbox-automation")
def update_inbox_automation(
    body: InboxAutomationUpdate,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    from app.services.inbox_settings import INBOX_SETTING_KEYS, set_inbox_mode
    updates = body.model_dump(exclude_unset=True)
    unknown = [key for key in updates if key not in INBOX_SETTING_KEYS]
    if unknown:
        raise HTTPException(status_code=400, detail=f"Unknown setting {unknown[0]}")
    try:
        for key, mode in updates.items():
            set_inbox_mode(db, key, mode, user_id=current_admin.id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    db.commit()
    from app.services.inbox_settings import inbox_modes
    logger.info("Inbox automation updated by %s: %s", current_admin.email, updates)
    return {"modes": inbox_modes(db)}


@router.get("/quote-price-overrides")
def get_quote_price_overrides(
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """Replacement-section list price and flat residential window rates.

    Sections and the finder are off until someone turns them on. Flat
    residential windows are on, at the default long and short rates, until
    someone saves a different mode or price. Stored in app_settings, so
    there is no migration. A missing window row is on.
    """
    from app.services.quote_price_overrides import load_price_overrides
    return load_price_overrides(db).as_api()


@router.put("/quote-price-overrides")
def update_quote_price_overrides(
    body: QuotePriceOverridesUpdate,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    from app.services.quote_price_overrides import save_price_overrides
    try:
        saved = save_price_overrides(
            db,
            user_id=current_admin.id,
            panel_mode=body.quote_replacement_section_pricing,
            finder_mode=body.quote_section_finder,
            window_mode=body.quote_flat_residential_windows,
            long_price=body.residential_window_long_price,
            short_price=body.residential_window_short_price,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    db.commit()
    logger.info(
        "Quote price overrides updated by %s: %s",
        current_admin.email,
        body.model_dump(exclude_unset=True),
    )
    return saved.as_api()


class OperatorPricingUpdate(BaseModel):
    enabled: Optional[bool] = None
    margins: Optional[dict] = None
    costs: Optional[dict] = None
    name: Optional[str] = None
    cost_basis: Optional[str] = None


@router.get("/operator-pricing/{customer_ref}")
def get_operator_pricing(
    customer_ref: str,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """Customer-specific operator cost table, margins and computed prices.

    ``customer_ref`` is the BC customer number (C00130) or BC customer GUID.
    """
    from app.services.customer_operator_pricing import describe
    found = describe(db, customer_ref)
    if found is None:
        raise HTTPException(status_code=404, detail="No operator pricing rule for this customer")
    return found


@router.put("/operator-pricing/{customer_ref}")
def update_operator_pricing(
    customer_ref: str,
    body: OperatorPricingUpdate,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """Monthly review hook: replace the cost table or margins for one customer.

    ``costs`` is ``{part_number: {"cost": 123.45, "source": "..."}}`` and
    replaces the whole table when sent. Prices are cost / (1 - margin) by
    OPxx prefix (OP19 LiftMaster, OP20 Nice / Micanan).
    """
    from app.services.customer_operator_pricing import save_customer_rule
    try:
        saved = save_customer_rule(
            db,
            customer_ref,
            enabled=body.enabled,
            margins=body.margins,
            costs=body.costs,
            name=body.name,
            cost_basis=body.cost_basis,
            user_id=current_admin.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    db.commit()
    logger.info("Operator pricing for %s updated by %s", customer_ref, current_admin.email)
    return saved


@router.get("/by-bc/{bc_customer_id}/profile")
def get_customer_profile(
    bc_customer_id: str,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """Ordering profile for one BC customer. Empty until seeded or edited."""
    return _profile_payload(db, bc_customer_id)


@router.put("/by-bc/{bc_customer_id}/profile")
def update_customer_profile(
    bc_customer_id: str,
    body: CustomerProfileUpdate,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """Staff edit. Changing a value locks that field against the next seed."""
    customer = db.query(BCCustomer).filter(BCCustomer.bc_customer_id == bc_customer_id).first()
    if customer is None and get_profile(db, bc_customer_id) is None:
        raise HTTPException(status_code=404, detail="BC customer not found")
    apply_staff_edit(
        db,
        bc_customer_id,
        body.model_dump(exclude_unset=True),
        staff_name=current_admin.email,
    )
    db.commit()
    return _profile_payload(db, bc_customer_id)


@router.post("/profiles/seed")
def seed_customer_profiles(
    body: ProfileSeedRequest,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """Re-read BC order and invoice history. Read-only against BC.

    Pass ``documents`` to seed from a payload instead of calling BC.
    Locked fields are left as staff set them.
    """
    from app.db.database import SessionLocal
    from app.integrations.bc.client import bc_client
    # One customer, or a caller-supplied document list, stays in this request.
    if body.bc_customer_id or body.documents is not None:
        stats = seed_profiles(
            db,
            bc_customer_id=body.bc_customer_id,
            documents=body.documents,
        )
        db.commit()
        logger.info(
            "Profile seed by %s: %s customers, %s documents",
            current_admin.email, stats.get("customers"), stats.get("documents"),
        )
        return stats
    current = seed_job_status(db)
    if current.get("status") == "running":
        raise HTTPException(status_code=409, detail="A profile seed is already running")
    ids = [
        row[0]
        for row in db.query(BCCustomer.bc_customer_id)
        .filter(~BCCustomer.bc_customer_id.like("TEMP-%"))
        .all()
    ]

    def _fetch(customer_id):
        return documents_from_bc(bc_client, customer_id)

    job = mark_seed_started(db, len(ids))
    db.commit()
    start_background_seed(ids, _fetch, SessionLocal, pause=0.25)
    logger.info("Profile seed-all started by %s for %s customers", current_admin.email, len(ids))
    return job


@router.get("/profiles/seed-status")
def customer_profile_seed_status(
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    return seed_job_status(db)


@router.post("/profiles/seed-reset")
def customer_profile_seed_reset(
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """Drop a seed that is still marked running after its worker is gone."""
    payload = reset_seed_job(db)
    db.commit()
    logger.info("Profile seed reset by %s", current_admin.email)
    return payload


@router.get("/{customer_id}", response_model=CustomerDetailResponse)
def get_customer(
    customer_id: int,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    """Get customer details"""
    customer = db.query(User).filter(
        User.id == customer_id,
        User.user_type == 'CUSTOMER'
    ).first()

    if not customer:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Customer not found"
        )

    # Get BC customer info if linked
    bc_company_name = None
    bc_price_multiplier = None
    pricing_tier = None
    freight_override = None
    freight_percent = None
    bc_contact_name = None
    bc_email = None
    bc_phone = None

    if customer.bc_customer_id:
        bc_customer = db.query(BCCustomer).filter(
            BCCustomer.bc_customer_id == customer.bc_customer_id
        ).first()
        if bc_customer:
            bc_company_name = bc_customer.company_name
            bc_price_multiplier = bc_customer.price_multiplier
            pricing_tier = bc_customer.pricing_tier
            policy = customer_freight_policy(bc_customer)
            freight_override = policy["mode"]
            freight_percent = policy["percent"]
            bc_contact_name = bc_customer.contact_name
            bc_email = bc_customer.email
            bc_phone = bc_customer.phone

    # Count quotes
    saved_quotes_count = db.query(SavedQuoteConfig).filter(
        SavedQuoteConfig.user_id == customer.id
    ).count()

    submitted_quotes_count = db.query(SavedQuoteConfig).filter(
        SavedQuoteConfig.user_id == customer.id,
        SavedQuoteConfig.is_submitted == True
    ).count()

    return CustomerDetailResponse(
        id=customer.id,
        email=customer.email,
        name=customer.name,
        is_active=customer.is_active,
        email_verified=customer.email_verified or False,
        account_type=getattr(customer, 'account_type', None) or 'dealer',
        account_status=getattr(customer, 'account_status', None) or 'active',
        company_name=getattr(customer, 'company_name', None),
        phone=getattr(customer, 'phone', None),
        bc_customer_id=customer.bc_customer_id,
        bc_company_name=bc_company_name,
        bc_price_multiplier=bc_price_multiplier,
        pricing_tier=pricing_tier,
        freight_override=freight_override,
        freight_percent=freight_percent,
        bc_contact_name=bc_contact_name,
        bc_email=bc_email,
        bc_phone=bc_phone,
        created_at=customer.created_at,
        last_login_at=customer.last_login_at,
        saved_quotes_count=saved_quotes_count,
        submitted_quotes_count=submitted_quotes_count
    )


@router.post("/{customer_id}/link", response_model=CustomerDetailResponse)
def link_customer_to_bc(
    customer_id: int,
    link_data: LinkCustomerRequest,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    """Link a customer portal account to a BC customer"""
    customer = db.query(User).filter(
        User.id == customer_id,
        User.user_type == 'CUSTOMER'
    ).first()

    if not customer:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Customer not found"
        )

    # Verify BC customer exists
    bc_customer = db.query(BCCustomer).filter(
        BCCustomer.bc_customer_id == link_data.bc_customer_id
    ).first()

    if not bc_customer:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="BC customer not found"
        )

    # Check if already linked to another portal account
    existing_link = db.query(User).filter(
        User.bc_customer_id == link_data.bc_customer_id,
        User.id != customer_id
    ).first()

    if existing_link:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"BC customer is already linked to another portal account ({existing_link.email})"
        )

    # Update customer
    customer.bc_customer_id = link_data.bc_customer_id
    db.commit()
    db.refresh(customer)

    logger.info(f"Admin {current_admin.email} linked customer {customer.email} to BC customer {link_data.bc_customer_id}")

    return get_customer(customer_id, current_admin, db)


@router.post("/{customer_id}/unlink", response_model=CustomerDetailResponse)
def unlink_customer_from_bc(
    customer_id: int,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    """Unlink a customer portal account from BC customer"""
    customer = db.query(User).filter(
        User.id == customer_id,
        User.user_type == 'CUSTOMER'
    ).first()

    if not customer:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Customer not found"
        )

    old_bc_id = customer.bc_customer_id
    customer.bc_customer_id = None
    db.commit()
    db.refresh(customer)

    logger.info(f"Admin {current_admin.email} unlinked customer {customer.email} from BC customer {old_bc_id}")

    return get_customer(customer_id, current_admin, db)


# ============================================================================
# LINKED USERS — multiple staff per BC customer (e.g. 2 quoters at one dealer)
# ============================================================================

class LinkedUserResponse(BaseModel):
    id: int
    email: str
    name: Optional[str]
    is_active: bool
    is_customer_admin: bool = False
    account_status: Optional[str] = None
    last_login_at: Optional[datetime]
    created_at: datetime


class AddLinkedUserRequest(BaseModel):
    email: EmailStr
    name: Optional[str] = None
    password: Optional[str] = None
    account_type: Optional[str] = None  # 'dealer' / 'home_builder' — defaults to anchor's
    is_customer_admin: bool = False  # mark as customer-admin on create


class UpdateLinkedUserRequest(BaseModel):
    """Admin-side patch on a linked user — role + status only.
    Admins can flip these freely; the customer-side endpoint has stricter
    rules (no last-admin removal, etc.). On the admin side the assumption
    is that OPENDC support knows what they're doing.
    """
    is_customer_admin: Optional[bool] = None
    is_active: Optional[bool] = None


@router.get("/{customer_id}/linked-users", response_model=List[LinkedUserResponse])
def list_linked_users(
    customer_id: int,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """List every customer-portal user sharing this customer's BC link.

    The path id is a User row; we resolve its bc_customer_id and return all
    customer users with that same link (including the anchor user itself).
    For unlinked accounts this just returns the anchor.
    """
    anchor = db.query(User).filter(
        User.id == customer_id,
        User.user_type == "CUSTOMER",
    ).first()
    if not anchor:
        raise HTTPException(404, "Customer not found")

    if not anchor.bc_customer_id:
        return [LinkedUserResponse.model_validate(anchor, from_attributes=True)]

    users = db.query(User).filter(
        User.bc_customer_id == anchor.bc_customer_id,
        User.user_type == "CUSTOMER",
    ).order_by(User.created_at.asc()).all()
    return [LinkedUserResponse.model_validate(u, from_attributes=True) for u in users]


@router.post("/{customer_id}/linked-users", response_model=LinkedUserResponse)
def add_linked_user(
    customer_id: int,
    body: AddLinkedUserRequest,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """Add another staff user under the same BC customer.

    If a user with the given email already exists, we link them to this
    BC customer (setting account_status='active' so they can log in
    immediately). Otherwise we create a fresh approved user with an
    admin-set password.
    """
    anchor = db.query(User).filter(
        User.id == customer_id,
        User.user_type == "CUSTOMER",
    ).first()
    if not anchor:
        raise HTTPException(404, "Customer not found")
    if not anchor.bc_customer_id:
        raise HTTPException(
            400,
            "Anchor customer is not linked to a BC customer. Link the BC "
            "customer first, then add staff users.",
        )

    target = db.query(User).filter(User.email == body.email).first()
    if target:
        if target.user_type != "CUSTOMER":
            raise HTTPException(400, "That email belongs to a non-customer account.")
        if target.bc_customer_id and target.bc_customer_id != anchor.bc_customer_id:
            raise HTTPException(
                400,
                "That user is already linked to a different BC customer. "
                "Unlink them from that account first.",
            )
        target.bc_customer_id = anchor.bc_customer_id
        target.account_status = "active"
        target.is_active = True
        if body.name and not target.name:
            target.name = body.name
        if body.account_type:
            target.account_type = body.account_type
        elif not target.account_type and anchor.account_type:
            target.account_type = anchor.account_type
        if body.password:
            target.password_hash = auth_service.get_password_hash(body.password)
        target.is_customer_admin = bool(body.is_customer_admin)
        db.commit()
        db.refresh(target)
        logger.info(
            f"Admin {current_admin.email} linked existing user {target.email} "
            f"to BC customer {anchor.bc_customer_id} (alongside {anchor.email})"
        )
        return LinkedUserResponse.model_validate(target, from_attributes=True)

    # Create a fresh user. Require a password since they'll need to log in.
    if not body.password or len(body.password) < 8:
        raise HTTPException(
            400,
            "Password is required (min 8 chars) when creating a new staff user.",
        )

    new_user = User(
        email=body.email,
        password_hash=auth_service.get_password_hash(body.password),
        name=body.name,
        role=UserRole.VIEWER,
        user_type="CUSTOMER",
        is_active=True,
        email_verified=True,
        account_type=body.account_type or anchor.account_type or "dealer",
        account_status="active",
        company_name=anchor.company_name,
        bc_customer_id=anchor.bc_customer_id,
        is_customer_admin=bool(body.is_customer_admin),
    )
    db.add(new_user)
    db.commit()
    db.refresh(new_user)
    logger.info(
        f"Admin {current_admin.email} created new linked user {new_user.email} "
        f"under BC customer {anchor.bc_customer_id} (alongside {anchor.email})"
    )
    return LinkedUserResponse.model_validate(new_user, from_attributes=True)


@router.patch("/{customer_id}/linked-users/{linked_id}", response_model=LinkedUserResponse)
def update_linked_user(
    customer_id: int,
    linked_id: int,
    body: UpdateLinkedUserRequest,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """Toggle is_customer_admin / is_active on a linked user.

    Used to grant or revoke customer-admin powers from the OPENDC side,
    or to enable/disable login. No last-admin safety check here — the
    admin side is the override path.
    """
    anchor = db.query(User).filter(
        User.id == customer_id,
        User.user_type == "CUSTOMER",
    ).first()
    if not anchor:
        raise HTTPException(404, "Customer not found")

    target = db.query(User).filter(
        User.id == linked_id,
        User.user_type == "CUSTOMER",
    ).first()
    if not target:
        raise HTTPException(404, "Linked user not found")

    # Only allow updating users on the same BC account, or the anchor
    # itself (which may be unlinked).
    if anchor.bc_customer_id and target.bc_customer_id != anchor.bc_customer_id and target.id != anchor.id:
        raise HTTPException(400, "That user is not on this account.")

    changed = []
    if body.is_customer_admin is not None:
        target.is_customer_admin = bool(body.is_customer_admin)
        changed.append(f"admin={target.is_customer_admin}")
    if body.is_active is not None:
        target.is_active = bool(body.is_active)
        changed.append(f"active={target.is_active}")

    db.commit()
    db.refresh(target)
    logger.info(
        f"Admin {current_admin.email} updated linked user {target.email} "
        f"({', '.join(changed) or 'no changes'})"
    )
    return LinkedUserResponse.model_validate(target, from_attributes=True)


@router.delete("/{customer_id}/linked-users/{linked_id}")
def remove_linked_user(
    customer_id: int,
    linked_id: int,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """Unlink (don't delete) a staff user from this BC customer.

    Refuses if `linked_id == customer_id` — the anchor user itself can't be
    unlinked from this endpoint; use the existing /unlink endpoint for that.
    """
    if linked_id == customer_id:
        raise HTTPException(
            400, "Cannot remove the anchor user via this endpoint. Use /unlink instead."
        )
    anchor = db.query(User).filter(
        User.id == customer_id,
        User.user_type == "CUSTOMER",
    ).first()
    if not anchor:
        raise HTTPException(404, "Customer not found")
    target = db.query(User).filter(
        User.id == linked_id,
        User.user_type == "CUSTOMER",
        User.bc_customer_id == anchor.bc_customer_id,
    ).first()
    if not target:
        raise HTTPException(404, "Linked user not found on this account")
    target.bc_customer_id = None
    db.commit()
    logger.info(
        f"Admin {current_admin.email} removed linked user {target.email} "
        f"from BC customer {anchor.bc_customer_id}"
    )
    return {"message": f"Removed {target.email} from this account"}


@router.patch("/{customer_id}", response_model=CustomerDetailResponse)
def update_customer(
    customer_id: int,
    update_data: UpdateCustomerRequest,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    """Update customer account details"""
    customer = db.query(User).filter(
        User.id == customer_id,
        User.user_type == 'CUSTOMER'
    ).first()

    if not customer:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Customer not found"
        )

    if update_data.name is not None:
        customer.name = update_data.name

    if update_data.is_active is not None:
        customer.is_active = update_data.is_active

    if update_data.email_verified is not None:
        customer.email_verified = update_data.email_verified

    db.commit()
    db.refresh(customer)

    logger.info(f"Admin {current_admin.email} updated customer {customer.email}")

    return get_customer(customer_id, current_admin, db)


@router.post("", response_model=CustomerDetailResponse)
def create_customer(
    create_data: CreateCustomerRequest,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    """Create a new customer account (admin-created)"""
    # Check if email already exists
    existing = db.query(User).filter(User.email == create_data.email).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="An account with this email already exists"
        )

    # Verify BC customer if provided
    if create_data.bc_customer_id:
        bc_customer = db.query(BCCustomer).filter(
            BCCustomer.bc_customer_id == create_data.bc_customer_id
        ).first()
        if not bc_customer:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="BC customer not found"
            )

    # Create user
    password_hash = auth_service.get_password_hash(create_data.password)

    customer = User(
        email=create_data.email,
        password_hash=password_hash,
        name=create_data.name,
        role=UserRole.VIEWER,
        user_type='CUSTOMER',
        is_active=True,
        email_verified=True,  # Admin-created accounts are pre-verified
        bc_customer_id=create_data.bc_customer_id
    )

    db.add(customer)
    db.commit()
    db.refresh(customer)

    logger.info(f"Admin {current_admin.email} created customer account {customer.email}")

    return get_customer(customer.id, current_admin, db)


@router.patch("/{customer_id}/pricing-tier")
def update_customer_pricing_tier(
    customer_id: int,
    update_data: UpdatePricingTierRequest,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    """Set the pricing tier for a customer's linked BC account"""
    customer = db.query(User).filter(
        User.id == customer_id,
        User.user_type == 'CUSTOMER'
    ).first()

    if not customer:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Customer not found"
        )

    if not customer.bc_customer_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Customer is not linked to a BC account"
        )

    bc_customer = db.query(BCCustomer).filter(
        BCCustomer.bc_customer_id == customer.bc_customer_id
    ).first()

    if not bc_customer:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="BC customer record not found"
        )

    # Validate tier value
    valid_tiers = {"gold", "silver", "bronze", "retail"}
    tier = update_data.pricing_tier
    if tier is not None:
        tier = tier.lower().strip()
        if tier not in valid_tiers:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid pricing tier: {tier}. Must be one of: {', '.join(sorted(valid_tiers))}"
            )

    bc_customer.pricing_tier = tier
    db.commit()

    logger.info(
        f"Admin {current_admin.email} set pricing tier for "
        f"{bc_customer.company_name} ({bc_customer.bc_customer_id}) to '{tier}'"
    )

    return get_customer(customer_id, current_admin, db)


@router.patch("/{customer_id}/freight")
def update_customer_freight(
    customer_id: int,
    update_data: UpdateFreightOverrideRequest,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    """Set how freight is charged on this customer's portal quotes.

    default uses the province rate (Alberta 7%, otherwise 9%).
    waive drops freight to $0 on every quote.
    percent replaces the province rate with freight_percent.
    A typed freight amount on one staff quote still wins over this rule.
    """
    customer = db.query(User).filter(
        User.id == customer_id,
        User.user_type == 'CUSTOMER'
    ).first()

    if not customer:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Customer not found"
        )

    if not customer.bc_customer_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Customer is not linked to a BC account"
        )

    bc_customer = db.query(BCCustomer).filter(
        BCCustomer.bc_customer_id == customer.bc_customer_id
    ).first()

    if not bc_customer:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="BC customer record not found"
        )

    try:
        assign_freight_override(
            bc_customer,
            update_data.freight_override,
            update_data.freight_percent,
        )
    except FreightOverrideError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        )

    db.commit()

    logger.info(
        f"Admin {current_admin.email} set freight override for "
        f"{bc_customer.company_name} ({bc_customer.bc_customer_id}) to "
        f"'{bc_customer.freight_override}'"
        + (f" {bc_customer.freight_percent}%" if bc_customer.freight_percent is not None else "")
    )

    return get_customer(customer_id, current_admin, db)


class SetPasswordRequest(BaseModel):
    new_password: str


@router.post("/{customer_id}/set-password")
def set_customer_password(
    customer_id: int,
    request: SetPasswordRequest,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    """Directly set a customer's password (admin use only)"""
    customer = db.query(User).filter(
        User.id == customer_id,
        User.user_type == 'CUSTOMER'
    ).first()

    if not customer:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Customer not found"
        )

    if len(request.new_password) < 8:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Password must be at least 8 characters"
        )

    customer.password_hash = auth_service.get_password_hash(request.new_password)
    # Clear any pending reset token
    customer.password_reset_token = None
    customer.password_reset_expires = None
    db.commit()

    logger.info(f"Admin {current_admin.email} set password for customer {customer.email}")

    return {"message": "Password updated successfully"}


# ============================================================================
# INSTALL PRICING ENDPOINTS
# ============================================================================

class InstallPricingRequest(BaseModel):
    residential_small: Optional[float] = None
    residential_medium: Optional[float] = None
    residential_large: Optional[float] = None
    commercial_base_rate: Optional[float] = None
    commercial_sqft_rate: Optional[float] = None
    max_auto_height: Optional[int] = 168
    travel_rate_per_km: Optional[float] = None


class InstallPricingResponse(BaseModel):
    id: int
    customer_id: int
    residential_small: Optional[float] = None
    residential_medium: Optional[float] = None
    residential_large: Optional[float] = None
    commercial_base_rate: Optional[float] = None
    commercial_sqft_rate: Optional[float] = None
    max_auto_height: int
    travel_rate_per_km: Optional[float] = None

    class Config:
        from_attributes = True


@router.get("/{customer_id}/install-pricing")
def get_customer_install_pricing(
    customer_id: int,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    """Get a customer's install pricing configuration"""
    customer = db.query(User).filter(
        User.id == customer_id,
        User.user_type == 'CUSTOMER'
    ).first()
    if not customer:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Customer not found")

    pricing = install_pricing_service.get_customer_pricing(customer_id, db)
    if not pricing:
        return {"install_pricing": None}

    return {
        "install_pricing": {
            "id": pricing.id,
            "customer_id": pricing.customer_id,
            "residential_small": float(pricing.residential_small) if pricing.residential_small is not None else None,
            "residential_medium": float(pricing.residential_medium) if pricing.residential_medium is not None else None,
            "residential_large": float(pricing.residential_large) if pricing.residential_large is not None else None,
            "commercial_base_rate": float(pricing.commercial_base_rate) if pricing.commercial_base_rate is not None else None,
            "commercial_sqft_rate": float(pricing.commercial_sqft_rate) if pricing.commercial_sqft_rate is not None else None,
            "max_auto_height": pricing.max_auto_height,
            "travel_rate_per_km": float(pricing.travel_rate_per_km) if pricing.travel_rate_per_km is not None else None,
        }
    }


@router.put("/{customer_id}/install-pricing")
def set_customer_install_pricing(
    customer_id: int,
    data: InstallPricingRequest,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    """Set/update a customer's install pricing configuration (upsert)"""
    customer = db.query(User).filter(
        User.id == customer_id,
        User.user_type == 'CUSTOMER'
    ).first()
    if not customer:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Customer not found")

    pricing = install_pricing_service.upsert_customer_pricing(
        customer_id=customer_id,
        data=data.model_dump(exclude_none=False),
        db=db,
    )

    logger.info(f"Admin {current_admin.email} updated install pricing for customer {customer.email}")

    return {
        "install_pricing": {
            "id": pricing.id,
            "customer_id": pricing.customer_id,
            "residential_small": float(pricing.residential_small) if pricing.residential_small is not None else None,
            "residential_medium": float(pricing.residential_medium) if pricing.residential_medium is not None else None,
            "residential_large": float(pricing.residential_large) if pricing.residential_large is not None else None,
            "commercial_base_rate": float(pricing.commercial_base_rate) if pricing.commercial_base_rate is not None else None,
            "commercial_sqft_rate": float(pricing.commercial_sqft_rate) if pricing.commercial_sqft_rate is not None else None,
            "max_auto_height": pricing.max_auto_height,
            "travel_rate_per_km": float(pricing.travel_rate_per_km) if pricing.travel_rate_per_km is not None else None,
        }
    }


@router.delete("/{customer_id}")
def delete_customer(
    customer_id: int,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    """Delete a customer account"""
    customer = db.query(User).filter(
        User.id == customer_id,
        User.user_type == 'CUSTOMER'
    ).first()

    if not customer:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Customer not found"
        )

    email = customer.email
    db.delete(customer)
    db.commit()

    logger.info(f"Admin {current_admin.email} deleted customer account {email}")

    return {"message": f"Customer account {email} deleted successfully"}


@router.get("/{customer_id}/activity")
def get_customer_activity(
    customer_id: int,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    """Get customer activity - saved quotes and orders"""
    customer = db.query(User).filter(
        User.id == customer_id,
        User.user_type == 'CUSTOMER'
    ).first()

    if not customer:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Customer not found"
        )

    # Get saved quotes
    quotes = db.query(SavedQuoteConfig).filter(
        SavedQuoteConfig.user_id == customer.id
    ).order_by(SavedQuoteConfig.created_at.desc()).all()

    quotes_data = [
        {
            "id": q.id,
            "name": q.name,
            "status": "submitted" if q.is_submitted else "draft",
            "bc_quote_number": q.bc_quote_number,
            "created_at": q.created_at.isoformat() if q.created_at else None,
            "submitted_at": q.submitted_at.isoformat() if q.submitted_at else None,
        }
        for q in quotes
    ]

    # Get orders via bc_customer_id
    orders_data = []
    if customer.bc_customer_id:
        orders = db.query(SalesOrder).filter(
            SalesOrder.customer_id == customer.bc_customer_id
        ).order_by(SalesOrder.created_at.desc()).all()

        orders_data = [
            {
                "id": o.id,
                "bc_order_number": o.bc_order_number,
                "status": o.status.value,
                "total_amount": float(o.total_amount) if o.total_amount else None,
                "created_at": o.created_at.isoformat() if o.created_at else None,
            }
            for o in orders
        ]

    return {
        "quotes": quotes_data,
        "orders": orders_data,
        "last_login_at": customer.last_login_at.isoformat() if customer.last_login_at else None,
    }


@router.get("/{customer_id}/quotes")
def list_customer_quotes(
    customer_id: int,
    search: Optional[str] = None,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """Admin: list all SavedQuoteConfig rows for one customer.

    Optional ?search= matches name (tag) or BC quote number, case-insensitive.
    Returns the same row shape the customer "My Quotes" page consumes so the
    admin UI can reuse the customer list component.
    """
    customer = db.query(User).filter(
        User.id == customer_id,
        User.user_type == 'CUSTOMER'
    ).first()
    if not customer:
        raise HTTPException(status_code=404, detail="Customer not found")

    like = f"%{search.strip()}%" if search and search.strip() else None
    q = db.query(SavedQuoteConfig).filter(SavedQuoteConfig.user_id == customer.id)
    if like:
        q = q.filter(or_(
            SavedQuoteConfig.name.ilike(like),
            SavedQuoteConfig.bc_quote_number.ilike(like),
            SavedQuoteConfig.creator_tag.ilike(like),
            SavedQuoteConfig.creator_email.ilike(like),
        ))
    configs = q.order_by(SavedQuoteConfig.created_at.desc()).all()

    snapshots = []
    if customer.bc_customer_id:
        snap_q = db.query(QuoteSnapshot).filter(
            QuoteSnapshot.creator_tag.isnot(None),
            QuoteSnapshot.bc_customer_id == customer.bc_customer_id,
        )
        if like:
            snap_q = snap_q.filter(or_(
                QuoteSnapshot.bc_quote_number.ilike(like),
                QuoteSnapshot.creator_tag.ilike(like),
                QuoteSnapshot.creator_email.ilike(like),
            ))
        snapshots = snap_q.order_by(QuoteSnapshot.created_at.desc()).all()
    saved_bc_ids = {c.bc_quote_id for c in configs if c.bc_quote_id}
    extra_snapshots = [s for s in snapshots if s.bc_quote_id not in saved_bc_ids]

    overlay = {}
    overlay_ids = [c.bc_quote_id for c in configs if c.bc_quote_id and not c.creator_tag]
    if overlay_ids:
        for snap in db.query(QuoteSnapshot).filter(QuoteSnapshot.bc_quote_id.in_(overlay_ids)).all():
            overlay[snap.bc_quote_id] = snap

    # Hydrate order_placed flag (matches customer portal _hydrate_order_placed)
    submitted_nums = [c.bc_quote_number for c in configs if c.bc_quote_number]
    submitted_nums.extend(s.bc_quote_number for s in extra_snapshots if s.bc_quote_number)
    ordered_nums: set = set()
    if submitted_nums and customer.bc_customer_id:
        rows = db.query(SalesOrder.bc_quote_number).filter(
            SalesOrder.customer_id == customer.bc_customer_id,
            SalesOrder.bc_quote_number.in_(submitted_nums),
        ).all()
        ordered_nums = {r[0] for r in rows if r[0]}

    def _row(config: SavedQuoteConfig) -> dict:
        snap = overlay.get(config.bc_quote_id)
        tag = config.creator_tag or (snap.creator_tag if snap else None)
        user_id = config.creator_user_id if config.creator_user_id is not None else (
            snap.creator_user_id if snap else None
        )
        email = config.creator_email or (snap.creator_email if snap else None)
        return {
            "id": config.id,
            "name": config.name,
            "description": config.description,
            "is_submitted": config.is_submitted,
            "bc_quote_number": config.bc_quote_number,
            "bc_quote_id": config.bc_quote_id,
            "created_at": config.created_at.isoformat() if config.created_at else None,
            "updated_at": config.updated_at.isoformat() if config.updated_at else None,
            "submitted_at": config.submitted_at.isoformat() if config.submitted_at else None,
            "order_placed": bool(config.bc_quote_number and config.bc_quote_number in ordered_nums),
            "creator_tag": tag,
            "creator_user_id": user_id,
            "creator_email": email,
        }

    payload = [_row(c) for c in configs]
    for snap in extra_snapshots:
        payload.append({
            "id": f"snapshot-{snap.id}",
            "name": snap.creator_tag or snap.bc_quote_number,
            "description": "Email auto-quote" if snap.source == "email" else "Configurator quote",
            "is_submitted": False,
            "bc_quote_number": snap.bc_quote_number,
            "bc_quote_id": snap.bc_quote_id,
            "created_at": snap.created_at.isoformat() if snap.created_at else None,
            "updated_at": snap.updated_at.isoformat() if snap.updated_at else None,
            "submitted_at": None,
            "order_placed": bool(snap.bc_quote_number and snap.bc_quote_number in ordered_nums),
            "creator_tag": snap.creator_tag,
            "creator_user_id": snap.creator_user_id,
            "creator_email": snap.creator_email,
        })
    return payload


@router.get("/notes-feed")
def get_notes_feed(
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
    note_type: Optional[str] = None,
    matched: Optional[str] = None,  # "matched" | "unmatched" | None
    limit: int = 100,
    offset: int = 0,
):
    """Global CRM feed — every note across every customer, reverse-chronological.
    Used by the Activity tab on the Customer Management page."""
    from app.db.models import CustomerNote

    query = db.query(CustomerNote)
    if note_type and note_type != 'all':
        query = query.filter(CustomerNote.note_type == note_type)
    if matched == 'matched':
        query = query.filter(CustomerNote.bc_customer_id.isnot(None))
    elif matched == 'unmatched':
        query = query.filter(CustomerNote.bc_customer_id.is_(None))

    total = query.count()
    notes = (
        query.order_by(CustomerNote.created_at.desc())
        .offset(offset)
        .limit(min(limit, 500))
        .all()
    )

    # Enrich with customer company name when matched, so the UI can show
    # "Acme Doors" instead of a bare GUID.
    customer_map: dict[str, str] = {}
    matched_ids = {n.bc_customer_id for n in notes if n.bc_customer_id}
    if matched_ids:
        customers = db.query(BCCustomer).filter(BCCustomer.bc_customer_id.in_(matched_ids)).all()
        customer_map = {c.bc_customer_id: c.company_name or c.contact_name or c.bc_customer_id for c in customers}

    return {
        "total": total,
        "notes": [
            {
                "id": n.id,
                "bc_customer_id": n.bc_customer_id,
                "customer_name": customer_map.get(n.bc_customer_id) if n.bc_customer_id else None,
                "match_key": n.match_key,
                "match_key_type": n.match_key_type,
                "note_type": n.note_type,
                "subject": n.subject,
                "body": n.body,
                "source": n.source,
                "source_ref": n.source_ref,
                "metadata": n.note_metadata,
                "created_at": n.created_at.isoformat() if n.created_at else None,
            }
            for n in notes
        ],
    }


@router.post("/notes/{note_id}/link")
def link_note_to_customer(
    note_id: int,
    body: dict,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """Assign an unmatched note to a specific BC customer. Used for triaging
    calls/emails from numbers that didn't auto-match."""
    from app.db.models import CustomerNote

    bc_customer_id = body.get('bc_customer_id')
    if not bc_customer_id:
        raise HTTPException(status_code=400, detail="bc_customer_id is required")

    customer = db.query(BCCustomer).filter(BCCustomer.bc_customer_id == bc_customer_id).first()
    if not customer:
        raise HTTPException(status_code=404, detail="BC customer not found")

    note = db.query(CustomerNote).filter(CustomerNote.id == note_id).first()
    if not note:
        raise HTTPException(status_code=404, detail="Note not found")

    note.bc_customer_id = bc_customer_id
    db.commit()
    return {"ok": True, "note_id": note_id, "bc_customer_id": bc_customer_id}


@router.get("/{customer_id}/notes")
def get_customer_notes(
    customer_id: int,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
    limit: int = 100,
):
    """List CRM notes (call transcripts, email summaries, meeting notes) logged
    by Donna / AI agents for this customer. Reverse-chronological."""
    customer = db.query(User).filter(
        User.id == customer_id,
        User.user_type == 'CUSTOMER',
    ).first()

    if not customer:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Customer not found",
        )

    if not customer.bc_customer_id:
        return {"notes": []}

    notes = (
        db.query(CustomerNote)
        .filter(CustomerNote.bc_customer_id == customer.bc_customer_id)
        .order_by(CustomerNote.created_at.desc())
        .limit(min(limit, 500))
        .all()
    )

    return {
        "notes": [
            {
                "id": n.id,
                "note_type": n.note_type,
                "subject": n.subject,
                "body": n.body,
                "source": n.source,
                "source_ref": n.source_ref,
                "match_key": n.match_key,
                "metadata": n.note_metadata,
                "created_at": n.created_at.isoformat() if n.created_at else None,
            }
            for n in notes
        ]
    }


@router.post("/{customer_id}/reset-password")
def admin_reset_password(
    customer_id: int,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    """Generate a password reset link for a customer (admin-initiated)"""
    customer = db.query(User).filter(
        User.id == customer_id,
        User.user_type == 'CUSTOMER'
    ).first()

    if not customer:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Customer not found"
        )

    # Generate reset token with 1-hour expiry
    reset_token = secrets.token_urlsafe(32)
    customer.password_reset_token = reset_token
    customer.password_reset_expires = datetime.utcnow() + timedelta(hours=1)
    db.commit()

    reset_link = f"{settings.CUSTOMER_PORTAL_URL}#/reset-password/{reset_token}"

    logger.info(f"Admin {current_admin.email} generated password reset for customer {customer.email}")

    return {
        "reset_token": reset_token,
        "reset_link": reset_link,
        "expires_in_hours": 1,
    }
