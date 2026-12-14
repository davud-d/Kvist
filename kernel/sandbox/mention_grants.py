# -*- coding: utf-8 -*-
"""Paths outside the workspace that the person named with ``@file:``: read, change and run.

Only the person's own message adds one, so the model can never widen its own reach.
Grants live for the session they were typed in and are shared with its helpers.
"""
from __future__ import annotations

from pathlib import Path

from kernel.sandbox.outside_paths import covered, grant_problem, kvist_config_dir
from kernel.sandbox.secret_paths import is_secret_path

_PROTECTED_PARTS = frozenset({".kvist"})


class MentionGrants:
    __slots__ = ("_sessions",)

    def __init__(self) -> None:
        self._sessions: dict[str, set[Path]] = {}

    def paths(self, session: str) -> frozenset[Path]:
        return frozenset(path for path in self._sessions.get(session, ()) if path.exists())

    def add(self, session: str, path: Path) -> str:
        """Grant the resolved ``path``; return why it cannot be granted, or ""."""
        if is_secret_path(path) or any(part.casefold() in _PROTECTED_PARTS for part in path.parts):
            return "it is protected"
        problem = grant_problem(path, kvist_config_dir())
        if problem:
            # The shell hint about "home" means nothing to the person.
            return problem.split(";")[0]
        self._sessions.setdefault(session, set()).add(path)
        return ""

    def covers(self, session: str, path: Path) -> bool:
        return covered(path, self.paths(session))
