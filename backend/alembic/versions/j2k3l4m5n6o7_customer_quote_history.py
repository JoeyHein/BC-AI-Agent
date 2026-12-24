"""Customer quote history mirror and reprice run log

Revision ID: j2k3l4m5n6o7
Revises: i1j2k3l4m5n6
Create Date: 2026-12-24 19:00:00.000000

Mirrors six months of Business Central sales quotes for the customer
portal, and records each live reprice that creates a new quote.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "j2k3l4m5n6o7"
down_revision: Union[str, None] = "i1j2k3l4m5n6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    tables = _tables()
    if "customer_quote_history" not in tables:
        op.create_table(
            "customer_quote_history",
            sa.Column("bc_quote_id", sa.String(length=100), nullable=False),
            sa.Column("number", sa.String(length=50), nullable=True),
            sa.Column("bc_customer_id", sa.String(length=100), nullable=True),
            sa.Column("customer_number", sa.String(length=40), nullable=True),
            sa.Column("document_date", sa.Date(), nullable=True),
            sa.Column("due_date", sa.Date(), nullable=True),
            sa.Column("status", sa.String(length=30), nullable=False, server_default="open"),
            sa.Column("total", sa.Numeric(12, 2), nullable=True),
            sa.Column("external_doc_no", sa.String(length=80), nullable=True),
            sa.Column("converted_so", sa.String(length=40), nullable=True),
            sa.Column("source", sa.String(length=20), nullable=False, server_default="staff"),
            sa.Column("lines_json", sa.JSON(), nullable=True),
            sa.Column("synced_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.PrimaryKeyConstraint("bc_quote_id"),
        )
        op.create_index("ix_customer_quote_history_number", "customer_quote_history", ["number"])
        op.create_index("ix_customer_quote_history_bc_customer_id", "customer_quote_history", ["bc_customer_id"])
        op.create_index("ix_customer_quote_history_customer_number", "customer_quote_history", ["customer_number"])

    if "quote_reprice_runs" not in tables:
        op.create_table(
            "quote_reprice_runs",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("bc_quote_id", sa.String(length=100), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=True),
            sa.Column("old_total", sa.Numeric(12, 2), nullable=True),
            sa.Column("new_total", sa.Numeric(12, 2), nullable=True),
            sa.Column("diff_json", sa.JSON(), nullable=True),
            sa.Column("accepted_quote_id", sa.String(length=100), nullable=True),
            sa.Column("accepted_quote_number", sa.String(length=50), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_quote_reprice_runs_bc_quote_id", "quote_reprice_runs", ["bc_quote_id"])
        op.create_index("ix_quote_reprice_runs_user_id", "quote_reprice_runs", ["user_id"])


def downgrade() -> None:
    tables = _tables()
    if "quote_reprice_runs" in tables:
        op.drop_index("ix_quote_reprice_runs_user_id", table_name="quote_reprice_runs")
        op.drop_index("ix_quote_reprice_runs_bc_quote_id", table_name="quote_reprice_runs")
        op.drop_table("quote_reprice_runs")
    if "customer_quote_history" in tables:
        op.drop_index("ix_customer_quote_history_customer_number", table_name="customer_quote_history")
        op.drop_index("ix_customer_quote_history_bc_customer_id", table_name="customer_quote_history")
        op.drop_index("ix_customer_quote_history_number", table_name="customer_quote_history")
        op.drop_table("customer_quote_history")
