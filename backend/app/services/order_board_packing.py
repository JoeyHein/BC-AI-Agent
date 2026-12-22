"""Upwardor packing-slip text, and the Friday slip email as a draft.

Nothing here sends mail. The Friday note is for Joey to send.
"""
from __future__ import annotations

import re

_SLIP = re.compile(r"packing\s*slip|packing\s*list", re.IGNORECASE)
_PO = re.compile(r"\bPO-?\s*(\d{3,8})\b", re.IGNORECASE)


def parse_upwardor_packing_slip(text: str) -> dict:
    if not _SLIP.search(text or ""):
        return {"purchase_orders": [], "shipped": False}
    numbers = []
    for match in _PO.finditer(text or ""):
        number = f"PO-{int(match.group(1)):06d}"
        if number not in numbers:
            numbers.append(number)
    return {"purchase_orders": numbers, "shipped": bool(numbers)}


def friday_slip_draft(rows: list) -> dict:
    lines = []
    for row in rows or []:
        if not row.get("packing_slip_in"):
            continue
        vendor = str(row.get("vendor_name") or "")
        if not (row.get("upwardor") or "upward" in vendor.lower()):
            continue
        lines.append(
            f"{row.get('purchase_order') or ''}  {row.get('sales_order') or ''}  {row.get('customer_name') or ''}".strip()
        )
    return {
        "status": "draft",
        "sent": False,
        "subject": "Friday packing slips",
        "body": "\n".join(lines),
        "line_count": len(lines),
    }
