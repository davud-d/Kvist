# -*- coding: utf-8 -*-
"""Errands: what Kvist does on a schedule, the machine woken for it (errands.py)

Revision ID: 0036
Revises: 0035
Create Date: 2026-12-28 00:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("tasks") as batch:
        batch.add_column(sa.Column("errand", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table(
        "errands",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=True),
        sa.Column("task_id", sa.Integer(), nullable=True),
        sa.Column("instruction", sa.Text(), nullable=False),
        sa.Column("repeat", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("next_run", sa.DateTime(), nullable=True),
        sa.Column("due_at", sa.DateTime(), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("paused", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("runs", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failures", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_run", sa.DateTime(), nullable=True),
        sa.Column("last_status", sa.String(20), nullable=False, server_default=""),
        sa.Column("last_reason", sa.String(60), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_errands_user_id", "errands", ["user_id"])
    op.create_index("ix_errands_task_id", "errands", ["task_id"])
    op.create_index("ix_errands_next_run", "errands", ["next_run"])


def downgrade() -> None:
    op.drop_table("errands")
    with op.batch_alter_table("tasks") as batch:
        batch.drop_column("errand")
