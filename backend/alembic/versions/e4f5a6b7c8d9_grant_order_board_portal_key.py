"""Grant the portal service key order-board read and edit

Revision ID: e4f5a6b7c8d9
Revises: a9b0c1d2e3f4
Create Date: 2026-12-16 18:10:00.000000

The key stored as OPENDC_PORTAL_SERVICE_KEY is the active automation
key. This adds order_board:read and order_board:edit to that key.
A key that does not already have the automation preset is unchanged.
New automation keys still omit these scopes.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from app.services.staff_service_keys_service import grant_order_board_scopes

revision: str = "e4f5a6b7c8d9"
down_revision: Union[str, None] = "a9b0c1d2e3f4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_REMOVE = ("order_board:read", "order_board:edit")


def _load(raw):
    if raw is None:
        return []
    if isinstance(raw, str):
        import json
        return json.loads(raw)
    return list(raw)


def upgrade() -> None:
    conn = op.get_bind()
    # Customer-profile migration tests stamp an older revision on a database
    # that never created staff service keys, then upgrade to head.
    if not sa.inspect(conn).has_table("staff_service_keys"):
        return
    rows = conn.execute(sa.text("SELECT id, scopes, status FROM staff_service_keys")).fetchall()
    stmt = sa.text("UPDATE staff_service_keys SET scopes = :scopes WHERE id = :id").bindparams(
        sa.bindparam("scopes", type_=sa.JSON()),
    )
    for row in rows:
        if row.status != "active":
            continue
        granted = grant_order_board_scopes(_load(row.scopes))
        if granted is None:
            continue
        conn.execute(stmt, {"scopes": granted, "id": row.id})


def downgrade() -> None:
    conn = op.get_bind()
    if not sa.inspect(conn).has_table("staff_service_keys"):
        return
    rows = conn.execute(sa.text("SELECT id, scopes FROM staff_service_keys")).fetchall()
    stmt = sa.text("UPDATE staff_service_keys SET scopes = :scopes WHERE id = :id").bindparams(
        sa.bindparam("scopes", type_=sa.JSON()),
    )
    for row in rows:
        scopes = _load(row.scopes)
        trimmed = [name for name in scopes if name not in _REMOVE]
        if trimmed == scopes:
            continue
        conn.execute(stmt, {"scopes": trimmed, "id": row.id})
