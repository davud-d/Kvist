# -*- coding: utf-8 -*-
"""Room for the "persistent" effort level: ten characters, the column held eight

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-25 04:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None


def _resize(old: int, new: int) -> None:
    # SQLite does not enforce a string's length, and changing one there means copying the whole table.
    if op.get_bind().dialect.name == "sqlite":
        return
    op.alter_column("users", "effort", existing_type=sa.String(old), type_=sa.String(new),
                    existing_nullable=False, existing_server_default="")


def upgrade() -> None:
    _resize(8, 16)


def downgrade() -> None:
    op.execute("UPDATE users SET effort = 'max' WHERE effort = 'persistent'")
    _resize(16, 8)
