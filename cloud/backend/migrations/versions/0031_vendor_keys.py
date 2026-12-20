# -*- coding: utf-8 -*-
"""Model vendors' API keys pasted in the admin panel

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-21 12:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "vendor_keys",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("vendor", sa.String(40), nullable=False, unique=True),
        sa.Column("key_enc", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("updated_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("last_check_at", sa.DateTime(), nullable=True),
        sa.Column("last_check_ok", sa.Boolean(), nullable=True),
        sa.Column("last_check_message", sa.String(120), nullable=False, server_default=""),
    )


def downgrade() -> None:
    op.drop_table("vendor_keys")
