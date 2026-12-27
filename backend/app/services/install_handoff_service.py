"""Elevated Doors install hand-off requests.

Customers can ask for installation on a quote or order. The portal
records an internal row for staff review. Nothing is emailed.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

from app.db.models import CustomerQuoteHistory, InstallHandoff, SavedQuoteConfig, User
from app.services.customer_order_lookup import OrderLookupError, resolve_customer_order

BLOCKED_EMAILS = frozenset({"jobnw66@gmail.com"})
HANDOFF_COPY = (
    "Installation jobs are run through Elevated Doors so the door supply "
    "and the install stay on separate tickets. Checking this box asks our "
    "team to review an Elevated Doors hand-off. Nothing is sent until staff "
    "review the request."
)


class HandoffError(Exception):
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


def create_handoff(
    db: Session,
    user: User,
    *,
    source_type: str,
    source_id: str,
    site_address: Optional[str] = None,
    contact_name: Optional[str] = None,
    contact_phone: Optional[str] = None,
    notes: Optional[str] = None,
) -> InstallHandoff:
    source_type = (source_type or "").strip().lower()
    source_id = str(source_id or "").strip()
    if source_type not in {"quote", "order"}:
        raise HandoffError("Choose a quote or an order for the install hand-off.")
    if not source_id:
        raise HandoffError("A quote or order is required.")
    if (user.email or "").strip().lower() in BLOCKED_EMAILS:
        raise HandoffError("This account cannot request an install hand-off.", 403)

    source_number = None
    if source_type == "quote":
        saved = None
        if source_id.isdigit():
            saved = db.query(SavedQuoteConfig).filter(
                SavedQuoteConfig.id == int(source_id),
                SavedQuoteConfig.user_id.in_(_company_ids(db, user)),
            ).first()
        if saved is None:
            saved = db.query(SavedQuoteConfig).filter(
                SavedQuoteConfig.bc_quote_id == source_id,
                SavedQuoteConfig.user_id.in_(_company_ids(db, user)),
            ).first()
        history = None
        if saved is None:
            history = db.query(CustomerQuoteHistory).filter(
                CustomerQuoteHistory.bc_quote_id == source_id,
                CustomerQuoteHistory.bc_customer_id == user.bc_customer_id,
            ).first()
            if history is None:
                history = db.query(CustomerQuoteHistory).filter(
                    CustomerQuoteHistory.number == source_id,
                    CustomerQuoteHistory.bc_customer_id == user.bc_customer_id,
                ).first()
        if saved is None and history is None:
            raise HandoffError("Quote not found", 404)
        if saved is not None:
            source_number = saved.bc_quote_number or saved.name
            source_id = str(saved.id)
        else:
            source_number = history.number
            source_id = history.bc_quote_id
    else:
        try:
            resolved = resolve_customer_order(db, user, source_id)
        except OrderLookupError as exc:
            raise HandoffError(exc.message, exc.status_code) from exc
        source_number = resolved.get("number")
        source_id = str(resolved.get("order_id") or source_id)

    existing = (
        db.query(InstallHandoff)
        .filter(
            InstallHandoff.customer_id.in_(_company_ids(db, user)),
            InstallHandoff.source_type == source_type,
            InstallHandoff.source_id == source_id,
            InstallHandoff.status.in_(("new", "reviewing")),
        )
        .first()
    )
    if existing:
        return existing

    row = InstallHandoff(
        id=str(uuid.uuid4()),
        customer_id=user.id,
        bc_customer_id=user.bc_customer_id,
        source_type=source_type,
        source_id=source_id,
        source_number=source_number,
        site_address=(site_address or "").strip() or None,
        contact_name=(contact_name or user.name or "").strip() or None,
        contact_phone=(contact_phone or user.phone or "").strip() or None,
        notes=(notes or "").strip() or None,
        status="new",
        created_at=datetime.utcnow(),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def list_customer_handoffs(db: Session, user: User) -> list[InstallHandoff]:
    return (
        db.query(InstallHandoff)
        .filter(InstallHandoff.customer_id.in_(_company_ids(db, user)))
        .order_by(InstallHandoff.created_at.desc())
        .all()
    )


def list_admin_handoffs(db: Session, status: Optional[str] = None) -> list[InstallHandoff]:
    query = db.query(InstallHandoff)
    if status:
        query = query.filter(InstallHandoff.status == status)
    return query.order_by(InstallHandoff.created_at.desc()).all()


def update_handoff(db: Session, handoff_id: str, *, status: Optional[str] = None, internal_notes: Optional[str] = None) -> InstallHandoff:
    row = db.query(InstallHandoff).filter(InstallHandoff.id == handoff_id).first()
    if row is None:
        raise HandoffError("Install hand-off not found", 404)
    if status:
        if status not in {"new", "reviewing", "handed_off", "declined"}:
            raise HandoffError("Unknown status")
        row.status = status
    if internal_notes is not None:
        row.internal_notes = internal_notes
    row.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(row)
    return row


def handoff_to_customer_dict(row: InstallHandoff) -> dict:
    return {
        "id": row.id,
        "source_type": row.source_type,
        "source_id": row.source_id,
        "source_number": row.source_number,
        "site_address": row.site_address,
        "status": row.status,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "message": HANDOFF_COPY,
    }


def handoff_to_admin_dict(row: InstallHandoff) -> dict:
    customer = row.customer
    return {
        "id": row.id,
        "customer_id": row.customer_id,
        "customer_name": customer.name if customer else None,
        "customer_email": customer.email if customer else None,
        "bc_customer_id": row.bc_customer_id,
        "source_type": row.source_type,
        "source_id": row.source_id,
        "source_number": row.source_number,
        "site_address": row.site_address,
        "contact_name": row.contact_name,
        "contact_phone": row.contact_phone,
        "notes": row.notes,
        "status": row.status,
        "internal_notes": row.internal_notes,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "partner": "Elevated Doors",
    }
