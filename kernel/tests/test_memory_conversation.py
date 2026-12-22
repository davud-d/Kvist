# -*- coding: utf-8 -*-
"""How the person works stays true in a conversation that is cut, stopped, resumed or corrected on the way."""
from __future__ import annotations

import pytest

from kernel.agent import agent_runtime, compaction_run
from kernel.agent.agent_model import context_token_limit
from kernel.agent.compaction import CompactionFailed
from kernel.agent.native_tools import HEARD_KEY, RUNTIME_KEY
from kernel.agent.shell_mode import typed_words
from kernel.memory.page import Page, Said
from kernel.tests.test_chat_compaction import make_agent, rows, surgeon, talk  # noqa: F401 - two are fixtures

RULE = "Никогда не пушь без моего слова"


@pytest.fixture
def agent(agent_factory):
    """An agent in the middle of a run whose conversation was told the rule in an earlier turn."""
    built = agent_factory(interactive=True)
    built._state.current_agent_role = "coder"
    _outcome, built.rule = Page(built.executor.workspace).keep(Said("rule", RULE, "не пушь пока не скажу"), origin="told")
    told = built._build_runtime_prompt("почини сборку", 1)
    assert RULE in told
    built._state.native_messages = [
        {"role": "system", "content": "system"}, {"role": "user", "content": told},
        {"role": "assistant", "content": "готово"}, {"role": "user", "content": "а теперь тесты"}]
    return built


def _said(messages) -> str:
    return "\n".join(message["content"] for message in messages if message["role"] == "user")


def test_a_rule_the_cut_took_away_is_said_again_and_only_then(agent, monkeypatch):
    whole = agent._state.native_messages
    cut = [whole[0], {"role": "user", "content": "✂ dropped"}, *whole[2:]]
    monkeypatch.setattr(compaction_run, "compact_if_due", lambda _agent, _messages: list(cut))
    agent_runtime._compact_if_due(agent)
    after = agent._state.native_messages

    assert after[:len(cut)] == cut and RULE in after[-1]["content"] and after[-1][RUNTIME_KEY] == "memory"
    monkeypatch.setattr(compaction_run, "compact_if_due", lambda _agent, messages: list(messages))
    agent_runtime._compact_if_due(agent)
    assert len(agent._state.native_messages) == len(after)


def test_a_turn_that_opens_over_the_limit_has_the_rule_from_its_first_request(agent, monkeypatch):
    prior = agent._state.native_messages[:3]
    limits = iter([1])
    monkeypatch.setattr(agent_runtime, "_previous_native_turn", lambda _agent, _system: prior)
    monkeypatch.setattr("kernel.agent.agent_model.context_token_limit", lambda _agent: next(limits, 1))
    monkeypatch.setattr(compaction_run, "may_try", lambda _agent, _size: True)
    monkeypatch.setattr(compaction_run, "compacted", lambda _agent, messages: [messages[0], messages[-1]])
    monkeypatch.setattr(compaction_run, "request_size", lambda _agent, _messages: 0)

    messages = agent_runtime._native_opening_messages(agent, "а теперь тесты", 1)

    assert RULE not in messages[1]["content"] and RULE in messages[-1]["content"]


def test_a_line_taken_back_during_a_run_is_named_in_the_next_request(agent):
    agent_runtime._collect_page_note(agent)
    assert agent._state.job_note == ""

    agent.undo_remembered(agent.rule.id)
    agent_runtime._collect_page_note(agent)

    assert f"- {agent.rule.id} (taken back)" in agent._state.job_note and RULE not in agent._state.job_note
    agent._state.job_note = ""
    agent_runtime._collect_page_note(agent)
    assert agent._state.job_note == ""


def test_a_line_noted_during_a_run_does_not_interrupt_it(agent):
    Page(agent.executor.workspace).keep(Said("rule", "Отвечай коротко", "а если коротко"), origin="told")
    agent.page_moved = True
    agent_runtime._collect_page_note(agent)

    assert agent._state.job_note == "" and not agent.page_moved


@pytest.mark.parametrize("undone", [False, True])
def test_a_resumed_run_hears_what_changed_while_it_was_stopped(agent, monkeypatch, undone):
    stored = [*agent._state.native_messages[:3], {"role": "user", "content": "а теперь тесты", HEARD_KEY: 0},
              {"role": "assistant", "content": "", "tool_calls": [
                  {"id": "c1", "type": "function", "function": {"name": "list_dir", "arguments": "{}"}}]},
              {"role": "tool", "tool_call_id": "c1", "content": "{}"}]
    monkeypatch.setattr(agent_runtime, "_read_native_run", lambda *_args, **_kwargs: [dict(message) for message in stored])
    agent._run_id, agent._state.native_messages, agent._state.native_tools = "run", [], True
    agent._state.task_updates = ["продолжай"]
    if undone:
        agent.undo_remembered(agent.rule.id)

    agent_runtime._restore_native_conversation(agent)
    news = agent._state.native_messages[len(stored):]

    # Their own words come last, after what the runtime has to say; and nothing is said when nothing changed.
    assert "продолжай" in news[-1]["content"] and len(news) == (2 if undone else 1)
    assert not undone or f"- {agent.rule.id} (taken back)" in news[0]["content"]


def test_nothing_is_added_where_the_prompt_goes_without_memory(agent):
    agent.config.lite_mode = True
    cut = [{"role": "system", "content": "s"}, {"role": "user", "content": "✂"}]

    assert agent_runtime._with_person(agent, cut) == cut


def test_a_chat_that_lost_its_first_message_still_knows_the_rule(agent_factory, monkeypatch):
    agent = agent_factory(interactive=True)
    Page(agent.executor.workspace).keep(Said("rule", RULE, "не пушь пока не скажу"), origin="told")
    sent = []
    monkeypatch.setattr(agent, "_chat_reply", lambda wire, *_args, **_kwargs: sent.append(wire) or "ок", raising=False)
    monkeypatch.setattr("kernel.agent.chat_compaction.compact_if_due", lambda _agent: False)
    for goal in ("привет", "как дела у проекта"):
        agent._run_chat(goal)
    monkeypatch.setattr(agent, "_trim_chat_messages_to_token_limit", lambda messages: [messages[0], *messages[-2:]], raising=False)
    for goal in ("а сборка", "а тесты", "а релиз"):
        agent._run_chat(goal)

    assert [_said(wire).count(RULE) for wire in sent] == [1, 1, 1, 1, 1]
    # What the person wrote is stored as they wrote it.
    assert [message["content"] for message in agent._chat_history if message["role"] == "user"][-1] == "а релиз"


def test_a_message_too_long_for_the_window_is_cut_to_it_with_the_rule_said_again(make_agent, surgeon):
    agent = make_agent([rows(f"r{index}", 20) for index in range(12)])
    Page(agent.executor.workspace).keep(Said("rule", RULE, "не пушь пока не скажу"), origin="told")
    talk(agent, "question one", "question two")
    surgeon.failure = CompactionFailed("no answer")
    agent.config.max_context_tokens = 8000
    talk(agent, "what is wrong here?\n" + rows("log", 900))

    sent = agent.client.requests[-1]["messages"]
    assert sum(agent._count_tokens(message["content"]) for message in sent) <= context_token_limit(agent)
    assert _said(sent).count(RULE) == 1


def test_a_helpers_follow_up_is_on_disk_before_the_conversation_counts_it(agent, monkeypatch):
    saved = []
    monkeypatch.setattr(agent, "_save_checkpoint", lambda goal, step: saved.append(list(agent._state.task_updates)), raising=False)
    agent._current_step = 3
    agent.inbox_source = lambda: ["начни с src"]
    agent_runtime._drain_inbox(agent)
    agent.inbox_source = lambda: []
    agent_runtime._drain_inbox(agent)

    assert saved == [["начни с src"]]


def test_follow_ups_cut_out_of_a_long_file_are_handed_over_again_in_their_order():
    messages = [{"role": "user", "content": "goal", HEARD_KEY: 0}, {"role": "user", "content": "Additional:\nда", HEARD_KEY: 3}]
    updates = ["не трогай папку billing", "нет, billing тоже поправь", "да", "дальше"]

    # The correction must stand after what it corrects, so everything from the first missing one is said again.
    assert agent_runtime._unheard_updates(messages, updates, _said(messages), cut=True) == updates
    assert agent_runtime._unheard_updates(messages, updates, _said(messages), cut=False) == ["дальше"]


def test_a_calendar_run_is_about_its_task():
    from kernel.agent.scheduled_run import SCHEDULED_RUN_GOAL

    goal = SCHEDULED_RUN_GOAL.format(run=1, id="s1", when="2026-12-23 09:00", late="", task="Проверь billing_queue (и воркеры)")

    assert typed_words(goal) == "Проверь billing_queue (и воркеры)"
