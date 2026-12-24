"""Ack-overdue reminders, the vendor mail log, and the audit backfill."""

from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db.models import (
    OrderBoardAckReminder,
    OrderBoardCommunication,
    OrderBoardOrder,
    OrderBoardOverride,
    OrderBoardPoLink,
)
from app.services.order_board_ack import (
    BACKFILL_PATH,
    CONTACTS_PATH,
    ack_overdue_days,
    apply_ack_backfill,
    load_contacts,
    record_communications,
    run_ack_reminders,
)
from app.services.order_board_status import classify_row

NOW = datetime(2026, 12, 15, 18, 0, tzinfo=timezone.utc)
TODAY = date(2026, 12, 15)


def _blue(**extra):
    payload = {
        "ignored": False,
        "ack_hold": None,
        "po_sent": True,
        "received_status": "Not received",
        "upwardor": True,
        "packing_slip_in": False,
        "ack_override": "",
        "vendor_ack": "",
        "po_order_date": date(2026, 12, 1),
        "stock": "none",
    }
    payload.update(extra)
    return payload


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    for table in (
        OrderBoardOrder.__table__,
        OrderBoardOverride.__table__,
        OrderBoardPoLink.__table__,
        OrderBoardAckReminder.__table__,
        OrderBoardCommunication.__table__,
    ):
        table.create(engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = Session()
    try:
        yield session
    finally:
        session.close()


def _add(db, so, po, **kwargs):
    if db.query(OrderBoardOrder).filter(OrderBoardOrder.so_number == so).one_or_none() is None:
        db.add(OrderBoardOrder(
            so_number=so,
            in_bc=True,
            shipped_status="Not shipped",
            credit=False,
            synced_at=NOW.replace(tzinfo=None),
        ))
    values = dict(
        origin="sync",
        po_sent=True,
        po_order_date=date(2026, 12, 1),
        vendor_name="Upwardor",
        vendor_number="UPW",
        received_status="Not received",
        upwardor=True,
        packing_slip_in=False,
    )
    values.update(kwargs)
    db.add(OrderBoardPoLink(so_number=so, po_number=po, **values))
    db.commit()


CONTACTS = [
    {"key": "upwardor", "label": "Upwardor", "match": ["upwardor", "upw"], "to": ["mpadda@upwardor.com"], "cc": ["mviljoen@upwardor.com"]},
    {"key": "elton", "label": "Elton", "match": ["elton"], "to": ["sales@eltonmanufacturing.com", "erin@eltonmanufacturing.com"], "cc": []},
    {"key": "guardian", "label": "ADH Guardian", "match": ["guardian"], "to": ["orders@adhguardian.com"], "cc": []},
    {"key": "nice", "label": "Nice", "match": ["nice"], "to": [], "cc": []},
]


class TestOverdue:
    def test_blue_row_with_no_ack_is_overdue_after_three_days(self):
        assert ack_overdue_days(_blue(), TODAY) == 14
        assert ack_overdue_days(_blue(po_order_date=date(2026, 12, 12)), TODAY) is None
        assert ack_overdue_days(_blue(po_order_date=date(2026, 12, 11)), TODAY) == 4

    def test_an_ack_or_a_hold_or_a_green_row_is_not_overdue(self):
        assert ack_overdue_days(_blue(vendor_ack="S-ORD1"), TODAY) is None
        assert ack_overdue_days(_blue(vendor_ack="pending"), TODAY) == 14
        assert ack_overdue_days(_blue(ignored=True), TODAY) is None
        assert ack_overdue_days(_blue(ack_hold="on_hold"), TODAY) is None
        assert ack_overdue_days(_blue(ack_hold="no_ack"), TODAY) is None
        assert ack_overdue_days(_blue(po_sent=False), TODAY) is None
        assert ack_overdue_days(_blue(received_status="Received"), TODAY) is None

    def test_packing_slip_is_purple_for_any_vendor_and_keeps_the_ship_date(self, db):
        _add(db, "SO-001500", "PO-001500", vendor_name="Elton", vendor_number="ELT", upwardor=False)
        record_communications(db, [{
            "id": "slip-1",
            "folder": "inbox",
            "subject": "Packing slip PO-001500",
            "bodyPreview": "Shipped today",
            "receivedDateTime": "2026-12-14T15:00:00Z",
            "from_address": "sales@eltonmanufacturing.com",
            "attachments": [{"name": "slip.pdf", "id": "att-1"}],
        }])
        db.commit()
        link = db.query(OrderBoardPoLink).one()
        assert link.packing_slip_in is True
        assert link.shipped_on == date(2026, 12, 14)
        colour, _badges = classify_row(
            stock="none", has_po=True, sent=True, received=False,
            upwardor=False, packing_slip_in=True,
        )
        assert colour == "purple"
        comm = db.query(OrderBoardCommunication).one()
        assert comm.direction == "inbound"
        assert "slip.pdf" in comm.attachment_names
        assert "graph://" in comm.attachment_refs

    def test_not_yet_shipped_is_not_logged_as_a_packing_slip(self, db):
        _add(db, "SO-001501", "PO-001501")
        record_communications(db, [{
            "id": "delay-1",
            "folder": "inbox",
            "subject": "PO-001501",
            "bodyPreview": "This order has not yet shipped",
            "receivedDateTime": "2026-12-14T15:00:00Z",
            "from_address": "mpadda@upwardor.com",
        }])
        db.commit()
        link = db.query(OrderBoardPoLink).one()
        assert link.packing_slip_in is False
        comm = db.query(OrderBoardCommunication).one()
        assert comm.kind != "packing_slip"

    def test_s_ord_only_packing_slips_resolve_to_each_linked_purchase_order(self, db):
        _add(db, "SO-001438", "PO-001138", vendor_ack="S-ORD117227")
        _add(db, "SO-001431", "PO-001131", vendor_ack="S-ORD117209")
        record_communications(db, [{
            "id": "slip-sord",
            "folder": "inbox",
            "subject": "Packing slips",
            "bodyPreview": "Packing slip S-ORD117227 and packing slip S-ORD117209",
            "receivedDateTime": "2026-12-14T15:00:00Z",
            "from_address": "mpadda@upwardor.com",
        }])
        db.commit()
        by_po = {row.po_number: row for row in db.query(OrderBoardPoLink).all()}
        assert by_po["PO-001138"].packing_slip_in is True
        assert by_po["PO-001131"].packing_slip_in is True
        logged = {row.po_number for row in db.query(OrderBoardCommunication).all()}
        assert logged == {"PO-001138", "PO-001131"}


class TestReminders:
    def test_one_email_per_vendor_and_erin_is_dropped(self, db):
        _add(db, "SO-1", "PO-001201", vendor_name="Upwardor")
        _add(db, "SO-2", "PO-001202", vendor_name="Upwardor")
        _add(db, "SO-3", "PO-001203", vendor_name="Elton", vendor_number="ELT", upwardor=False)
        sent = []
        result = run_ack_reminders(
            db, NOW, sender=lambda group: sent.append(group) or "graph",
            enabled=True, contacts=CONTACTS,
        )
        assert result["sent"] == 2
        by_vendor = {group["vendor_key"]: group for group in sent}
        assert {po["po_number"] for po in by_vendor["upwardor"]["purchase_orders"]} == {"PO-001201", "PO-001202"}
        assert "erin@eltonmanufacturing.com" not in by_vendor["elton"]["to"]
        assert db.query(OrderBoardAckReminder).filter(OrderBoardAckReminder.dry_run.is_(False)).count() == 3

    def test_a_reminder_waits_48_hours(self, db):
        _add(db, "SO-1", "PO-001201")
        _add(db, "SO-2", "PO-001202")
        db.add(OrderBoardAckReminder(
            po_number="PO-001201",
            vendor_key="upwardor",
            sent_at=NOW.replace(tzinfo=None) - timedelta(hours=47),
            dry_run=False,
        ))
        db.commit()
        sent = []
        result = run_ack_reminders(
            db, NOW, sender=lambda group: sent.append(group) or "graph",
            enabled=True, contacts=CONTACTS,
        )
        assert result["sent"] == 1
        numbers = {po["po_number"] for po in sent[0]["purchase_orders"]}
        assert numbers == {"PO-001202"}

    def test_flag_off_logs_and_does_not_send(self, db):
        _add(db, "SO-1", "PO-001201")
        _add(db, "SO-2", "PO-001204", vendor_name="Nice", vendor_number="NICE", upwardor=False)
        sent = []

        def _boom(group):
            sent.append(group)
            raise AssertionError("sent")

        result = run_ack_reminders(db, NOW, sender=_boom, enabled=False, contacts=CONTACTS)
        assert sent == []
        assert result["dry_run"] is True
        assert result["sent"] == 0
        assert db.query(OrderBoardAckReminder).filter(OrderBoardAckReminder.dry_run.is_(True)).count() == 1
        assert result["unmatched"][0]["po_number"] == "PO-001204"

    def test_hold_and_ignored_purchase_orders_are_left_out(self, db):
        _add(db, "SO-1", "PO-001201", ack_hold="on_hold")
        _add(db, "SO-2", "PO-001202", ignored=True)
        result = run_ack_reminders(db, NOW, sender=lambda group: "graph", enabled=True, contacts=CONTACTS)
        assert result["groups"] == []
        assert result["unmatched"] == []

    def test_guardian_3pl_copy_asks_them_to_confirm(self, db):
        _add(
            db, "SO-1", "PO-001300",
            vendor_name="ADH Guardian", vendor_number="ADH", upwardor=False, tpl_stock=True,
            item_summary="door section",
        )
        sent = []
        run_ack_reminders(
            db, NOW, sender=lambda group: sent.append(group) or "graph",
            enabled=True, contacts=CONTACTS,
        )
        assert "3PL stock in Redcliff" in sent[0]["body"]
        assert "no shipment needed" in sent[0]["body"]

    def test_shipped_contacts_do_not_include_erin(self):
        contacts = load_contacts(CONTACTS_PATH)
        elton = next(row for row in contacts if row["key"] == "elton")
        blob = " ".join(elton["to"] + elton["cc"]).lower()
        assert "erin" not in blob
        assert {row["key"] for row in contacts} >= {"upwardor", "guardian", "elton", "dek", "janus"}


class TestCommunicationsAndBackfill:
    def test_sent_and_inbox_mail_are_logged_once(self, db):
        _add(db, "SO-001410", "PO-001136")
        messages = [
            {
                "id": "out-1",
                "folder": "sent",
                "subject": "PO-001136",
                "bodyPreview": "Please proceed",
                "sentDateTime": "2026-12-09T15:00:00Z",
                "from_address": "joey@opendc.ca",
                "toRecipients": [{"emailAddress": {"address": "mpadda@upwardor.com"}}],
            },
            {
                "id": "in-1",
                "folder": "inbox",
                "subject": "Acknowledgement S-ORD117257 for PO-001136",
                "bodyPreview": "Confirmed",
                "receivedDateTime": "2026-12-10T12:00:00Z",
                "from_address": "mpadda@upwardor.com",
                "webLink": "https://outlook.office.com/mail/in-1",
            },
        ]
        assert record_communications(db, messages) == 2
        assert record_communications(db, messages) == 0
        db.commit()
        rows = db.query(OrderBoardCommunication).order_by(OrderBoardCommunication.direction).all()
        assert [row.direction for row in rows] == ["inbound", "outbound"]
        assert rows[0].web_link.startswith("https://")
        link = db.query(OrderBoardPoLink).one()
        assert link.vendor_ack == "S-ORD117257"
        assert link.ack_source == "email"

    def test_backfill_writes_known_acks_and_leaves_the_unconfirmed_ones(self, db):
        payload = json.loads(BACKFILL_PATH.read_text(encoding="utf-8"))
        for index, row in enumerate(payload["acks"] + payload["holds"] + payload["unconfirmed"]):
            _add(db, f"SO-{index}", row["po_number"], vendor_name=row["vendor"], po_sent=True)
        db.add(OrderBoardOrder(
            so_number="SO-001394",
            in_bc=True,
            shipped_status="Not shipped",
            credit=False,
            synced_at=NOW.replace(tzinfo=None),
        ))
        db.commit()
        result = apply_ack_backfill(db)
        db.commit()
        assert result["acks"] == 31
        assert result["holds"] == 2
        assert result["unconfirmed"] == ["PO-001121", "PO-001105"]
        known = db.query(OrderBoardPoLink).filter(OrderBoardPoLink.po_number == "PO-001146").one()
        assert known.ack_override == "S-ORD117322"
        assert known.ack_on_override == date(2026, 12, 14)
        assert known.ack_source == "audit"
        revised = db.query(OrderBoardPoLink).filter(OrderBoardPoLink.po_number == "PO-001119").one()
        assert revised.ack_on_override == date(2026, 12, 10)
        assert "Revised Dec 10" in revised.note
        nice = db.query(OrderBoardPoLink).filter(OrderBoardPoLink.po_number == "PO-001139").one()
        assert nice.ack_override == "SO-888714 / SO-888715"
        guardian = db.query(OrderBoardPoLink).filter(OrderBoardPoLink.po_number == "PO-001147").one()
        assert guardian.ack_override == "14060"
        assert guardian.ack_on_override == date(2026, 12, 16)
        upwardor = db.query(OrderBoardPoLink).filter(
            OrderBoardPoLink.po_number == "PO-001158",
            OrderBoardPoLink.so_number == "SO-001394",
        ).one()
        assert upwardor.ack_override == "S-ORD117325"
        assert upwardor.origin == "manual"
        assert db.query(OrderBoardPoLink).filter(OrderBoardPoLink.po_number == "PO-001137").one().ack_hold == "on_hold"
        assert db.query(OrderBoardPoLink).filter(OrderBoardPoLink.po_number == "PO-001027").one().ack_hold == "no_ack"
        missing = db.query(OrderBoardPoLink).filter(OrderBoardPoLink.po_number == "PO-001121").one()
        assert missing.ack_override is None
        assert db.query(OrderBoardCommunication).filter(OrderBoardCommunication.message_id == "audit:PO-001105").count() == 0
        known.ack_override = "KEEP"
        db.commit()
        apply_ack_backfill(db)
        db.refresh(known)
        assert known.ack_override == "KEEP"
