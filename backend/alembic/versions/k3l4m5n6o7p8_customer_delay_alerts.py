"""Customer delay-alert review queue

Revision ID: k3l4m5n6o7p8
Revises: j2k3l4m5n6o7
Create Date: 2026-12-27 22:30:00.000000

Stores pending delay-alert drafts for Upwardor orders that have not
shipped within 35 days. Drafts stay pending until a staff click.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "k3l4m5n6o7p8"
down_revision: Union[str, None] = "j2k3l4m5n6o7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    if "customer_delay_alerts" in _tables():
        return
    op.create_table(
        "customer_delay_alerts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("so_number", sa.String(length=40), nullable=False),
        sa.Column("customer_name", sa.String(length=255), nullable=True),
        sa.Column("customer_number", sa.String(length=40), nullable=True),
        sa.Column("customer_email", sa.String(length=255), nullable=True),
        sa.Column("po_number", sa.String(length=40), nullable=True),
        sa.Column("upwardor_ack", sa.String(length=80), nullable=True),
        sa.Column("clock_start", sa.Date(), nullable=True),
        sa.Column("days_waiting", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("days_past_threshold", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("board_status", sa.String(length=120), nullable=True),
        sa.Column("stage", sa.String(length=60), nullable=True),
        sa.Column("subject", sa.String(length=200), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
        sa.Column("snooze_until", sa.Date(), nullable=True),
        sa.Column("sent_at", sa.DateTime(), nullable=True),
        sa.Column("sent_by_user_id", sa.Integer(), nullable=True),
        sa.Column("last_error", sa.String(length=400), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("so_number", name="uq_customer_delay_alert_so"),
    )
    op.create_index("ix_customer_delay_alerts_id", "customer_delay_alerts", ["id"])
    op.create_index("ix_customer_delay_alerts_so_number", "customer_delay_alerts", ["so_number"])
    op.create_index("ix_customer_delay_alerts_customer_number", "customer_delay_alerts", ["customer_number"])
    op.create_index("ix_customer_delay_alerts_status", "customer_delay_alerts", ["status"])


def downgrade() -> None:
    if "customer_delay_alerts" not in _tables():
        return
    op.drop_index("ix_customer_delay_alerts_status", table_name="customer_delay_alerts")
    op.drop_index("ix_customer_delay_alerts_customer_number", table_name="customer_delay_alerts")
    op.drop_index("ix_customer_delay_alerts_so_number", table_name="customer_delay_alerts")
    op.drop_index("ix_customer_delay_alerts_id", table_name="customer_delay_alerts")
    op.drop_table("customer_delay_alerts")
