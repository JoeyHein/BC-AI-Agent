"""Resolve a customer order from Business Central or the local mirror."""
from __future__ import annotations

import logging
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.db.models import BCCustomer, OrderBoardOrder, SalesOrder, User
from app.integrations.bc.client import bc_client
from app.services.late_orders import normalize_so

logger = logging.getLogger(__name__)

BC_BUSY_MESSAGE = "Business Central is busy — retry"


class OrderLookupError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def customer_number_for_user(db: Session, user: User) -> Optional[str]:
    if not user.bc_customer_id:
        return None
    customer = db.query(BCCustomer).filter(BCCustomer.bc_customer_id == user.bc_customer_id).first()
    if customer is None:
        return None
    number = str(customer.customer_number or (customer.customer_metadata or {}).get("number") or "").strip()
    return number or None


def _owns_local_order(db: Session, user: User, order: SalesOrder) -> bool:
    if user.bc_customer_id and order.bc_customer_id and order.bc_customer_id == user.bc_customer_id:
        return True
    number = customer_number_for_user(db, user)
    if number and order.customer_number and order.customer_number == number:
        return True
    if user.bc_customer_id and order.customer_id and order.customer_id == user.bc_customer_id:
        return True
    return False


def local_sales_order(db: Session, user: User, order_id: str) -> Optional[SalesOrder]:
    token = str(order_id or "").strip()
    if not token:
        return None
    so = normalize_so(token)
    query = db.query(SalesOrder)
    row = None
    if so:
        row = query.filter(SalesOrder.bc_order_number == so).first()
    if row is None:
        row = query.filter(SalesOrder.bc_id == token).first()
    if row is None:
        row = query.filter(SalesOrder.bc_order_id == token).first()
    if row is None:
        return None
    if not _owns_local_order(db, user, row):
        return None
    return row


def local_board_order(db: Session, user: User, order_id: str) -> Optional[OrderBoardOrder]:
    token = str(order_id or "").strip()
    so = normalize_so(token)
    row = None
    try:
        if so:
            row = db.query(OrderBoardOrder).filter(OrderBoardOrder.so_number == so).one_or_none()
        if row is None and token:
            row = db.query(OrderBoardOrder).filter(OrderBoardOrder.bc_id == token).one_or_none()
    except Exception:
        logger.debug("Order board lookup skipped", exc_info=True)
        try:
            db.rollback()
        except Exception:
            pass
        return None
    if row is None:
        return None
    number = customer_number_for_user(db, user)
    if number and row.customer_number and row.customer_number != number:
        return None
    if number and row.customer_number == number:
        return row
    return None


def fetch_bc_order(user: User, order_id: str) -> tuple[Optional[dict], Optional[Exception]]:
    if not user.bc_customer_id:
        return None, None
    try:
        data = bc_client.get_customer_order_details(order_id, user.bc_customer_id)
        return data, None
    except Exception as exc:
        logger.warning("BC order lookup failed for %s: %s", order_id, exc)
        return None, exc


def resolve_customer_order(db: Session, user: User, order_id: str) -> dict[str, Any]:
    """Return a customer-owned order from BC or the local mirror.

    Raises OrderLookupError 404 when the order is missing or belongs to
    someone else. A BC outage with no local row is 503 so the portal can
    ask the customer to retry.
    """
    if not user.bc_customer_id:
        raise OrderLookupError("Account not linked to Business Central customer", 403)

    bc_data, bc_error = fetch_bc_order(user, order_id)
    if bc_data:
        return {
            "source": "bc",
            "bc": bc_data,
            "local": local_sales_order(db, user, bc_data.get("id") or order_id)
            or local_sales_order(db, user, bc_data.get("number") or ""),
            "board": local_board_order(db, user, bc_data.get("number") or order_id),
            "order_id": bc_data.get("id") or order_id,
            "number": bc_data.get("number"),
            "bc_busy": False,
        }

    local = local_sales_order(db, user, order_id)
    board = local_board_order(db, user, order_id)
    if local or board:
        number = (local.bc_order_number if local else None) or (board.so_number if board else None)
        guid = (local.bc_id or local.bc_order_id) if local else (board.bc_id if board else order_id)
        return {
            "source": "local",
            "bc": None,
            "local": local,
            "board": board,
            "order_id": guid or order_id,
            "number": number,
            "bc_busy": bc_error is not None,
        }

    if bc_error is not None:
        raise OrderLookupError(BC_BUSY_MESSAGE, 503)
    raise OrderLookupError("Order not found", 404)


def list_local_orders(db: Session, user: User) -> list[SalesOrder]:
    if not user.bc_customer_id:
        return []
    number = customer_number_for_user(db, user)
    query = db.query(SalesOrder).filter(
        (SalesOrder.bc_customer_id == user.bc_customer_id)
        | (SalesOrder.customer_id == user.bc_customer_id)
    )
    rows = query.order_by(SalesOrder.order_date.desc()).all()
    if number:
        extra = (
            db.query(SalesOrder)
            .filter(SalesOrder.customer_number == number)
            .order_by(SalesOrder.order_date.desc())
            .all()
        )
        seen = {row.id for row in rows}
        rows.extend(row for row in extra if row.id not in seen)
    return rows
