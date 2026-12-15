"""Store the vendor send on the order-board link

Revision ID: c2d3e4f5a6b7
Revises: a9b0c1d2e3f4
Create Date: 2026-12-15 21:30:00.000000

Sent is an email to the vendor. These columns keep who it went to and
the Outlook link.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c2d3e4f5a6b7"
down_revision: Union[str, None] = "a9b0c1d2e3f4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("order_board_po_links", sa.Column("sent_to", sa.Text(), nullable=True))
    op.add_column("order_board_po_links", sa.Column("sent_message_link", sa.Text(), nullable=True))
    op.add_column("order_board_po_links", sa.Column("sent_source", sa.String(length=32), nullable=True))


def downgrade() -> None:
    op.drop_column("order_board_po_links", "sent_source")
    op.drop_column("order_board_po_links", "sent_message_link")
    op.drop_column("order_board_po_links", "sent_to")
