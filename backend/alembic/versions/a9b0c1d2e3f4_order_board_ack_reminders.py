"""Order board acknowledgement reminders and vendor mail

Revision ID: a9b0c1d2e3f4
Revises: f8a9b0c1d2e3
Create Date: 2026-12-15 20:55:00.000000

The portal stores every vendor email about a purchase order, the ack
number and date, and a reminder log. Sending stays off until
ACK_REMINDER_EMAILS_ENABLED is true.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a9b0c1d2e3f4"
down_revision: Union[str, None] = "f8a9b0c1d2e3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("order_board_po_links", sa.Column("ack_hold", sa.String(length=20), nullable=True))
    op.add_column(
        "order_board_po_links",
        sa.Column("tpl_stock", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("order_board_po_links", sa.Column("item_summary", sa.String(length=160), nullable=True))
    op.add_column("order_board_po_links", sa.Column("ack_source", sa.String(length=32), nullable=True))
    op.add_column("order_board_po_links", sa.Column("shipped_on", sa.Date(), nullable=True))
    op.add_column("order_board_po_links", sa.Column("comms_search_at", sa.DateTime(), nullable=True))
    op.create_table(
        "order_board_ack_reminders",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("po_number", sa.String(length=40), nullable=False),
        sa.Column("vendor_key", sa.String(length=40), nullable=True),
        sa.Column("vendor_name", sa.String(length=255), nullable=True),
        sa.Column("recipients", sa.Text(), nullable=True),
        sa.Column("subject", sa.String(length=200), nullable=True),
        sa.Column("sent_at", sa.DateTime(), nullable=False),
        sa.Column("dry_run", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_order_board_ack_reminders_po_number", "order_board_ack_reminders", ["po_number"])
    op.create_index("ix_order_board_ack_reminders_sent_at", "order_board_ack_reminders", ["sent_at"])
    op.create_table(
        "order_board_communications",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("po_number", sa.String(length=40), nullable=False),
        sa.Column("so_number", sa.String(length=40), nullable=False),
        sa.Column("direction", sa.String(length=12), nullable=False),
        sa.Column("occurred_at", sa.DateTime(), nullable=True),
        sa.Column("from_address", sa.String(length=255), nullable=True),
        sa.Column("to_addresses", sa.Text(), nullable=True),
        sa.Column("subject", sa.String(length=300), nullable=True),
        sa.Column("snippet", sa.Text(), nullable=True),
        sa.Column("message_id", sa.String(length=220), nullable=False),
        sa.Column("web_link", sa.Text(), nullable=True),
        sa.Column("attachment_names", sa.Text(), nullable=True),
        sa.Column("attachment_refs", sa.Text(), nullable=True),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("vendor_key", sa.String(length=40), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("message_id", "po_number", "so_number", name="uq_order_board_communication"),
    )
    op.create_index("ix_order_board_communications_po_number", "order_board_communications", ["po_number"])
    op.create_index("ix_order_board_communications_so_number", "order_board_communications", ["so_number"])
    op.create_index("ix_order_board_communications_occurred_at", "order_board_communications", ["occurred_at"])


def downgrade() -> None:
    op.drop_index("ix_order_board_communications_occurred_at", table_name="order_board_communications")
    op.drop_index("ix_order_board_communications_so_number", table_name="order_board_communications")
    op.drop_index("ix_order_board_communications_po_number", table_name="order_board_communications")
    op.drop_table("order_board_communications")
    op.drop_index("ix_order_board_ack_reminders_sent_at", table_name="order_board_ack_reminders")
    op.drop_index("ix_order_board_ack_reminders_po_number", table_name="order_board_ack_reminders")
    op.drop_table("order_board_ack_reminders")
    op.drop_column("order_board_po_links", "comms_search_at")
    op.drop_column("order_board_po_links", "shipped_on")
    op.drop_column("order_board_po_links", "ack_source")
    op.drop_column("order_board_po_links", "item_summary")
    op.drop_column("order_board_po_links", "tpl_stock")
    op.drop_column("order_board_po_links", "ack_hold")
