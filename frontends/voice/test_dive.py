# -*- coding: utf-8 -*-
from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

import dive
from PIL import Image


class DiveTest(unittest.TestCase):
    def test_activity_groups_steps_and_tracks_completion(self):
        activity = dive.Activity()
        tool = dict(kind="terminal", name=dict(en="Terminal", ru="Терминал"), target="ls", purpose="Inspect")
        activity.update(dict(type="call_begin", call_id="a", tool=tool))
        activity.update(dict(type="step", call_id="a", tool=tool))
        activity.update(dict(type="action_result", call_id="a", ok=False))
        activity.update(dict(type="step", call_id="b", user_message="Done"))
        self.assertEqual(
            [(r.kind, r.text) for r in activity.rows], [("failed", "Inspect")]
        )

    def test_a_skill_call_reads_skill_name_and_target(self):
        tool = dict(
            kind="skill",
            name=dict(en="Open page", ru="Открытие страницы"),
            skill=dict(en="Browser", ru="Браузер"),
            target="x.org",
        )
        for ru, text in ((False, "Browser · Open page x.org"), (True, "Браузер · Открытие страницы x.org")):
            activity = dive.Activity(ru=ru)
            activity.update(dict(type="step", call_id="a", tool=tool))
            self.assertEqual([r.text for r in activity.rows], [text])

    def test_interleaved_reasoning_streams(self):
        activity = dive.Activity()
        activity.update(dict(type="reasoning_chunk", stream_id="a", text="old"))
        activity.update(dict(type="reasoning_chunk", stream_id="b", text="other"))
        activity.update(dict(type="reasoning_chunk", stream_id="a", text="new"))
        activity.update(
            dict(type="reasoning_chunk", stream_id="a", text=" text", append=True)
        )
        activity.update(
            dict(type="reasoning_commit", stream_id="a", duration_seconds=1.4)
        )
        self.assertEqual([row.text for row in activity.rows], ["new text", "other"])
        self.assertEqual(activity.rows[0].duration, 1.4)

    def test_tail_does_not_replay_finished_streams(self):
        activity = dive.Activity()
        activity.update(dict(type="reasoning_chunk", stream_id="a", text=" A\n \n B "))
        self.assertEqual(activity.tail(), "A\nB")
        activity.update(dict(type="reasoning_chunk", stream_id="b", text="C"))
        self.assertEqual(activity.tail(), "C")
        activity.update(dict(type="reasoning_commit", stream_id="b"))
        self.assertEqual(activity.tail(), "A\nB")
        activity.update(dict(type="reasoning_commit", stream_id="a"))
        self.assertEqual(activity.tail(), "")
        activity.update(dict(type="reasoning_commit", stream_id="a"))
        self.assertEqual(len(activity.rows), 2)

    def test_state_ignores_late_approval_and_cancelled_release(self):
        palette = object.__new__(dive.Palette)
        palette.app = Mock(
            generation=8, question=dict(kind="confirm", request_id="next")
        )
        palette.visible = True
        palette.event(dict(op="yes", generation=8, request="old"))
        palette.event(dict(op="yes", generation=7, request="next"))
        palette.app.respond.assert_not_called()
        palette.event(dict(op="yes", generation=8, request="next"))
        palette.app.respond.assert_called_once_with(True)
        palette.deferred, palette.ticket = Mock(), 4
        palette.event(dict(op="released", ticket=3))
        palette.app.guarded.assert_not_called()
        palette.event(dict(op="released", ticket=4))
        palette.event(dict(op="released", ticket=4))
        palette.app.guarded.assert_called_once()

    def test_answer_snapshots_and_deltas(self):
        panel = Mock(reply="old", activity=dive.Activity())
        for event in [dict(text="a"), dict(text="ab"), dict(text="c", append=True)]:
            dive.Dive.on_reply(
                panel, "stream_chunk", dict(type="stream_chunk", **event)
            )
        self.assertEqual(panel.reply, "abc")
        dive.Dive.on_reply(panel, "stream_commit", dict(type="stream_commit", text=""))
        panel.palette.set_status.assert_called_with("")

    def test_commands(self):
        self.assertEqual(dive.parse("Приблизь три два!"), ("zoom", [3, 2]))
        self.assertEqual(dive.parse("click Save As."), ("label", "save as"))
        self.assertEqual(dive.parse("Введи Привет!"), ("type", "Привет!"))
        for invalid in ("confirm", "нажми; rm something", "type a\nb", "10"):
            if invalid.startswith("нажми"):
                self.assertEqual(dive.parse(invalid)[0], "label")
            else:
                with self.assertRaises(ValueError):
                    dive.parse(invalid)

    def test_grid(self):
        box = dive.Box(40, 60, 100, 101)
        cells = [box.cell(i) for i in range(1, 10)]
        self.assertEqual(sum(c.w * c.h for c in cells), 10100)
        self.assertEqual(cells[-1].center(), (123, 144))

    def test_unique_phrase(self):
        header = "level\tblock_num\tpar_num\tline_num\tleft\ttop\twidth\theight\ttext\n"
        line = (
            "5\t1\t1\t1\t10\t30\t20\t10\tСохранить\n5\t1\t1\t1\t40\t30\t10\t10\tкак\n"
        )
        self.assertEqual(dive.locate(header + line, "сохранить как"), (30, 35))
        for data in (header, header + line + line):
            with self.assertRaises(ValueError):
                dive.locate(data, "сохранить")

    @patch("dive.x")
    def test_expiry(self, x):
        with self.assertRaises(ValueError):
            dive.Dive.apply(Mock(), "key", "Tab", -1)
        x.assert_not_called()

    @patch("dive.x")
    def test_moved(self, x):
        with self.assertRaises(ValueError):
            dive.Dive.apply(Mock(), "type", "hello", float("inf"))
        x.assert_not_called()

    def test_changed_preview(self):
        panel = Mock(region=dive.Box(0, 0, 50, 50), frame=Image.new("RGB", (50, 50)))
        panel.pointer.patch.return_value = bytes([255]) * 33 * 33 * 3
        with self.assertRaises(ValueError):
            dive.Dive.verify_click(panel, (25, 25))
        panel.refresh.assert_called_once()

    def test_speech_only_previews(self):
        panel = Mock(window="123", busy=False, question=None)
        dive.Dive.command(panel, "введи Привет")
        panel.stage.assert_called_once_with("type", "Привет")
        panel.execute.assert_not_called()

    def test_glide_stays_inside_and_lands_exactly(self):
        panel = Mock(frame_ms=8, bounds=dive.Box(10, 20, 500, 400), position=(13, 22))
        callbacks = []
        root = Mock()
        root.call_later.side_effect = lambda _, fn: callbacks.append(fn)
        with patch(
            "dive_pointer.monotonic", side_effect=[i / 240 for i in range(1000)]
        ):
            dive.Pointer.glide(panel, root, (509, 419), lambda: True)
            while callbacks:
                callbacks.pop()()
        points = [call.args[0] for call in panel.move.call_args_list]
        self.assertGreater(len(points), 10)
        self.assertTrue(all(10 <= x < 510 and 20 <= y < 420 for x, y in points))
        self.assertEqual(points[-1], (509, 419))

    def test_stopped_glide_cannot_move_again(self):
        panel = Mock(frame_ms=8, bounds=dive.Box(0, 0, 100, 100), position=(3, 3))
        root = Mock()
        valid = Mock(side_effect=[True, False])
        dive.Pointer.glide(panel, root, (95, 95), valid)
        root.call_later.call_args.args[1]()
        panel.move.assert_not_called()

    @patch("dive_live.subprocess.Popen")
    @patch("dive_live.threading.Thread")
    def test_vision_skips_unchanged_and_inflight_frames(self, thread, popen):
        live = dive.Live(Mock(), "ru")
        pointer = Mock()
        pointer.snapshot.return_value = Image.new("RGB", (256, 256))
        live.sample(pointer)
        live.next = 0
        live.sample(pointer)
        pointer.snapshot.assert_called_once()
        live.busy = False
        live.sample(pointer)
        thread.assert_called_once()
        live.next = 0
        pointer.snapshot.return_value = Image.new("RGB", (256, 256), "white")
        live.sample(pointer)
        self.assertEqual(thread.call_count, 2)

    def test_hidden_target_stops_before_capture(self):
        panel = Mock(next_check=0, core=None)
        panel.palette.workspace_changed.return_value = False
        panel.pointer.visible.return_value = False
        dive.Dive.watch(panel)
        panel.stop.assert_called_once()
        panel.live.sample.assert_not_called()

    def test_ordinary_text_goes_to_kvist_verbatim(self):
        for text in ("привет", "введи Привет", "открой Spotify", "click Save", "10"):
            panel = Mock(busy=False, question=None)
            dive.Dive.route(panel, text)
            panel.offer_goal.assert_called_once_with(text)
            panel.command.assert_not_called()
            panel.pin.assert_not_called()

    def test_no_implicit_approval_from_a_text_reply(self):
        panel = Mock(question={"kind": "confirm", "request_id": "a"})
        dive.Dive.answer_question(panel, "да")
        panel.guarded.assert_not_called()

    def test_a_new_target_needs_a_new_observation(self):
        panel = Mock(window="45", observed="42")
        dive.Dive.gui_request(
            panel,
            {"body": '{"tool":"interact","params":{"window":"45","action":"tab"}}'},
        )
        panel.stage.assert_not_called()
        panel.respond.assert_called_once()

    def test_decline_returns_null_to_the_tool(self):
        panel = Mock(question={"purpose": "dive", "kind": "text"})
        dive.Dive.deny(panel)
        panel.respond.assert_called_once_with(None)
        panel.execute.assert_not_called()

    def test_cursor_raster_is_a_bare_arrow_without_the_hotspot(self):
        import dive_cursor

        w, h, bgrx, rects = dive_cursor._raster()
        self.assertEqual((w, h), (24, 32))
        self.assertEqual(len(bgrx), 24 * 32 * 4)
        self.assertFalse(
            any(rx <= 6 < rx + rw and ry <= 6 < ry + rh for rx, ry, rw, rh in rects)
        )
        top = min(ry for _, ry, _, _ in rects)
        self.assertEqual(max(ry for _, ry, _, _ in rects) - top + 1, 22)

    def test_workspace_tracking_stays_active_in_busy_pill_mode(self):
        palette = object.__new__(dive.Palette)
        palette.app = Mock(pointer=None, busy=True)
        palette.visible = False
        palette.desktop = b"1"
        palette.revision = 0
        palette.schedule = Mock()
        palette.workspace = Mock(return_value=b"2")
        self.assertTrue(palette.workspace_changed())
        self.assertEqual(palette.revision, 1)

    def test_workspace_handles_empty_desktop_property(self):
        palette = object.__new__(dive.Palette)
        palette.desktop_atoms = (1, 2)
        palette.conn = Mock()
        palette.conn.screen.return_value.root.get_full_property.side_effect = [
            Mock(value=[]),
            Mock(value=b"1\0"),
        ]
        self.assertIsNone(dive.Palette.workspace(palette))

    def test_silence_tree_walks_deep_children_bfs(self):
        nodes = [Mock(id=i) for i in range(60)]
        for i in range(59):
            nodes[i].query_tree.return_value.children = [nodes[i + 1]]
        nodes[59].query_tree.return_value.children = []
        pointer = Mock(blank=Mock(id=99))
        visited = []
        pointer.silence_cursor.side_effect = lambda win: visited.append(win.id)
        dive.Pointer.silence_tree(pointer, nodes[0], limit=64)
        self.assertEqual(visited, list(range(60)))

    def test_sprite_bind_scopes_window_to_client_bounds(self):
        import dive_cursor

        sprite = object.__new__(dive_cursor.Sprite)
        sprite.win = Mock()
        sprite.pos = None
        sprite.origin = (0, 0)
        sprite.size = (1, 1)
        sprite.w, sprite.h = 72, 48
        sprite.conn = Mock()
        sprite.bind(dive.Box(100, 200, 800, 600))
        sprite.win.configure.assert_called_once_with(
            x=94, y=194, width=872, height=648
        )
        self.assertEqual(sprite.origin, (94, 194))
        self.assertEqual(sprite.size, (872, 648))
