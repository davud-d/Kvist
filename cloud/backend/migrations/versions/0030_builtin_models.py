# -*- coding: utf-8 -*-
"""Built-in models: per-task model and cost, call log, reservations, personal API keys, region signals

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-21 09:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("users") as batch:
        batch.add_column(sa.Column("max_parallel_override", sa.Integer(), nullable=True))
    with op.batch_alter_table("tasks") as batch:
        batch.add_column(sa.Column("model_id", sa.String(60), nullable=False, server_default=""))
        batch.add_column(sa.Column("model_coef", sa.Integer(), nullable=False, server_default="1"))
        batch.add_column(sa.Column("llm_cost_micros", sa.BigInteger(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("llm_overage_seconds", sa.BigInteger(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("llm_frozen", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table(
        "model_calls",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("task_id", sa.Integer(), nullable=True),
        sa.Column("api_key_id", sa.Integer(), nullable=True),
        sa.Column("model_id", sa.String(60), nullable=False),
        sa.Column("vendor", sa.String(40), nullable=False),
        sa.Column("input_tokens", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("cache_read_tokens", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("cache_write_tokens", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("output_tokens", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("cost_micros", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("charged_seconds", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(20), nullable=False, server_default="ok"),
        sa.Column("prefix_hash", sa.String(16), nullable=False, server_default=""),
        sa.Column("client_ip", sa.String(45), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index("ix_model_calls_user_id", "model_calls", ["user_id"])
    op.create_index("ix_model_calls_task_id", "model_calls", ["task_id"])
    op.create_index("ix_model_calls_api_key_id", "model_calls", ["api_key_id"])
    op.create_index("ix_model_calls_created_at", "model_calls", ["created_at"])
    op.create_table(
        "llm_reservations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("task_id", sa.Integer(), nullable=True),
        sa.Column("api_key_id", sa.Integer(), nullable=True),
        sa.Column("seconds", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_llm_reservations_user_id", "llm_reservations", ["user_id"])
    op.create_table(
        "api_keys",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("name", sa.String(60), nullable=False, server_default=""),
        sa.Column("prefix", sa.String(12), nullable=False),
        sa.Column("key_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("frozen_until", sa.DateTime(), nullable=True),
        sa.Column("frozen_reason", sa.String(200), nullable=False, server_default=""),
    )
    op.create_index("ix_api_keys_user_id", "api_keys", ["user_id"])
    op.create_table(
        "region_signals",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("country", sa.String(2), nullable=False),
        sa.Column("source", sa.String(40), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_region_signals_user_id", "region_signals", ["user_id"])
    op.create_index("ix_region_signals_created_at", "region_signals", ["created_at"])


def downgrade() -> None:
    op.drop_table("region_signals")
    op.drop_table("api_keys")
    op.drop_table("llm_reservations")
    op.drop_table("model_calls")
    with op.batch_alter_table("tasks") as batch:
        for column in ("llm_frozen", "llm_overage_seconds", "llm_cost_micros", "model_coef", "model_id"):
            batch.drop_column(column)
    with op.batch_alter_table("users") as batch:
        batch.drop_column("max_parallel_override")
