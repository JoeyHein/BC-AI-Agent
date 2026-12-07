"""Parse supplier confirmations into a purchase order, a supplier order
number, an expected receipt date, and a status.

Covers mail that lands in joey@ and Finance@:

* Upwardor acknowledgements (S-ORD, often ``PO#001114`` or ``PO 1130``),
  including PDF filenames that are the S-ORD number, and "orders queued
  for picking" notes.
* Nice, Ultra-Lite, Cardinal, Guardian, and Elton confirmations and
  "ready for pickup" notices.
* Upwardor / Michael open-order lists (a spreadsheet or a pasted table).

Status is one of acknowledged, queued for picking, ready for pickup, or
shipped. Matching is by our PO number (subject, body, or attachment name)
or by the supplier's own order number. Nothing here calls Business
Central or sends mail.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date
from typing import List, Optional, Sequence

from app.services.vendor_ack_parser import (
    ORDER_DIGITS_RE,
    PO_DASH_RE,
    PO_HASH_RE,
    PO_LABELED_RE,
    SORD_RE,
    _coerce_date,
    email_body_text,
    html_to_text,
    normalize_po_number,
    parse_acknowledgement,
    po_base,
)

PO_SPACE_RE = re.compile(r"(?i)\bPO\s+(\d{3,})\s*(?:\(\s*(\d+)\s*\))?")

_DATE_TOKEN = (
    r"\d{4}-\d{2}-\d{2}"
    r"|\d{1,2}[\-/][A-Za-z]{3,}[\-/]\d{2,4}"
    r"|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}"
    r"|\d{1,2}[/-]\d{1,2}[/-]\d{2,4}"
)
DATE_LABEL_RE = re.compile(
    r"(?i)(?:completion|expected(?:\s+\w+){0,2}|promised|ship(?:ment)?|ready|eta|delivery)"
    r"\s*date\s*[:\-]?\s*(" + _DATE_TOKEN + r")"
)
READY_ON_RE = re.compile(
    r"(?i)(?:ready(?:\s+for\s+pick[\s-]?up)?|pick[\s-]?up|shipped)"
    r"\s+(?:on|by)\s+(" + _DATE_TOKEN + r")"
)
KNOWN_ORDER_RE = re.compile(
    r"\b(S-ORD\s*\d{4,}|UL-\d{4,}|NC-\d{4,}|CD-\d{4,}|GD-\d{4,}|G-\d{4,}|E-\d{4,})\b",
    re.IGNORECASE,
)
_SHIPPED_RE = re.compile(
    r"(?i)\b(?:has been shipped|have shipped|has shipped|was shipped|now shipped|"
    r"order shipped|shipment notice|shipped on|in transit)\b"
)
_READY_RE = re.compile(
    r"(?i)\bready\s+for\s+pick[\s-]?up\b|\bavailable\s+for\s+pick[\s-]?up\b"
)
_QUEUED_RE = re.compile(
    r"(?i)\bqueued\s+for\s+picking\b|\borders\s+queued\b|\breleased\s+to\s+(?:the\s+)?pick"
)
_FREIGHT_BOOKED_RE = re.compile(
    r"(?i)\b(?:freight\s+(?:has\s+been\s+|is\s+|was\s+)?booked|"
    r"carrier\s+(?:has\s+been\s+|is\s+)?booked|"
    r"pickup\s+(?:has\s+been\s+|is\s+)?scheduled|"
    r"bol\s*(?:no\.?|number|#)|pro\s*(?:no\.?|number|#)\s*[:#]?\s*\d)"
)

MAIL_STATUSES = ("acknowledged", "queued_for_picking", "ready_for_pickup", "shipped")
MAIL_STATUS_RANK = {name: index for index, name in enumerate(MAIL_STATUSES, start=1)}
MAIL_STATUS_LABELS = {
    "acknowledged": "Acknowledged",
    "queued_for_picking": "Queued for picking",
    "ready_for_pickup": "Ready for pickup",
    "shipped": "Shipped",
}
_KNOWN_SENDER_BITS = (
    "upwardor.com",
    "elton",
    "ultralitedoors",
    "ultralite",
    "ultra-lite",
    "cardinaldoor",
    "guardiandoor",
    "niceforyou",
    "nice-canada",
    "nicecanada",
)
SUPPLIER_NO_RE = re.compile(
    r"(?i)(?:sales\s*order|our\s*order|order\s*(?:no\.?|number|#)|"
    r"confirmation\s*(?:no\.?|number|#)|acknowledgement\s*(?:no\.?|number|#))"
    r"\s*[:#\-]?\s*([A-Z]{0,5}-?\d{4,})"
)
_OUR_SO_RE = re.compile(r"\bSO-(\d{3,})\b", re.IGNORECASE)

_PO_HEADERS = ("purchase order", "your po", "customer po", "od po", "p.o", "po number", "po #", "po no")
_SORD_HEADERS = ("sales order", "s-ord", "supplier order", "supplier so", "our order", "order number", "order no")
_DATE_HEADERS = ("expected", "ship date", "completion", "eta", "receipt date", "ready date")


@dataclass
class ParsedSupplierConfirmation:
    vendor_key: str
    supplier_order_no: Optional[str]
    po_numbers: List[str] = field(default_factory=list)
    our_so_numbers: List[str] = field(default_factory=list)
    expected_date: Optional[date] = None
    source: str = "acknowledgement"  # acknowledgement | open_orders
    mail_status: str = "acknowledged"  # acknowledged | queued_for_picking | ready_for_pickup | shipped
    freight_booked: bool = False


def find_po_numbers(*chunks: str) -> List[str]:
    """Every PO mentioned, normalized to PO-001107. ``PO 1107`` counts."""
    found: List[str] = []
    seen = set()
    for chunk in chunks:
        if not chunk:
            continue
        for pattern in (PO_LABELED_RE, PO_HASH_RE, PO_DASH_RE, PO_SPACE_RE):
            for match in pattern.finditer(chunk):
                suffix = match.group(2) if match.lastindex and match.lastindex >= 2 else None
                number = normalize_po_number(match.group(1), suffix)
                base = po_base(number) or number
                if base in seen:
                    continue
                seen.add(base)
                found.append(number if suffix else base)
    return found


def _sord_numbers(*chunks: str) -> List[str]:
    found: List[str] = []
    for chunk in chunks:
        if not chunk:
            continue
        for match in SORD_RE.finditer(chunk):
            number = f"S-ORD{match.group(1)}"
            if number not in found:
                found.append(number)
    return found


def _norm_order(token: str) -> str:
    compact = re.sub(r"\s+", "", token or "").upper()
    if compact.startswith("S-ORD"):
        return "S-ORD" + re.sub(r"\D", "", compact)
    return compact


def _known_order_numbers(*chunks: str) -> List[str]:
    found: List[str] = []
    for chunk in chunks:
        if not chunk:
            continue
        for match in KNOWN_ORDER_RE.finditer(chunk):
            token = _norm_order(match.group(1))
            if token and token not in found:
                found.append(token)
    return found


def _supplier_numbers(*chunks: str) -> List[str]:
    found = _sord_numbers(*chunks)
    for token in _known_order_numbers(*chunks):
        if token not in found:
            found.append(token)
    sord_digits = {re.sub(r"\D", "", number) for number in found}
    for chunk in chunks:
        if not chunk:
            continue
        for match in SUPPLIER_NO_RE.finditer(chunk):
            token = re.sub(r"\s+", "", match.group(1)).upper()
            if token.startswith("PO"):
                continue
            if re.fullmatch(r"SO-?\d+", token):
                continue
            digits = re.sub(r"\D", "", token)
            if digits and digits in sord_digits:
                continue
            if token.isdigit():
                token = f"S-ORD{token}" if "s-ord" in chunk.lower() or "upwardor" in chunk.lower() else token
            if token not in found:
                found.append(token)
    return found


def _our_sales_orders(*chunks: str) -> List[str]:
    found: List[str] = []
    for chunk in chunks:
        if not chunk:
            continue
        for match in _OUR_SO_RE.finditer(chunk):
            number = f"SO-{int(match.group(1)):06d}"
            if number not in found:
                found.append(number)
    return found


def _labeled_date(*chunks: str) -> Optional[date]:
    for chunk in chunks:
        if not chunk:
            continue
        for pattern in (DATE_LABEL_RE, READY_ON_RE):
            match = pattern.search(chunk)
            if not match:
                continue
            parsed = _coerce_date(match.group(1).strip())
            if parsed:
                return parsed
    return None


def detect_mail_status(*chunks: str) -> str:
    """Most advanced status named in the message. A ship date alone is not shipped."""
    blob = "\n".join(chunk for chunk in chunks if chunk)
    if _SHIPPED_RE.search(blob):
        return "shipped"
    if _READY_RE.search(blob):
        return "ready_for_pickup"
    if _QUEUED_RE.search(blob):
        return "queued_for_picking"
    return "acknowledged"


def freight_is_booked(*chunks: str) -> bool:
    blob = "\n".join(chunk for chunk in chunks if chunk)
    return bool(_FREIGHT_BOOKED_RE.search(blob))


def known_supplier_sender(sender: str) -> bool:
    sender_l = (sender or "").lower()
    return any(bit in sender_l for bit in _KNOWN_SENDER_BITS)


def vendor_key_for(sender: str, subject: str, body: str) -> str:
    blob = f"{sender or ''}\n{subject or ''}\n{body or ''}".lower()
    sender_l = (sender or "").lower()
    if "upwardor" in blob or "s-ord" in blob:
        return "upwardor"
    if "ultralite" in blob or "ultra-lite" in blob or "ultra lite" in blob:
        return "ultralite"
    if "cardinaldoor" in blob or "cardinal door" in blob or "cardinal" in sender_l:
        return "cardinal"
    if "guardiandoor" in blob or "guardian door" in blob or "guardian" in sender_l:
        return "guardian"
    if any(bit in blob for bit in ("niceforyou", "nice-canada", "nicecanada", "nice group", "nice north")):
        return "nice"
    if "elton" in blob:
        return "elton"
    return "supplier"


def _vendor_for_token(vendor: str, token: Optional[str]) -> str:
    if vendor != "supplier" or not token:
        return vendor
    if token.startswith("S-ORD"):
        return "upwardor"
    if token.startswith("UL-"):
        return "ultralite"
    if token.startswith("NC-"):
        return "nice"
    if token.startswith("CD-"):
        return "cardinal"
    if token.startswith("GD-") or token.startswith("G-"):
        return "guardian"
    if token.startswith("E-"):
        return "elton"
    return vendor


def is_open_orders_message(subject: str, body: str, filename: str = "") -> bool:
    blob = f"{subject or ''}\n{body or ''}\n{filename or ''}".lower()
    if "open order" in blob or "open-order" in blob or "sales order master" in blob:
        return True
    if "michael" in blob and ("upwardor" in blob or "s-ord" in blob):
        return True
    return False


def is_supplier_confirmation_email(subject: str, body: str, sender: str = "", filename: str = "") -> bool:
    """True when the message is worth opening for a confirmation, status, or open-order list."""
    blob = f"{subject or ''}\n{body or ''}\n{sender or ''}\n{filename or ''}".lower()
    if is_open_orders_message(subject, body, filename):
        return True
    known = known_supplier_sender(sender) or any(bit in blob for bit in (
        "upwardor", "s-ord", "ultralite", "ultra-lite", "ultra lite",
        "cardinal door", "cardinaldoor", "guardian door", "guardiandoor",
        "niceforyou", "nice group", "nice north", "elton",
    ))
    if not known:
        return False
    if any(token in blob for token in (
        "confirm", "acknowledg", "s-ord", "order#", "order #",
        "queued for picking", "orders queued",
        "ready for pickup", "ready for pick-up", "ready for pick up",
        "has shipped", "shipment notice", "shipped on", "in transit",
        "purchase order", " po-", " po ", "po#", "po #", "p.o.",
    )):
        return True
    if find_po_numbers(filename) or _known_order_numbers(filename):
        return True
    return False


def _one(
    vendor: str,
    supplier_no: Optional[str],
    po_numbers: Sequence[str],
    our_sos: Sequence[str],
    expected: Optional[date],
    source: str,
    mail_status: str = "acknowledged",
    freight_booked: bool = False,
) -> List[ParsedSupplierConfirmation]:
    pos = list(po_numbers) or [None]
    rows = []
    status = mail_status if mail_status in MAIL_STATUS_RANK else "acknowledged"
    for po in pos:
        if not supplier_no and not po and not expected:
            continue
        rows.append(ParsedSupplierConfirmation(
            vendor_key=vendor,
            supplier_order_no=supplier_no,
            po_numbers=[po] if po else [],
            our_so_numbers=list(our_sos),
            expected_date=expected,
            source=source,
            mail_status=status,
            freight_booked=bool(freight_booked),
        ))
    return rows


def _deduped_po_spans(line: str) -> List[tuple]:
    spans = []
    seen = set()
    for pattern in (PO_LABELED_RE, PO_HASH_RE, PO_DASH_RE, PO_SPACE_RE):
        for match in pattern.finditer(line or ""):
            suffix = match.group(2) if match.lastindex and match.lastindex >= 2 else None
            number = normalize_po_number(match.group(1), suffix)
            base = po_base(number) or number
            if base in seen:
                continue
            seen.add(base)
            spans.append((match.start(), match.end(), number if suffix else base))
    spans.sort(key=lambda item: item[0])
    return spans


def _pairs_in_text(text: str, *, upwardor: bool = False) -> List[tuple]:
    """PO, supplier order, and date that share a line. One date is not copied onto other lines."""
    found = []
    seen = set()
    for line in (text or "").splitlines() or [text or ""]:
        pos = _deduped_po_spans(line)
        if not pos:
            continue
        orders = [
            (match.start(), match.end(), _norm_order(match.group(1)))
            for match in KNOWN_ORDER_RE.finditer(line)
        ]
        if upwardor and not orders:
            orders = [
                (match.start(), match.end(), f"S-ORD{match.group(1)}")
                for match in ORDER_DIGITS_RE.finditer(line)
            ]
        when = _labeled_date(line)
        used = set()
        for start, end, po in pos:
            best_i = None
            best_dist = 10 ** 9
            for index, (order_start, order_end, token) in enumerate(orders):
                if index in used:
                    continue
                dist = min(abs(order_start - end), abs(start - order_end))
                if dist < best_dist:
                    best_dist = dist
                    best_i = index
            token = None
            if best_i is not None and best_dist <= 80:
                used.add(best_i)
                token = orders[best_i][2]
            key = (po_base(po) or po, token)
            if key in seen:
                continue
            seen.add(key)
            found.append((po, token, when))
    return found


def _collect_pairs(*chunks: str) -> List[tuple]:
    blob = "\n".join(chunk for chunk in chunks if chunk).lower()
    upwardor = "upwardor" in blob or "s-ord" in blob
    found = []
    seen = set()
    for chunk in chunks:
        for po, token, when in _pairs_in_text(chunk or "", upwardor=upwardor):
            key = (po_base(po) or po, token)
            if key in seen:
                continue
            seen.add(key)
            found.append((po, token, when))
    return found


def _rows_from_pairs(
    vendor: str,
    pairs: Sequence[tuple],
    our_sos: Sequence[str],
    mail_status: str,
    freight_booked: bool,
) -> List[ParsedSupplierConfirmation]:
    rows: List[ParsedSupplierConfirmation] = []
    for po, token, when in pairs:
        if not po and not token and not when:
            continue
        rows.extend(_one(
            _vendor_for_token(vendor, token),
            token,
            [po] if po else [],
            our_sos,
            when,
            "acknowledgement",
            mail_status=mail_status,
            freight_booked=freight_booked,
        ))
    return rows


def _message_scope(subject: str, body: str, filename: str, pdf_text: str) -> tuple:
    """Attachment files keep the PO named on that file. The body is the fallback."""
    attachment = bool(filename and filename not in {"(body)", ""})
    if attachment and find_po_numbers(pdf_text, filename, subject):
        return (pdf_text, filename, subject)
    return (pdf_text, filename, subject, body)


def parse_confirmation_text(
    *,
    subject: str = "",
    body: str = "",
    sender: str = "",
    filename: str = "",
    pdf_text: str = "",
) -> List[ParsedSupplierConfirmation]:
    """Parse one acknowledgement body or PDF. Open-order tables use the other parser."""
    subject = subject or ""
    body = body or ""
    pdf_text = pdf_text or ""
    filename = filename or ""
    status = detect_mail_status(subject, body, pdf_text, filename)
    booked = freight_is_booked(subject, body, pdf_text, filename)
    vendor = vendor_key_for(sender, subject, f"{body}\n{pdf_text}\n{filename}")
    scope = _message_scope(subject, body, filename, pdf_text)
    our_sos = _our_sales_orders(pdf_text, body, subject)
    pairs = _collect_pairs(*scope)
    unique = []
    for po, _token, _when in pairs:
        base = po_base(po) or po
        if base and base not in unique:
            unique.append(base)
    if len(unique) >= 2:
        return _rows_from_pairs(vendor, pairs, our_sos, status, booked)

    ack = parse_acknowledgement(subject=subject, body=body, filename=filename, pdf_text=pdf_text)
    pos = find_po_numbers(*scope)
    supplier_nos = _supplier_numbers(*scope)
    expected = _labeled_date(*scope)
    if ack is not None:
        if ack.vendor_order_no and ack.vendor_order_no not in supplier_nos:
            supplier_nos.insert(0, ack.vendor_order_no)
        if ack.our_po_number:
            base = po_base(ack.our_po_number)
            if base and base not in {po_base(p) for p in pos}:
                pos.insert(0, ack.our_po_number)
        if ack.completion_date and expected is None:
            expected = ack.completion_date
        for so in ack.our_so_numbers or []:
            if so not in our_sos:
                our_sos.append(so)
        if vendor == "supplier":
            vendor = "upwardor"
    supplier_no = supplier_nos[0] if supplier_nos else None
    if not supplier_no and not pos and not expected:
        return []
    return _one(
        _vendor_for_token(vendor, supplier_no),
        supplier_no,
        pos,
        our_sos,
        expected,
        "acknowledgement",
        mail_status=status,
        freight_booked=booked,
    )


def _header_index(cells: Sequence, needles: Sequence[str]) -> Optional[int]:
    for index, cell in enumerate(cells):
        label = re.sub(r"\s+", " ", str(cell or "").strip().lower())
        if not label:
            continue
        for needle in needles:
            if needle in label:
                # "Sales Order No." is the supplier order, not our PO.
                if needle in ("po",) and "sales" in label:
                    continue
                return index
    return None


def _po_header_index(cells: Sequence) -> Optional[int]:
    for index, cell in enumerate(cells):
        label = re.sub(r"\s+", " ", str(cell or "").strip().lower())
        if not label or "sales order" in label:
            continue
        if label in {"po", "p.o.", "p.o"} or any(needle in label for needle in _PO_HEADERS):
            return index
    return None


def parse_open_order_rows(rows: Sequence[Sequence]) -> List[ParsedSupplierConfirmation]:
    """Rows of an open-order list. The first matching header row names the columns.

    Raises ValueError when no header identifies a PO column or a supplier
    order column. An empty list after a real header means the supplier sent
    no open orders.
    """
    header_at = None
    po_idx = sord_idx = date_idx = None
    scanned = list(rows or [])
    for offset, raw in enumerate(scanned[:20]):
        cells = list(raw or [])
        po_idx = _po_header_index(cells)
        sord_idx = _header_index(cells, _SORD_HEADERS)
        date_idx = _header_index(cells, _DATE_HEADERS)
        if po_idx is not None or sord_idx is not None:
            header_at = offset
            break
    if header_at is None:
        raise ValueError("Open-order list has no PO or supplier-order column")
    parsed: List[ParsedSupplierConfirmation] = []
    for raw in scanned[header_at + 1:]:
        cells = list(raw or [])
        if not any(str(c or "").strip() for c in cells):
            continue
        po_text = str(cells[po_idx]).strip() if po_idx is not None and po_idx < len(cells) else ""
        sord_text = str(cells[sord_idx]).strip() if sord_idx is not None and sord_idx < len(cells) else ""
        date_text = str(cells[date_idx]).strip() if date_idx is not None and date_idx < len(cells) else ""
        pos = find_po_numbers(po_text) or find_po_numbers(" ".join(str(c or "") for c in cells))
        supplier_nos = _supplier_numbers(sord_text, po_text)
        if not supplier_nos and sord_text:
            token = re.sub(r"\s+", "", sord_text).upper()
            if token and not token.startswith("PO") and not re.fullmatch(r"SO-?\d+", token):
                supplier_nos = [token if token.startswith("S-ORD") or not token.isdigit() else f"S-ORD{token}"]
                if token.isdigit():
                    supplier_nos = [f"S-ORD{token}"]
        expected = _coerce_date(date_text) if date_text else None
        if not expected:
            expected = _labeled_date(date_text)
        supplier_no = supplier_nos[0] if supplier_nos else None
        if not supplier_no and not pos:
            continue
        parsed.extend(_one("upwardor", supplier_no, pos, [], expected, "open_orders"))
    return parsed


_LINE_RE = re.compile(
    r"(?i)\b(PO[-\s]?\d{3,}(?:\(\s*\d+\s*\))?)\b"
    r".{0,60}?"
    r"\b(S-ORD\s*\d{4,}|[A-Z]{1,5}-?\d{4,})\b"
    r"(?:.{0,40}?(" + _DATE_TOKEN + r"))?"
)


def parse_open_order_text(text: str) -> List[ParsedSupplierConfirmation]:
    """Pasted lines such as ``PO-001107  S-ORD116307  2026-12-04``."""
    rows = []
    for line in (text or "").splitlines():
        match = _LINE_RE.search(line)
        if not match:
            continue
        po = match.group(1)
        supplier = re.sub(r"\s+", "", match.group(2)).upper()
        if supplier.startswith("PO"):
            continue
        when = _coerce_date(match.group(3)) if match.group(3) else None
        rows.extend(_one(
            "upwardor",
            supplier if supplier.startswith("S-ORD") or not supplier.startswith("SO-") else supplier,
            find_po_numbers(po),
            [],
            when,
            "open_orders",
        ))
    return rows


def parse_open_order_csv(content: bytes) -> List[ParsedSupplierConfirmation]:
    text = content.decode("utf-8-sig", errors="replace")
    reader = csv.reader(io.StringIO(text))
    return parse_open_order_rows(list(reader))


def parse_open_order_xlsx(content: bytes) -> List[ParsedSupplierConfirmation]:
    from openpyxl import load_workbook

    if not content:
        raise ValueError("Open-order workbook is empty")
    wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    try:
        ws = wb.active
        rows = [list(row) for row in ws.iter_rows(values_only=True)]
    finally:
        wb.close()
    return parse_open_order_rows(rows)


def parse_supplier_message(
    *,
    subject: str = "",
    body: str = "",
    sender: str = "",
    filename: str = "",
    pdf_text: str = "",
    attachment_bytes: Optional[bytes] = None,
) -> List[ParsedSupplierConfirmation]:
    """One email. Spreadsheet attachments are open-order lists; the rest are acknowledgements."""
    name = (filename or "").lower()
    if attachment_bytes and (name.endswith(".xlsx") or name.endswith(".xlsm")):
        return parse_open_order_xlsx(attachment_bytes)
    if attachment_bytes and name.endswith(".csv"):
        return parse_open_order_csv(attachment_bytes)
    text = "\n".join(part for part in (pdf_text, body, subject) if part)
    if is_open_orders_message(subject, body, filename) and not pdf_text:
        listed = parse_open_order_text(text)
        if listed:
            return listed
    if is_open_orders_message(subject, body, filename) and pdf_text:
        listed = parse_open_order_text(pdf_text) or parse_open_order_text(body)
        if listed:
            return listed
    return parse_confirmation_text(
        subject=subject, body=body, sender=sender, filename=filename, pdf_text=pdf_text,
    )


def message_body(email: dict) -> str:
    return email_body_text(email) or html_to_text(email.get("bodyPreview") or "")
