# -*- coding: utf-8 -*-
"""Keep both placements reserved until the migrated domain is identified."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0029"
down_revision = "0028"


def upgrade() -> None:
    op.add_column("machines", sa.Column("migration_ref", sa.String(200), nullable=False, server_default=""))
    op.add_column("machines", sa.Column("migration_uuid", sa.String(36), nullable=False, server_default=""))


def downgrade() -> None:
    if op.get_bind().execute(sa.text("SELECT 1 FROM machines WHERE migration_ref <> '' LIMIT 1")).first():
        raise RuntimeError("Resolve pending VM migrations before downgrade")
    op.drop_column("machines", "migration_uuid")
    op.drop_column("machines", "migration_ref")
