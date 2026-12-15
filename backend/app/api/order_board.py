"""Order board routes.

GET /api/order-board is the read. A staff login with sales-order access
can open it, and so can a kiosk token (query ``kiosk`` or header
``X-Order-Board-Token``). The kiosk token cannot save a stock mark or
mint another token.

Stock marks and notes are stored here. Business Central is not written.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.staff_principal import require_staff
from app.db.database import get_db
from app.db.models import User
from app.services.auth_service import auth_service
from app.services.order_board_kiosk import (
    authenticate,
    create_token,
    list_tokens,
    public_row,
    revoke_token,
)
from app.services.order_board_elevated import elevated_snapshot
from app.services.order_board_service import assemble, public_override, save_override
from app.services.staff_permissions import has_permission

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/order-board", tags=["order-board"])


class OverrideIn(BaseModel):
    stock: str = Field(..., description="none, partial, or full")
    note: str = ""
    link_po: str | None = None
    link_vendor: str | None = None
    ignore_po: str | None = None
    ack_hold: str | None = None
    tpl_stock: bool | None = None
    mark_sent: bool | None = None
    sent_on: str | None = None
    po_number: str | None = None
    vendor_ack: str | None = None
    vendor_ack_on: str | None = None
    expected_on: str | None = None


class ImportIn(BaseModel):
    """Staff ``orders`` map, or Joey's Excel file (stock, links, ignore_pos, notes)."""

    model_config = ConfigDict(extra="allow")

    orders: dict | None = None
    overwrite: bool = False
    stock: dict | None = None
    links: dict | None = None
    ignore_pos: dict | None = None
    po_status: dict | None = None
    so_status: dict | None = None


class KioskTokenIn(BaseModel):
    name: str


def _presented_kiosk_token(request: Request) -> str:
    header = (request.headers.get("x-order-board-token") or "").strip()
    query = (request.query_params.get("kiosk") or "").strip()
    if header or query:
        return header or query
    bearer = request.headers.get("authorization") or ""
    if bearer.lower().startswith("bearer "):
        token = bearer[7:].strip()
        if token.startswith("obd_"):
            return token
    return ""


def _staff_bearer(request: Request) -> str:
    bearer = request.headers.get("authorization") or ""
    if not bearer.lower().startswith("bearer "):
        return ""
    token = bearer[7:].strip()
    if token.startswith("obd_"):
        return ""
    return token


def _staff_user(request: Request, db: Session) -> User:
    token = _staff_bearer(request)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    payload = auth_service.decode_token(token)
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials",
        )
    if payload.get("user_type") == "customer":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Staff access required")
    try:
        user_id = int(payload.get("sub"))
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials",
        )
    user = auth_service.get_user_by_id(db, user_id=user_id)
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or inactive",
        )
    if (getattr(user, "user_type", None) or "").upper() == "CUSTOMER":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Staff access required")
    return user


def _require_reader(request: Request, db: Session) -> None:
    """Kiosk token, or a staff login that can see sales orders."""
    kiosk = _presented_kiosk_token(request)
    if kiosk:
        decision = authenticate(db, kiosk)
        if decision == "ok":
            return
        if decision == "revoked":
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Kiosk token revoked")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid kiosk token",
        )
    user = _staff_user(request, db)
    if not has_permission(user, "sales_orders.view"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to do that",
        )


@router.get("")
def order_board(request: Request, db: Session = Depends(get_db)):
    """The board. Read-only against Business Central."""
    _require_reader(request, db)
    try:
        return assemble(db)
    except Exception as exc:
        logger.exception("Order board refresh failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Business Central is not available for the order board",
        ) from exc


@router.get("/elevated")
def order_board_elevated(request: Request, db: Session = Depends(get_db)):
    """Elevated Doors side of the wall. Empty until a session cookie is configured."""
    _require_reader(request, db)
    return elevated_snapshot()


@router.patch("/orders/{so_number}")
def update_order_override(
    so_number: str,
    body: OverrideIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_staff),
):
    """Mark all-from-stock, part-from-stock, or clear it, and save a note.

    Stored in the portal database only.
    """
    if not has_permission(current_user, "sales_orders.edit"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to do that",
        )
    try:
        row = save_override(
            db,
            so_number,
            stock=body.stock,
            note=body.note,
            user_id=current_user.id,
        )
        if body.link_po or body.ignore_po:
            from app.services.order_board_sync import _manual_link, _po_number, _set_ignored, normalize_so as _norm
            so = _norm(so_number)
            if body.link_po:
                po = _po_number(body.link_po)
                if not po:
                    raise ValueError("Purchase order number is required")
                _manual_link(db, so, po, body.link_vendor or "", "")
            if body.ignore_po:
                po = _po_number(body.ignore_po)
                if not po:
                    raise ValueError("Purchase order number is required")
                _set_ignored(db, so, po, True)
            db.commit()
        fields = body.model_fields_set
        if "mark_sent" in fields:
            from app.services.order_board_sync import _po_number
            from app.services.late_orders import parse_date
            from app.db.models import OrderBoardPoLink
            po = _po_number(body.po_number or "")
            if not po:
                raise ValueError("Purchase order number is required")
            rows = db.query(OrderBoardPoLink).filter(OrderBoardPoLink.po_number == po).all()
            if not rows:
                raise ValueError("That purchase order is not on the board")
            sent_on = parse_date(body.sent_on) if body.sent_on else None
            for link in rows:
                if body.mark_sent:
                    link.po_sent = True
                    link.sent_on_locked = True
                    link.po_sent_on = sent_on or link.po_sent_on
                else:
                    link.sent_on_locked = False
                    link.po_sent = False
                    link.po_sent_on = None
            db.commit()
        if "ack_hold" in fields or "tpl_stock" in fields:
            from app.services.order_board_ack import normalize_ack_hold, set_po_flags
            from app.services.order_board_sync import _po_number
            po = _po_number(body.po_number or "")
            if not po:
                raise ValueError("Purchase order number is required")
            set_po_flags(
                db,
                po,
                ack_hold_set="ack_hold" in fields,
                ack_hold=normalize_ack_hold(body.ack_hold) if "ack_hold" in fields else None,
                tpl_stock_set="tpl_stock" in fields,
                tpl_stock=bool(body.tpl_stock),
            )
            db.commit()
        if {"vendor_ack", "vendor_ack_on", "expected_on"} & fields:
            from app.services.order_board_sync import set_staff_fields
            set_staff_fields(
                db,
                so_number,
                po_number=body.po_number or "",
                vendor_ack=body.vendor_ack,
                vendor_ack_on=body.vendor_ack_on,
                expected_on=body.expected_on,
                set_ack="vendor_ack" in fields,
                set_ack_on="vendor_ack_on" in fields,
                set_expected="expected_on" in fields,
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        board = assemble(db)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Saved, but Business Central is not available to refresh the board",
        ) from exc
    return {"override": public_override(row), "board": board}


@router.get("/ack-reminders")
def order_board_ack_reminders(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_staff),
):
    """What the next reminder run would send. Does not send mail."""
    if not has_permission(current_user, "sales_orders.view"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You do not have permission to do that")
    from app.services.order_board_ack import plan_reminders
    return plan_reminders(db)


@router.get("/communications")
def order_board_communications(
    request: Request,
    po: str = "",
    db: Session = Depends(get_db),
):
    """Emails about one purchase order. Staff or the TV token can read them."""
    _require_reader(request, db)
    from app.db.models import OrderBoardCommunication
    from app.services.order_board_ack import public_communication
    from app.services.order_board_sync import _po_number
    number = _po_number(po)
    if not number:
        raise HTTPException(status_code=400, detail="Purchase order number is required")
    rows = (
        db.query(OrderBoardCommunication)
        .filter(OrderBoardCommunication.po_number == number)
        .order_by(OrderBoardCommunication.occurred_at.desc())
        .all()
    )
    return {"po_number": number, "communications": [public_communication(row) for row in rows]}


@router.post("/sync")
def order_board_sync_now(
    db: Session = Depends(get_db),
    _current_user: User = Depends(require_staff),
):
    """Run one sync now. Staff only. Does not write to Business Central."""
    from app.integrations.bc.client import bc_client
    from app.integrations.email.client import graph_client
    from app.services.order_board_sync import run_sync
    if not has_permission(_current_user, "sales_orders.edit"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You do not have permission to do that")
    return run_sync(db, bc_client, graph_client)


@router.post("/import")
def order_board_import(
    body: ImportIn,
    db: Session = Depends(get_db),
    _current_user: User = Depends(require_staff),
):
    """Import stock marks, notes, manual links, and ignored purchase orders.

    Existing marks are kept unless overwrite is true.
    """
    from app.services.order_board_sync import import_overrides
    if not has_permission(_current_user, "sales_orders.edit"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You do not have permission to do that")
    try:
        raw = body.model_dump()
        overwrite = bool(raw.pop("overwrite", False))
        return import_overrides(db, raw, overwrite=overwrite)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/kiosk-tokens")
def order_board_tokens(
    db: Session = Depends(get_db),
    _current_user: User = Depends(require_staff),
):
    return {"tokens": [public_row(row) for row in list_tokens(db)]}


@router.post("/kiosk-tokens", status_code=status.HTTP_201_CREATED)
def order_board_create_token(
    body: KioskTokenIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_staff),
):
    try:
        row, plaintext = create_token(db, name=body.name, created_by_user_id=current_user.id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    payload = public_row(row)
    payload["token"] = plaintext
    payload["path"] = f"/order-board/tv?kiosk={plaintext}"
    return payload


@router.post("/kiosk-tokens/{token_id}/revoke")
def order_board_revoke_token(
    token_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_staff),
):
    row = revoke_token(db, token_id=token_id, revoked_by_user_id=current_user.id)
    if row is None:
        raise HTTPException(status_code=404, detail="Kiosk token not found")
    return public_row(row)
