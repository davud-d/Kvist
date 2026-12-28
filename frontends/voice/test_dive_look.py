# -*- coding: utf-8 -*-
"""The contract between the controller and the panel, and the cursor's one-bit mask."""

from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import Mock

import dive_cursor
from dive_palette import Palette

ASK = dict(id="7", title="Send?", body="Mail", yes="Send", no="No")


def palette():
    app = Mock(
        generation=1,
        question=None,
        pointer=None,
        busy=False,
        pending=None,
        requesting_live=False,
        draft=None,
        reply="",
        description="",
        live=None,
        window=None,
        mark=None,
    )
    app.activity.rows = []
    view = object.__new__(Palette)
    view.app, view.tr = app, lambda en, ru: en
    view.visible = view.grid = False
    view.mic = view.status_text = view.indicator = ""
    view.revision = view.reset = view.ticket = view.note_id = 0
    view.render = view.deferred = view.preview = view.sent = None
    view.told = dict(
        phase="off", level=0, heard="", hearing="", task="", note="", ask=None
    )
    return view


def sent(view):
    out = io.StringIO()
    with redirect_stdout(out):
        view.flush()
    return json.loads(out.getvalue()) if out.getvalue() else None


class LookTest(unittest.TestCase):
    def test_tell_changes_only_what_it_names(self):
        view = palette()
        view.tell(phase="listening", heard="Write", level=0.4)
        view.tell(hearing=" to Andrey")
        state = view.state()
        self.assertEqual(
            (state["phase"], state["heard"], state["hearing"], state["level"]),
            ("listening", "Write", " to Andrey", 0.4),
        )
        with self.assertRaises(TypeError):
            view.tell(title="x")

    def test_an_unchanged_state_is_not_sent_twice(self):
        view = palette()
        view.tell(phase="thinking")
        self.assertEqual(sent(view)["phase"], "thinking")
        view.tell(phase="thinking")
        self.assertIsNone(sent(view))
        view.tell(phase="acting")
        self.assertEqual(sent(view)["phase"], "acting")

    def test_every_new_note_is_shown_again(self):
        view = palette()
        view.tell(note="Done")
        first = sent(view)["note_id"]
        view.tell(note="Done")
        self.assertGreater(sent(view)["note_id"], first)
        view.tell(note="")
        self.assertEqual(sent(view)["note_id"], first + 1)

    def test_a_live_session_is_a_pill_even_when_hidden(self):
        view = palette()
        self.assertEqual(view.mode(), "hidden")
        view.live(True)
        self.assertEqual(view.mode(), "pill")
        view.live(False)
        self.assertEqual(view.mode(), "hidden")

    def test_a_live_session_can_be_written_to(self):
        view = palette()
        view.live(True)
        view.event(dict(op="open", generation=1, request=""))
        self.assertEqual(view.mode(), "entry")
        view.event(dict(op="submit", text="  open the mail ", generation=1, request=""))
        view.app.on_text.assert_called_once_with("open the mail")
        view.app.submit.assert_not_called()
        self.assertEqual(view.mode(), "pill")
        for leave in ("fold", "mic"):
            view.event(dict(op="open", generation=1, request=""))
            view.event(dict(op=leave, generation=1, request=""))
            self.assertEqual(view.mode(), "pill")
        view.app.on_text.assert_called_once()
        view.app.microphone.assert_not_called()

    def test_only_the_question_on_screen_can_be_answered(self):
        view = palette()
        view.live(True)
        view.event(dict(op="answer", id="7", yes=True))
        view.tell(ask=ASK)
        view.event(dict(op="answer", id="6", yes=True))
        view.app.on_answer.assert_not_called()
        view.event(dict(op="answer", id="7", yes=True))
        view.app.on_answer.assert_called_once_with("7", True)
        view.tell(ask=None)
        view.event(dict(op="answer", id="7", yes=True))
        view.app.on_answer.assert_called_once()

    def test_a_question_is_answered_once(self):
        view = palette()
        view.live(True)
        view.tell(ask=ASK)
        view.event(dict(op="answer", id="7", yes=True))
        view.tell(ask=ASK)
        view.event(dict(op="answer", id="7", yes=False))
        view.app.on_answer.assert_called_once_with("7", True)
        view.tell(ask=None)
        view.tell(ask=ASK)
        view.event(dict(op="answer", id="7", yes=False))
        view.app.on_answer.assert_called_with("7", False)

    def test_nothing_of_a_session_survives_it(self):
        view = palette()
        view.live(True)
        view.tell(phase="asking", note="Done", ask=ASK)
        view.live(False)
        view.live(True)
        state = view.state()
        self.assertEqual(
            (state["phase"], state["note"], state["ask"]), ("off", "", None)
        )

    def test_the_level_is_always_a_number_in_range(self):
        view = palette()
        for given, kept in ((float("nan"), 0.0), (-1, 0.0), (7, 1.0), (0.4, 0.4)):
            view.tell(level=given)
            self.assertEqual(view.state()["level"], kept)

    def test_the_cursor_mask_ends_on_the_solid_outline(self):
        art = dive_cursor.artwork()
        rects = dive_cursor._raster()[3]
        mask = {(x, y) for rx, y, rw, _ in rects for x in range(rx, rx + rw)}
        edge = [
            (x, y)
            for x, y in mask
            if any(
                near not in mask
                for near in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1))
            )
        ]
        self.assertGreater(len(edge), 40)
        self.assertEqual({art.getpixel(p)[:3] for p in edge}, {(0x0C, 0x1C, 0x24)})
        self.assertIn((0x43, 0xD3, 0xFF), {art.getpixel(p)[:3] for p in mask})


if __name__ == "__main__":
    unittest.main()
