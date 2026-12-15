"""Order board purchase-order match fields

Revision ID: f8a9b0c1d2e3
Revises: a4b5c6d7e8f9
Create Date: 2026-12-15 19:40:00.000000

Work Description is longer than 200 characters when several purchase
orders share one sales order. Sent Items search results and Excel
purchase-order notes are stored so a later sync does not drop them.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f8a9b0c1d2e3"
down_revision: Union[str, None] = "a4b5c6d7e8f9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Batch mode so the SQLite migration test can change the column type.
    with op.batch_alter_table("order_board_orders") as batch:
        batch.alter_column(
            "work_description",
            existing_type=sa.String(length=200),
            type_=sa.Text(),
            existing_nullable=True,
        )
    op.add_column(
        "order_board_po_links",
        sa.Column("sent_on_locked", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("order_board_po_links", sa.Column("sent_search_at", sa.DateTime(), nullable=True))
    op.add_column("order_board_po_links", sa.Column("note", sa.Text(), nullable=True))
    op.create_table(
        "order_board_po_notes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("po_number", sa.String(length=40), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("sent", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("sent_on", sa.Date(), nullable=True),
        sa.Column("ack", sa.String(length=120), nullable=True),
        sa.Column("colour", sa.String(length=20), nullable=True),
        sa.Column("status", sa.String(length=80), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_order_board_po_notes_id", "order_board_po_notes", ["id"])
    op.create_index("ix_order_board_po_notes_po_number", "order_board_po_notes", ["po_number"], unique=True)
    op.create_table(
        "order_board_ignored_pos",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("po_number", sa.String(length=40), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_order_board_ignored_pos_id", "order_board_ignored_pos", ["id"])
    op.create_index(
        "ix_order_board_ignored_pos_po_number",
        "order_board_ignored_pos",
        ["po_number"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("ix_order_board_ignored_pos_po_number", table_name="order_board_ignored_pos")
    op.drop_index("ix_order_board_ignored_pos_id", table_name="order_board_ignored_pos")
    op.drop_table("order_board_ignored_pos")
    op.drop_index("ix_order_board_po_notes_po_number", table_name="order_board_po_notes")
    op.drop_index("ix_order_board_po_notes_id", table_name="order_board_po_notes")
    op.drop_table("order_board_po_notes")
    op.drop_column("order_board_po_links", "note")
    op.drop_column("order_board_po_links", "sent_search_at")
    op.drop_column("order_board_po_links", "sent_on_locked")
    with op.batch_alter_table("order_board_orders") as batch:
        batch.alter_column(
            "work_description",
            existing_type=sa.Text(),
            type_=sa.String(length=200),
            existing_nullable=True,
        )
