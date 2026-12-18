# -*- coding: utf-8 -*-
from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

import dive


class DiveTest(unittest.TestCase):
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

    @patch("dive.geometry", return_value="moved")
    @patch("dive.x")
    def test_moved(self, x, geometry):
        with self.assertRaises(ValueError):
            dive.Dive.apply(Mock(), "type", "hello", float("inf"))
        self.assertEqual(x.call_count, 1)

    @patch("dive.capture")
    def test_changed_preview(self, capture):
        panel = Mock(
            region=dive.Box(0, 0, 50, 50), frame=dive.Image.new("RGB", (50, 50))
        )
        capture.return_value = dive.Image.new("RGB", (50, 50), "white")
        with self.assertRaises(ValueError):
            dive.Dive.verify_click(panel, (25, 25))
        panel.refresh.assert_called_once()

    def test_speech_only_previews(self):
        panel = Mock(window="123")
        dive.Dive.command(panel, "введи Привет")
        panel.stage.assert_called_once_with("type", "Привет")
        panel.execute.assert_not_called()
