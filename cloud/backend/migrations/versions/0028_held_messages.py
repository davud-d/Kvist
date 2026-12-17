# -*- coding: utf-8 -*-
"""Messages written while the agent is still starting, kept until it can take them."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0028"
down_revision = "0027"


def upgrade() -> None:
    op.add_column("tasks", sa.Column("held_messages", sa.JSON(), nullable=False, server_default="[]"))


def downgrade() -> None:
    op.drop_column("tasks", "held_messages")
