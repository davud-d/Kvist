# -*- coding: utf-8 -*-
"""Google identity, preview and per-session delivery."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0026"
down_revision = "0025"


def upgrade() -> None:
    op.create_table(
        "telegram_pairs",
        sa.Column("connection", sa.String(255), primary_key=True),
        sa.Column("code_hash", sa.String(64), unique=True, nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
    )
    with op.batch_alter_table("users") as batch:
        for name in ("google_sub", "telegram_connection"):
            batch.add_column(sa.Column(name, sa.String(255)))
            batch.create_unique_constraint("uq_users_" + name, [name])
        batch.add_column(sa.Column("preview_hash", sa.String(64)))
        batch.create_index("ix_users_preview_hash", ["preview_hash"])
        batch.add_column(sa.Column("preview_at", sa.DateTime()))
        batch.add_column(sa.Column("gmail_address", sa.String(320), nullable=False, server_default=""))
        for name in ("gmail_token_enc", "telegram_chats"):
            batch.add_column(sa.Column(name, sa.Text(), nullable=False, server_default=""))
    op.add_column("tasks", sa.Column("delivery", sa.Text(), nullable=False, server_default=""))
    op.add_column("tasks", sa.Column("delivery_status", sa.String(20), nullable=False, server_default=""))


def downgrade() -> None:
    op.drop_table("telegram_pairs")
    with op.batch_alter_table("users") as batch:
        for name in ("google_sub", "telegram_connection"):
            batch.drop_constraint("uq_users_" + name, type_="unique")
            batch.drop_column(name)
        batch.drop_index("ix_users_preview_hash")
        for name in ("preview_hash", "preview_at", "gmail_address", "gmail_token_enc", "telegram_chats"):
            batch.drop_column(name)
    op.drop_column("tasks", "delivery")
    op.drop_column("tasks", "delivery_status")
