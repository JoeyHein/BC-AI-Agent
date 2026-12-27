"""Customer portal saved-quote, pricing, and BC quote routes."""
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import Response
from sqlalchemy.orm import Session
from pydantic import BaseModel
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

@router.get("/saved-quotes", response_model=List[SavedQuoteConfigResponse])
def list_saved_quotes(
    search: Optional[str] = None,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db)
):
    """List all saved quote configurations for current customer.

    Optional ?search= matches the job name / tag (including a tag saved only
    in config_data), the description, a PO / reference, or the BC quote
    number. Case-insensitive substring. This is the customer
    "look up by quote # or tag" box.
    """
    # Company-scoped: any user sharing this BC customer link sees all the
    # quotes built by anyone on the account. Filtering happens in Python so
    # the tag stored inside config_data matches on both Postgres and SQLite.
    configs = db.query(SavedQuoteConfig).filter(
        SavedQuoteConfig.user_id.in_(_company_user_ids(current_user, db))
    ).order_by(SavedQuoteConfig.created_at.desc()).all()
    if search and search.strip():
        term = search.strip()
        configs = [
            config for config in configs
            if quote_matches_search(
                config.name,
                term,
                config.description,
                config.bc_quote_number,
                config.config_data,
            )
        ]
    return _hydrate_order_placed(configs, db)


@router.post("/saved-quotes", response_model=SavedQuoteConfigResponse)
def create_saved_quote(
    config_data: SavedQuoteConfigCreate,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db)
):
    """Save a new door configuration draft"""
    config = SavedQuoteConfig(
        user_id=current_user.id,
        name=config_data.name,
        description=config_data.description,
        config_data=_strip_ephemeral_door_keys(config_data.config_data),
        is_submitted=False
    )

    db.add(config)
    db.commit()
    db.refresh(config)

    logger.info(f"Saved quote config created: {config.id} for user {current_user.email}")

    return _config_to_response(config, db)


@router.get("/saved-quotes/{config_id}", response_model=SavedQuoteConfigResponse)
def get_saved_quote(
    config_id: int,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db)
):
    """Get a specific saved quote configuration"""
    config = db.query(SavedQuoteConfig).filter(
        SavedQuoteConfig.id == config_id,
        SavedQuoteConfig.user_id.in_(_company_user_ids(current_user, db)),
    ).first()

    if not config:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Saved configuration not found"
        )

    return _config_to_response(config, db)


@router.put("/saved-quotes/{config_id}", response_model=SavedQuoteConfigResponse)
def update_saved_quote(
    config_id: int,
    update_data: SavedQuoteConfigUpdate,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db)
):
    """Update a saved quote configuration.

    Edit lock: a quote is editable until an order has been placed against it.
    Submit alone does NOT lock edits — the customer can still revise doors
    until they click Place Order.

    Behavior by state:
      - No BC quote yet: update config_data freely
      - BC quote exists (priced and/or submitted), no order placed:
            diff doors → surgically patch only changed doors' lines in BC,
            keeping the BC quote number stable
      - Order placed: reject edit (changes go through the order flow instead)
    """
    config = db.query(SavedQuoteConfig).filter(
        SavedQuoteConfig.id == config_id,
        SavedQuoteConfig.user_id.in_(_company_user_ids(current_user, db)),
    ).first()

    if not config:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Saved configuration not found"
        )

    if _has_sales_order_for_quote(config, db):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot edit a quote once an order has been placed against it."
        )

    if update_data.name is not None:
        config.name = update_data.name
    if update_data.description is not None:
        config.description = update_data.description

    if update_data.config_data is not None:
        new_config_data = _strip_ephemeral_door_keys(update_data.config_data)
        if config.bc_quote_id:
            # Surgical edit against the existing BC quote (same quote number).
            try:
                pricing_tier = (
                    _get_customer_pricing_tier(current_user.bc_customer_id, db)
                    if current_user.bc_customer_id else "retail"
                )
                delivery_type = new_config_data.get("deliveryType", "delivery")
                result = _edit_bc_quote_lines(
                    config=config,
                    new_config_data=new_config_data,
                    bc_customer_id=current_user.bc_customer_id,
                    pricing_tier=pricing_tier,
                    db=db,
                    customer_user_id=current_user.id,
                    delivery_type=delivery_type,
                )
                config.config_data = new_config_data
                config.bc_line_map = result.get("line_map")
            except HTTPException:
                raise
            except Exception as e:
                logger.error(f"Failed to edit BC quote {config.bc_quote_number}: {e}", exc_info=True)
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail=f"Failed to edit quote: {str(e)}"
                )
        else:
            # Draft (no BC quote yet): just update config_data
            config.config_data = new_config_data

    config.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(config)

    logger.info(f"Saved quote config updated: {config.id}")

    return _config_to_response(config, db)


@router.delete("/saved-quotes/{config_id}")
def delete_saved_quote(
    config_id: int,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db)
):
    """Delete a saved quote configuration"""
    config = db.query(SavedQuoteConfig).filter(
        SavedQuoteConfig.id == config_id,
        SavedQuoteConfig.user_id.in_(_company_user_ids(current_user, db)),
    ).first()

    if not config:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Saved configuration not found"
        )

    if _has_sales_order_for_quote(config, db):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete a quote that has been converted to an order."
        )

    # Best-effort: clean up the BC quote if one exists and no order is attached
    if config.bc_quote_id:
        try:
            bc_client.delete_sales_quote(config.bc_quote_id)
            logger.info(f"Deleted BC quote {config.bc_quote_number} on config delete")
        except Exception as e:
            logger.warning(f"Could not delete BC quote {config.bc_quote_id}: {e}")

    db.delete(config)
    db.commit()

    logger.info(f"Saved quote config deleted: {config_id}")

    return {"message": "Configuration deleted successfully"}


@router.post("/saved-quotes/{config_id}/duplicate", response_model=SavedQuoteConfigResponse)
def duplicate_saved_quote(
    config_id: int,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """Create a fresh copy of a saved quote.

    Use case: a customer wants to base a new quote on an existing one without
    losing the original (e.g. "same install but different door series"). The
    copy starts as a clean draft — fresh door uids, no BC quote linkage, no
    pricing, no line map, prefixed name. The original is untouched.
    """
    import uuid as _uuid

    source = db.query(SavedQuoteConfig).filter(
        SavedQuoteConfig.id == config_id,
        SavedQuoteConfig.user_id.in_(_company_user_ids(current_user, db)),
    ).first()
    if not source:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Saved configuration not found",
        )

    # Deep-clone the config_data and assign fresh door_uids so the copy diverges
    # from the original even if both go through edits independently. Strip any
    # state that's tied to the original BC quote (line counts, etc).
    src_data = source.config_data or {}
    new_doors = []
    for d in (src_data.get("doors") or []):
        clone = dict(d)
        clone["door_uid"] = str(_uuid.uuid4())
        new_doors.append(clone)
    new_data = _strip_customer_price_controls({**src_data, "doors": new_doors})

    new_name = source.name or "Untitled Quote"
    if not new_name.lower().startswith("copy of "):
        new_name = f"Copy of {new_name}"

    copy = SavedQuoteConfig(
        user_id=current_user.id,
        name=new_name,
        description=source.description,
        config_data=new_data,
        is_submitted=False,
        # Explicitly NO bc_quote_id, bc_quote_number, bc_line_map — fresh draft.
    )

    db.add(copy)
    db.commit()
    db.refresh(copy)

    logger.info(
        f"Saved quote config duplicated: {source.id} -> {copy.id} "
        f"for user {current_user.email}"
    )

    return _config_to_response(copy, db)


@router.post("/price-preview")
def price_preview(
    body: PricePreviewRequest,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """
    Running dealer estimate while a quote is being designed.

    Uses the same local selling-price and freight helpers as an unlinked
    estimate, with this customer's tier and province. It does not create or
    edit a Business Central quote. Review still calls get-pricing for the
    official quote.
    """
    doors = _validate_doors_config({"doors": body.doors})
    delivery_type = body.deliveryType
    if current_user.bc_customer_id:
        pricing_tier = _get_customer_pricing_tier(current_user.bc_customer_id, db)
        doors, delivery_type = _apply_portal_profile(
            db,
            current_user.bc_customer_id,
            doors,
            delivery_type,
            None,
        )
    else:
        pricing_tier = "retail"

    bc_customer = None
    if current_user.bc_customer_id:
        bc_customer = db.query(BCCustomer).filter(
            BCCustomer.bc_customer_id == current_user.bc_customer_id
        ).first()
    result = _estimate_pricing_locally(
        doors=doors,
        pricing_tier=pricing_tier,
        config_id=0,
        db=db,
        delivery_type=delivery_type,
        province=_customer_province(db, current_user.bc_customer_id),
        freight_policy=customer_freight_policy(bc_customer),
        bc_customer_id=current_user.bc_customer_id,
    )
    presented = present_customer_pricing(result)
    return {
        "success": True,
        "is_estimate": True,
        "pricing_tier": pricing_tier,
        "pricing": presented.get("pricing"),
        "freight": presented.get("freight"),
        "line_pricing": presented.get("line_pricing"),
        "door_results": presented.get("door_results"),
    }


@router.post("/saved-quotes/{config_id}/get-pricing")
def get_pricing_for_saved_quote(
    config_id: int,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db)
):
    """
    Generate a real BC sales quote with item lines to get customer-specific pricing.

    Creates the quote in BC with the customer's ID so BC applies their pricing.
    Stores the bc_quote_id on the saved config but does NOT mark as submitted.
    """
    config = db.query(SavedQuoteConfig).filter(
        SavedQuoteConfig.id == config_id,
        SavedQuoteConfig.user_id.in_(_company_user_ids(current_user, db)),
    ).first()

    if not config:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Saved configuration not found"
        )

    if _has_sales_order_for_quote(config, db):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot re-price a quote that has been converted to an order."
        )

    try:
        doors = _validate_doors_config(config.config_data or {})

        if current_user.bc_customer_id:
            # Linked customer: create a real BC quote for accurate pricing (incl. tax)
            pricing_tier = _get_customer_pricing_tier(current_user.bc_customer_id, db)
            delivery_type = (config.config_data or {}).get("deliveryType", "delivery")

            if config.bc_quote_id:
                # Existing BC quote: edit in place so the same quote number
                # stays in BC across re-prices. Only the lines that changed
                # are touched, via the bc_line_map / surgical edit path.
                # Without this, every "Build Quote" click would create a
                # duplicate BC quote and orphan the previous one.
                logger.info(
                    f"Re-pricing existing BC quote {config.bc_quote_number} "
                    f"for config {config_id} via surgical edit"
                )
                result = _edit_bc_quote_lines(
                    config=config,
                    new_config_data=config.config_data or {},
                    bc_customer_id=current_user.bc_customer_id,
                    pricing_tier=pricing_tier,
                    db=db,
                    customer_user_id=current_user.id,
                    delivery_type=delivery_type,
                )
            else:
                # First-time pricing: create the BC quote.
                result = _generate_bc_quote_with_items(
                    doors=doors,
                    bc_customer_id=current_user.bc_customer_id,
                    config_id=config.id,
                    pricing_tier=pricing_tier,
                    db=db,
                    po_number=(config.config_data or {}).get("poNumber"),
                    delivery_type=delivery_type,
                    customer_user_id=current_user.id,
                    line_price_overrides=customer_quote_adjustments(config)[0],
                    freight_amount=customer_quote_adjustments(config)[1],
                )

            # Store BC quote reference (but NOT submitted)
            config.bc_quote_id = result["bc_quote_id"]
            config.bc_quote_number = result["bc_quote_number"]
            config.bc_line_map = result.get("line_map")
        else:
            # Unlinked customer: estimate locally at retail, no BC quote created
            pricing_tier = "retail"
            delivery_type = (config.config_data or {}).get("deliveryType", "delivery")
            result = _estimate_pricing_locally(
                doors=doors,
                pricing_tier=pricing_tier,
                config_id=config.id,
                db=db,
                delivery_type=delivery_type,
                line_price_overrides=customer_quote_adjustments(config)[0],
                freight_amount=customer_quote_adjustments(config)[1],
            )

        config.updated_at = datetime.utcnow()
        db.commit()
        db.refresh(config)

        logger.info(
            f"Pricing generated for config {config_id}: "
            f"BC Quote {result['bc_quote_number']}, "
            f"{result['lines_added']} lines, tier={pricing_tier}"
        )

        return present_customer_pricing({
            "success": True,
            "config_id": config.id,
            "bc_quote_id": result["bc_quote_id"],
            "bc_quote_number": result["bc_quote_number"],
            "lines_added": result.get("lines_added"),
            "lines_failed": result.get("lines_failed"),
            "pricing": result.get("pricing"),
            "line_pricing": result.get("line_pricing"),
            "door_results": result.get("door_results"),
            "freight": result.get("freight"),
            "price_override_warnings": result.get("price_override_warnings"),
        })

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error generating pricing for config {config_id}: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to generate pricing: {str(e)}"
        )


@router.post("/saved-quotes/{config_id}/confirm", response_model=SavedQuoteConfigResponse)
def confirm_saved_quote(
    config_id: int,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db)
):
    """
    Confirm a priced quote - marks it as submitted.

    Requires that pricing has already been generated (bc_quote_id exists).
    """
    config = db.query(SavedQuoteConfig).filter(
        SavedQuoteConfig.id == config_id,
        SavedQuoteConfig.user_id.in_(_company_user_ids(current_user, db)),
    ).first()

    if not config:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Saved configuration not found"
        )

    if _has_sales_order_for_quote(config, db):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot confirm a quote that has already been converted to an order."
        )

    if not config.bc_quote_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Pricing has not been generated yet. Please get pricing first."
        )

    # Confirm is idempotent — safe to re-confirm after an edit (the customer may
    # edit and re-confirm multiple times until they place the order).
    if not config.is_submitted:
        config.is_submitted = True
        config.submitted_at = datetime.utcnow()
        db.commit()
        db.refresh(config)

    logger.info(f"Quote confirmed: config {config_id}, BC Quote {config.bc_quote_number}")

    return _config_to_response(config, db)


@router.post("/saved-quotes/{config_id}/refresh-pricing")
def refresh_pricing_for_saved_quote(
    config_id: int,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db)
):
    """
    Refresh pricing for a saved quote after config changes.

    Edits the existing BC quote in place if one exists (preserving the
    same quote number across re-prices), or creates a new one if this
    is the first time pricing is requested.
    """
    config = db.query(SavedQuoteConfig).filter(
        SavedQuoteConfig.id == config_id,
        SavedQuoteConfig.user_id.in_(_company_user_ids(current_user, db)),
    ).first()

    if not config:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Saved configuration not found"
        )

    if _has_sales_order_for_quote(config, db):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot refresh pricing on a quote that has been converted to an order."
        )

    try:
        doors = _validate_doors_config(config.config_data or {})

        if current_user.bc_customer_id:
            # Linked customer: edit existing BC quote in place if one
            # already exists, otherwise create a new one. Same logic as
            # /get-pricing — never delete + recreate when an unsubmitted
            # BC quote is sitting there, that just orphans it.
            pricing_tier = _get_customer_pricing_tier(current_user.bc_customer_id, db)
            delivery_type = (config.config_data or {}).get("deliveryType", "delivery")

            if config.bc_quote_id:
                logger.info(
                    f"Refreshing pricing on existing BC quote "
                    f"{config.bc_quote_number} for config {config_id} via surgical edit"
                )
                result = _edit_bc_quote_lines(
                    config=config,
                    new_config_data=config.config_data or {},
                    bc_customer_id=current_user.bc_customer_id,
                    pricing_tier=pricing_tier,
                    db=db,
                    customer_user_id=current_user.id,
                    delivery_type=delivery_type,
                )
            else:
                result = _generate_bc_quote_with_items(
                    doors=doors,
                    bc_customer_id=current_user.bc_customer_id,
                    config_id=config.id,
                    pricing_tier=pricing_tier,
                    db=db,
                    po_number=(config.config_data or {}).get("poNumber"),
                    delivery_type=delivery_type,
                    customer_user_id=current_user.id,
                    line_price_overrides=customer_quote_adjustments(config)[0],
                    freight_amount=customer_quote_adjustments(config)[1],
                )

            config.bc_quote_id = result["bc_quote_id"]
            config.bc_quote_number = result["bc_quote_number"]
            config.bc_line_map = result.get("line_map")
        else:
            # Unlinked customer: recalculate local estimate at retail
            pricing_tier = "retail"
            delivery_type = (config.config_data or {}).get("deliveryType", "delivery")
            result = _estimate_pricing_locally(
                doors=doors,
                pricing_tier=pricing_tier,
                config_id=config.id,
                db=db,
                delivery_type=delivery_type,
                line_price_overrides=customer_quote_adjustments(config)[0],
                freight_amount=customer_quote_adjustments(config)[1],
            )

        config.updated_at = datetime.utcnow()
        db.commit()
        db.refresh(config)

        logger.info(f"Pricing refreshed for config {config_id}: BC Quote {result['bc_quote_number']}, tier={pricing_tier}")

        return present_customer_pricing({
            "success": True,
            "config_id": config.id,
            "bc_quote_id": result["bc_quote_id"],
            "bc_quote_number": result["bc_quote_number"],
            "lines_added": result.get("lines_added"),
            "lines_failed": result.get("lines_failed"),
            "pricing": result.get("pricing"),
            "line_pricing": result.get("line_pricing"),
            "door_results": result.get("door_results"),
            "freight": result.get("freight"),
            "price_override_warnings": result.get("price_override_warnings"),
        })

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error refreshing pricing for config {config_id}: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to refresh pricing: {str(e)}"
        )


@router.post("/saved-quotes/{config_id}/submit", response_model=SavedQuoteConfigResponse)
def submit_saved_quote(
    config_id: int,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db)
):
    """
    Submit a saved configuration.

    If the quote already has BC pricing (bc_quote_id), just confirms it.
    If no pricing yet, generates the full BC quote with item lines first, then confirms.
    """
    config = db.query(SavedQuoteConfig).filter(
        SavedQuoteConfig.id == config_id,
        SavedQuoteConfig.user_id.in_(_company_user_ids(current_user, db)),
    ).first()

    if not config:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Saved configuration not found"
        )

    if _has_sales_order_for_quote(config, db):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot submit a quote that has been converted to an order."
        )

    if not current_user.bc_customer_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Your account is not yet linked to a Business Central customer account. "
                "Please contact us to complete your account setup before submitting a quote."
            )
        )

    try:
        # If no BC quote yet, generate one with real item lines
        if not config.bc_quote_id:
            doors = _validate_doors_config(config.config_data or {})
            pricing_tier = _get_customer_pricing_tier(current_user.bc_customer_id, db)

            result = _generate_bc_quote_with_items(
                doors=doors,
                bc_customer_id=current_user.bc_customer_id,
                config_id=config.id,
                pricing_tier=pricing_tier,
                db=db,
                po_number=(config.config_data or {}).get("poNumber"),
                customer_user_id=current_user.id,
                delivery_type=(config.config_data or {}).get("deliveryType", "delivery"),
                line_price_overrides=customer_quote_adjustments(config)[0],
                freight_amount=customer_quote_adjustments(config)[1],
            )

            config.bc_quote_id = result["bc_quote_id"]
            config.bc_quote_number = result["bc_quote_number"]
            config.bc_line_map = result.get("line_map")

        # Mark as submitted
        config.is_submitted = True
        config.submitted_at = datetime.utcnow()
        db.commit()
        db.refresh(config)

        logger.info(f"Quote submitted: config {config_id}, BC Quote {config.bc_quote_number}")

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error submitting quote for config {config_id}: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to submit quote: {str(e)}"
        )

    return _config_to_response(config, db)


class ConvertQuoteRequest(BaseModel):
    customer_po: Optional[str] = None


def _raise_history_error(exc) -> None:
    from app.services.customer_quote_history import QuoteHistoryError
    if isinstance(exc, QuoteHistoryError):
        raise HTTPException(status_code=exc.status_code, detail=str(exc))
    raise exc


@router.post("/saved-quotes/{config_id}/place-order")
def place_order_from_quote(
    config_id: int,
    body: Optional[ConvertQuoteRequest] = None,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db)
):
    """
    Convert a priced/submitted quote to a sales order via BC's makeOrder action.
    A customer PO or job tag is required.
    """
    from app.services.customer_quote_history import convert_quote_with_po

    config = db.query(SavedQuoteConfig).filter(
        SavedQuoteConfig.id == config_id,
        SavedQuoteConfig.user_id.in_(_company_user_ids(current_user, db)),
    ).first()

    if not config:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Saved configuration not found"
        )

    if not config.bc_quote_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This quote has not been priced yet. Please get pricing first."
        )

    try:
        return convert_quote_with_po(
            db,
            current_user,
            config.bc_quote_id,
            body.customer_po if body else None,
            config=config,
        )
    except Exception as exc:
        _raise_history_error(exc)


# ============================================================================
# SHOP DRAWINGS (Stage 1: framing drawing pipeline)
# ============================================================================

@router.post("/saved-quotes/{config_id}/framing-drawing")
def generate_framing_drawing_endpoint(
    config_id: int,
    fmt: str = "pdf",
    door_index: int = 0,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """Generate a framing shop drawing for a saved quote.

    Stage 1 returns a formatted sheet with title block and a placeholder
    viewport — actual door geometry lands in Stage 2.

    Query params:
      fmt: "pdf" (default) or "dxf"
      door_index: which door in the config to draw (0-based; default 0)
    """
    from app.services.shop_drawings import generate_framing_drawing

    fmt = (fmt or "pdf").lower()
    if fmt not in ("pdf", "dxf"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="fmt must be 'pdf' or 'dxf'",
        )

    config = db.query(SavedQuoteConfig).filter(
        SavedQuoteConfig.id == config_id,
        SavedQuoteConfig.user_id.in_(_company_user_ids(current_user, db)),
    ).first()
    if not config:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Saved configuration not found",
        )

    try:
        content = generate_framing_drawing(
            config_data=config.config_data or {},
            customer_name=current_user.name or current_user.email,
            job_number=config.bc_quote_number or f"Q-{config.id}",
            fmt=fmt,
            drawing_date=config.updated_at or config.created_at,
            config_id=config.id,
            door_index=door_index,
            db=db,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    media_type = "application/pdf" if fmt == "pdf" else "application/dxf"
    filename = f"framing-{config.bc_quote_number or config.id}.{fmt}"
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )


# ============================================================================
# QUOTE HISTORY, REPRICE, AND CONVERSION
# ============================================================================

@router.get("/quotes/history")
def list_customer_quote_history(
    months: int = 6,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """Six-month BC quote history for the logged-in customer's business."""
    from app.services.customer_quote_history import list_quote_history

    try:
        return list_quote_history(db, current_user, months=months)
    except Exception as exc:
        _raise_history_error(exc)


@router.post("/quotes/history/{quote_id}/reprice")
def preview_customer_quote_reprice(
    quote_id: str,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """Read-only old-vs-new pricing preview. Does not write a BC quote."""
    from app.services.customer_quote_history import preview_reprice

    try:
        return preview_reprice(db, current_user, quote_id)
    except Exception as exc:
        _raise_history_error(exc)


@router.post("/quotes/history/{quote_id}/accept")
def accept_customer_quote_reprice(
    quote_id: str,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """Create a new BC quote at current pricing. The original quote stays intact."""
    from app.services.customer_quote_history import accept_reprice

    try:
        return accept_reprice(db, current_user, quote_id)
    except Exception as exc:
        _raise_history_error(exc)


@router.post("/quotes/{quote_id}/convert")
def convert_customer_quote(
    quote_id: str,
    body: ConvertQuoteRequest,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """Convert a quote to an order. Requires a customer PO or job tag."""
    from app.services.customer_quote_history import convert_quote_with_po

    try:
        return convert_quote_with_po(db, current_user, quote_id, body.customer_po)
    except Exception as exc:
        _raise_history_error(exc)


# ============================================================================
# BC QUOTES ENDPOINTS
# ============================================================================

@router.get("/bc-quotes", response_model=List[BCQuoteResponse])
def list_bc_quotes(
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db)
):
    """List all BC quotes for current customer"""
    if not current_user.bc_customer_id:
        return []

    try:
        quotes = bc_client.get_customer_quotes(current_user.bc_customer_id)
        return [
            BCQuoteResponse(
                id=q.get("id", ""),
                number=q.get("number", ""),
                customer_id=q.get("customerId"),
                customer_name=q.get("customerName"),
                document_date=q.get("documentDate"),
                due_date=q.get("dueDate"),
                status=q.get("status"),
                total_amount=q.get("totalAmountIncludingTax"),
                currency_code=q.get("currencyCode")
            )
            for q in quotes
        ]
    except Exception as e:
        logger.error(f"Error fetching BC quotes: {e}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Business Central is busy — retry",
        )


def _customer_output_map(quote_number: Optional[str]):
    """BC Output flags, when the quote number is known. Missing map is fine."""
    if not quote_number:
        return None
    try:
        return bc_client.get_quote_output_map(quote_number)
    except Exception:
        logger.warning("Quote output flags were not loaded for %s", quote_number, exc_info=True)
        return None


@router.get("/bc-quotes/{quote_id}")
def get_bc_quote_detail(
    quote_id: str,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db)
):
    """Get BC quote details with line items"""
    if not current_user.bc_customer_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account not linked to Business Central customer"
        )

    try:
        # Get quote
        quote = bc_client.get_sales_quote(quote_id)
        if not quote:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Quote not found"
            )

        # Verify this quote belongs to the customer
        if quote.get("customerId") != current_user.bc_customer_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied"
            )

        # Comment lines are the door headers. Page them so a long quote is complete.
        lines = bc_client.get_document_lines(
            f"salesQuotes({quote_id})/salesQuoteLines"
        )
        output_map = _customer_output_map(quote.get("number"))

        return {
            "quote": BCQuoteResponse(
                id=quote.get("id", ""),
                number=quote.get("number", ""),
                customer_id=quote.get("customerId"),
                customer_name=quote.get("customerName"),
                document_date=quote.get("documentDate"),
                due_date=quote.get("dueDate"),
                status=quote.get("status"),
                total_amount=quote.get("totalAmountIncludingTax"),
                currency_code=quote.get("currencyCode")
            ),
            # Package rows and standalone lines only. Component unit prices
            # are not part of this payload.
            "lines": collapse_customer_line_pricing(lines, output_by_sequence=output_map),
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error fetching BC quote detail: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to fetch quote details"
        )


@router.get("/bc-quotes/{quote_id}/pdf")
def download_customer_quote_pdf(
    quote_id: str,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db)
):
    """
    Download a customer quote PDF.

    Door packages are one line each (description, quantity, package total).
    Component rows and internal price notes are not on this PDF. Staff still
    download the Business Central itemized PDF from the admin quote route.
    Verifies the quote belongs to the customer.
    """
    if not current_user.bc_customer_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account not linked to Business Central customer"
        )

    try:
        # Verify quote belongs to customer
        quote = bc_client.get_sales_quote(quote_id)
        if not quote:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Quote not found"
            )

        if quote.get("customerId") != current_user.bc_customer_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied"
            )

        # Customer download is a package summary. The Business Central PDF
        # itemizes every component and stays on the staff download.
        lines = bc_client.get_document_lines(
            f"salesQuotes({quote_id})/salesQuoteLines"
        )
        pdf_bytes = build_customer_quote_pdf(
            quote,
            lines,
            output_by_sequence=_customer_output_map(quote.get("number")),
        )

        ext_doc = quote.get("externalDocumentNumber", "")
        filename = f"Quote_{ext_doc or quote.get('number', quote_id)}.pdf"

        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"'
            }
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error downloading quote PDF: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to download quote PDF"
        )

