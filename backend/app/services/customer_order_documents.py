"""Customer order documents: quote, acknowledgement, packing slip, invoice.

Every download is scoped to the logged-in customer's order. PDFs carry
selling prices only. Internal costs, margins, and vendor names stay off
the customer copy.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Optional

from fpdf import FPDF
from sqlalchemy.orm import Session

from app.db.models import CustomerQuoteHistory, Invoice, PackingSlip, SavedQuoteConfig, User
from app.integrations.bc.client import bc_client
from app.services.customer_order_lookup import (
    BC_BUSY_MESSAGE,
    OrderLookupError,
    resolve_customer_order,
)
from app.services.customer_order_status import redact_customer_text
from app.services.customer_quote_presentation import build_customer_quote_pdf
from app.services.late_orders import normalize_so
from app.services.packing_slip_service import build_packing_slip_pdf

logger = logging.getLogger(__name__)

DOCUMENT_TYPES = (
    ("quote", "Quote PDF"),
    ("acknowledgement", "Order acknowledgement"),
    ("packing_slip", "Packing slip"),
    ("invoice", "Invoice"),
)


class DocumentError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _safe(value: Any) -> str:
    return redact_customer_text(value)


def _linked_quote(db: Session, user: User, resolved: dict) -> Optional[dict]:
    number = resolved.get("number")
    local = resolved.get("local")
    quote_number = None
    if local and local.bc_quote_number:
        quote_number = local.bc_quote_number
    history = None
    if number:
        history = (
            db.query(CustomerQuoteHistory)
            .filter(
                CustomerQuoteHistory.bc_customer_id == user.bc_customer_id,
                CustomerQuoteHistory.converted_so == normalize_so(str(number)),
            )
            .first()
        )
    if history is None and quote_number:
        history = (
            db.query(CustomerQuoteHistory)
            .filter(
                CustomerQuoteHistory.bc_customer_id == user.bc_customer_id,
                CustomerQuoteHistory.number == quote_number,
            )
            .first()
        )
    saved = None
    if history:
        saved = (
            db.query(SavedQuoteConfig)
            .filter(SavedQuoteConfig.bc_quote_id == history.bc_quote_id)
            .first()
        )
        return {
            "bc_quote_id": history.bc_quote_id,
            "number": history.number,
            "history": history,
            "saved": saved,
        }
    if quote_number:
        history = (
            db.query(CustomerQuoteHistory)
            .filter(
                CustomerQuoteHistory.bc_customer_id == user.bc_customer_id,
                CustomerQuoteHistory.number == quote_number,
            )
            .first()
        )
        if history:
            return {
                "bc_quote_id": history.bc_quote_id,
                "number": history.number,
                "history": history,
                "saved": None,
            }
    bc = resolved.get("bc") or {}
    quote_id = bc.get("quoteId") or bc.get("salesQuoteId")
    if quote_id:
        return {"bc_quote_id": quote_id, "number": bc.get("quoteNumber"), "history": None, "saved": None}
    return None


def _packing_slips(db: Session, resolved: dict) -> list[PackingSlip]:
    number = normalize_so(str(resolved.get("number") or ""))
    if not number:
        return []
    return (
        db.query(PackingSlip)
        .filter(PackingSlip.so_number == number)
        .order_by(PackingSlip.posting_date.desc())
        .all()
    )


def _invoices(db: Session, resolved: dict) -> list[dict]:
    bc = resolved.get("bc") or {}
    rows = []
    for inv in bc.get("invoices") or []:
        rows.append({
            "id": inv.get("id"),
            "number": inv.get("number"),
            "total": inv.get("totalAmountIncludingTax"),
            "date": inv.get("invoiceDate"),
        })
    local = resolved.get("local")
    if local:
        for inv in db.query(Invoice).filter(Invoice.sales_order_id == local.id).all():
            if any(row.get("number") == inv.invoice_number for row in rows):
                continue
            rows.append({
                "id": inv.bc_invoice_id or str(inv.id),
                "number": inv.invoice_number,
                "total": float(inv.total_amount) if inv.total_amount is not None else None,
                "date": inv.posted_at.isoformat() if inv.posted_at else None,
                "local": inv,
            })
    return rows


def list_order_documents(db: Session, user: User, order_id: str) -> dict:
    try:
        resolved = resolve_customer_order(db, user, order_id)
    except OrderLookupError as exc:
        raise DocumentError(exc.message, exc.status_code) from exc

    quote = _linked_quote(db, user, resolved)
    slips = _packing_slips(db, resolved)
    invoices = _invoices(db, resolved)
    bc_busy = bool(resolved.get("bc_busy"))

    documents = []
    documents.append(_doc_row(
        "quote",
        "Quote PDF",
        available=quote is not None,
        reason=None if quote else "No quote is linked to this order yet.",
        filename=f"Quote_{quote['number']}.pdf" if quote and quote.get("number") else "Quote.pdf",
    ))
    ack_available = resolved.get("source") == "bc" or resolved.get("local") is not None
    documents.append(_doc_row(
        "acknowledgement",
        "Order acknowledgement",
        available=ack_available,
        reason=None if ack_available else "Acknowledgement is not ready yet.",
        filename=f"Order_Acknowledgement_{resolved.get('number') or order_id}.pdf",
        retry=bc_busy and resolved.get("source") != "bc",
    ))
    documents.append(_doc_row(
        "packing_slip",
        "Packing slip",
        available=bool(slips) or bool((resolved.get("bc") or {}).get("shipments")),
        reason=None if (slips or (resolved.get("bc") or {}).get("shipments")) else "Packing slip is available after the order ships.",
        filename=f"Packing_Slip_{resolved.get('number') or order_id}.pdf",
    ))
    documents.append(_doc_row(
        "invoice",
        "Invoice",
        available=bool(invoices),
        reason=None if invoices else "Invoice is available after the order is billed.",
        filename=f"Invoice_{invoices[0]['number']}.pdf" if invoices and invoices[0].get("number") else "Invoice.pdf",
        retry=bc_busy and not invoices,
    ))

    payload = {
        "order_id": resolved.get("order_id"),
        "order_number": resolved.get("number"),
        "bc_available": not bc_busy,
        "retry_message": BC_BUSY_MESSAGE if bc_busy else None,
        "documents": documents,
    }
    _assert_customer_safe(payload)
    return payload


def _doc_row(doc_type, label, *, available, reason, filename, retry=False) -> dict:
    return {
        "type": doc_type,
        "label": label,
        "available": bool(available),
        "reason": reason,
        "filename": filename,
        "retry": bool(retry),
        "retry_message": BC_BUSY_MESSAGE if retry else None,
    }


def download_order_document(db: Session, user: User, order_id: str, doc_type: str) -> tuple[bytes, str]:
    doc_type = (doc_type or "").strip().lower()
    if doc_type not in {row[0] for row in DOCUMENT_TYPES}:
        raise DocumentError("Unknown document type", 404)
    try:
        resolved = resolve_customer_order(db, user, order_id)
    except OrderLookupError as exc:
        raise DocumentError(exc.message, exc.status_code) from exc

    if doc_type == "quote":
        return _quote_pdf(db, user, resolved)
    if doc_type == "acknowledgement":
        return _acknowledgement_pdf(resolved)
    if doc_type == "packing_slip":
        return _packing_slip_pdf(db, resolved)
    return _invoice_pdf(db, resolved)


def _quote_pdf(db: Session, user: User, resolved: dict) -> tuple[bytes, str]:
    quote = _linked_quote(db, user, resolved)
    if quote is None:
        raise DocumentError("Quote PDF is not available for this order.", 404)
    history = quote.get("history")
    if history:
        lines = history.lines_json or []
        pdf = build_customer_quote_pdf(
            {
                "number": history.number,
                "customerName": (resolved.get("local").customer_name if resolved.get("local") else None),
                "documentDate": history.document_date.isoformat() if history.document_date else None,
                "totalAmountIncludingTax": float(history.total) if history.total is not None else None,
            },
            lines,
        )
        return pdf, f"Quote_{history.number or quote['bc_quote_id']}.pdf"
    try:
        bc_quote = bc_client.get_sales_quote(quote["bc_quote_id"])
        if not bc_quote or bc_quote.get("customerId") != user.bc_customer_id:
            raise DocumentError("Quote not found", 404)
        lines = bc_client.get_document_lines(f"salesQuotes({quote['bc_quote_id']})/salesQuoteLines")
        pdf = build_customer_quote_pdf(bc_quote, lines)
        return pdf, f"Quote_{bc_quote.get('number') or quote['bc_quote_id']}.pdf"
    except DocumentError:
        raise
    except Exception as exc:
        logger.warning("Quote PDF BC fetch failed: %s", exc)
        raise DocumentError(BC_BUSY_MESSAGE, 503) from exc


def _acknowledgement_pdf(resolved: dict) -> tuple[bytes, str]:
    order_id = resolved.get("order_id")
    number = resolved.get("number") or order_id
    if resolved.get("source") == "bc" and order_id:
        try:
            pdf = bc_client.get_order_confirmation_pdf(order_id)
            if pdf:
                return pdf, f"Order_Acknowledgement_{number}.pdf"
        except Exception as exc:
            logger.warning("Acknowledgement PDF BC fetch failed: %s", exc)
            if resolved.get("local") is None:
                raise DocumentError(BC_BUSY_MESSAGE, 503) from exc
    local = resolved.get("local")
    board = resolved.get("board")
    if local is None and board is None and resolved.get("bc") is None:
        raise DocumentError("Acknowledgement is not available.", 404)
    pdf = _simple_pdf(
        title="ORDER ACKNOWLEDGEMENT",
        pairs=[
            ("Sales order", number),
            ("Customer", _safe((local.customer_name if local else None) or (board.customer_name if board else "") or "")),
            ("Customer PO", _safe((local.external_document_number if local else None) or (board.customer_po if board else "") or "")),
            ("Order date", str((local.order_date if local else None) or (board.order_date if board else "") or "")),
        ],
        lines=_local_lines(local),
    )
    return pdf, f"Order_Acknowledgement_{number}.pdf"


def _packing_slip_pdf(db: Session, resolved: dict) -> tuple[bytes, str]:
    slips = _packing_slips(db, resolved)
    number = resolved.get("number") or resolved.get("order_id")
    if slips:
        slip = slips[0]
        if slip.pdf_bytes:
            return bytes(slip.pdf_bytes), f"Packing_Slip_{slip.shipment_number or number}.pdf"
        payload = {
            "shipment_number": slip.shipment_number,
            "so_number": slip.so_number,
            "customer_name": _safe(slip.customer_name),
            "customer_po": _safe(slip.customer_po),
            "posting_date": slip.posting_date.isoformat() if slip.posting_date else "",
            "lines": _local_lines(resolved.get("local")),
            "backorders": [],
        }
        return build_packing_slip_pdf(payload), f"Packing_Slip_{slip.shipment_number or number}.pdf"

    bc = resolved.get("bc") or {}
    shipments = bc.get("shipments") or []
    if shipments:
        shipment = shipments[0]
        payload = {
            "shipment_number": shipment.get("number") or "",
            "so_number": number,
            "customer_name": _safe(bc.get("customerName") or ""),
            "customer_po": _safe(bc.get("externalDocumentNumber") or ""),
            "posting_date": shipment.get("shipmentDate") or "",
            "lines": [
                {
                    "item": line.get("lineObjectNumber") or "",
                    "description": _safe(line.get("description") or ""),
                    "quantity": line.get("quantity") or 0,
                }
                for line in (bc.get("lines") or [])
            ],
            "backorders": [],
        }
        return build_packing_slip_pdf(payload), f"Packing_Slip_{shipment.get('number') or number}.pdf"
    raise DocumentError("Packing slip is available after the order ships.", 404)


def _invoice_pdf(db: Session, resolved: dict) -> tuple[bytes, str]:
    invoices = _invoices(db, resolved)
    if not invoices:
        if resolved.get("bc_busy"):
            raise DocumentError(BC_BUSY_MESSAGE, 503)
        raise DocumentError("Invoice is available after the order is billed.", 404)
    invoice = invoices[0]
    invoice_id = invoice.get("id")
    if invoice_id and resolved.get("source") == "bc":
        try:
            pdf = bc_client.get_invoice_pdf(invoice_id)
            if pdf:
                return pdf, f"Invoice_{invoice.get('number') or invoice_id}.pdf"
        except Exception as exc:
            logger.warning("Invoice PDF BC fetch failed: %s", exc)
    local = resolved.get("local")
    pdf = _simple_pdf(
        title="INVOICE",
        pairs=[
            ("Invoice", invoice.get("number") or ""),
            ("Sales order", resolved.get("number") or ""),
            ("Customer", _safe(local.customer_name if local else "")),
            ("Date", str(invoice.get("date") or "")),
            ("Amount", f"${float(invoice['total']):,.2f} CAD" if invoice.get("total") is not None else ""),
        ],
        lines=_local_lines(local),
    )
    return pdf, f"Invoice_{invoice.get('number') or 'order'}.pdf"


def _local_lines(local) -> list[dict]:
    if local is None:
        return []
    rows = []
    for line in local.line_items or []:
        rows.append({
            "item": line.item_no or "",
            "description": _safe(line.description or ""),
            "quantity": line.quantity or 0,
        })
    return rows


def _simple_pdf(*, title: str, pairs: list[tuple[str, str]], lines: list[dict]) -> bytes:
    pdf = FPDF(format="Letter")
    pdf.set_auto_page_break(auto=True, margin=18)
    pdf.add_page()
    pdf.set_fill_color(20, 48, 84)
    pdf.rect(0, 0, 216, 24, "F")
    pdf.set_xy(12, 8)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("Helvetica", "B", 14)
    pdf.cell(0, 8, "Open Distribution Company Inc.", ln=1)
    pdf.ln(10)
    pdf.set_text_color(20, 48, 84)
    pdf.set_font("Helvetica", "B", 14)
    pdf.cell(0, 8, title, ln=1)
    pdf.set_text_color(0, 0, 0)
    pdf.set_font("Helvetica", size=11)
    for label, value in pairs:
        pdf.set_font("Helvetica", "B", 11)
        pdf.cell(40, 6, label)
        pdf.set_font("Helvetica", size=11)
        pdf.cell(0, 6, _safe(value), ln=1)
    if lines:
        pdf.ln(4)
        pdf.set_font("Helvetica", "B", 10)
        pdf.cell(40, 6, "Item", border=1)
        pdf.cell(110, 6, "Description", border=1)
        pdf.cell(30, 6, "Qty", border=1, ln=1)
        pdf.set_font("Helvetica", size=9)
        for row in lines:
            pdf.cell(40, 6, str(row.get("item") or "")[:22], border=1)
            pdf.cell(110, 6, _safe(row.get("description") or "")[:70], border=1)
            pdf.cell(30, 6, str(row.get("quantity") or 0), border=1, ln=1)
    pdf.ln(8)
    pdf.set_font("Helvetica", size=8)
    pdf.set_text_color(90, 90, 90)
    pdf.cell(0, 5, f"Generated {datetime.utcnow().strftime('%Y-%m-%d')}", ln=1)
    raw = pdf.output()
    return bytes(raw)


def _assert_customer_safe(payload: dict) -> None:
    blob = str(payload).lower()
    for token in ("unit cost", "unitcost", "margin", "upwardor", "manaras"):
        if token in blob:
            raise DocumentError("Document list contained internal data", 500)
