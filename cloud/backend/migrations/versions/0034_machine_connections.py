# -*- coding: utf-8 -*-
"""Which sites (Yandex Eda, Wildberries) the person is signed in to on their machine, as its runner says

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-26 00:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("machines") as batch:
        batch.add_column(sa.Column("connections", sa.JSON(), nullable=False, server_default="[]"))


def downgrade() -> None:
    with op.batch_alter_table("machines") as batch:
        batch.drop_column("connections")
