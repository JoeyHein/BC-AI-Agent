"""Colour and linking rules for the office order board.

This module does not call Business Central and does not write anything.
The board service fetches documents and passes plain dicts in.

Shipped and received status come from line quantities. The header flags
``fullyShipped`` and ``fullyReceived`` are wrong often enough on this
tenant that they are ignored.

A purchase order is sent only when an opendc.ca mailbox sent it to the
vendor, or a person marked it sent. Business Central Open is not sent.
Released means receiving has started. The ack clock starts at that send.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from typing import Any, Optional

from app.services.late_orders import normalize_so, parse_date, sales_orders_on_po

STOCK_NONE = "none"
STOCK_PARTIAL = "partial"
STOCK_FULL = "full"
STOCK_VALUES = (STOCK_NONE, STOCK_PARTIAL, STOCK_FULL)

# Sales orders Joey already marked pulled from stock on the Excel board.
# stock_overrides.json is not in this repo. These five are the seed.
# A later edit in the portal is kept; the seed does not overwrite it.
SEED_FULL_STOCK = (
    "SO-001375",
    "SO-001381",
    "SO-001407",
    "SO-001416",
    "SO-001424",
)

COLOURS = ("red", "blue", "purple", "green")

LINKING_NOTE = (
    "A purchase order is tied to a sales order the same way the rest of the portal already does it: "
    "text on the purchase order (external document, your reference, or a line such as Built from SO-), "
    "a special-order sales number or sales-order id on the line, the purchasing log allocation, "
    "the order-tracker link, a supplier acknowledgement, or a saved supplier-order map. "
    "One purchase order can name several sales orders. Each sales order stays one row, "
    "unless that sales order has more than one purchase order, in which case it has one row per purchase order."
)

SENT_NOTE = (
    "Sent means an Open Distribution mailbox emailed the purchase order to the vendor, "
    "or a person marked it sent. Business Central Open is not sent. "
    "Released means receiving has started. "
    "The send date is the email time, or the date a person entered. "
    "The acknowledgement clock starts then. An unsent purchase order stays red and is not reminded."
)

LEGEND = (
    {
        "colour": "red",
        "label": "No PO or not sent",
        "detail": "Nothing is ordered, or a purchase order exists and has not been sent. Part from stock still needs a purchase order for the rest.",
    },
    {
        "colour": "blue",
        "label": "PO sent",
        "detail": "Emailed to the vendor, marked sent, or Business Central Released (receiving started).",
    },
    {
        "colour": "purple",
        "label": "Upwardor shipped",
        "detail": "Upwardor has shipped and the packing slip is in. Not yet received.",
    },
    {
        "colour": "green",
        "label": "Stock or received",
        "detail": "Marked all from stock, or the purchase-order lines are received.",
    },
)

_LINE_SO_KEYS = (
    "specialOrderSalesNo",
    "special_order_sales_no",
    "salesOrderNo",
    "salesOrderNumber",
    "sales_order_no",
)
_CANCELLED = "cancel"


def po_key(number: Any) -> str:
    """Digits of a purchase-order number, so PO-001136 and PO-1136 match."""
    head = str(number or "").split("(", 1)[0]
    digits = re.sub(r"\D", "", head)
    return digits.lstrip("0")


def clean_work_description(value: Any) -> str:
    """One line of Work Description. Blank and the BC null date are empty."""
    if value is None or value is False:
        return ""
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8", errors="ignore")
    text = " ".join(str(value).replace("\x00", " ").split())
    if not text or text.startswith("0001-01-01"):
        return ""
    return text[:4000]


def work_description_on_order(order: dict) -> str:
    """Work Description when the sales-order payload already carries it."""
    for key, value in (order or {}).items():
        lowered = str(key).lower().replace("_", "")
        if "work" in lowered and "desc" in lowered:
            text = clean_work_description(value)
            if text:
                return text
    return ""


def _num(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _lines(document: dict, line_key: str, alt_key: str) -> list:
    lines = document.get(line_key)
    if lines is None:
        lines = document.get(alt_key)
    return [line for line in lines or [] if isinstance(line, dict)]


def _is_quantity_line(line: dict) -> bool:
    kind = str(line.get("lineType") or line.get("line_type") or "Item").strip().lower()
    return kind != "comment"


def _field(line: dict, *names: str) -> float:
    for name in names:
        if line.get(name) is not None:
            return _num(line.get(name))
    return 0.0


def shipment_status(order: dict) -> str:
    """Shipped, Partial, Not shipped, or No lines.

    Uses shipped and invoiced quantity on each non-comment line.
    ``fullyShipped`` is not read. A negative quantity (a credit) is shipped
    only when the shipped or invoiced quantity has moved the same way.
    Zero movement on a credit is Not shipped.
    """
    tracked = []
    for line in _lines(order, "salesOrderLines", "lines"):
        if not _is_quantity_line(line):
            continue
        qty = _field(line, "quantity")
        if abs(qty) < 1e-9:
            continue
        shipped = _field(line, "shippedQuantity", "shipped_quantity")
        invoiced = _field(line, "invoicedQuantity", "invoiced_quantity")
        tracked.append((qty, shipped, invoiced))
    if not tracked:
        return "No lines"

    def covered(qty: float, shipped: float, invoiced: float) -> bool:
        if qty > 0:
            return max(shipped, invoiced) + 1e-6 >= qty
        return min(shipped, invoiced) - 1e-6 <= qty

    def moved(qty: float, shipped: float, invoiced: float) -> bool:
        if qty > 0:
            return max(shipped, invoiced) > 1e-6
        return min(shipped, invoiced) < -1e-6

    if all(covered(*row) for row in tracked):
        return "Shipped"
    if any(moved(*row) for row in tracked):
        return "Partial"
    return "Not shipped"


def is_credit(order: dict) -> bool:
    quantities = []
    for line in _lines(order, "salesOrderLines", "lines"):
        if not _is_quantity_line(line):
            continue
        qty = _field(line, "quantity")
        if abs(qty) >= 1e-9:
            quantities.append(qty)
    return bool(quantities) and all(qty < 0 for qty in quantities)


def receipt_status(po: Optional[dict]) -> str:
    """Received, Partial, Not received, or No lines. ``fullyReceived`` is not read."""
    if not po:
        return "—"
    tracked = []
    for line in _lines(po, "purchaseOrderLines", "lines"):
        if not _is_quantity_line(line):
            continue
        qty = _field(line, "quantity")
        if abs(qty) < 1e-9:
            continue
        received = _field(line, "receivedQuantity", "received_quantity")
        tracked.append((qty, received))
    if not tracked:
        return "No lines"

    def covered(qty: float, received: float) -> bool:
        if qty > 0:
            return received + 1e-6 >= qty
        return received - 1e-6 <= qty

    def moved(qty: float, received: float) -> bool:
        if qty > 0:
            return received > 1e-6
        return received < -1e-6

    if all(covered(*row) for row in tracked):
        return "Received"
    if any(moved(*row) for row in tracked):
        return "Partial"
    return "Not received"


def is_upwardor(vendor_number: Any, vendor_name: Any) -> bool:
    token = str(vendor_number or "").strip().upper()
    if token in {"UPW", "UPWARDOR", "UPWARD"}:
        return True
    return "upward" in str(vendor_name or "").lower()


def sent_signal(po: dict) -> dict:
    """Whether this document already carries an outbound send.

    Business Central Open is not a send. Released is receiving, not a send.
    A ``sent_at`` on the document is an email the caller already accepted.
    """
    status = str(po.get("status") or "").strip().lower()
    if _CANCELLED in status:
        return {"sent": False, "sent_on": None, "source": None}
    emailed = po.get("sent_at") or po.get("emailed_at") or po.get("was_emailed")
    if not emailed:
        return {"sent": False, "sent_on": None, "source": None}
    sent_on = parse_date(po.get("sent_at") or po.get("emailed_at"))
    return {
        "sent": True,
        "sent_on": sent_on.isoformat() if sent_on else None,
        "source": "email",
    }


def so_numbers_on_purchase_order(po: dict, id_to_so: Optional[dict] = None) -> list:
    """Sales orders named on one purchase order.

    Starts from the portal's existing text scan (external document, your
    reference, line descriptions including ``Built from SO-`` and ``SO 1336``),
    then adds special-order fields and a sales-order id on the line.
    """
    found: list = []
    seen = set()

    def add(raw: Any) -> None:
        so = normalize_so(str(raw or ""))
        if so and so not in seen:
            seen.add(so)
            found.append(so)

    for so in sales_orders_on_po(po or {}):
        add(so)
    id_to_so = id_to_so or {}
    for line in _lines(po or {}, "purchaseOrderLines", "lines"):
        for key in _LINE_SO_KEYS:
            add(line.get(key))
        sales_id = line.get("salesOrderId") or line.get("sales_order_id")
        if sales_id and id_to_so.get(str(sales_id)):
            add(id_to_so[str(sales_id)])
    return found


def _iso(value: Optional[date]) -> Optional[str]:
    return value.isoformat() if value else None


def _order_amount(order: dict) -> Optional[float]:
    for key in ("totalAmountExcludingTax", "totalAmountIncludingTax", "amount"):
        if order.get(key) is not None and order.get(key) != "":
            return round(_num(order.get(key)), 2)
    return None


def _customer_po(order: dict) -> str:
    external = str(order.get("externalDocumentNumber") or order.get("external_document_number") or "").strip()
    if external:
        return external
    return str(order.get("yourReference") or order.get("your_reference") or "").strip()


def classify_row(
    *,
    stock: str,
    has_po: bool,
    sent: bool,
    received: bool,
    upwardor: bool,
    packing_slip_in: bool,
    receiving: bool = False,
    partial: bool = False,
) -> tuple:
    """Return ``(colour, badges)``.

    All-from-stock is green even when no purchase order exists.
    Part-from-stock is a badge. With no purchase order the row stays red,
    because the rest still has to be ordered (tracks on SO-001410).
    """
    stock = stock if stock in STOCK_VALUES else STOCK_NONE
    badges: list = []
    if stock == STOCK_PARTIAL:
        badges.append("Part from stock")
    if stock == STOCK_FULL:
        badges.append("All from stock")
        if has_po and not sent and not received:
            badges.append("PO not sent")
        return "green", badges
    if has_po and received:
        badges.append("Received")
        return "green", badges
    if has_po and packing_slip_in:
        badges.append("Upwardor shipped" if upwardor else "Shipped")
        return "purple", badges
    if has_po and receiving:
        badges.append("Receiving")
        if partial:
            badges.append("Partial receipt")
        return "blue", badges
    if has_po and sent:
        badges.append("PO sent")
        if partial:
            badges.append("Partial receipt")
        return "blue", badges
    if has_po:
        badges.append("PO not sent")
        return "red", badges
    badges.append("No purchase order")
    return "red", badges


def status_label(colour: str, badges: list) -> str:
    """Short pill text. Not sent and no purchase order are both red."""
    names = set(badges or [])
    if "Received" in names:
        return "Received"
    if colour == "green":
        return "Stock"
    if colour == "purple":
        return "Shipped"
    if "Partial receipt" in names:
        return "Partial"
    if "Receiving" in names:
        return "Receiving"
    if colour == "blue":
        return "Sent"
    if "Not sent" in names or "PO not sent" in names:
        return "PO not sent"
    return "No PO"


def po_expected_date(po: Optional[dict]):
    """Vendor line expected receipt, else the purchase-order expected receipt date."""
    if not po:
        return None
    found = []
    for line in _lines(po, "purchaseOrderLines", "lines"):
        if not _is_quantity_line(line):
            continue
        parsed = parse_date(line.get("expectedReceiptDate") or line.get("expected_receipt_date"))
        if parsed:
            found.append(parsed)
    if found:
        return min(found)
    return parse_date(po.get("expectedReceiptDate") or po.get("expected_receipt_date"))


_ACK_TOKEN = re.compile(r"\bS-?\s*ORD\s*(\d{3,8})\b", re.IGNORECASE)


def ack_token(text: str) -> str:
    """Upwardor acknowledgement written as S-ORD117322 or S-ORD 117322."""
    match = _ACK_TOKEN.search(text or "")
    if not match:
        return ""
    return f"S-ORD{match.group(1)}"


def resolve_ack(override: str, work_description: str, synced_ack: str) -> tuple:
    """Staff override, then Work Description, then the email or vendor order number."""
    if (override or "").strip():
        return override.strip(), "staff"
    token = ack_token(work_description)
    if token:
        return token, "work_description"
    if (synced_ack or "").strip():
        source = "email" if ack_token(synced_ack) else "vendor_order_no"
        return synced_ack.strip(), source
    short = (work_description or "").strip()
    if short and len(short) <= 40:
        return short, "work_description"
    return "", None


def _packing_slip_in(po: Optional[dict], slips: list) -> bool:
    if po and str(po.get("ship_notice_status") or "").strip().lower() == "shipped":
        return True
    for slip in slips or []:
        if str((slip or {}).get("status") or "").strip().lower() != "rejected":
            return True
    return False


def _slip_text(po: Optional[dict], slips: list, shipped: str) -> str:
    parts = []
    if _packing_slip_in(po, slips):
        parts.append("Packing slip in")
    elif po and str(po.get("mail_status") or po.get("supplier_status") or "").strip().lower() == "shipped":
        parts.append("Vendor shipped")
    if shipped:
        parts.append(shipped)
    return " · ".join(parts) if parts else "—"


def _ack(order: dict, po: Optional[dict], work_descriptions: dict, so: str) -> tuple:
    text = work_description_on_order(order) or clean_work_description((work_descriptions or {}).get(so))
    if text:
        return text, "work_description"
    if po:
        vendor_order = str(po.get("vendor_order_no") or po.get("vendorOrderNo") or "").strip()
        if vendor_order:
            return vendor_order, "vendor_order_no"
    return "", None


def _sort_key(row: dict) -> tuple:
    label = row.get("status_label") or ""
    if label in {"No PO", "Not sent", "PO not sent"}:
        band = 0
    elif label == "Sent":
        band = 1
    elif label == "Shipped":
        band = 2
    else:
        band = 3
    return (
        band,
        row.get("order_date") or "9999-99-99",
        row.get("sales_order") or "",
        row.get("purchase_order") or "",
    )


def _sales_order_number(order: dict) -> str:
    so = normalize_so(str(order.get("number") or ""))
    if so:
        return so
    raw = str(order.get("number") or "").strip()
    if raw:
        return raw
    identifier = str(order.get("id") or "").strip()
    return f"SO-{identifier[:8]}" if identifier else "SO-UNKNOWN"


def build_board(
    sales_orders: list,
    purchase_orders: list,
    *,
    overrides: Optional[dict] = None,
    packing_slips: Optional[dict] = None,
    work_descriptions: Optional[dict] = None,
    extra_so_by_po: Optional[dict] = None,
    extra_po_by_so: Optional[dict] = None,
    generated_at: Optional[datetime] = None,
) -> dict:
    """One row per sales order, or one row per sales order and purchase order.

    Every input sales order is on the board. Nothing is dropped for status,
    date, ``fullyShipped``, an empty line list, or a negative quantity.
    ``counts_match`` is true when the set of sales-order numbers on the rows
    is the same set that came in. ``row_count`` is higher when any sales
    order has more than one purchase order.
    """
    overrides = overrides or {}
    packing_slips = packing_slips or {}
    work_descriptions = {
        normalize_so(str(key)) or str(key): clean_work_description(value)
        for key, value in (work_descriptions or {}).items()
    }
    generated_at = generated_at or datetime.now(timezone.utc)

    entries = [( _sales_order_number(order), order) for order in (sales_orders or [])]
    id_to_so = {}
    for so, order in entries:
        if order.get("id"):
            id_to_so[str(order["id"])] = so

    pos_by_key: dict = {}
    for po in purchase_orders or []:
        if _CANCELLED in str(po.get("status") or "").lower():
            continue
        key = po_key(po.get("number"))
        if key and key not in pos_by_key:
            pos_by_key[key] = po

    so_to_keys: dict = {so: [] for so, _order in entries}
    for po in pos_by_key.values():
        key = po_key(po.get("number"))
        linked = so_numbers_on_purchase_order(po, id_to_so)
        for raw_key, extras in (extra_so_by_po or {}).items():
            if po_key(raw_key) == key:
                for extra in extras or []:
                    so = normalize_so(str(extra))
                    if so and so not in linked:
                        linked.append(so)
        for so in linked:
            if so in so_to_keys and key not in so_to_keys[so]:
                so_to_keys[so].append(key)

    for raw_so, numbers in (extra_po_by_so or {}).items():
        so = normalize_so(str(raw_so)) or str(raw_so)
        if so not in so_to_keys:
            continue
        for number in numbers or []:
            key = po_key(number)
            if key and key in pos_by_key and key not in so_to_keys[so]:
                so_to_keys[so].append(key)

    rows = []
    for so, order in entries:
        keys = so_to_keys.get(so) or []
        pos = [pos_by_key[key] for key in keys] or [None]
        override = overrides.get(so) or {}
        stock = str(override.get("stock") or STOCK_NONE).strip().lower()
        if stock not in STOCK_VALUES:
            stock = STOCK_NONE
        note = str(override.get("note") or "").strip()
        slips = packing_slips.get(so) or []
        shipped = shipment_status(order)
        credit = is_credit(order)
        order_on = parse_date(order.get("orderDate") or order.get("order_date"))
        requested = parse_date(order.get("requestedDeliveryDate") or order.get("requested_date"))
        promised = parse_date(order.get("promisedDeliveryDate") or order.get("promised_date"))
        for po in pos:
            signal = sent_signal(po) if po else {"sent": False, "sent_on": None, "source": None}
            received_label = receipt_status(po)
            received = received_label == "Received"
            upwardor = bool(po) and is_upwardor(po.get("vendorNumber") or po.get("vendor_number"), po.get("vendorName") or po.get("vendor_name"))
            slip_in = _packing_slip_in(po, slips)
            status = str((po or {}).get("status") or "").strip().lower()
            work = work_description_on_order(order) or clean_work_description((work_descriptions or {}).get(so))
            synced_ack = ""
            if po:
                synced_ack = str(po.get("vendor_order_no") or po.get("vendorOrderNo") or po.get("vendor_ack") or "").strip()
            ack, ack_source = resolve_ack("", work, synced_ack)
            from app.services.order_board_ack import is_ack_number, is_placeholder_ack
            if is_placeholder_ack(ack):
                ack, ack_source = "", None
            sent = bool(signal["sent"]) or is_ack_number(ack)
            if sent and not signal["sent"]:
                signal = {"sent": True, "sent_on": signal.get("sent_on"), "source": "vendor_ack"}
            colour, badges = classify_row(
                stock=stock,
                has_po=po is not None,
                sent=sent,
                received=received,
                upwardor=upwardor,
                packing_slip_in=slip_in,
                receiving=status == "released",
                partial=received_label == "Partial",
            )
            if credit and "Credit" not in badges:
                badges.append("Credit")
            label = status_label(colour, badges)
            po_number = str(po.get("number") or "").strip() if po else ""
            po_on = parse_date((po or {}).get("orderDate") or (po or {}).get("order_date")) if po else None
            expected = po_expected_date(po)
            rows.append({
                "id": f"{so}|{po_number}",
                "sales_order": so,
                "sales_order_id": order.get("id"),
                "order_date": _iso(order_on),
                "customer_name": str(order.get("customerName") or order.get("customer_name") or "").strip(),
                "customer_number": str(order.get("customerNumber") or order.get("customer_number") or "").strip(),
                "customer_po": _customer_po(order),
                "purchase_order": po_number or None,
                "purchase_order_id": (po or {}).get("id"),
                "vendor_name": str((po or {}).get("vendorName") or (po or {}).get("vendor_name") or "").strip(),
                "vendor_number": str((po or {}).get("vendorNumber") or (po or {}).get("vendor_number") or "").strip(),
                "po_status": str((po or {}).get("status") or "").strip(),
                "po_sent": bool(signal["sent"]) if po else False,
                "po_sent_on": signal["sent_on"] if po else None,
                "po_sent_source": signal["source"] if po else None,
                "vendor_ack": ack,
                "vendor_ack_source": ack_source,
                "vendor_ack_on": None,
                "po_date": _iso(po_on),
                "expected_on": _iso(expected),
                "status_label": label,
                "work_description": work,
                "shipped_status": shipped,
                "packing_slip": _slip_text(po, slips, shipped),
                "packing_slip_in": slip_in,
                "received_status": received_label if po else "—",
                "requested_date": _iso(requested),
                "promised_date": _iso(promised),
                "amount": _order_amount(order),
                "colour": colour,
                "badges": badges,
                "stock": stock,
                "note": note,
                "upwardor": upwardor,
                "credit": credit,
            })

    rows.sort(key=_sort_key)
    tv = television_rows(rows)
    input_set = {so for so, _order in entries}
    row_set = {row["sales_order"] for row in rows}
    missing = sorted(input_set - row_set)
    counts = {colour: 0 for colour in COLOURS}
    for row in rows:
        counts[row["colour"]] = counts.get(row["colour"], 0) + 1
    amount_seen = set()
    amount_total = 0.0
    for row in rows:
        if row["sales_order"] in amount_seen or row["amount"] is None:
            continue
        amount_seen.add(row["sales_order"])
        amount_total += row["amount"]

    return {
        "generated_at": generated_at.astimezone(timezone.utc).isoformat(),
        "sales_order_count": len(sales_orders or []),
        "row_count": len(rows),
        "unique_sales_orders": len(row_set),
        "sales_orders_missing": missing,
        "counts_match": not missing and row_set == input_set,
        "colour_counts": counts,
        "sales_order_amount_total": round(amount_total, 2),
        "linking_note": LINKING_NOTE,
        "sent_note": SENT_NOTE,
        "legend": list(LEGEND),
        "rows": rows,
        "tv": tv,
    }


def _as_iso(value) -> Optional[str]:
    if value is None or value == "":
        return None
    if hasattr(value, "isoformat"):
        text = value.isoformat()
        return text[:10] if len(text) >= 10 and text[4] == "-" else text
    text = str(value)
    return text[:10] if len(text) >= 10 else text


def board_from_records(orders: list, links: list, *, generated_at: Optional[datetime] = None) -> dict:
    """Build the board from stored rows. Does not call Business Central."""
    generated_at = generated_at or datetime.now(timezone.utc)
    by_so: dict = {}
    for link in links or []:
        if link.get("ignored"):
            continue
        by_so.setdefault(link.get("so_number"), []).append(link)

    rows = []
    amount_seen = set()
    amount_total = 0.0
    for order in orders or []:
        so = order.get("so_number") or order.get("sales_order")
        related = by_so.get(so) or [None]
        stock = str(order.get("stock") or STOCK_NONE).strip().lower()
        if stock not in STOCK_VALUES:
            stock = STOCK_NONE
        note = str(order.get("note") or "").strip()
        shipped = order.get("shipped_status") or "Not shipped"
        credit = bool(order.get("credit"))
        amount = order.get("amount")
        if so not in amount_seen and amount is not None:
            amount_seen.add(so)
            amount_total += float(amount)
        for link in related:
            has_po = link is not None
            received = bool(link) and link.get("received_status") == "Received"
            sent = bool(link) and bool(link.get("po_sent"))
            upwardor = bool(link) and bool(link.get("upwardor"))
            slip_in = bool(link) and bool(link.get("packing_slip_in"))
            status_name = str((link or {}).get("po_status") or "").strip().lower()
            colour, badges = classify_row(
                stock=stock,
                has_po=has_po,
                sent=sent,
                received=received,
                upwardor=upwardor,
                packing_slip_in=slip_in,
                receiving=status_name == "released",
                partial=str((link or {}).get("received_status") or "") == "Partial",
            )
            if credit and "Credit" not in badges:
                badges.append("Credit")
            po_number = (link or {}).get("po_number") or ""
            link_note = str((link or {}).get("note") or "").strip()
            row_note = note
            if link_note and link_note not in row_note:
                row_note = " ".join(part for part in (row_note, link_note) if part)
            work = str(order.get("work_description") or "").strip()
            override_ack = str((link or {}).get("ack_override") or order.get("ack_override") or "").strip()
            synced_ack = str((link or {}).get("vendor_ack") or "").strip()
            # Per-link acknowledgement wins over the first S-ORD in the whole
            # Work Description. That first token is the wrong purchase order
            # when one sales order has several.
            from app.services.order_board_ack import is_ack_number, is_placeholder_ack
            stored_source = str((link or {}).get("ack_source") or "").strip()
            comment = ""
            if override_ack and not is_ack_number(override_ack) and not is_placeholder_ack(override_ack):
                comment = override_ack
            if is_ack_number(override_ack):
                ack = ack_token(override_ack) or override_ack
                ack_source = stored_source or "staff"
            elif is_ack_number(synced_ack):
                ack = ack_token(synced_ack) or synced_ack
                ack_source = stored_source or "email"
            elif is_placeholder_ack(synced_ack) or is_placeholder_ack(override_ack) or not (override_ack or synced_ack):
                ack, ack_source = resolve_ack("", work, "")
                if is_placeholder_ack(ack):
                    ack, ack_source = "", None
            else:
                ack = override_ack or synced_ack
                ack_source = stored_source or "staff"
            label = status_label(colour, badges)
            ack_on = (link or {}).get("ack_on_override") or order.get("ack_on_override") or (link or {}).get("vendor_ack_on")
            from app.services.order_board_ack import ack_overdue_days, edmonton_today
            overdue_days = None
            if link is not None:
                overdue_days = ack_overdue_days({
                    "ignored": link.get("ignored"),
                    "ack_hold": link.get("ack_hold"),
                    "po_sent": sent,
                    "received_status": link.get("received_status"),
                    "upwardor": upwardor,
                    "packing_slip_in": slip_in,
                    "ack_override": override_ack,
                    "vendor_ack": ack,
                    "po_sent_on": link.get("po_sent_on"),
                    "email_sent_at": link.get("email_sent_at"),
                    "stock": stock,
                }, edmonton_today(generated_at))
            expected = (link or {}).get("expected_override") or order.get("expected_override") or (link or {}).get("expected_on")
            rows.append({
                "id": f"{so}|{po_number}",
                "sales_order": so,
                "sales_order_id": order.get("bc_id"),
                "order_date": _as_iso(order.get("order_date")),
                "customer_name": order.get("customer_name") or "",
                "customer_number": order.get("customer_number") or "",
                "customer_po": order.get("customer_po") or "",
                "purchase_order": po_number or None,
                "purchase_order_id": None,
                "vendor_name": (link or {}).get("vendor_name") or "",
                "vendor_number": (link or {}).get("vendor_number") or "",
                "po_status": (link or {}).get("po_status") or "",
                "po_sent": sent,
                "po_sent_on": _as_iso((link or {}).get("po_sent_on")),
                "po_sent_source": (link or {}).get("sent_source") or ("email" if sent else None),
                "vendor_ack": ack,
                "vendor_ack_source": ack_source,
                "vendor_ack_on": _as_iso(ack_on),
                "ack_comment": comment,
                "ack_overdue": overdue_days is not None,
                "ack_overdue_days": overdue_days,
                "ack_reminder_on": _as_iso((link or {}).get("ack_reminder_on")),
                "ack_hold": (link or {}).get("ack_hold") or "",
                "shipped_on": _as_iso((link or {}).get("shipped_on")),
                "po_date": _as_iso((link or {}).get("po_order_date") or (link or {}).get("po_date")),
                "expected_on": _as_iso(expected),
                "status_label": label,
                "work_description": work,
                "shipped_status": shipped,
                "packing_slip": (link or {}).get("packing_slip") or shipped,
                "packing_slip_in": slip_in,
                "received_status": (link or {}).get("received_status") if link else "—",
                "requested_date": _as_iso(order.get("requested_date")),
                "promised_date": _as_iso(order.get("promised_date")),
                "amount": amount,
                "colour": colour,
                "badges": badges,
                "stock": stock,
                "note": row_note,
                "upwardor": upwardor,
                "credit": credit,
                "link_origin": (link or {}).get("origin"),
            })

    rows.sort(key=_sort_key)
    input_set = {order.get("so_number") or order.get("sales_order") for order in orders or []}
    row_set = {row["sales_order"] for row in rows}
    missing = sorted(so for so in (input_set - row_set) if so)
    counts = {colour: 0 for colour in COLOURS}
    for row in rows:
        counts[row["colour"]] = counts.get(row["colour"], 0) + 1
    return {
        "generated_at": generated_at.astimezone(timezone.utc).isoformat(),
        "sales_order_count": len(orders or []),
        "row_count": len(rows),
        "unique_sales_orders": len(row_set),
        "sales_orders_missing": missing,
        "counts_match": not missing and row_set == input_set,
        "colour_counts": counts,
        "sales_order_amount_total": round(amount_total, 2),
        "linking_note": LINKING_NOTE,
        "sent_note": SENT_NOTE,
        "legend": list(LEGEND),
        "rows": rows,
        "tv": television_rows(rows),
        "source": "portal",
    }


def television_rows(rows: list) -> dict:
    """Wall layout. One screen, no scrolling.

    Red and unsent stay in ``problems``. Blue and purple stay in ``moving``.
    Green rows collapse. A sales order is finished only when every one of
    its rows is green, so a part-stock order that still needs a purchase
    order stays on the problem list.
    """
    problems = []
    moving = []
    green_rows = []
    for row in rows or []:
        colour = row.get("colour")
        if colour == "green":
            green_rows.append(row)
        elif colour in {"red", "unsent"}:
            problems.append(row)
        else:
            moving.append(row)
    active = {row.get("sales_order") for row in problems + moving}
    finished = []
    seen = set()
    for row in green_rows:
        so = row.get("sales_order")
        if not so or so in active or so in seen:
            continue
        seen.add(so)
        finished.append(so)
    return {
        "problems": problems,
        "moving": moving,
        "finished_count": len(finished),
        "finished_sales_orders": finished,
    }
