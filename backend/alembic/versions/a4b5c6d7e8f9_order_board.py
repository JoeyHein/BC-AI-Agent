"""Order board stock marks and TV kiosk tokens

Revision ID: a4b5c6d7e8f9
Revises: h4i5j6k7l8m9
Create Date: 2026-12-15 18:30:00.000000

Stock marks live in the portal. Business Central is not written.
The five full-stock sales orders are the Excel board seed. A later
edit is not overwritten because this insert runs only in the migration;
the app also inserts a missing row and leaves an existing row alone.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a4b5c6d7e8f9"
down_revision: Union[str, None] = "h4i5j6k7l8m9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_SEED = (
    "SO-001375",
    "SO-001381",
    "SO-001407",
    "SO-001416",
    "SO-001424",
)


def upgrade() -> None:
    op.create_table(
        "order_board_overrides",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("so_number", sa.String(length=40), nullable=False),
        sa.Column("stock", sa.String(length=20), nullable=False, server_default="none"),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column("updated_by_user_id", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("so_number", name="uq_order_board_override_so"),
        sa.ForeignKeyConstraint(
            ["updated_by_user_id"], ["users.id"], ondelete="SET NULL"
        ),
        sa.CheckConstraint(
            "stock IN ('none', 'partial', 'full')",
            name="order_board_overrides_stock_chk",
        ),
    )
    op.create_index("ix_order_board_overrides_id", "order_board_overrides", ["id"])
    op.create_index("ix_order_board_overrides_so_number", "order_board_overrides", ["so_number"])

    op.create_table(
        "order_board_orders",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("so_number", sa.String(length=40), nullable=False),
        sa.Column("bc_id", sa.String(length=80), nullable=True),
        sa.Column("in_bc", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("order_date", sa.Date(), nullable=True),
        sa.Column("customer_name", sa.String(length=255), nullable=True),
        sa.Column("customer_number", sa.String(length=40), nullable=True),
        sa.Column("customer_po", sa.String(length=80), nullable=True),
        sa.Column("amount", sa.Float(), nullable=True),
        sa.Column("requested_date", sa.Date(), nullable=True),
        sa.Column("promised_date", sa.Date(), nullable=True),
        sa.Column("shipped_status", sa.String(length=40), nullable=False, server_default="Not shipped"),
        sa.Column("credit", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("work_description", sa.String(length=200), nullable=True),
        sa.Column("ack_override", sa.String(length=80), nullable=True),
        sa.Column("ack_on_override", sa.Date(), nullable=True),
        sa.Column("expected_override", sa.Date(), nullable=True),
        sa.Column("synced_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("so_number", name="uq_order_board_order_so"),
    )
    op.create_index("ix_order_board_orders_so_number", "order_board_orders", ["so_number"])
    op.create_index("ix_order_board_orders_in_bc", "order_board_orders", ["in_bc"])

    op.create_table(
        "order_board_po_links",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("so_number", sa.String(length=40), nullable=False),
        sa.Column("po_number", sa.String(length=40), nullable=False),
        sa.Column("vendor_name", sa.String(length=255), nullable=True),
        sa.Column("vendor_number", sa.String(length=40), nullable=True),
        sa.Column("origin", sa.String(length=20), nullable=False, server_default="sync"),
        sa.Column("ignored", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("po_status", sa.String(length=40), nullable=True),
        sa.Column("po_order_date", sa.Date(), nullable=True),
        sa.Column("po_sent", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("po_sent_on", sa.Date(), nullable=True),
        sa.Column("email_sent_at", sa.DateTime(), nullable=True),
        sa.Column("vendor_ack", sa.String(length=80), nullable=True),
        sa.Column("vendor_ack_on", sa.Date(), nullable=True),
        sa.Column("ack_override", sa.String(length=80), nullable=True),
        sa.Column("ack_on_override", sa.Date(), nullable=True),
        sa.Column("expected_on", sa.Date(), nullable=True),
        sa.Column("expected_source", sa.String(length=20), nullable=True),
        sa.Column("expected_override", sa.Date(), nullable=True),
        sa.Column("packing_slip", sa.String(length=120), nullable=True),
        sa.Column("packing_slip_in", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("received_status", sa.String(length=40), nullable=False, server_default="Not received"),
        sa.Column("upwardor", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("so_number", "po_number", name="uq_order_board_po_link"),
    )
    op.create_index("ix_order_board_po_links_so_number", "order_board_po_links", ["so_number"])
    op.create_index("ix_order_board_po_links_po_number", "order_board_po_links", ["po_number"])

    op.create_table(
        "order_board_sync_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="running"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("summary_json", sa.JSON(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "status IN ('running', 'success', 'failed')",
            name="order_board_sync_runs_status_chk",
        ),
    )
    op.create_index("ix_order_board_sync_runs_started_at", "order_board_sync_runs", ["started_at"])
    op.create_index("ix_order_board_sync_runs_status", "order_board_sync_runs", ["status"])

    overrides = sa.table(
        "order_board_overrides",
        sa.column("so_number", sa.String),
        sa.column("stock", sa.String),
        sa.column("note", sa.Text),
    )
    op.bulk_insert(
        overrides,
        [
            {"so_number": so, "stock": "full", "note": "Pulled from stock."}
            for so in _SEED
        ],
    )

    op.create_table(
        "order_board_kiosk_tokens",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("key_prefix", sa.String(length=12), nullable=False),
        sa.Column("key_hash", sa.String(length=64), nullable=False),
        sa.Column("scope", sa.String(length=40), nullable=False, server_default="order_board:read"),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="active"),
        sa.Column("created_by_user_id", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_by_user_id", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"], ["users.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["revoked_by_user_id"], ["users.id"], ondelete="SET NULL"
        ),
        sa.CheckConstraint(
            "status IN ('active', 'revoked')",
            name="order_board_kiosk_tokens_status_chk",
        ),
    )
    op.create_index("ix_order_board_kiosk_tokens_id", "order_board_kiosk_tokens", ["id"])
    op.create_index(
        "ix_order_board_kiosk_tokens_key_prefix", "order_board_kiosk_tokens", ["key_prefix"]
    )
    op.create_index("ix_order_board_kiosk_tokens_status", "order_board_kiosk_tokens", ["status"])


def downgrade() -> None:
    op.drop_index("ix_order_board_sync_runs_status", table_name="order_board_sync_runs")
    op.drop_index("ix_order_board_sync_runs_started_at", table_name="order_board_sync_runs")
    op.drop_table("order_board_sync_runs")
    op.drop_index("ix_order_board_po_links_po_number", table_name="order_board_po_links")
    op.drop_index("ix_order_board_po_links_so_number", table_name="order_board_po_links")
    op.drop_table("order_board_po_links")
    op.drop_index("ix_order_board_orders_in_bc", table_name="order_board_orders")
    op.drop_index("ix_order_board_orders_so_number", table_name="order_board_orders")
    op.drop_table("order_board_orders")
    op.drop_index("ix_order_board_kiosk_tokens_status", table_name="order_board_kiosk_tokens")
    op.drop_index("ix_order_board_kiosk_tokens_key_prefix", table_name="order_board_kiosk_tokens")
    op.drop_index("ix_order_board_kiosk_tokens_id", table_name="order_board_kiosk_tokens")
    op.drop_table("order_board_kiosk_tokens")
    op.drop_index("ix_order_board_overrides_so_number", table_name="order_board_overrides")
    op.drop_index("ix_order_board_overrides_id", table_name="order_board_overrides")
    op.drop_table("order_board_overrides")
