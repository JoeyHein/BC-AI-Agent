"""Delay-only customer alert drafts.

An Upwardor-sourced sales order is eligible when a linked purchase order
has not shipped within 35 days of the acknowledgement date, or the PO
sent/order date when there is no acknowledgement. Shipped, received,
completed, canceled, and ignored orders are left out.

This module creates pending drafts for staff review. It never sends mail
on its own. Approve & Send is the only path that calls a sender, and only
after an explicit staff click. Routine stage changes do not draft or send.
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta
from typing import Callable, Optional

from sqlalchemy import inspect
from sqlalchemy.orm import Session

from app.services.customer_order_status import (
    UPWARDOR_DELAY_DAYS,
    _active_links,
    _as_date,
    _link_ack,
    _link_ack_on,
    _truthy,
    stage_label,
)
from app.services.customer_update_drafts import (
    _clean_email,
    load_customer_directory,
    recipient_for_order,
)
from app.services.late_orders import normalize_so

logger = logging.getLogger(__name__)

# Routine Pending → Processed → Received → Shipped mail stays off.
ROUTINE_STAGE_CHANGE_EMAILS_ENABLED = False

BLOCKED_CUSTOMER_EMAILS = frozenset({"jobnw66@gmail.com"})
JW_OVERHEAD_EMAIL = "jwohdoors@gmail.com"
JW_OVERHEAD_NAME = "jw overhead"

STATUS_PENDING = "pending"
STATUS_SNOOZED = "snoozed"
STATUS_DISMISSED = "dismissed"
STATUS_SENT = "sent"
STATUS_MARKED_SENT = "marked_sent"
STATUS_CLOSED = "closed"

OPEN_STATUSES = {STATUS_PENDING, STATUS_SNOOZED}
HANDLED_STATUSES = {STATUS_DISMISSED, STATUS_SENT, STATUS_MARKED_SENT}

DEFAULT_SNOOZE_DAYS = 7
_COST_RE = re.compile(r"\b(cost|margin|markup|wholesale|unit\s*cost)\b", re.IGNORECASE)
_CLOSED_ORDER = ("cancel", "complete", "invoic", "closed")


class DelayAlertError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _tables_ready(db: Session) -> bool:
    bind = db.get_bind()
    if bind is None:
        return False
    names = set(inspect(bind).get_table_names())
    return {
        "customer_delay_alerts",
        "order_board_orders",
        "order_board_po_links",
    }.issubset(names)


def _row_dict(row) -> dict:
    return {column.name: getattr(row, column.name) for column in row.__table__.columns}


def mail_configuration() -> dict:
    """Whether the portal can send mail, without attempting a send."""
    try:
        from app.integrations.email.client import graph_client
        if getattr(graph_client, "app", None) is not None:
            return {"configured": True, "sender": "graph", "reason": None}
    except Exception:
        pass
    try:
        from app.services.notification_service import notification_service
        if all([
            notification_service.tenant_id,
            notification_service.client_id,
            notification_service.client_secret,
        ]):
            return {"configured": True, "sender": "notification", "reason": None}
    except Exception:
        pass
    return {
        "configured": False,
        "sender": None,
        "reason": "Mail is not configured. The draft was not sent.",
    }


def rewrite_customer_email(email: Optional[str], customer_name: Optional[str] = None) -> Optional[str]:
    """Never use jobnw66. JW Overhead Door Service goes to jwohdoors."""
    cleaned = _clean_email(email) if email else None
    name = str(customer_name or "").strip().lower()
    blocked = bool(cleaned and cleaned.lower() in BLOCKED_CUSTOMER_EMAILS)
    jw = JW_OVERHEAD_NAME in name
    if blocked or jw:
        return JW_OVERHEAD_EMAIL
    return cleaned


def _order_closed(order: dict) -> bool:
    if order.get("in_bc") is False:
        return True
    shipped = str(order.get("shipped_status") or "").strip().lower()
    if shipped == "shipped":
        return True
    blob = " ".join(
        str(order.get(key) or "")
        for key in ("status", "shipped_status", "note")
    ).lower()
    return any(token in blob for token in _CLOSED_ORDER)


def _link_shipped_or_received(link: dict) -> bool:
    received = str(link.get("received_status") or "").strip()
    if received in {"Received", "Partial"}:
        return True
    if _truthy(link.get("packing_slip_in")):
        return True
    return False


def clock_start_for_link(link: dict) -> Optional[date]:
    """Acknowledgement date, otherwise the PO sent or order date."""
    return (
        _link_ack_on(link)
        or _as_date(link.get("po_sent_on") or link.get("po_order_date") or link.get("email_sent_at"))
    )


def delayed_upwardor_link(links: list[dict], today: date) -> Optional[dict]:
    """Oldest unshipped Upwardor link that is at least 35 days old."""
    oldest = None
    oldest_start = None
    for link in _active_links(links):
        if not _truthy(link.get("upwardor")):
            continue
        if _link_shipped_or_received(link):
            continue
        start = clock_start_for_link(link)
        if start is None:
            continue
        if (today - start).days < UPWARDOR_DELAY_DAYS:
            continue
        if oldest_start is None or start < oldest_start:
            oldest = link
            oldest_start = start
    return oldest


def draft_copy(customer_name: str, so_number: str) -> tuple[str, str]:
    who = (customer_name or "").strip() or "there"
    subject = f"Update on sales order {so_number}"
    body = (
        f"Hello {who},\n\n"
        f"We wanted to give you a short update on sales order {so_number}. "
        "This order is taking longer than our usual timeline, and we are "
        "following up so we can give you a ship date. We will write again "
        "as soon as we have one.\n\n"
        "Thank you for your patience.\n\n"
        "Joey\n"
        "Open Distribution\n"
    )
    return subject, body


def _board_status(order: dict, link: dict, stage: Optional[str]) -> str:
    parts = []
    if stage:
        parts.append(stage_label(stage))
    shipped = str(order.get("shipped_status") or "").strip()
    if shipped:
        parts.append(shipped)
    received = str(link.get("received_status") or "").strip()
    if received:
        parts.append(received)
    return " · ".join(parts)[:120]


def _alert_dict(row) -> dict:
    return {
        "id": row.id,
        "so_number": row.so_number,
        "customer_name": row.customer_name,
        "customer_number": row.customer_number,
        "customer_email": row.customer_email,
        "po_number": row.po_number,
        "upwardor_ack": row.upwardor_ack,
        "clock_start": row.clock_start.isoformat() if row.clock_start else None,
        "days_waiting": row.days_waiting,
        "days_past_threshold": row.days_past_threshold,
        "board_status": row.board_status,
        "stage": row.stage,
        "subject": row.subject,
        "body": row.body,
        "status": row.status,
        "snooze_until": row.snooze_until.isoformat() if row.snooze_until else None,
        "sent_at": row.sent_at.isoformat() if row.sent_at else None,
        "last_error": row.last_error,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "auto_send": False,
    }


def _get_alert(db: Session, alert_id: int):
    from app.db.models import CustomerDelayAlert

    row = db.query(CustomerDelayAlert).filter(CustomerDelayAlert.id == alert_id).one_or_none()
    if row is None:
        raise DelayAlertError("Delay alert not found.", status=404)
    return row


def _assert_customer_safe(subject: str, body: str, email: Optional[str]) -> None:
    blob = f"{subject}\n{body}"
    if _COST_RE.search(blob):
        raise DelayAlertError("Remove cost or margin details before sending.")
    if email and email.lower() in BLOCKED_CUSTOMER_EMAILS:
        raise DelayAlertError("That customer email cannot be used.")
    if "brian" in blob.lower() and "cc" in blob.lower():
        raise DelayAlertError("Do not CC Brian on a customer delay alert.")


def detect_delay(
    order: dict,
    links: list[dict],
    *,
    today: Optional[date] = None,
    stage: Optional[str] = None,
) -> Optional[dict]:
    """Return delay evidence for one order, or None when no alert is due."""
    today = today or date.today()
    if _order_closed(order):
        return None
    link = delayed_upwardor_link(links or [], today)
    if link is None:
        return None
    start = clock_start_for_link(link)
    days_waiting = (today - start).days
    so = normalize_so(str(order.get("so_number") or order.get("number") or ""))
    return {
        "so_number": so,
        "customer_name": str(order.get("customer_name") or "").strip() or None,
        "customer_number": str(order.get("customer_number") or "").strip() or None,
        "po_number": str(link.get("po_number") or "").strip() or None,
        "upwardor_ack": _link_ack(link) or None,
        "clock_start": start,
        "days_waiting": days_waiting,
        "days_past_threshold": max(0, days_waiting - UPWARDOR_DELAY_DAYS),
        "board_status": _board_status(order, link, stage),
        "stage": stage,
    }


def _recipient_for(db: Session, order, directory: dict) -> Optional[str]:
    payload = {
        "customer_number": order.customer_number,
        "customerNumber": order.customer_number,
        "customer_name": order.customer_name,
        "customerName": order.customer_name,
    }
    email = recipient_for_order(payload, directory)
    if not email and order.customer_number:
        from app.db.models import BCCustomer
        try:
            card = (
                db.query(BCCustomer)
                .filter(BCCustomer.customer_number == order.customer_number)
                .first()
            )
        except Exception:
            card = None
        if card is not None:
            email = card.email
    return rewrite_customer_email(email, order.customer_name)


def _refresh_open_row(row, evidence: dict, email: Optional[str], now: datetime) -> None:
    row.customer_name = evidence.get("customer_name") or row.customer_name
    row.customer_number = evidence.get("customer_number") or row.customer_number
    if email and (not row.customer_email or row.customer_email.lower() in BLOCKED_CUSTOMER_EMAILS):
        row.customer_email = email
    elif row.customer_email:
        row.customer_email = rewrite_customer_email(row.customer_email, row.customer_name)
    row.po_number = evidence.get("po_number") or row.po_number
    row.upwardor_ack = evidence.get("upwardor_ack") or row.upwardor_ack
    row.clock_start = evidence.get("clock_start") or row.clock_start
    row.days_waiting = evidence["days_waiting"]
    row.days_past_threshold = evidence["days_past_threshold"]
    row.board_status = evidence.get("board_status") or row.board_status
    row.stage = evidence.get("stage") or row.stage
    row.updated_at = now


def sync_delay_alerts(
    db: Session,
    *,
    today: Optional[date] = None,
    now: Optional[datetime] = None,
    skip_table_check: bool = False,
    directory: Optional[dict] = None,
) -> dict:
    """Create or refresh pending delay-alert drafts. Never sends email."""
    from app.db.models import CustomerDelayAlert, CustomerOrderStatus, OrderBoardOrder, OrderBoardPoLink

    summary = {
        "created": 0,
        "updated": 0,
        "reopened": 0,
        "closed": 0,
        "skipped": 0,
        "emails_sent": 0,
        "routine_stage_emails": 0,
    }
    if ROUTINE_STAGE_CHANGE_EMAILS_ENABLED:
        logger.error("Routine stage-change emails must stay disabled")
    # Inspecting SQLite after a flush can roll back uncommitted status rows,
    # so the order-status refresh checks the table before it writes.
    if not skip_table_check and not _tables_ready(db):
        summary["skipped"] = "tables_missing"
        return summary

    today = today or date.today()
    now = now or datetime.utcnow()
    if directory is None:
        try:
            directory = load_customer_directory(db)
        except Exception:
            directory = {}

    links_by_so: dict[str, list] = {}
    for link in db.query(OrderBoardPoLink).all():
        links_by_so.setdefault(link.so_number, []).append(_row_dict(link))

    stages = {}
    try:
        for row in db.query(CustomerOrderStatus).all():
            stages[row.so_number] = row.stage
    except Exception:
        stages = {}

    existing = {row.so_number: row for row in db.query(CustomerDelayAlert).all()}
    live_delayed = set()

    for order in db.query(OrderBoardOrder).filter(OrderBoardOrder.in_bc.is_(True)).all():
        evidence = detect_delay(
            _row_dict(order),
            links_by_so.get(order.so_number) or [],
            today=today,
            stage=stages.get(order.so_number),
        )
        if evidence is None:
            continue
        live_delayed.add(order.so_number)
        email = _recipient_for(db, order, directory)
        row = existing.get(order.so_number)
        if row is None:
            subject, body = draft_copy(order.customer_name or "", order.so_number)
            row = CustomerDelayAlert(
                so_number=order.so_number,
                customer_name=evidence.get("customer_name"),
                customer_number=evidence.get("customer_number"),
                customer_email=email,
                po_number=evidence.get("po_number"),
                upwardor_ack=evidence.get("upwardor_ack"),
                clock_start=evidence.get("clock_start"),
                days_waiting=evidence["days_waiting"],
                days_past_threshold=evidence["days_past_threshold"],
                board_status=evidence.get("board_status"),
                stage=evidence.get("stage"),
                subject=subject,
                body=body,
                status=STATUS_PENDING,
                created_at=now,
                updated_at=now,
            )
            db.add(row)
            existing[order.so_number] = row
            summary["created"] += 1
            logger.info("[DelayAlert] drafted %s (not sent)", order.so_number)
            continue

        if row.status in HANDLED_STATUSES:
            summary["skipped"] += 1
            continue
        if row.status == STATUS_SNOOZED and row.snooze_until and row.snooze_until > today:
            _refresh_open_row(row, evidence, email, now)
            summary["updated"] += 1
            continue
        if row.status == STATUS_SNOOZED:
            row.status = STATUS_PENDING
            row.snooze_until = None
            summary["reopened"] += 1
        _refresh_open_row(row, evidence, email, now)
        if row.status == STATUS_CLOSED:
            row.status = STATUS_PENDING
            summary["reopened"] += 1
        summary["updated"] += 1

    for so_number, row in existing.items():
        if so_number in live_delayed:
            continue
        if row.status in OPEN_STATUSES or row.status == STATUS_CLOSED:
            if row.status != STATUS_CLOSED:
                row.status = STATUS_CLOSED
                row.updated_at = now
                summary["closed"] += 1

    db.flush()
    return summary


def list_alerts(db: Session, *, status: Optional[str] = None, today: Optional[date] = None) -> dict:
    from app.db.models import CustomerDelayAlert

    if not _tables_ready(db):
        return {"alerts": [], "pending_count": 0, "mail": mail_configuration()}
    today = today or date.today()
    sync_delay_alerts(db, today=today)
    query = db.query(CustomerDelayAlert)
    if status and status != "all":
        query = query.filter(CustomerDelayAlert.status == status)
    elif not status:
        query = query.filter(CustomerDelayAlert.status == STATUS_PENDING)
    rows = query.order_by(CustomerDelayAlert.days_past_threshold.desc(), CustomerDelayAlert.so_number).all()
    pending = (
        db.query(CustomerDelayAlert)
        .filter(CustomerDelayAlert.status == STATUS_PENDING)
        .count()
    )
    return {
        "alerts": [_alert_dict(row) for row in rows],
        "pending_count": pending,
        "mail": mail_configuration(),
        "routine_stage_change_emails": ROUTINE_STAGE_CHANGE_EMAILS_ENABLED,
        "auto_send": False,
    }


def update_draft(db: Session, alert_id: int, *, subject=None, body=None, customer_email=None) -> dict:
    row = _get_alert(db, alert_id)
    if row.status not in OPEN_STATUSES:
        raise DelayAlertError("Only a pending or snoozed draft can be edited.", status=409)
    if subject is not None:
        row.subject = str(subject).strip()[:200]
    if body is not None:
        row.body = str(body)
    if customer_email is not None:
        rewritten = rewrite_customer_email(customer_email, row.customer_name)
        row.customer_email = rewritten
    _assert_customer_safe(row.subject, row.body, row.customer_email)
    row.updated_at = datetime.utcnow()
    db.flush()
    return _alert_dict(row)


def dismiss_alert(db: Session, alert_id: int) -> dict:
    row = _get_alert(db, alert_id)
    if row.status in {STATUS_SENT, STATUS_MARKED_SENT}:
        raise DelayAlertError("A sent alert cannot be dismissed.", status=409)
    row.status = STATUS_DISMISSED
    row.snooze_until = None
    row.updated_at = datetime.utcnow()
    db.flush()
    return _alert_dict(row)


def snooze_alert(db: Session, alert_id: int, *, days: int = DEFAULT_SNOOZE_DAYS, today: Optional[date] = None) -> dict:
    row = _get_alert(db, alert_id)
    if row.status not in OPEN_STATUSES:
        raise DelayAlertError("Only a pending or snoozed draft can be snoozed.", status=409)
    today = today or date.today()
    wait = max(1, int(days or DEFAULT_SNOOZE_DAYS))
    row.status = STATUS_SNOOZED
    row.snooze_until = today + timedelta(days=wait)
    row.updated_at = datetime.utcnow()
    db.flush()
    return _alert_dict(row)


def mark_sent(db: Session, alert_id: int, *, user_id: Optional[int] = None) -> dict:
    row = _get_alert(db, alert_id)
    if row.status in {STATUS_SENT, STATUS_MARKED_SENT}:
        return _alert_dict(row)
    row.status = STATUS_MARKED_SENT
    row.sent_at = datetime.utcnow()
    row.sent_by_user_id = user_id
    row.snooze_until = None
    row.last_error = None
    row.updated_at = datetime.utcnow()
    db.flush()
    return _alert_dict(row)


def retrigger_alert(db: Session, alert_id: int) -> dict:
    row = _get_alert(db, alert_id)
    row.status = STATUS_PENDING
    row.snooze_until = None
    row.last_error = None
    row.updated_at = datetime.utcnow()
    db.flush()
    return _alert_dict(row)


def default_sender(payload: dict) -> None:
    mail = mail_configuration()
    if not mail["configured"]:
        raise DelayAlertError(mail["reason"], status=503)
    to_email = payload["to_email"]
    subject = payload["subject"]
    body = payload["body"]
    if mail["sender"] == "graph":
        from app.integrations.email.client import graph_client
        from app.services.ops_tracker_service import text_to_html, tracker_mailbox

        mailbox = tracker_mailbox()
        graph_client.send_mail(
            from_email=mailbox,
            to=to_email,
            subject=subject,
            html_body=text_to_html(body),
        )
        return
    from app.services.notification_service import notification_service

    html = "<br>".join(
        line.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        for line in body.splitlines()
    )
    ok = notification_service.send_email([to_email], subject, html, is_html=True, cc=None)
    if not ok:
        raise DelayAlertError("The email sender did not send this message.", status=502)


def approve_and_send(
    db: Session,
    alert_id: int,
    *,
    user_id: Optional[int] = None,
    sender: Optional[Callable[[dict], None]] = None,
) -> dict:
    """Send one draft after an explicit staff click. Never CCs anyone."""
    row = _get_alert(db, alert_id)
    if row.status != STATUS_PENDING:
        raise DelayAlertError("Only a pending draft can be approved and sent.", status=409)
    email = rewrite_customer_email(row.customer_email, row.customer_name)
    row.customer_email = email
    if not email or "@" not in email:
        raise DelayAlertError("Add a customer email before sending.")
    _assert_customer_safe(row.subject, row.body, email)
    mail = mail_configuration()
    payload = {
        "to_email": email,
        "subject": row.subject,
        "body": row.body,
        "cc": None,
        "so_number": row.so_number,
    }
    send = sender or default_sender
    if sender is None and not mail["configured"]:
        row.last_error = mail["reason"]
        row.updated_at = datetime.utcnow()
        db.flush()
        return {
            "alert": _alert_dict(row),
            "sent": False,
            "mail_configured": False,
            "reason": mail["reason"],
        }
    try:
        send(payload)
    except DelayAlertError:
        raise
    except Exception as exc:
        row.last_error = str(exc)[:400]
        row.updated_at = datetime.utcnow()
        db.flush()
        raise DelayAlertError(f"The email was not sent: {exc}", status=502)
    row.status = STATUS_SENT
    row.sent_at = datetime.utcnow()
    row.sent_by_user_id = user_id
    row.last_error = None
    row.updated_at = datetime.utcnow()
    db.flush()
    return {
        "alert": _alert_dict(row),
        "sent": True,
        "mail_configured": True,
        "reason": None,
    }
