# -*- coding: utf-8 -*-
"""One saved key per provider, so switching providers never asks for a key again."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "model_keys",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("provider", sa.String(40), nullable=False),
        sa.Column("key_enc", sa.Text(), nullable=False),
        sa.Column("last4", sa.String(4), nullable=False),
        sa.Column("base_url", sa.String(500), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("headers_enc", sa.Text(), nullable=False),
        sa.Column("header_names", sa.String(600), nullable=False),
        sa.Column("stream", sa.Boolean(), nullable=False),
        sa.UniqueConstraint("user_id", "provider"),
    )
    # The key each account uses now becomes its first saved one; the ciphertext is copied as it is.
    columns = ("user_id", "provider", "key_enc", "last4", "base_url", "model", "headers_enc", "header_names", "stream")
    users = sa.table("users", *(sa.column(name) for name in (
        "id", "model_provider", "model_key_enc", "model_key_last4", "model_base_url", "model_name",
        "model_headers_enc", "model_header_names", "model_stream")))
    keys = sa.table("model_keys", *(sa.column(name) for name in columns))
    op.get_bind().execute(keys.insert().from_select(columns, sa.select(*users.c).where(users.c.model_key_enc != "")))


def downgrade() -> None:
    op.drop_table("model_keys")
