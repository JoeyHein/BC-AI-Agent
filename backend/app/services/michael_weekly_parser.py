"""Parse Michael's weekly Upwardor email for orders ready to ship.

The weekly note lists purchase orders or S-ORD numbers that are complete
and waiting to ship to our warehouse. Matching writes ``vendor_ready_on``
on the order-board purchase-order link. Nothing here emails a customer.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Iterable, Optional

from sqlalchemy.orm import Session

from app.services.late_orders import parse_date
from app.services.supplier_confirmation_parser import find_po_numbers
from app.services.vendor_ack_parser import SORD_RE

_READY_RE = re.compile(
    r"(?i)\b(?:completed?|complete|ready(?:\s+to\s+ship)?|awaiting\s+ship|"
    r"waiting\s+to\s+ship|finished|production\s+complete|ready\s+for\s+pick[\s-]?up)\b"
)
_WEEKLY_RE = re.compile(
    r"(?i)\b(?:weekly|open[\s-]?order|status\s+update|completed\s+orders?|"
    r"ready\s+to\s+ship)\b"
)
_MICHAEL_RE = re.compile(r"(?i)\b(?:michael|mpadda@upwardor\.com|upwardor)\b")
_DATE_RE = re.compile(
    r"\b(\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4})\b"
)


def is_michael_weekly_message(subject: str = "", body: str = "", sender: str = "") -> bool:
    blob = f"{subject or ''}\n{body or ''}\n{sender or ''}"
    if not _MICHAEL_RE.search(blob) and "s-ord" not in blob.lower():
        return False
    return bool(_WEEKLY_RE.search(blob) or _READY_RE.search(blob))


def _message_text(message: dict) -> str:
    subject = str(message.get("subject") or "")
    body = message.get("bodyPreview") or message.get("body") or ""
    if isinstance(body, dict):
        body = body.get("content") or ""
    sender = str(message.get("from_address") or message.get("sender") or "")
    return f"{subject}\n{body}\n{sender}"


def _line_date(line: str, fallback: Optional[date]) -> Optional[date]:
    match = _DATE_RE.search(line or "")
    if match:
        parsed = parse_date(match.group(1))
        if parsed:
            return parsed
    return fallback


def parse_michael_weekly_ready(
    subject: str = "",
    body: str = "",
    sender: str = "",
    received_at=None,
) -> list[dict]:
    """Return ready rows: po_number and/or supplier_order_no plus ready_on."""
    if not is_michael_weekly_message(subject, body, sender):
        return []
    fallback = None
    if isinstance(received_at, datetime):
        fallback = received_at.date()
    elif isinstance(received_at, date):
        fallback = received_at
    else:
        fallback = parse_date(received_at)
    found = []
    seen = set()
    text = f"{subject or ''}\n{body or ''}"
    for raw in text.splitlines() or [text]:
        line = raw.strip()
        if not line or not _READY_RE.search(line):
            # A weekly list can mark the whole message ready in the subject
            # and then list PO / S-ORD lines without repeating the word.
            if not (_READY_RE.search(subject or "") and (find_po_numbers(line) or SORD_RE.search(line))):
                continue
        pos = find_po_numbers(line)
        sords = [f"S-ORD{match.group(1)}" for match in SORD_RE.finditer(line)]
        if not pos and not sords:
            continue
        ready_on = _line_date(line, fallback)
        key = (tuple(pos), tuple(sords), ready_on)
        if key in seen:
            continue
        seen.add(key)
        found.append({
            "po_numbers": pos,
            "supplier_order_nos": sords,
            "ready_on": ready_on,
        })
    if not found and _READY_RE.search(text):
        pos = find_po_numbers(text)
        sords = [f"S-ORD{match.group(1)}" for match in SORD_RE.finditer(text)]
        if pos or sords:
            found.append({
                "po_numbers": pos,
                "supplier_order_nos": sords,
                "ready_on": fallback,
            })
    return found


def parse_michael_weekly_messages(messages: Iterable[dict]) -> list[dict]:
    rows = []
    for message in messages or []:
        sender = str(message.get("from_address") or "")
        body = message.get("bodyPreview") or ""
        if isinstance(message.get("body"), dict):
            body = message["body"].get("content") or body
        rows.extend(parse_michael_weekly_ready(
            subject=str(message.get("subject") or ""),
            body=str(body or ""),
            sender=sender,
            received_at=message.get("receivedDateTime") or message.get("sentDateTime"),
        ))
    return rows


def apply_michael_weekly_ready(db: Session, messages: Iterable[dict], *, today: Optional[date] = None) -> int:
    """Write vendor_ready_on for purchase orders named as complete."""
    from app.db.models import OrderBoardPoLink

    today = today or date.today()
    parsed = parse_michael_weekly_messages(messages)
    if not parsed:
        return 0
    links = db.query(OrderBoardPoLink).all()
    by_po = {}
    by_ack = {}
    for link in links:
        by_po.setdefault(str(link.po_number or "").strip().upper(), []).append(link)
        ack = str(link.ack_override or link.vendor_ack or "").strip().upper().replace(" ", "")
        if ack:
            by_ack.setdefault(ack, []).append(link)
    changed = 0
    for row in parsed:
        targets = []
        for po in row.get("po_numbers") or []:
            targets.extend(by_po.get(str(po).strip().upper(), []))
        for sord in row.get("supplier_order_nos") or []:
            targets.extend(by_ack.get(str(sord).strip().upper().replace(" ", ""), []))
        ready_on = row.get("ready_on") or today
        seen = set()
        for link in targets:
            if link.id in seen or link.ignored:
                continue
            seen.add(link.id)
            if link.vendor_ready_on is None:
                link.vendor_ready_on = ready_on
                changed += 1
    return changed
