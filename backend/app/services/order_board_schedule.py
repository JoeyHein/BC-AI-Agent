"""Promised ship date for each sales order.

Upwardor is the acknowledgement date plus three weeks, the same window
the production schedule treats as their ship target. A date the vendor
already named replaces that estimate.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

UPWARDOR_SHIP_DAYS = 21


def promised_ship(link: dict, ack_on) -> tuple:
    if str((link or {}).get("expected_source") or "") == "vendor":
        named = _as_date((link or {}).get("expected_on") or (link or {}).get("expected_override"))
        if named:
            return named, "vendor"
    vendor = str((link or {}).get("vendor_name") or "")
    upwardor = bool((link or {}).get("upwardor")) or "upward" in vendor.lower()
    acked = _as_date(ack_on)
    if upwardor and acked:
        return acked + timedelta(days=UPWARDOR_SHIP_DAYS), "ack_plus_3_weeks"
    return None, ""


def ship_schedule(rows: list) -> list:
    items = []
    for row in rows or []:
        day = row.get("promised_ship_on")
        if not day:
            continue
        items.append({
            "sales_order": row.get("sales_order") or "",
            "purchase_order": row.get("purchase_order") or "",
            "vendor_name": row.get("vendor_name") or "",
            "promised_ship_on": day if isinstance(day, str) else day.isoformat(),
            "promised_ship_source": row.get("promised_ship_source") or "",
        })
    items.sort(key=lambda item: (item["promised_ship_on"], item["sales_order"]))
    return items


def _as_date(value):
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value)[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None
