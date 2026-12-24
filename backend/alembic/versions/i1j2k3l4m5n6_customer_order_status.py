"""Customer order status, timeline events, and portal customer numbers

Revision ID: i1j2k3l4m5n6
Revises: h6i7j8k9l0m1
Create Date: 2026-12-24 18:30:00.000000

Adds the live customer-facing order stage tables, vendor-ready evidence
on purchase-order links, and bc_customers.customer_number so portal
users keyed by BC GUID can join to the order board.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "i1j2k3l4m5n6"
down_revision: Union[str, None] = "h6i7j8k9l0m1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def _columns(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if table not in inspector.get_table_names():
        return set()
    return {col["name"] for col in inspector.get_columns(table)}


def upgrade() -> None:
    tables = _tables()
    if "bc_customers" in tables and "customer_number" not in _columns("bc_customers"):
        op.add_column(
            "bc_customers",
            sa.Column("customer_number", sa.String(length=40), nullable=True),
        )
        op.create_index(
            "ix_bc_customers_customer_number",
            "bc_customers",
            ["customer_number"],
        )

    if "order_board_po_links" in tables:
        cols = _columns("order_board_po_links")
        if "vendor_ready_on" not in cols:
            op.add_column(
                "order_board_po_links",
                sa.Column("vendor_ready_on", sa.Date(), nullable=True),
            )
        if "ack_message_id" not in cols:
            op.add_column(
                "order_board_po_links",
                sa.Column("ack_message_id", sa.String(length=220), nullable=True),
            )

    if "customer_order_status" not in tables:
        op.create_table(
            "customer_order_status",
            sa.Column("so_number", sa.String(length=40), nullable=False),
            sa.Column("bc_customer_id", sa.String(length=100), nullable=True),
            sa.Column("customer_number", sa.String(length=40), nullable=True),
            sa.Column("flow", sa.String(length=20), nullable=False, server_default="supplier"),
            sa.Column("stage", sa.String(length=60), nullable=False, server_default="pending"),
            sa.Column("stage_at", sa.DateTime(), nullable=True),
            sa.Column("eta", sa.Date(), nullable=True),
            sa.Column("detail", sa.JSON(), nullable=True),
            sa.Column("delay_flagged", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("delay_reason", sa.String(length=240), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.PrimaryKeyConstraint("so_number"),
        )
        op.create_index(
            "ix_customer_order_status_bc_customer_id",
            "customer_order_status",
            ["bc_customer_id"],
        )
        op.create_index(
            "ix_customer_order_status_customer_number",
            "customer_order_status",
            ["customer_number"],
        )

    if "customer_order_events" not in tables:
        op.create_table(
            "customer_order_events",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("so_number", sa.String(length=40), nullable=False),
            sa.Column("stage", sa.String(length=60), nullable=False),
            sa.Column("occurred_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("source", sa.String(length=40), nullable=True),
            sa.Column("evidence", sa.JSON(), nullable=True),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("so_number", "stage", name="uq_customer_order_event_stage"),
        )
        op.create_index(
            "ix_customer_order_events_so_number",
            "customer_order_events",
            ["so_number"],
        )

    bind = op.get_bind()
    if bind.dialect.name == "postgresql" and "bc_customers" in _tables() and "customer_number" in _columns("bc_customers"):
        op.execute(
            sa.text(
                """
                UPDATE bc_customers
                SET customer_number = customer_metadata->>'number'
                WHERE customer_number IS NULL
                  AND customer_metadata IS NOT NULL
                  AND COALESCE(customer_metadata->>'number', '') <> ''
                """
            )
        )


def downgrade() -> None:
    tables = _tables()
    if "customer_order_events" in tables:
        op.drop_index("ix_customer_order_events_so_number", table_name="customer_order_events")
        op.drop_table("customer_order_events")
    if "customer_order_status" in tables:
        op.drop_index("ix_customer_order_status_customer_number", table_name="customer_order_status")
        op.drop_index("ix_customer_order_status_bc_customer_id", table_name="customer_order_status")
        op.drop_table("customer_order_status")
    if "order_board_po_links" in tables:
        cols = _columns("order_board_po_links")
        if "ack_message_id" in cols:
            op.drop_column("order_board_po_links", "ack_message_id")
        if "vendor_ready_on" in cols:
            op.drop_column("order_board_po_links", "vendor_ready_on")
    if "bc_customers" in tables and "customer_number" in _columns("bc_customers"):
        op.drop_index("ix_bc_customers_customer_number", table_name="bc_customers")
        op.drop_column("bc_customers", "customer_number")
