# -*- coding: utf-8 -*-
"""Optional Gmail reading, and which chats have used it."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0027"
down_revision = "0026"


def upgrade() -> None:
    op.add_column("users", sa.Column("gmail_read", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("tasks", sa.Column("mail_read", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("tasks", "mail_read")
    op.drop_column("users", "gmail_read")
