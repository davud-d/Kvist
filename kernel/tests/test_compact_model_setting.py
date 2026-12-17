# -*- coding: utf-8 -*-
from __future__ import annotations

import json

from kernel.config.user_config import get_saved_compact_model, save_compact_model, save_title_model


def test_compact_model_round_trips_and_clears(tmp_path):
    path = tmp_path / "config.json"
    assert get_saved_compact_model(path) is None
    save_compact_model("  cheap-model ", path)
    assert get_saved_compact_model(path) == "cheap-model"
    save_title_model("titles", path)
    save_compact_model("", path)
    assert get_saved_compact_model(path) is None
    # Clearing it leaves the neighbouring keys alone.
    assert json.loads(path.read_text(encoding="utf-8"))["title_model"] == "titles"
