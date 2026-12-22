"""Grant the portal service key Guardian inventory read and edit

Revision ID: h6i7j8k9l0m1
Revises: g5h6i7j8k9l0
Create Date: 2026-12-22 16:05:00.000000

The key stored as OPENDC_PORTAL_SERVICE_KEY is the active automation
key. This adds guardian_inventory:read and guardian_inventory:edit.
A key that does not already have the automation preset is unchanged.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from app.services.staff_service_keys_service import grant_guardian_inventory_scopes

revision: str = "h6i7j8k9l0m1"
down_revision: Union[str, None] = "g5h6i7j8k9l0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_REMOVE = ("guardian_inventory:read", "guardian_inventory:edit")


def _load(raw):
    if raw is None:
        return []
    if isinstance(raw, str):
        import json
        return json.loads(raw)
    return list(raw)


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "staff_service_keys" not in inspector.get_table_names():
        return
    rows = conn.execute(sa.text("SELECT id, scopes, status FROM staff_service_keys")).fetchall()
    stmt = sa.text("UPDATE staff_service_keys SET scopes = :scopes WHERE id = :id").bindparams(
        sa.bindparam("scopes", type_=sa.JSON()),
    )
    for row in rows:
        if row.status != "active":
            continue
        granted = grant_guardian_inventory_scopes(_load(row.scopes))
        if granted is None:
            continue
        conn.execute(stmt, {"scopes": granted, "id": row.id})


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "staff_service_keys" not in inspector.get_table_names():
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
