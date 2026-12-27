"""Customer portal CX endpoints: documents, reorder, operator fit, defaults, install hand-off."""
from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.admin_customers import get_current_admin
from app.api.customer_auth import get_current_customer
from app.api.customer_portal import _config_to_response, get_db
from app.db.models import User
from app.services.customer_account_defaults import get_customer_defaults, save_customer_defaults
from app.services.customer_order_documents import DocumentError, download_order_document, list_order_documents
from app.services.customer_reorder import ReorderError, duplicate_history_quote, reorder_from_order
from app.services.install_handoff_service import (
    HANDOFF_COPY,
    HandoffError,
    create_handoff,
    handoff_to_admin_dict,
    handoff_to_customer_dict,
    list_admin_handoffs,
    list_customer_handoffs,
    update_handoff,
)
from app.services.operator_sizing import fit_operators_for_door

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/customer/portal", tags=["customer-portal-cx"])
admin_router = APIRouter(prefix="/api/admin/install-handoffs", tags=["admin-install-handoffs"])


class OperatorFitRequest(BaseModel):
    doorType: Optional[str] = "residential"
    doorSeries: Optional[str] = None
    doorWidth: Optional[float] = 96
    doorHeight: Optional[float] = 84
    doorWeight: Optional[float] = None
    liftType: Optional[str] = "standard"


class DefaultsUpdate(BaseModel):
    fields: Optional[dict] = None
    door: Optional[dict] = None
    track_mount: Optional[str] = None
    track_size: Optional[str] = None
    track_radius: Optional[str] = None
    lift_type: Optional[str] = None
    astragal_size: Optional[str] = None
    lhr_mount: Optional[str] = None
    delivery_type: Optional[str] = None


class HandoffCreate(BaseModel):
    source_type: str
    source_id: str
    site_address: Optional[str] = None
    contact_name: Optional[str] = None
    contact_phone: Optional[str] = None
    notes: Optional[str] = None


class HandoffUpdate(BaseModel):
    status: Optional[str] = None
    internal_notes: Optional[str] = None


def _raise(exc) -> None:
    raise HTTPException(status_code=exc.status_code, detail=exc.message)


@router.get("/orders/{order_id}/documents")
def get_order_documents(
    order_id: str,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    try:
        return list_order_documents(db, current_user, order_id)
    except DocumentError as exc:
        _raise(exc)


@router.get("/orders/{order_id}/documents/{doc_type}")
def download_order_document_pdf(
    order_id: str,
    doc_type: str,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    try:
        pdf_bytes, filename = download_order_document(db, current_user, order_id, doc_type)
    except DocumentError as exc:
        _raise(exc)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/quotes/history/{quote_id}/duplicate")
def duplicate_history(
    quote_id: str,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    try:
        draft = duplicate_history_quote(db, current_user, quote_id)
    except ReorderError as exc:
        _raise(exc)
    return _config_to_response(draft, db)


@router.post("/orders/{order_id}/reorder")
def reorder_order(
    order_id: str,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    try:
        draft = reorder_from_order(db, current_user, order_id)
    except ReorderError as exc:
        _raise(exc)
    return _config_to_response(draft, db)


@router.post("/operators/fit")
def fit_operators(
    body: OperatorFitRequest,
    current_user: User = Depends(get_current_customer),
):
    payload = fit_operators_for_door(body.model_dump())
    blob = str(payload).lower()
    if "unitcost" in blob or "unit_cost" in blob:
        raise HTTPException(status_code=500, detail="Operator list contained internal pricing")
    return payload


@router.get("/account-defaults")
def read_account_defaults(
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    return get_customer_defaults(db, current_user)


@router.put("/account-defaults")
def write_account_defaults(
    body: DefaultsUpdate,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    payload = body.model_dump(exclude_unset=True)
    try:
        return save_customer_defaults(db, current_user, payload)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get("/install-handoffs")
def customer_handoffs(
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    return {
        "message": HANDOFF_COPY,
        "handoffs": [handoff_to_customer_dict(row) for row in list_customer_handoffs(db, current_user)],
    }


@router.post("/install-handoffs", status_code=status.HTTP_201_CREATED)
def create_customer_handoff(
    body: HandoffCreate,
    current_user: User = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    try:
        row = create_handoff(
            db,
            current_user,
            source_type=body.source_type,
            source_id=body.source_id,
            site_address=body.site_address,
            contact_name=body.contact_name,
            contact_phone=body.contact_phone,
            notes=body.notes,
        )
    except HandoffError as exc:
        _raise(exc)
    return handoff_to_customer_dict(row)


@admin_router.get("")
def admin_list_handoffs(
    status_filter: Optional[str] = None,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    rows = list_admin_handoffs(db, status=status_filter)
    return {"handoffs": [handoff_to_admin_dict(row) for row in rows]}


@admin_router.patch("/{handoff_id}")
def admin_update_handoff(
    handoff_id: str,
    body: HandoffUpdate,
    current_admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    try:
        row = update_handoff(db, handoff_id, status=body.status, internal_notes=body.internal_notes)
    except HandoffError as exc:
        _raise(exc)
    return handoff_to_admin_dict(row)
