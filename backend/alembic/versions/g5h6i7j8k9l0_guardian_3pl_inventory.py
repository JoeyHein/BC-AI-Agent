"""Guardian 3PL inventory ledger, catalog, counts, and TV tokens

Revision ID: g5h6i7j8k9l0
Revises: e4f5a6b7c8d9
Create Date: 2026-12-22 16:00:00.000000

Guardian-owned consignment stock in Redcliff. Business Central is not
written. OD-owned stock stays in BC and is only displayed beside this ledger.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "g5h6i7j8k9l0"
down_revision: Union[str, None] = "e4f5a6b7c8d9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "guardian_skus",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("sku", sa.String(length=80), nullable=False),
        sa.Column("bc_item_number", sa.String(length=80), nullable=True),
        sa.Column("description", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("category", sa.String(length=40), nullable=False, server_default="Accessory"),
        sa.Column("unit_of_measure", sa.String(length=20), nullable=False, server_default="EA"),
        sa.Column("track_serials", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("reorder_threshold", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("archived", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("source", sa.String(length=20), nullable=False, server_default="manual"),
        sa.Column("staff_edited", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("last_bc_sync_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("sku", name="uq_guardian_sku"),
    )
    op.create_index("ix_guardian_skus_id", "guardian_skus", ["id"])
    op.create_index("ix_guardian_skus_sku", "guardian_skus", ["sku"])
    op.create_index("ix_guardian_skus_bc_item_number", "guardian_skus", ["bc_item_number"])
    op.create_index("ix_guardian_skus_active", "guardian_skus", ["active"])
    op.create_index("ix_guardian_skus_archived", "guardian_skus", ["archived"])

    op.create_table(
        "guardian_count_sessions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="open"),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("started_by", sa.String(length=255), nullable=True),
        sa.Column("started_by_user_id", sa.Integer(), nullable=True),
        sa.Column("posted_at", sa.DateTime(), nullable=True),
        sa.Column("posted_by", sa.String(length=255), nullable=True),
        sa.Column("posted_by_user_id", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["started_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["posted_by_user_id"], ["users.id"], ondelete="SET NULL"),
    )
    op.create_index("ix_guardian_count_sessions_id", "guardian_count_sessions", ["id"])
    op.create_index("ix_guardian_count_sessions_status", "guardian_count_sessions", ["status"])

    op.create_table(
        "guardian_ledger_entries",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("sku_id", sa.Integer(), nullable=False),
        sa.Column("movement_type", sa.String(length=40), nullable=False),
        sa.Column("quantity_delta", sa.Integer(), nullable=False),
        sa.Column("event_date", sa.Date(), nullable=False),
        sa.Column("guardian_so", sa.String(length=80), nullable=True),
        sa.Column("od_po", sa.String(length=80), nullable=True),
        sa.Column("container_ref", sa.String(length=80), nullable=True),
        sa.Column("tracking_or_bol", sa.String(length=120), nullable=True),
        sa.Column("customer_name", sa.String(length=255), nullable=True),
        sa.Column("serial_numbers", sa.JSON(), nullable=True),
        sa.Column("idempotency_key", sa.String(length=160), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("ownership_from", sa.String(length=20), nullable=False, server_default="guardian_3pl"),
        sa.Column("ownership_to", sa.String(length=20), nullable=False, server_default="guardian_3pl"),
        sa.Column("count_session_id", sa.Integer(), nullable=True),
        sa.Column("created_by", sa.String(length=255), nullable=True),
        sa.Column("created_by_user_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["sku_id"], ["guardian_skus.id"]),
        sa.ForeignKeyConstraint(["count_session_id"], ["guardian_count_sessions.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.UniqueConstraint("idempotency_key", name="uq_guardian_ledger_idempotency"),
        sa.CheckConstraint(
            "movement_type IN ('opening_count', 'container_receive', '3pl_ship_out', "
            "'od_purchase_from_3pl', 'return_to_stock', 'physical_count_adjustment', 'damage_writeoff')",
            name="guardian_ledger_movement_chk",
        ),
    )
    op.create_index("ix_guardian_ledger_entries_id", "guardian_ledger_entries", ["id"])
    op.create_index("ix_guardian_ledger_entries_sku_id", "guardian_ledger_entries", ["sku_id"])
    op.create_index("ix_guardian_ledger_entries_movement_type", "guardian_ledger_entries", ["movement_type"])
    op.create_index("ix_guardian_ledger_entries_event_date", "guardian_ledger_entries", ["event_date"])
    op.create_index("ix_guardian_ledger_entries_guardian_so", "guardian_ledger_entries", ["guardian_so"])
    op.create_index("ix_guardian_ledger_entries_od_po", "guardian_ledger_entries", ["od_po"])
    op.create_index("ix_guardian_ledger_entries_container_ref", "guardian_ledger_entries", ["container_ref"])
    op.create_index("ix_guardian_ledger_entries_created_at", "guardian_ledger_entries", ["created_at"])
    op.create_index("ix_guardian_ledger_sku_event", "guardian_ledger_entries", ["sku_id", "event_date"])

    op.create_table(
        "guardian_count_lines",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("session_id", sa.Integer(), nullable=False),
        sa.Column("sku_id", sa.Integer(), nullable=False),
        sa.Column("counted_qty", sa.Integer(), nullable=False),
        sa.Column("ledger_qty_at_save", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["session_id"], ["guardian_count_sessions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["sku_id"], ["guardian_skus.id"]),
        sa.UniqueConstraint("session_id", "sku_id", name="uq_guardian_count_line"),
    )
    op.create_index("ix_guardian_count_lines_id", "guardian_count_lines", ["id"])
    op.create_index("ix_guardian_count_lines_session_id", "guardian_count_lines", ["session_id"])
    op.create_index("ix_guardian_count_lines_sku_id", "guardian_count_lines", ["sku_id"])

    op.create_table(
        "guardian_kiosk_tokens",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("key_prefix", sa.String(length=12), nullable=False),
        sa.Column("key_hash", sa.String(length=64), nullable=False),
        sa.Column("scope", sa.String(length=40), nullable=False, server_default="guardian_inventory:read"),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="active"),
        sa.Column("created_by_user_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_by_user_id", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["revoked_by_user_id"], ["users.id"], ondelete="SET NULL"),
    )
    op.create_index("ix_guardian_kiosk_tokens_id", "guardian_kiosk_tokens", ["id"])
    op.create_index("ix_guardian_kiosk_tokens_key_prefix", "guardian_kiosk_tokens", ["key_prefix"])
    op.create_index("ix_guardian_kiosk_tokens_status", "guardian_kiosk_tokens", ["status"])


def downgrade() -> None:
    op.drop_table("guardian_kiosk_tokens")
    op.drop_table("guardian_count_lines")
    op.drop_table("guardian_ledger_entries")
    op.drop_table("guardian_count_sessions")
    op.drop_table("guardian_skus")
