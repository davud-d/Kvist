# -*- coding: utf-8 -*-
"""kvist-session --tool-view shows every event exactly as kernel/protocol/tool_view.py does."""
from __future__ import annotations

import json
import os
import subprocess

import pytest

from kernel.protocol.tool_view import present
from kernel.session.native import bundled_session_binary
from kernel.tests.test_tool_view import CASES

pytestmark = pytest.mark.skipif(
    os.name == "nt" or bundled_session_binary() is None, reason="kvist-session is not built"
)


def _native(events: list[dict]) -> list[dict]:
    lines = "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events)
    done = subprocess.run([str(bundled_session_binary()), "--tool-view"], input=lines, capture_output=True,
                          text=True, encoding="utf-8", timeout=30, check=True)
    return [json.loads(line) for line in done.stdout.splitlines()]


def test_both_twins_give_the_same_event_with_the_same_key_order() -> None:
    # An event the person never sees prints no line, so each case goes alone.
    for raw in CASES:
        expected = present(raw)
        native = _native([raw])
        assert native == ([] if expected is None else [expected]), raw
        # json.dumps keeps key order, so equal text means equal keys in equal order.
        assert [json.dumps(got, ensure_ascii=False) for got in native] == (
            [] if expected is None else [json.dumps(expected, ensure_ascii=False)]), raw


def test_a_line_that_is_not_an_event_passes_unchanged() -> None:
    done = subprocess.run([str(bundled_session_binary()), "--tool-view"], input="not json\n[1, 2]\n",
                          capture_output=True, text=True, timeout=30, check=True)
    assert done.stdout == "not json\n[1, 2]\n"
