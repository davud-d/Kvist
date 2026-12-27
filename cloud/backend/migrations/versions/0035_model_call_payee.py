# -*- coding: utf-8 -*-
"""Whom the service paid for a built-in model's call: the vendor itself or OpenRouter

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-28 00:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("model_calls") as batch:
        batch.add_column(sa.Column("payee", sa.String(40), nullable=False, server_default=""))
    # Until now every call went to the vendor itself.
    op.execute("UPDATE model_calls SET payee = vendor")


def downgrade() -> None:
    with op.batch_alter_table("model_calls") as batch:
        batch.drop_column("payee")
