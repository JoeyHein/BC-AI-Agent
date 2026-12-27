"""Admin review queue for delay-only customer alerts.

GET lists pending drafts. Nothing on these routes sends mail except
POST /{id}/approve, and only after a staff click. Scan and list never send.
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.admin_customers import get_current_admin
from app.db.database import SessionLocal
from app.db.models import User
from app.services.delay_alert_service import (
    DelayAlertError,
    approve_and_send,
    dismiss_alert,
    list_alerts,
    mark_sent,
    retrigger_alert,
    snooze_alert,
    sync_delay_alerts,
    update_draft,
)

router = APIRouter(prefix="/api/admin/delay-alerts", tags=["delay-alerts"])


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


class DraftIn(BaseModel):
    subject: Optional[str] = None
    body: Optional[str] = None
    customer_email: Optional[str] = None


class SnoozeIn(BaseModel):
    days: int = Field(default=7, ge=1, le=90)


def _run(fn):
    try:
        return fn()
    except DelayAlertError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@router.get("")
def get_delay_alerts(
    status: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_admin),
):
    payload = list_alerts(db, status=status)
    db.commit()
    return payload


@router.post("/scan")
def scan_delay_alerts(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_admin),
):
    summary = sync_delay_alerts(db)
    db.commit()
    summary["emails_sent"] = 0
    return summary


@router.patch("/{alert_id}")
def patch_delay_alert(
    alert_id: int,
    body: DraftIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_admin),
):
    result = _run(lambda: update_draft(
        db,
        alert_id,
        subject=body.subject,
        body=body.body,
        customer_email=body.customer_email,
    ))
    db.commit()
    return result


@router.post("/{alert_id}/approve")
def approve_delay_alert(
    alert_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_admin),
):
    """Send one draft. This is the only delay-alert route that can send mail."""
    result = _run(lambda: approve_and_send(db, alert_id, user_id=user.id))
    db.commit()
    return result


@router.post("/{alert_id}/dismiss")
def dismiss_delay_alert(
    alert_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_admin),
):
    result = _run(lambda: dismiss_alert(db, alert_id))
    db.commit()
    return result


@router.post("/{alert_id}/snooze")
def snooze_delay_alert(
    alert_id: int,
    body: SnoozeIn | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_admin),
):
    days = body.days if body is not None else 7
    result = _run(lambda: snooze_alert(db, alert_id, days=days))
    db.commit()
    return result


@router.post("/{alert_id}/mark-sent")
def mark_delay_alert_sent(
    alert_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_admin),
):
    result = _run(lambda: mark_sent(db, alert_id, user_id=user.id))
    db.commit()
    return result


@router.post("/{alert_id}/retrigger")
def retrigger_delay_alert(
    alert_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_admin),
):
    result = _run(lambda: retrigger_alert(db, alert_id))
    db.commit()
    return result
