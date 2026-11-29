# -*- coding: utf-8 -*-
"""Owners pinned to their account: the ADMIN_GITHUB_LOGINS name an account holds, kept through a GitHub rename

Revision ID: 0021
Revises: 0020
Create Date: 2026-11-29 06:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("users") as batch:
        batch.add_column(sa.Column("owner_login", sa.String(100), nullable=True))
        batch.create_unique_constraint("uq_users_owner_login", ["owner_login"])


def downgrade() -> None:
    with op.batch_alter_table("users") as batch:
        batch.drop_constraint("uq_users_owner_login", type_="unique")
        batch.drop_column("owner_login")
