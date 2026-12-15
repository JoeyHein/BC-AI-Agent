"""Elevated Doors panel for the office TV.

Elevated Doors is a different platform (JoeyHein/elevated-doors-platform).
Its jobs, quotes, and invoices are not in this database and are not in
Business Central. The reads that match the wall are:

* today's jobs: GET /api/v1/dispatch/board?date=YYYY-MM-DD
  Better Auth session, branch scope, role manager or dispatcher.
  A corporate session is rejected.
* upcoming count: GET /api/v1/dashboard/owner?period=7d
  field data.tiles.bookingsFuture
  roles corporate_admin, manager, dispatcher
* open quotes: GET /api/v1/quotes
  statuses draft, priced, and committed are still open
* unpaid invoices: GET /api/v1/invoices?status=finalized
  and GET /api/v1/invoices?status=sent
  The owner dashboard field data.tiles.openArCents is the same total.

Those routes accept X-Elevated-Service-Key (a hashed key minted on
Elevated Doors) or, when that key is empty, a Better Auth cookie.
Until ELEVATED_DOORS_BASE_URL and one of those secrets are set, the
panel stays empty and names the endpoint. It does not invent jobs.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Callable, Optional
from zoneinfo import ZoneInfo

import requests

from app.config import settings

logger = logging.getLogger(__name__)

EDMONTON = ZoneInfo("America/Edmonton")
HOST = "https://elevated-doors.com"

PANELS = (
    {
        "id": "today",
        "title": "Today",
        "endpoint": f"GET {HOST}/api/v1/dispatch/board?date=YYYY-MM-DD",
        "auth": "Better Auth session on a branch. Role manager or dispatcher. Corporate sessions are rejected.",
    },
    {
        "id": "upcoming",
        "title": "Upcoming",
        "endpoint": f"GET {HOST}/api/v1/dashboard/owner?period=7d",
        "auth": "Better Auth session. Role corporate_admin, manager, or dispatcher. Count is data.tiles.bookingsFuture.",
    },
    {
        "id": "quotes",
        "title": "Open quotes",
        "endpoint": f"GET {HOST}/api/v1/quotes",
        "auth": "Better Auth session. Open means status draft, priced, or committed.",
    },
    {
        "id": "invoices",
        "title": "Unpaid invoices",
        "endpoint": f"GET {HOST}/api/v1/invoices?status=finalized and status=sent",
        "auth": "Better Auth session. Not a technician. Owner dashboard data.tiles.openArCents is the same total.",
    },
)

_OPEN_QUOTES = {"draft", "priced", "committed"}
_UNPAID = {"finalized", "sent"}


def _blank(reason: str) -> dict:
    return {
        "connected": False,
        "reason": reason,
        "newDoor": None,
        "panels": [
            {**panel, "items": [], "summary": None, "error": None}
            for panel in PANELS
        ],
    }


def _get(fetch: Callable, url: str, cookie: str) -> tuple:
    response = fetch(url, cookie)
    status = getattr(response, "status_code", None)
    if status is None and isinstance(response, dict):
        return 200, response
    if status != 200:
        return status or 0, None
    try:
        body = response.json()
    except Exception:
        return status, None
    return status, body


def _items_from_board(body: dict) -> list:
    data = (body or {}).get("data") or {}
    rows = data.get("jobs") or data.get("stops") or data.get("items") or []
    if isinstance(data, list):
        rows = data
    found = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        label = (
            row.get("customerName")
            or row.get("customer_name")
            or row.get("title")
            or row.get("jobId")
            or ""
        )
        detail = row.get("status") or row.get("window") or row.get("address") or ""
        if label or detail:
            found.append({"label": str(label), "detail": str(detail)})
    return found


def elevated_snapshot(
    *,
    now: Optional[datetime] = None,
    fetch: Optional[Callable] = None,
) -> dict:
    """Live Elevated Doors reads, or an empty panel that names the missing session."""
    base = (settings.ELEVATED_DOORS_BASE_URL or "").rstrip("/")
    service_key = (settings.ELEVATED_DOORS_SERVICE_KEY or "").strip()
    cookie = (settings.ELEVATED_DOORS_COOKIE or "").strip()
    if not base or not (service_key or cookie):
        return _blank(
            "Not connected. Set ELEVATED_DOORS_BASE_URL to https://elevated-doors.com "
            "and ELEVATED_DOORS_SERVICE_KEY to the office TV key. "
            "ELEVATED_DOORS_COOKIE is used only when the key is empty."
        )

    credential = service_key or cookie

    def default_fetch(url: str, credential_value: str):
        headers = {"Accept": "application/json"}
        if service_key:
            headers["X-Elevated-Service-Key"] = credential_value
        else:
            headers["Cookie"] = credential_value
        return requests.get(url, headers=headers, timeout=8)

    fetch = fetch or default_fetch
    today = (now or datetime.now(EDMONTON)).strftime("%Y-%m-%d")
    panels = []
    any_ok = False

    def one(panel_id: str, url: str, summarize) -> None:
        nonlocal any_ok
        meta = next(panel for panel in PANELS if panel["id"] == panel_id)
        try:
            status, body = _get(fetch, url, credential)
        except Exception as exc:
            logger.warning("Elevated Doors %s failed: %s", panel_id, exc)
            panels.append({**meta, "items": [], "summary": None, "error": "The request failed"})
            return
        if status != 200 or not isinstance(body, dict):
            panels.append({
                **meta,
                "items": [],
                "summary": None,
                "error": f"HTTP {status}" if status else "No JSON",
            })
            return
        any_ok = True
        items, summary = summarize(body)
        panels.append({**meta, "items": items, "summary": summary, "error": None})

    one("today", f"{base}/api/v1/dispatch/board?date={today}", lambda body: (_items_from_board(body), None))

    def upcoming(body):
        tiles = ((body.get("data") or {}).get("tiles") or {})
        count = tiles.get("bookingsFuture")
        summary = None if count is None else f"{count} booked ahead"
        return [], summary

    one("upcoming", f"{base}/api/v1/dashboard/owner?period=7d", upcoming)

    def quotes(body):
        rows = ((body.get("data") or {}).get("rows") or [])
        items = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            if str(row.get("status") or "") not in _OPEN_QUOTES:
                continue
            label = row.get("customerName") or row.get("number") or row.get("id") or "Quote"
            items.append({"label": str(label), "detail": str(row.get("status") or "")})
        return items, f"{len(items)} open" if items else "None open"

    one("quotes", f"{base}/api/v1/quotes", quotes)

    def invoices(body):
        rows = body.get("data") if isinstance(body, dict) else None
        if isinstance(rows, dict):
            rows = rows.get("rows") or []
        if not isinstance(rows, list):
            rows = []
        items = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            if str(row.get("status") or "") not in _UNPAID:
                continue
            label = row.get("customerName") or row.get("jobTitle") or row.get("id") or "Invoice"
            total = row.get("total")
            detail = str(row.get("status") or "")
            if total not in (None, ""):
                detail = f"{detail} ${total}".strip()
            items.append({"label": str(label), "detail": detail})
        return items, f"{len(items)} unpaid" if items else "None unpaid"

    finalized = f"{base}/api/v1/invoices?status=finalized&limit=50"
    sent = f"{base}/api/v1/invoices?status=sent&limit=50"
    # Two status filters. Merge after both calls by inlining a combined summarize.
    try:
        status_a, body_a = _get(fetch, finalized, credential)
        status_b, body_b = _get(fetch, sent, credential)
    except Exception as exc:
        logger.warning("Elevated Doors invoices failed: %s", exc)
        status_a, body_a, status_b, body_b = 0, None, 0, None
    meta = next(panel for panel in PANELS if panel["id"] == "invoices")
    if status_a == 200 or status_b == 200:
        any_ok = True
        items, summary = invoices({"data": (body_a or {}).get("data") if isinstance(body_a, dict) else []})
        more, _summary = invoices({"data": (body_b or {}).get("data") if isinstance(body_b, dict) else []})
        items = items + more
        panels.append({**meta, "items": items, "summary": f"{len(items)} unpaid" if items else "None unpaid", "error": None})
    else:
        code = status_a or status_b or 0
        panels.append({**meta, "items": [], "summary": None, "error": f"HTTP {code}" if code else "The request failed"})

    # Keep panel order stable: today, upcoming, quotes, invoices.
    order = {panel["id"]: index for index, panel in enumerate(PANELS)}
    panels.sort(key=lambda panel: order.get(panel["id"], 99))
    new_door = _new_door(fetch, base, credential)
    if not any_ok and not new_door:
        return {
            "connected": False,
            "reason": "Elevated Doors rejected the credential. The service key may be revoked, or the cookie may have expired.",
            "newDoor": None,
            "panels": panels,
        }
    return {"connected": True, "reason": None, "newDoor": new_door, "panels": panels}


def _new_door(fetch: Callable, base: str, credential: str):
    """New-door snapshot. A missing route does not invent visits or spend."""
    try:
        status, body = _get(fetch, f"{base}/api/v1/order-board/new-door", credential)
    except Exception as exc:
        logger.warning("Elevated Doors new-door read failed: %s", exc)
        return None
    if status != 200 or not isinstance(body, dict):
        return None
    data = body.get("data")
    return data if isinstance(data, dict) else None
