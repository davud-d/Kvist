# -*- coding: utf-8 -*-
"""A call's label is what the person's card says, so a status line and a card never name one call two ways."""
from __future__ import annotations

from kernel.agent.call_labels import call_label, trim_purpose


def test_labels_are_the_cards_words_in_the_response_language():
    assert call_label("read_file", {"path": "src/x.py"}, "ru") == "Чтение файла src/x.py"
    assert call_label("search_code", {"query": "role", "path": "src/"}, "ru") == 'Поиск по файлам "role"'
    assert call_label("replace_in_file", {"path": "a.py", "old_text": "x", "new_text": "y"}, "en") == "Edit a.py"
    assert call_label("read_multiple_files", {"paths": ["a.py", "b.py"]}, "ru") == "Чтение файлов a.py, b.py"
    assert call_label("git_status", {}, "ru") == "Состояние Git"
    assert call_label("offer_best_of", {"reason": "Two designs fit.", "count": 3}, "en") == "Offer several attempts"


def test_a_skill_tool_is_labelled_with_its_skill():
    view = {"skill": {"en": "Browser", "ru": "Браузер"}, "name": {"en": "Open page", "ru": "Открытие страницы"},
            "target": "https://x.org"}
    label = call_label("skill_call", {"skill": "browser", "tool": "open_page"}, "ru", view=view)
    assert label == "Браузер · Открытие страницы https://x.org"


def test_the_models_closing_calls_keep_a_status_of_their_own():
    assert call_label("final_answer", {}, "ru") == "отвечает"
    assert call_label("refuse", {"reason": "x"}, "en") == "refuses"


def test_shell_label_is_the_model_purpose_or_the_command():
    assert call_label("run_shell", {"command": ["pytest", "-q"]}, "ru", purpose="гоняю тесты парсера") == "гоняю тесты парсера"
    assert call_label("run_shell", {"command": ["pytest", "-q"]}, "ru") == "Терминал pytest -q"


def test_purpose_is_cut_to_ten_words_not_refused():
    assert trim_purpose("one two three four five six seven eight nine ten eleven twelve") == (
        "one two three four five six seven eight nine ten"
    )
    assert trim_purpose(None) == ""
