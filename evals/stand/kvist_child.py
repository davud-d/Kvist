# -*- coding: utf-8 -*-
"""The Kvist core as one case's agent: stdio-multi on stdin/stdout, run logs kept in the workspace.

usage: kvist_child.py WORKSPACE   (started by run.py)
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from kernel.main import build_agent  # noqa: E402
from kernel.protocol.event_stdio import launch_multi  # noqa: E402


def build_agent_with_logs(executor, **kwargs):
    kwargs["persist_logs"] = True
    return build_agent(executor, **kwargs)


if __name__ == "__main__":
    launch_multi(sys.argv[1], build_agent_with_logs, approval_mode="ask")
