"""Ack time and ship time per vendor.

Ack target is three days from the outbound PO email. Upwardor ship
target is three weeks from the acknowledgement.
"""
from __future__ import annotations

from datetime import date, datetime
from statistics import median

ACK_TARGET_DAYS = 3
UPWARDOR_SHIP_DAYS = 21
_PLACEHOLDER = {"", "pending", "—", "-", "none", "n/a", "na", "tbd"}


def vendor_scorecard(rows: list, *, today: date) -> list:
    grouped: dict = {}
    for row in rows or []:
        if row.get("ignored"):
            continue
        name = str(row.get("vendor_name") or "").strip() or "No vendor"
        grouped.setdefault(name, []).append(row)
    cards = []
    for name, items in sorted(grouped.items()):
        upwardor = any(_is_upwardor(row) for row in items)
        ack_days = []
        ship_days = []
        late_acks = 0
        late_ships = 0
        for row in items:
            sent = _as_date(row.get("email_sent_at"))
            acked = _as_date(row.get("vendor_ack_on"))
            shipped = _as_date(row.get("shipped_on"))
            has_ack = str(row.get("vendor_ack") or "").strip().lower() not in _PLACEHOLDER
            if sent and acked and has_ack and acked >= sent:
                ack_days.append((acked - sent).days)
            elif sent and row.get("po_sent") and not has_ack and (today - sent).days > ACK_TARGET_DAYS:
                late_acks += 1
            if acked and shipped and shipped >= acked:
                days = (shipped - acked).days
                ship_days.append(days)
                if _is_upwardor(row) and days > UPWARDOR_SHIP_DAYS:
                    late_ships += 1
            elif _is_upwardor(row) and acked and has_ack and shipped is None and (today - acked).days > UPWARDOR_SHIP_DAYS:
                if str(row.get("received_status") or "") != "Received":
                    late_ships += 1
        cards.append({
            "vendor": name,
            "ack_count": len(ack_days),
            "ack_days_median": _median_days(ack_days),
            "ack_target_days": ACK_TARGET_DAYS,
            "late_acks": late_acks,
            "ship_count": len(ship_days),
            "ship_days_median": _median_days(ship_days),
            "ship_target_days": UPWARDOR_SHIP_DAYS if upwardor else None,
            "late_ships": late_ships,
        })
    return cards


def _is_upwardor(row: dict) -> bool:
    if row.get("upwardor"):
        return True
    return "upward" in str(row.get("vendor_name") or "").lower()


def _median_days(values: list):
    if not values:
        return None
    return int(median(values))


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
