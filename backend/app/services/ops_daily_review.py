"""Daily follow-ups and sales orders that still have no purchase order.

Follow-ups are customer or supplier threads waiting on Open Distribution for
more than one Alberta business day, plus purchase orders whose supplier
promised date has passed and nothing has been received.

The link check flags an open sales order that is at least one business day
old, has no linked purchase order, and is not covered by on-hand stock.
A purchase order that shares the same items and is not already tied to
several other orders is named as a possible link (for example SO-001336
and Janus PO-001031). Nothing here sends mail or writes to Business Central.
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Sequence

from sqlalchemy import inspect
from sqlalchemy.orm import Session

from app.services.alberta_business_days import business_days_between
from app.services.late_orders import (
    _NON_STOCK,
    is_open_unshipped,
    normalize_so,
    parse_date,
    placeholder_dates,
    po_expected_dates,
    po_outstanding_qty,
    po_was_sent,
    sales_orders_on_po,
)
from app.services.vendor_ack_parser import po_base

logger = logging.getLogger(__name__)

_WAIT_BUSINESS_DAYS = 1
_LINK_BUSINESS_DAYS = 1
_SUGGEST_SO_CAP = 3

_SUPPLIER_HINTS = (
    "elton",
    "upwardor",
    "janus",
    "lynx",
    "ultra",
    "hormann",
    "northwest",
    "dekcanada",
    "dek canada",
    "icontrols",
    "canimex",
)


def _tables(db: Optional[Session]) -> set:
    if db is None:
        return set()
    try:
        return set(inspect(db.connection()).get_table_names())
    except Exception:
        return set()


def _canonical_so(value: str) -> str:
    normalized = normalize_so(value or "")
    if normalized:
        return normalized
    digits = re.sub(r"\D", "", value or "")
    if not digits:
        return ""
    return f"SO-{int(digits):06d}"


def _so_lines(order: dict) -> List[dict]:
    return list(order.get("salesOrderLines") or order.get("lines") or [])


def _po_lines(po: dict) -> List[dict]:
    return list(po.get("purchaseOrderLines") or po.get("lines") or [])


def _item_no(line: dict) -> str:
    return (line.get("lineObjectNumber") or line.get("item_no") or "").strip().upper()


def _line_open_qty(line: dict, done_keys: Sequence[str]) -> float:
    if (line.get("lineType") or line.get("line_type") or "Item") != "Item":
        return 0.0
    item = _item_no(line)
    if not item or item in _NON_STOCK:
        return 0.0
    try:
        qty = float(line.get("quantity") or 0)
    except (TypeError, ValueError):
        return 0.0
    done = 0.0
    for key in done_keys:
        if line.get(key) is None:
            continue
        try:
            done = max(done, float(line.get(key) or 0))
        except (TypeError, ValueError):
            continue
    return max(0.0, qty - done)


def _outstanding_items(order: dict) -> Dict[str, float]:
    totals: Dict[str, float] = {}
    for line in _so_lines(order):
        qty = _line_open_qty(line, ("shippedQuantity", "shipped_quantity", "invoicedQuantity"))
        if qty <= 0:
            continue
        item = _item_no(line)
        totals[item] = totals.get(item, 0.0) + qty
    return totals


def _po_open_items(po: dict) -> Dict[str, float]:
    totals: Dict[str, float] = {}
    for line in _po_lines(po):
        qty = _line_open_qty(line, ("receivedQuantity", "received_quantity"))
        if qty <= 0:
            continue
        item = _item_no(line)
        totals[item] = totals.get(item, 0.0) + qty
    return totals


def _received_qty(po: dict) -> float:
    total = 0.0
    for line in _po_lines(po):
        if (line.get("lineType") or line.get("line_type") or "Item") != "Item":
            continue
        try:
            total += float(line.get("receivedQuantity") if line.get("receivedQuantity") is not None else line.get("received_quantity") or 0)
        except (TypeError, ValueError):
            continue
    return total


def _order_entered(order: dict) -> Optional[date]:
    return parse_date(order.get("orderDate") or order.get("order_date"))


def _customer_po(order: dict) -> str:
    return str(order.get("externalDocumentNumber") or order.get("external_document_number") or "").strip().upper()


def _po_external(po: dict) -> str:
    return str(po.get("externalDocumentNumber") or po.get("external_document_number") or "").strip().upper()


def linked_purchase_orders(
    sales_orders: Sequence[dict],
    purchase_orders: Sequence[dict],
    db: Optional[Session] = None,
) -> Dict[str, List[str]]:
    """Canonical SO → PO numbers we can already tie together. No writes."""
    links: Dict[str, List[str]] = {}

    def add(so_value: str, po_number: str) -> None:
        so = _canonical_so(so_value)
        number = po_base(po_number) or (po_number or "").strip().upper()
        if not so or not number:
            return
        bucket = links.setdefault(so, [])
        if number not in bucket:
            bucket.append(number)

    customer_pos = {}
    for order in sales_orders or []:
        so = _canonical_so(order.get("number") or "")
        token = _customer_po(order)
        if so and token and token != so and len(token) >= 3:
            customer_pos.setdefault(token, []).append(so)

    for po in purchase_orders or []:
        number = po.get("number") or ""
        if po_outstanding_qty(po) <= 0 and not _po_open_items(po):
            continue
        for so in sales_orders_on_po(po):
            add(so, number)
        external = _po_external(po)
        if external in customer_pos and len(customer_pos[external]) == 1:
            add(customer_pos[external][0], number)

    tables = _tables(db)
    if db is not None and "po_agent_log" in tables:
        try:
            from app.services.po_so_link_service import po_so_link_service
            for so, rows in po_so_link_service.links_by_so(db).items():
                for row in rows:
                    if row.get("po_number"):
                        add(so, row["po_number"])
        except Exception as exc:
            logger.warning("PO allocation links unavailable: %s", exc)
    if db is not None and "ops_tracked_lines" in tables:
        from app.db.models import OpsTrackedLine
        for line in (
            db.query(OpsTrackedLine)
            .filter(OpsTrackedLine.active.is_(True))
            .filter(OpsTrackedLine.linked_po_number.isnot(None))
            .all()
        ):
            add(line.so_number or "", line.linked_po_number or "")
    if db is not None and "supplier_confirmations" in tables:
        from app.db.models import SupplierConfirmation
        for row in db.query(SupplierConfirmation).filter(SupplierConfirmation.our_po_number.isnot(None)).all():
            for so in row.our_so_numbers or []:
                add(so, row.our_po_number or "")
    return links


def _stock_covers(items: Dict[str, float], on_hand: Dict[str, float]) -> bool:
    if not items:
        return True
    for item, qty in items.items():
        try:
            have = float(on_hand.get(item) or on_hand.get(item.upper()) or 0)
        except (TypeError, ValueError):
            have = 0.0
        if have + 1e-6 < qty:
            return False
    return True


def unlinked_sales_orders(
    sales_orders: Sequence[dict],
    purchase_orders: Sequence[dict],
    *,
    today: Optional[date] = None,
    on_hand: Optional[Dict[str, float]] = None,
    stock_checked: bool = False,
    db: Optional[Session] = None,
) -> List[dict]:
    """Open orders with no PO and no stock coverage, a business day after entry."""
    today = today or date.today()
    links = linked_purchase_orders(sales_orders, purchase_orders, db)
    hand = {str(key).upper(): value for key, value in (on_hand or {}).items()}
    candidates = []
    for order in sales_orders or []:
        if not is_open_unshipped(order):
            continue
        entered = _order_entered(order)
        if entered is None or business_days_between(entered, today) < _LINK_BUSINESS_DAYS:
            continue
        so = _canonical_so(order.get("number") or "")
        display = (order.get("number") or so).strip()
        if links.get(so):
            continue
        items = _outstanding_items(order)
        if not items:
            continue
        covered = stock_checked and _stock_covers(items, hand)
        if covered:
            continue
        short = [item for item, qty in items.items() if not stock_checked or float(hand.get(item) or 0) + 1e-6 < qty]
        candidates.append({
            "so_number": display,
            "canonical": so,
            "customer": order.get("customerName") or order.get("customer_name") or "",
            "order_date": entered.isoformat(),
            "business_days": business_days_between(entered, today),
            "items": sorted(items),
            "short_items": sorted(short or items),
            "item_qty": items,
        })

    po_items = []
    linked_pos = {number for numbers in links.values() for number in numbers}
    for po in purchase_orders or []:
        number = po_base(po.get("number") or "") or (po.get("number") or "")
        if not number or number in linked_pos:
            continue
        items = _po_open_items(po)
        if not items:
            continue
        po_items.append({
            "po_number": number,
            "vendor": po.get("vendorName") or po.get("vendor_name") or "",
            "items": set(items),
        })

    suggestions: Dict[str, List[dict]] = {}
    pair_counts: Dict[str, int] = {}
    for row in candidates:
        so_items = set(row["item_qty"])
        matches = []
        for po in po_items:
            overlap = so_items & po["items"]
            if not overlap:
                continue
            # The PO was bought for this job when its open items sit inside the
            # sales order, or the sales order's open items all sit on the PO.
            if not (po["items"].issubset(so_items) or so_items.issubset(po["items"])):
                continue
            matches.append((len(overlap), po))
        matches.sort(key=lambda item: (-item[0], item[1]["po_number"]))
        top = matches[0][0] if matches else 0
        chosen = [po for score, po in matches if score == top]
        suggestions[row["canonical"]] = chosen
        for po in chosen:
            pair_counts[po["po_number"]] = pair_counts.get(po["po_number"], 0) + 1

    flagged = []
    for row in candidates:
        possible = [
            po for po in suggestions.get(row["canonical"]) or []
            if pair_counts.get(po["po_number"], 0) <= _SUGGEST_SO_CAP
        ]
        suggested = possible[0] if len(possible) == 1 else None
        if stock_checked:
            reason = (
                "No linked purchase order and on-hand does not cover "
                + ", ".join(row["short_items"])
            )
        else:
            reason = "No linked purchase order. On-hand stock was not checked."
        if suggested:
            reason += f". Possible link: {suggested['po_number']}"
            if suggested["vendor"]:
                reason += f" ({suggested['vendor']})"
        flagged.append({
            "so_number": row["so_number"],
            "customer": row["customer"],
            "order_date": row["order_date"],
            "business_days": row["business_days"],
            "items": row["items"],
            "suggested_po": suggested["po_number"] if suggested else None,
            "suggested_vendor": suggested["vendor"] if suggested else "",
            "reason": reason,
        })
    flagged.sort(key=lambda row: (row["order_date"], row["so_number"]))
    return flagged


def _side(email: str, subject: str, vendor_emails: Sequence[str], customer_emails: Sequence[str]) -> str:
    address = (email or "").strip().lower()
    blob = f"{address}\n{subject or ''}".lower()
    if address and address in {item.strip().lower() for item in customer_emails if item}:
        return "customer"
    if address and address in {item.strip().lower() for item in vendor_emails if item}:
        return "supplier"
    if any(hint in blob for hint in _SUPPLIER_HINTS):
        return "supplier"
    try:
        from app.services.ops_po_mail import VENDOR_DOMAINS, domain_of
        host = domain_of(address)
        for domain in VENDOR_DOMAINS:
            if host == domain or host.endswith("." + domain):
                return "supplier"
    except Exception:
        pass
    return "customer"


def waiting_threads(
    inbox: Sequence[dict],
    sent: Sequence[dict],
    *,
    today: Optional[date] = None,
    mailbox: str = "",
    vendor_emails: Optional[Sequence[str]] = None,
    customer_emails: Optional[Sequence[str]] = None,
) -> List[dict]:
    """Inbox threads with no later reply from us, waiting more than 1 business day."""
    from app.services.ops_tracker_service import messages_needing_reply

    today = today or date.today()
    needed = messages_needing_reply(inbox or [], sent or [], mailbox or "", today)
    rows = []
    for message in needed:
        received = message.get("received_at")
        if not received:
            continue
        received_on = received.date() if isinstance(received, datetime) else received
        waited = business_days_between(received_on, today)
        if waited <= _WAIT_BUSINESS_DAYS:
            continue
        email = message.get("from_email") or ""
        subject = message.get("subject") or ""
        rows.append({
            "side": _side(email, subject, vendor_emails or [], customer_emails or []),
            "from_email": email,
            "from_name": message.get("from_name") or "",
            "subject": subject,
            "received_on": received_on.isoformat(),
            "business_days": waited,
            "web_link": message.get("web_link") or "",
            "message_id": message.get("id") or "",
        })
    rows.sort(key=lambda row: (row["received_on"], row["from_email"], row["subject"]))
    return rows


def threads_from_actions(
    db: Optional[Session],
    *,
    today: Optional[date] = None,
    vendor_emails: Optional[Sequence[str]] = None,
    customer_emails: Optional[Sequence[str]] = None,
) -> List[dict]:
    """Threads the order tracker already marked as needing a reply."""
    if db is None or "ops_action_items" not in _tables(db):
        return []
    today = today or date.today()
    from app.db.models import OpsActionItem
    rows = []
    for action in (
        db.query(OpsActionItem)
        .filter(OpsActionItem.kind == "needs_reply")
        .filter(OpsActionItem.status == "open")
        .all()
    ):
        payload = action.payload_json or {}
        received = parse_date(payload.get("received_at"))
        if received is None and action.due_at:
            received = action.due_at.date() - timedelta(days=1)
        if received is None or business_days_between(received, today) <= _WAIT_BUSINESS_DAYS:
            continue
        email = payload.get("from_email") or ""
        subject = payload.get("subject") or action.title or ""
        rows.append({
            "side": _side(email, subject, vendor_emails or [], customer_emails or []),
            "from_email": email,
            "from_name": payload.get("from_name") or "",
            "subject": subject,
            "received_on": received.isoformat(),
            "business_days": business_days_between(received, today),
            "web_link": payload.get("web_link") or "",
            "message_id": action.source_ref or "",
        })
    rows.sort(key=lambda row: (row["received_on"], row["from_email"], row["subject"]))
    return rows


def overdue_receipts(
    purchase_orders: Sequence[dict],
    *,
    today: Optional[date] = None,
    confirmed_dates: Optional[Dict[str, date]] = None,
) -> List[dict]:
    """Sent POs whose supplier date has passed and nothing has been received."""
    today = today or date.today()
    placeholders = placeholder_dates(purchase_orders or [])
    confirmed = confirmed_dates or {}
    rows = []
    for po in purchase_orders or []:
        if not po_was_sent(po) or po_outstanding_qty(po) <= 0:
            continue
        if _received_qty(po) > 0:
            continue
        number = po_base(po.get("number") or "") or (po.get("number") or "")
        promised = confirmed.get(number)
        if promised is None:
            real = [day for day in po_expected_dates(po) if day not in placeholders]
            promised = max(real) if real else None
        if promised is None or promised >= today:
            continue
        rows.append({
            "po_number": number,
            "vendor": po.get("vendorName") or po.get("vendor_name") or "",
            "promised_date": promised.isoformat(),
            "business_days": business_days_between(promised, today),
            "reason": f"Supplier date {promised.isoformat()} has passed and nothing has been received",
        })
    rows.sort(key=lambda row: (row["promised_date"], row["po_number"]))
    return rows


def _emails_on_documents(sales_orders: Sequence[dict], purchase_orders: Sequence[dict]) -> tuple:
    customers = []
    vendors = []
    for order in sales_orders or []:
        for key in ("email", "customerEmail", "customer_email", "sellToEmail"):
            value = order.get(key)
            if isinstance(value, str) and "@" in value:
                customers.append(value)
    for po in purchase_orders or []:
        for key in ("vendor_email", "vendorEmail"):
            value = po.get(key)
            if isinstance(value, str) and "@" in value:
                vendors.append(value)
    return customers, vendors


def build_daily_review(
    db: Optional[Session],
    sales_orders: Sequence[dict],
    purchase_orders: Sequence[dict],
    *,
    today: Optional[date] = None,
    on_hand: Optional[Dict[str, float]] = None,
    stock_checked: bool = False,
    read_mail: bool = False,
    confirmed_dates: Optional[Dict[str, date]] = None,
) -> dict:
    """Portal and morning-email payload. Does not send mail or write to BC."""
    today = today or date.today()
    customers, vendors = _emails_on_documents(sales_orders, purchase_orders)
    threads = threads_from_actions(
        db, today=today, vendor_emails=vendors, customer_emails=customers,
    )
    if read_mail:
        try:
            from app.services.ops_tracker_service import read_mailbox
            from app.integrations.email.client import graph_client
            mailbox = read_mailbox(graph_client)
            if mailbox.get("available"):
                live = waiting_threads(
                    mailbox.get("inbox") or [],
                    mailbox.get("sent") or [],
                    today=today,
                    mailbox=mailbox.get("mailbox") or "",
                    vendor_emails=vendors,
                    customer_emails=customers,
                )
                seen = {row.get("message_id") for row in live if row.get("message_id")}
                threads = live + [row for row in threads if row.get("message_id") not in seen]
        except Exception as exc:
            logger.warning("Follow-up mailbox read failed: %s", exc)
    return {
        "threads": threads,
        "overdue_receipts": overdue_receipts(
            purchase_orders, today=today, confirmed_dates=confirmed_dates,
        ),
        "unlinked_orders": unlinked_sales_orders(
            sales_orders,
            purchase_orders,
            today=today,
            on_hand=on_hand,
            stock_checked=stock_checked,
            db=db,
        ),
        "stock_checked": bool(stock_checked),
    }


def email_followup_section(review: dict) -> str:
    import html as html_lib

    threads = review.get("threads") or []
    receipts = review.get("overdue_receipts") or []
    parts = ["<h3>Waiting on us</h3>"]
    if not threads:
        parts.append("<p>No customer or supplier thread has been waiting on us for more than 1 business day.</p>")
    else:
        parts.append(
            f"<p><b>{len(threads)}</b> email thread(s) have been waiting on us for more than 1 business day.</p>"
        )
        parts.append(
            "<table cellpadding='6' cellspacing='0' border='1' style='border-collapse:collapse;font-size:14px'>"
            "<tr><th align='left'>Who</th><th align='left'>From</th><th align='left'>Subject</th>"
            "<th align='left'>Since</th><th align='left'>Business days</th></tr>"
        )
        for row in threads:
            who = "Supplier" if row.get("side") == "supplier" else "Customer"
            parts.append(
                "<tr>"
                f"<td>{html_lib.escape(who)}</td>"
                f"<td>{html_lib.escape(row.get('from_name') or row.get('from_email') or '')}</td>"
                f"<td>{html_lib.escape(row.get('subject') or '')}</td>"
                f"<td>{html_lib.escape(row.get('received_on') or '')}</td>"
                f"<td>{row.get('business_days') or ''}</td>"
                "</tr>"
            )
        parts.append("</table>")
    parts.append("<h3>Promised, not received</h3>")
    if not receipts:
        parts.append("<p>No sent purchase order is past its supplier date with nothing received.</p>")
    else:
        parts.append(
            f"<p><b>{len(receipts)}</b> purchase order(s) are past the supplier's date and nothing has been received.</p>"
        )
        parts.append(
            "<table cellpadding='6' cellspacing='0' border='1' style='border-collapse:collapse;font-size:14px'>"
            "<tr><th align='left'>PO</th><th align='left'>Vendor</th><th align='left'>Promised</th><th align='left'>Why</th></tr>"
        )
        for row in receipts:
            parts.append(
                "<tr>"
                f"<td>{html_lib.escape(row.get('po_number') or '')}</td>"
                f"<td>{html_lib.escape(row.get('vendor') or '')}</td>"
                f"<td>{html_lib.escape(row.get('promised_date') or '')}</td>"
                f"<td>{html_lib.escape(row.get('reason') or '')}</td>"
                "</tr>"
            )
        parts.append("</table>")
    return "\n".join(parts)


def email_unlinked_section(review: dict) -> str:
    import html as html_lib

    rows = review.get("unlinked_orders") or []
    parts = ["<h3>Sales orders with no purchase order</h3>"]
    if not rows:
        parts.append(
            "<p>No open sales order is a business day old with no linked purchase order and no stock coverage.</p>"
        )
        return "\n".join(parts)
    parts.append(
        f"<p><b>{len(rows)}</b> open sales order(s) are at least 1 business day old, "
        "have no linked purchase order, and are not covered by on-hand stock.</p>"
    )
    parts.append(
        "<table cellpadding='6' cellspacing='0' border='1' style='border-collapse:collapse;font-size:14px'>"
        "<tr><th align='left'>SO</th><th align='left'>Customer</th><th align='left'>Entered</th>"
        "<th align='left'>Possible PO</th><th align='left'>Why</th></tr>"
    )
    for row in rows:
        possible = row.get("suggested_po") or ""
        if row.get("suggested_vendor"):
            possible = f"{possible} ({row['suggested_vendor']})" if possible else ""
        parts.append(
            "<tr>"
            f"<td>{html_lib.escape(row.get('so_number') or '')}</td>"
            f"<td>{html_lib.escape(row.get('customer') or '')}</td>"
            f"<td>{html_lib.escape(row.get('order_date') or '')}</td>"
            f"<td>{html_lib.escape(possible)}</td>"
            f"<td>{html_lib.escape(row.get('reason') or '')}</td>"
            "</tr>"
        )
    parts.append("</table>")
    return "\n".join(parts)
