"""Supplier status mail, pending Business Central changes, freight clock.

Revision ID: h4i5j6k7l8m9
Revises: h3i4j5k6l7m8
Create Date: 2026-12-07

The mailbox poll still does not write to Business Central. Suggestions
land in supplier_bc_changes and stay pending until someone approves one.
"""

import sqlalchemy as sa
from alembic import op


revision = "h4i5j6k7l8m9"
down_revision = "h3i4j5k6l7m8"
branch_labels = None
depends_on = None


def _has_column(table: str, column: str) -> bool:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if table not in inspector.get_table_names():
        return False
    return column in {col["name"] for col in inspector.get_columns(table)}


def _add(table: str, column: sa.Column) -> None:
    if table not in sa.inspect(op.get_bind()).get_table_names():
        return
    if _has_column(table, column.name):
        return
    op.add_column(table, column)


def upgrade():
    _add("supplier_confirmations", sa.Column("mail_status", sa.String(40), nullable=True))
    _add("supplier_confirmations", sa.Column("source_web_link", sa.String(500), nullable=True))
    _add("supplier_confirmations", sa.Column("status_at", sa.DateTime(), nullable=True))

    _add("ops_tracked_pos", sa.Column("supplier_status", sa.String(40), nullable=True))
    _add("ops_tracked_pos", sa.Column("supplier_promised_date", sa.Date(), nullable=True))
    _add("ops_tracked_pos", sa.Column("source_email_url", sa.String(500), nullable=True))
    _add("ops_tracked_pos", sa.Column("supplier_status_at", sa.DateTime(), nullable=True))
    _add("ops_tracked_pos", sa.Column("freight_booked_at", sa.DateTime(), nullable=True))

    bind = op.get_bind()
    if "supplier_bc_changes" in sa.inspect(bind).get_table_names():
        return
    op.create_table(
        "supplier_bc_changes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("dedupe_key", sa.String(220), nullable=False),
        sa.Column("po_number", sa.String(40), nullable=False),
        sa.Column("field_name", sa.String(40), nullable=False),
        sa.Column("current_value", sa.String(80), nullable=True),
        sa.Column("proposed_value", sa.String(80), nullable=False),
        sa.Column("supplier_order_no", sa.String(60), nullable=True),
        sa.Column("source_email_id", sa.String(300), nullable=True),
        sa.Column("source_web_link", sa.String(500), nullable=True),
        sa.Column("subject", sa.String(300), nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("bc_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("approved_at", sa.DateTime(), nullable=True),
        sa.Column("approved_by_user_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["approved_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("dedupe_key", name="uq_supplier_bc_change_dedupe"),
    )
    op.create_index("ix_supplier_bc_changes_po_number", "supplier_bc_changes", ["po_number"])
    op.create_index("ix_supplier_bc_changes_status", "supplier_bc_changes", ["status"])


def downgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "supplier_bc_changes" in inspector.get_table_names():
        op.drop_table("supplier_bc_changes")
    for table, columns in (
        ("ops_tracked_pos", (
            "freight_booked_at", "supplier_status_at", "source_email_url",
            "supplier_promised_date", "supplier_status",
        )),
        ("supplier_confirmations", ("status_at", "source_web_link", "mail_status")),
    ):
        if table not in inspector.get_table_names():
            continue
        for column in columns:
            if _has_column(table, column):
                op.drop_column(table, column)
