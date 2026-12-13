# -*- coding: utf-8 -*-
"""Protect owner-chosen names during periodic title updates."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tasks", sa.Column("title_manual", sa.Boolean(), nullable=False, server_default=sa.false()))
    tasks = sa.table("tasks", sa.column("id"), sa.column("title"), sa.column("title_manual"))
    events = sa.table("task_events", sa.column("task_id"), sa.column("type"), sa.column("payload", sa.JSON))
    db = op.get_bind()
    # Legacy sessions accepted only the first generated title. Protect names with no matching event.
    db.execute(tasks.update().where(tasks.c.title != "").values(title_manual=True))
    titles = sa.select(events.c.task_id, events.c.payload).where(events.c.type == "session_title")
    for task_id, payload in db.execute(titles):
        title = payload.get("title")
        if isinstance(title, str) and title.strip():
            db.execute(tasks.update().where(tasks.c.id == task_id, tasks.c.title == " ".join(title.split())[:120].rstrip())
                       .values(title_manual=False))


def downgrade() -> None:
    op.drop_column("tasks", "title_manual")
