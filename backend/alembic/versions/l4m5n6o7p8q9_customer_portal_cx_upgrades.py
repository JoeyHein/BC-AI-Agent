"""Customer portal CX: install hand-off queue

Revision ID: l4m5n6o7p8q9
Revises: k3l4m5n6o7p8
Create Date: 2026-12-27 23:00:00.000000

Stores optional Elevated Doors install hand-off requests from the
customer portal. Rows are internal; creating one never sends email.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "l4m5n6o7p8q9"
down_revision: Union[str, None] = "k3l4m5n6o7p8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    if "install_handoffs" in _tables():
        return
    op.create_table(
        "install_handoffs",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("customer_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("bc_customer_id", sa.String(length=100), nullable=True),
        sa.Column("source_type", sa.String(length=20), nullable=False),
        sa.Column("source_id", sa.String(length=100), nullable=False),
        sa.Column("source_number", sa.String(length=50), nullable=True),
        sa.Column("site_address", sa.Text(), nullable=True),
        sa.Column("contact_name", sa.String(length=255), nullable=True),
        sa.Column("contact_phone", sa.String(length=50), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="new"),
        sa.Column("internal_notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_install_handoffs_customer_id", "install_handoffs", ["customer_id"])
    op.create_index("ix_install_handoffs_bc_customer_id", "install_handoffs", ["bc_customer_id"])
    op.create_index("ix_install_handoffs_source_type", "install_handoffs", ["source_type"])
    op.create_index("ix_install_handoffs_source_id", "install_handoffs", ["source_id"])
    op.create_index("ix_install_handoffs_status", "install_handoffs", ["status"])


def downgrade() -> None:
    if "install_handoffs" not in _tables():
        return
    op.drop_index("ix_install_handoffs_status", table_name="install_handoffs")
    op.drop_index("ix_install_handoffs_source_id", table_name="install_handoffs")
    op.drop_index("ix_install_handoffs_source_type", table_name="install_handoffs")
    op.drop_index("ix_install_handoffs_bc_customer_id", table_name="install_handoffs")
    op.drop_index("ix_install_handoffs_customer_id", table_name="install_handoffs")
    op.drop_table("install_handoffs")
