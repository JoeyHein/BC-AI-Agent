"""One acknowledgement source for the order board.

Business Central's Vendor Order No. wins. A vendor PDF parser is next.
The email S-ORD regex is only a fallback when both of those are empty.
"""
from __future__ import annotations

import re

from app.services.order_board_ack import paired_ack
from app.services.vendor_ack_parser import SORD_RE, parse_acknowledgement

_PLACEHOLDER = {"pending", "—", "-", "none", "n/a", "na", "tbd", "no ack", ""}

_GUARDIAN = re.compile(r"(?i)\b(?:so|sales\s+order)\s*#?\s*(\d{4,8})\b")
_ELTON = re.compile(r"\b(0\d{5,7})\b")
_JANUS = re.compile(r"(?i)\bQ-?\s*(\d{4,8})\b")
_DEK = re.compile(r"\b(\d{5,8}-\d{2})\b")
_NICE = re.compile(r"(?i)\bSO-(\d{5,8})\b")


def is_real_ack(value: str) -> bool:
    return str(value or "").strip().lower() not in _PLACEHOLDER


def parse_guardian(text: str) -> str:
    match = _GUARDIAN.search(text or "")
    return match.group(1) if match else ""


def parse_elton(text: str) -> str:
    match = _ELTON.search(text or "")
    return match.group(1) if match else ""


def parse_janus(text: str) -> str:
    match = _JANUS.search(text or "")
    return f"Q-{match.group(1)}" if match else ""


def parse_dek(text: str) -> str:
    match = _DEK.search(text or "")
    return match.group(1) if match else ""


def parse_nice(text: str) -> str:
    found = _NICE.findall(text or "")
    if not found:
        return ""
    return " / ".join(f"SO-{number}" for number in found)


def parse_upwardor_pdf(text: str, po_number: str) -> str:
    """Reuse the Upwardor acknowledgement PDF parser on extracted text."""
    if not (text or "").strip():
        return ""
    parsed = parse_acknowledgement(subject=po_number or "", pdf_text=text, body=text)
    if parsed is None:
        return ""
    number = (parsed.vendor_order_no or "").strip()
    if number:
        return number
    match = SORD_RE.search(text or "")
    return f"S-ORD{match.group(1)}" if match else ""


def parse_vendor_document(vendor: str, text: str, po_number: str = "") -> str:
    name = (vendor or "").lower()
    if "upward" in name or name in {"upw"}:
        return parse_upwardor_pdf(text, po_number)
    if "guardian" in name:
        return parse_guardian(text)
    if "elton" in name:
        return parse_elton(text)
    if "janus" in name:
        return parse_janus(text)
    if "dek" in name:
        return parse_dek(text)
    if "nice" in name:
        return parse_nice(text)
    return ""


def choose_ack(
    *,
    vendor_order_no: str = "",
    vendor: str = "",
    pdf_text: str = "",
    email_text: str = "",
    po_number: str = "",
) -> tuple:
    """Return ``(number, source)``. Email regex is last."""
    if is_real_ack(vendor_order_no):
        return str(vendor_order_no).strip(), "vendor_order_no"
    parsed = parse_vendor_document(vendor, pdf_text, po_number)
    if parsed:
        return parsed, "pdf"
    fallback = paired_ack(email_text, po_number)
    if fallback:
        return fallback, "email"
    return "", ""
