# -*- coding: utf-8 -*-
"""Restore generated session titles from the cloud event history."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    tasks = sa.table("tasks", sa.column("id"), sa.column("title"))
    events = sa.table("task_events", sa.column("task_id"), sa.column("type"),
                      sa.column("seq"), sa.column("payload", sa.JSON))
    titles = (
        sa.select(events.c.task_id, events.c.payload)
        .join(tasks, tasks.c.id == events.c.task_id)
        .where(tasks.c.title == "", events.c.type == "session_title")
        .order_by(events.c.task_id, events.c.seq)
    )
    db = op.get_bind()
    for task_id, payload in db.execute(titles):
        title = payload.get("title")
        if isinstance(title, str) and title.strip():
            db.execute(tasks.update().where(tasks.c.id == task_id, tasks.c.title == "")
                       .values(title=" ".join(title.split())[:120].rstrip()))


def downgrade() -> None:
    # Recovered titles are indistinguishable from names the owner has since chosen.
    pass
