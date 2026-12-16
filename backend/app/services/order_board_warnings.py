"""Flags for rows whose board data disagrees with the evidence.

The sales-order date has no time of day. A same-day order with no
purchase order is not flagged, because four hours cannot be measured
from a date alone. An order from a previous day is past four hours.
"""
from __future__ import annotations

import re
from datetime import date, datetime

_PLACEHOLDER = {"", "pending", "—", "-", "none", "n/a", "na", "tbd"}
_CANCELLED = "cancel"


def data_warnings(rows: list, *, today: date) -> list:
    warnings = []
    by_po: dict = {}
    for row in rows or []:
        po = str(row.get("purchase_order") or "").strip()
        so = str(row.get("sales_order") or "").strip()
        if po and so and not row.get("ignored"):
            by_po.setdefault(po, set()).add(so)
        warnings.extend(_row_warnings(row, today))
    for po, sales in sorted(by_po.items()):
        if len(sales) < 2:
            continue
        warnings.append({
            "code": "ambiguous_po",
            "sales_order": "",
            "purchase_order": po,
            "message": f"{po} is linked to {len(sales)} sales orders",
        })
    return warnings


def _row_warnings(row: dict, today: date) -> list:
    found = []
    so = str(row.get("sales_order") or "").strip()
    po = str(row.get("purchase_order") or "").strip()
    status = str(row.get("po_status") or "").strip().lower()
    stock = str(row.get("stock") or "none").strip().lower()
    if po and not row.get("po_sent") and _CANCELLED not in status:
        found.append(_flag("never_sent", so, po, f"{po} exists and has not been sent"))
    if not po and stock != "full" and _past_four_hours(row.get("order_date"), today):
        found.append(_flag("no_po", so, "", f"{so} has no purchase order"))
    if str(row.get("ack_hold") or "") == "on_hold" and row.get("po_sent"):
        found.append(_flag("held_but_sent", so, po, f"{po or so} is on hold and still shows as sent"))
    ack = str(row.get("vendor_ack") or "").strip()
    work = str(row.get("work_description") or "")
    if ack.lower() not in _PLACEHOLDER and _work_still_pending(work, po):
        found.append(_flag("ack_pending_in_work", so, po, f"{po or so} has an acknowledgement while Work Description still says pending"))
    return found


def _past_four_hours(value, today: date) -> bool:
    opened = value if isinstance(value, date) and not isinstance(value, datetime) else None
    if opened is None and isinstance(value, str) and len(value) >= 10:
        try:
            opened = date.fromisoformat(value[:10])
        except ValueError:
            return False
    if opened is None:
        return False
    return opened < today


def _work_still_pending(work: str, po: str) -> bool:
    if not work or not re.search(r"pending", work, re.IGNORECASE):
        return False
    if not po:
        return True
    for chunk in re.split(r"[|\n]+", work):
        if po.lower() in chunk.lower() and re.search(r"pending", chunk, re.IGNORECASE):
            return True
    return False


def _flag(code: str, so: str, po: str, message: str) -> dict:
    return {"code": code, "sales_order": so, "purchase_order": po, "message": message}
