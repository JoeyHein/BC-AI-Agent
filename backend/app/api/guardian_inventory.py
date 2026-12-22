"""Guardian 3PL inventory routes.

Staff JWT and staff service keys can read and write. The TV summary also
accepts a read-only kiosk token. Business Central is read for catalog
seed and OD-owned on-hand; it is never written.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.staff_principal import require_staff
from app.db.database import get_db
from app.db.models import User
from app.services.auth_service import auth_service
from app.services.guardian_inventory_kiosk import (
    authenticate,
    create_token,
    list_tokens,
    public_row,
    revoke_token,
)
from app.services.guardian_inventory_service import (
    GuardianInventoryError,
    archive_sku,
    import_skus,
    inventory_report,
    list_ledger,
    list_skus,
    on_hand_summary,
    parse_sku_csv,
    post_count,
    post_movement,
    post_movements,
    preview_count,
    public_entry,
    public_sku,
    reconcile,
    report_csv,
    save_count_lines,
    start_count,
    sync_skus_from_bc,
    tv_summary,
    upsert_sku,
)
from app.services.staff_permissions import has_permission

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/guardian-inventory", tags=["guardian-inventory"])


class SkuIn(BaseModel):
    model_config = ConfigDict(extra="allow")

    sku: str
    bc_item_number: Optional[str] = None
    description: Optional[str] = None
    category: Optional[str] = None
    unit_of_measure: Optional[str] = None
    track_serials: Optional[bool] = None
    reorder_threshold: Optional[int] = None
    active: Optional[bool] = None
    archived: Optional[bool] = None


class SkuImportIn(BaseModel):
    csv: Optional[str] = None
    items: Optional[list[dict]] = None


class MovementIn(BaseModel):
    model_config = ConfigDict(extra="allow")

    sku: str
    movement_type: str
    quantity: Optional[int] = None
    quantity_delta: Optional[int] = None
    event_date: Optional[str] = None
    guardian_so: Optional[str] = None
    od_po: Optional[str] = None
    container_ref: Optional[str] = None
    tracking_or_bol: Optional[str] = None
    customer_name: Optional[str] = None
    serial_numbers: Optional[Any] = None
    idempotency_key: Optional[str] = None
    notes: Optional[str] = None


class MovementBatchIn(BaseModel):
    movements: list[MovementIn] = Field(default_factory=list)


class CountStartIn(BaseModel):
    notes: Optional[str] = None


class CountLinesIn(BaseModel):
    lines: list[dict] = Field(default_factory=list)


class ReconcileIn(BaseModel):
    model_config = ConfigDict(extra="allow")

    csv: Optional[str] = None
    items: Optional[list[dict]] = None


class KioskTokenIn(BaseModel):
    name: str


def _actor(user: User) -> str:
    return user.email or user.name or "staff"


def _can_view(user: User) -> bool:
    return has_permission(user, "inventory.view") or has_permission(user, "receiving.view")


def _can_edit(user: User) -> bool:
    return has_permission(user, "inventory.edit") or has_permission(user, "receiving.edit")


def _require_view(user: User) -> None:
    if not _can_view(user):
        raise HTTPException(status_code=403, detail="You do not have permission to do that")


def _require_edit(user: User) -> None:
    if not _can_edit(user):
        raise HTTPException(status_code=403, detail="You do not have permission to do that")


def _presented_kiosk_token(request: Request) -> str:
    header = (request.headers.get("x-guardian-inventory-token") or "").strip()
    query = (request.query_params.get("kiosk") or "").strip()
    if header or query:
        return header or query
    bearer = request.headers.get("authorization") or ""
    if bearer.lower().startswith("bearer "):
        token = bearer[7:].strip()
        if token.startswith("gid_"):
            return token
    return ""


def _staff_user(request: Request, db: Session) -> User:
    bearer = request.headers.get("authorization") or ""
    token = bearer[7:].strip() if bearer.lower().startswith("bearer ") else ""
    if not token or token.startswith("gid_"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    from app.api.staff_principal import service_user_if_key
    from fastapi.security import HTTPAuthorizationCredentials

    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
    service_user = service_user_if_key(request, credentials, db)
    if service_user is not None:
        return service_user
    payload = auth_service.decode_token(token)
    if not payload:
        raise HTTPException(status_code=401, detail="Invalid authentication credentials")
    if payload.get("user_type") == "customer":
        raise HTTPException(status_code=403, detail="Staff access required")
    try:
        user_id = int(payload.get("sub"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=401, detail="Invalid authentication credentials")
    user = auth_service.get_user_by_id(db, user_id=user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=401, detail="User not found or inactive")
    return user


def _require_tv_reader(request: Request, db: Session) -> None:
    kiosk = _presented_kiosk_token(request)
    if kiosk:
        decision = authenticate(db, kiosk)
        if decision == "ok":
            return
        if decision == "revoked":
            raise HTTPException(status_code=403, detail="Kiosk token revoked")
        raise HTTPException(status_code=401, detail="Invalid kiosk token")
    user = _staff_user(request, db)
    _require_view(user)


def _http_error(exc: GuardianInventoryError) -> HTTPException:
    message = str(exc)
    code = 404 if "not found" in message.lower() or message.startswith("Unknown") else 400
    return HTTPException(status_code=code, detail=message)


@router.get("/skus")
def guardian_skus(
    include_archived: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(require_staff),
):
    _require_view(user)
    return {"items": [public_sku(row) for row in list_skus(db, include_archived=include_archived)]}


@router.post("/skus", status_code=status.HTTP_201_CREATED)
def guardian_create_sku(
    body: SkuIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_staff),
):
    _require_edit(user)
    try:
        row = upsert_sku(db, body.model_dump(), staff_edited=True)
    except GuardianInventoryError as exc:
        raise _http_error(exc) from exc
    return public_sku(row)


@router.patch("/skus/{sku}")
def guardian_update_sku(
    sku: str,
    body: SkuIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_staff),
):
    _require_edit(user)
    payload = body.model_dump(exclude_unset=True)
    payload["sku"] = sku
    try:
        row = upsert_sku(db, payload, staff_edited=True)
    except GuardianInventoryError as exc:
        raise _http_error(exc) from exc
    return public_sku(row)


@router.delete("/skus/{sku}")
def guardian_archive_sku(
    sku: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_staff),
):
    _require_edit(user)
    try:
        row = archive_sku(db, sku)
    except GuardianInventoryError as exc:
        raise _http_error(exc) from exc
    return public_sku(row)


@router.post("/skus/import")
def guardian_import_skus(
    body: SkuImportIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_staff),
):
    _require_edit(user)
    rows = list(body.items or [])
    if body.csv:
        rows.extend(parse_sku_csv(body.csv))
    if not rows:
        raise HTTPException(status_code=400, detail="Provide items or csv")
    return import_skus(db, rows)


@router.post("/skus/sync-from-bc")
def guardian_sync_from_bc(
    db: Session = Depends(get_db),
    user: User = Depends(require_staff),
):
    _require_edit(user)
    try:
        return sync_skus_from_bc(db)
    except Exception as exc:
        logger.exception("Guardian BC catalog sync failed")
        raise HTTPException(
            status_code=503,
            detail="Business Central is not available to sync Guardian items",
        ) from exc


@router.get("/on-hand")
def guardian_on_hand(
    include_archived: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(require_staff),
):
    _require_view(user)
    return on_hand_summary(db, include_archived=include_archived, include_bc=True)


@router.get("/dashboard")
def guardian_dashboard(
    db: Session = Depends(get_db),
    user: User = Depends(require_staff),
):
    _require_view(user)
    return on_hand_summary(db, include_bc=True)


@router.get("/ledger")
def guardian_ledger(
    sku: Optional[str] = None,
    movement_type: Optional[str] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
    reference: Optional[str] = None,
    transfers_only: bool = False,
    limit: int = Query(500, ge=1, le=2000),
    db: Session = Depends(get_db),
    user: User = Depends(require_staff),
):
    _require_view(user)
    try:
        return {
            "items": list_ledger(
                db,
                sku=sku,
                movement_type=movement_type,
                start=start,
                end=end,
                reference=reference,
                transfers_only=transfers_only,
                limit=limit,
            )
        }
    except GuardianInventoryError as exc:
        raise _http_error(exc) from exc


@router.get("/transfers")
def guardian_transfers(
    sku: Optional[str] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
    reference: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_staff),
):
    _require_view(user)
    try:
        return {
            "ownership_note": (
                "Each row is stock that left Guardian-owned 3PL and moved into "
                "Open Distribution / Business Central stock."
            ),
            "items": list_ledger(
                db,
                sku=sku,
                start=start,
                end=end,
                reference=reference,
                transfers_only=True,
            ),
        }
    except GuardianInventoryError as exc:
        raise _http_error(exc) from exc


@router.post("/movements")
def guardian_post_movement(
    body: MovementIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_staff),
):
    _require_edit(user)
    try:
        row, duplicate = post_movement(
            db,
            body.model_dump(),
            created_by=_actor(user),
            created_by_user_id=user.id,
        )
    except GuardianInventoryError as exc:
        raise _http_error(exc) from exc
    return {"duplicate": duplicate, "entry": public_entry(row)}


@router.post("/movements/batch")
def guardian_post_batch(
    body: MovementBatchIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_staff),
):
    _require_edit(user)
    if not body.movements:
        raise HTTPException(status_code=400, detail="movements is required")
    try:
        return post_movements(
            db,
            [item.model_dump() for item in body.movements],
            created_by=_actor(user),
            created_by_user_id=user.id,
        )
    except GuardianInventoryError as exc:
        raise _http_error(exc) from exc


@router.post("/counts", status_code=status.HTTP_201_CREATED)
def guardian_start_count(
    body: CountStartIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_staff),
):
    _require_edit(user)
    session = start_count(db, notes=body.notes, started_by=_actor(user), user_id=user.id)
    return preview_count(db, session.id)


@router.put("/counts/{session_id}/lines")
def guardian_save_count_lines(
    session_id: int,
    body: CountLinesIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_staff),
):
    _require_edit(user)
    try:
        save_count_lines(db, session_id, body.lines)
        return preview_count(db, session_id)
    except GuardianInventoryError as exc:
        raise _http_error(exc) from exc


@router.get("/counts/{session_id}")
def guardian_preview_count(
    session_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_staff),
):
    _require_view(user)
    try:
        return preview_count(db, session_id)
    except GuardianInventoryError as exc:
        raise _http_error(exc) from exc


@router.post("/counts/{session_id}/post")
def guardian_post_count(
    session_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_staff),
):
    _require_edit(user)
    try:
        return post_count(db, session_id, posted_by=_actor(user), user_id=user.id)
    except GuardianInventoryError as exc:
        raise _http_error(exc) from exc


@router.post("/reconcile")
def guardian_reconcile(
    body: ReconcileIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_staff),
):
    _require_view(user)
    payload: Any
    if body.csv:
        payload = body.csv
    elif body.items:
        payload = body.items
    else:
        payload = body.model_dump()
    try:
        return reconcile(db, payload)
    except GuardianInventoryError as exc:
        raise _http_error(exc) from exc


@router.get("/reports")
def guardian_report(
    start: str,
    end: str,
    format: str = "json",
    db: Session = Depends(get_db),
    user: User = Depends(require_staff),
):
    _require_view(user)
    try:
        report = inventory_report(db, start, end)
    except GuardianInventoryError as exc:
        raise _http_error(exc) from exc
    if format == "csv":
        filename = f"guardian-3pl-{report['start']}-to-{report['end']}.csv"
        return Response(
            content=report_csv(report),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    return report


@router.get("/tv-summary")
def guardian_tv_summary(request: Request, db: Session = Depends(get_db)):
    _require_tv_reader(request, db)
    return tv_summary(db)


@router.get("/kiosk-tokens")
def guardian_tokens(
    db: Session = Depends(get_db),
    user: User = Depends(require_staff),
):
    if not has_permission(user, "users.manage"):
        raise HTTPException(status_code=403, detail="You do not have permission to do that")
    return {"tokens": [public_row(row) for row in list_tokens(db)]}


@router.post("/kiosk-tokens", status_code=status.HTTP_201_CREATED)
def guardian_create_token(
    body: KioskTokenIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_staff),
):
    if not has_permission(user, "users.manage"):
        raise HTTPException(status_code=403, detail="You do not have permission to do that")
    try:
        row, plaintext = create_token(db, name=body.name, created_by_user_id=user.id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    payload = public_row(row)
    payload["token"] = plaintext
    payload["path"] = f"/guardian-inventory/tv?kiosk={plaintext}"
    return payload


@router.post("/kiosk-tokens/{token_id}/revoke")
def guardian_revoke_token(
    token_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_staff),
):
    if not has_permission(user, "users.manage"):
        raise HTTPException(status_code=403, detail="You do not have permission to do that")
    row = revoke_token(db, token_id=token_id, revoked_by_user_id=user.id)
    if row is None:
        raise HTTPException(status_code=404, detail="Kiosk token not found")
    return public_row(row)
