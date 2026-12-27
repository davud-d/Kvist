# -*- coding: utf-8 -*-
"""A chat with Kvist in Telegram (telegram_chat.py), and the person's word on memory

Revision ID: 0037
Revises: 0036
Create Date: 2026-12-28 00:00:01.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("users") as batch:
        batch.add_column(sa.Column("telegram_chat_id", sa.BigInteger(), nullable=True))
        batch.add_column(sa.Column("telegram_task_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("telegram_update", sa.BigInteger(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("memory", sa.String(3), nullable=False, server_default=""))
        batch.create_index("ix_users_telegram_chat_id", ["telegram_chat_id"], unique=True)
    with op.batch_alter_table("tasks") as batch:
        batch.add_column(sa.Column("telegram", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table(
        "telegram_links",
        sa.Column("code_hash", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "telegram_notes",
        sa.Column("chat_id", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("message_id", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("task_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("telegram_notes")
    op.drop_table("telegram_links")
    with op.batch_alter_table("tasks") as batch:
        batch.drop_column("telegram")
    with op.batch_alter_table("users") as batch:
        batch.drop_index("ix_users_telegram_chat_id")
        for name in ("telegram_chat_id", "telegram_task_id", "telegram_update", "memory"):
            batch.drop_column(name)
