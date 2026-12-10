# -*- coding: utf-8 -*-
"""Exports of chosen files: the files the agent made in a task, not its whole folder

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-10 23:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("exports") as batch:
        batch.add_column(sa.Column("paths", sa.Text(), nullable=False, server_default=""))


def downgrade() -> None:
    with op.batch_alter_table("exports") as batch:
        batch.drop_column("paths")
