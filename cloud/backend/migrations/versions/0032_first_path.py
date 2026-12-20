# -*- coding: utf-8 -*-
"""The first path for non-programmers: default project, uploads, resume after payment, the person's estimates,
Remote machines' model keys

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-21 18:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("users") as batch:
        batch.add_column(sa.Column("builtin_default", sa.Boolean(), nullable=False, server_default=sa.true()))
    with op.batch_alter_table("projects") as batch:
        batch.add_column(sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()))
    with op.batch_alter_table("tasks") as batch:
        batch.add_column(sa.Column("paused_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("human_estimate", sa.String(8), nullable=False, server_default=""))
        batch.add_column(sa.Column("files_made", sa.Integer(), nullable=False, server_default="0"))
    with op.batch_alter_table("funnel_events") as batch:
        batch.add_column(sa.Column("detail", sa.String(40), nullable=False, server_default=""))
    with op.batch_alter_table("api_keys") as batch:
        batch.add_column(sa.Column("machine_id", sa.Integer(), nullable=True))
        batch.create_index("ix_api_keys_machine_id", ["machine_id"])
    op.create_table(
        "uploads",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("path", sa.String(500), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_uploads_user_id", "uploads", ["user_id"])
    op.create_index("ix_uploads_project_id", "uploads", ["project_id"])


def downgrade() -> None:
    op.drop_index("ix_uploads_project_id", table_name="uploads")
    op.drop_index("ix_uploads_user_id", table_name="uploads")
    op.drop_table("uploads")
    with op.batch_alter_table("api_keys") as batch:
        batch.drop_index("ix_api_keys_machine_id")
        batch.drop_column("machine_id")
    with op.batch_alter_table("funnel_events") as batch:
        batch.drop_column("detail")
    with op.batch_alter_table("tasks") as batch:
        batch.drop_column("files_made")
        batch.drop_column("human_estimate")
        batch.drop_column("paused_at")
    with op.batch_alter_table("projects") as batch:
        batch.drop_column("is_default")
    with op.batch_alter_table("users") as batch:
        batch.drop_column("builtin_default")
