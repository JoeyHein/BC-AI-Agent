"""Shared customer-portal dependencies."""
from __future__ import annotations

import logging

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.db.database import SessionLocal
from app.integrations.bc.client import (
    BCClientError,
    BCNotFoundError,
    BCUnavailableError,
    BCValidationError,
    bc_client as _bc_client_singleton,
)

logger = logging.getLogger(__name__)

BC_BUSY_DETAIL = "Business Central is busy — retry"


class _BCClientProxy:
    """Resolve bc_client at call time so tests can patch customer_portal.bc_client."""

    def __getattr__(self, name):
        try:
            from app.api import customer_portal as portal
            client = getattr(portal, "bc_client", _bc_client_singleton)
        except Exception:
            client = _bc_client_singleton
        return getattr(client, name)


bc_client = _BCClientProxy()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def raise_bc_http(exc: Exception, *, not_found_detail: str = "Not found") -> None:
    """Map typed BC errors onto portal HTTP responses."""
    if isinstance(exc, HTTPException):
        raise exc
    if isinstance(exc, BCNotFoundError):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=not_found_detail) from exc
    if isinstance(exc, BCValidationError):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if isinstance(exc, (BCUnavailableError, BCClientError)):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=BC_BUSY_DETAIL,
        ) from exc
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=BC_BUSY_DETAIL,
    ) from exc
