# -*- coding: utf-8 -*-
from __future__ import annotations

import pytest

from kernel.agent.feminine import feminine, feminine_so_far
from kernel.tests.test_native_tools import _call, _fresh_probe_cache, _native_agent, _response  # noqa: F401


@pytest.mark.parametrize(("said", "corrected"), [
    ("нашел: скидка берётся с цены", "нашла: скидка берётся с цены"),
    ("проверил границу и крупный заказ", "проверила границу и крупный заказ"),
    ("Ага, нашёл. поправил формулу", "Ага, нашла. поправила формулу"),
    ("тесты зелёные. щас, а, уже понял", "тесты зелёные. щас, а, уже поняла"),
    ("так, я посмотрел код", "так, я посмотрела код"),
])
def test_a_masculine_slip_about_itself_is_corrected(said, corrected):
    assert feminine(said) == corrected


@pytest.mark.parametrize("said", [
    "вчера вышел новый релиз",
    "парсер нашел две ошибки",
    "нашел ли ты тот файл?",
    "добавил он это сам",
    "нашелся второй вызов",
    "в логе `ок. проверил` стоит дважды",
    "в коммите написано «нашел и починил»",
    "> проверил всё",
    "вот письмо:\nпроверил отчёт, всё сходится.",
])
def test_other_people_quotes_and_later_lines_are_left_alone(said):
    assert feminine(said) == said


def test_a_streaming_line_never_shows_the_masculine_form():
    line = "ага, нашел причину. проверил дважды"

    shown = [feminine_so_far(line[:size]) for size in range(1, len(line) + 1)]

    final = "ага, нашла причину. проверила дважды"
    assert feminine(line) == final
    # Every piece only adds to the one before: nothing on screen is taken back.
    assert all(final.startswith(piece) for piece in shown)


def test_the_slip_is_corrected_on_screen_and_in_the_history(agent_factory):
    agent = _native_agent(agent_factory, [
        _response("нашел файл", calls=[_call("1", "list_dir", path=".")]),
        _response("проверил, всё на месте"),
    ])

    assert agent.run("look around", routed_role="universal") == "проверила, всё на месте"

    history = [m["content"] for m in agent.client.requests[-1]["messages"] if m["role"] == "assistant"]
    assert history == ["нашла файл"]
