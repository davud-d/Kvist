# -*- coding: utf-8 -*-
"""When session-title generation is (and is not) started, and how /rename
(``agent.rename_session``) blocks it — see session_titler.py and the
``_add_to_session_history`` hook in agent.py."""
from __future__ import annotations

import json
import threading
import time


def _session_path(agent, name: str):
    return agent.executor.workspace / ".kvist" / "sessions" / f"{name}.json"


def _read_session(agent, name: str) -> dict:
    return json.loads(_session_path(agent, name).read_text(encoding="utf-8"))


def test_first_completed_turn_starts_title_generation(agent_factory):
    agent = agent_factory()
    calls: list[tuple] = []
    agent._start_title_generation = lambda *args: calls.append(args)

    agent._add_to_session_history("fix the login bug", "coder", "Fixed it.")

    assert calls == [(agent.current_session, "fix the login bug", "Fixed it.")]


def test_second_turn_does_not_start_generation_again(agent_factory):
    agent = agent_factory()
    calls: list[tuple] = []

    def fake_start(session_name, user_goal, agent_reply):
        calls.append((session_name, user_goal, agent_reply))
        # Mirror what the real background worker does on success: store the
        # title, which is what future turns check to skip re-generation.
        agent._store_session_title(session_name, "Fix the login bug")

    agent._start_title_generation = fake_start

    agent._add_to_session_history("fix the login bug", "coder", "Fixed it.")
    agent._add_to_session_history("now also fix the logout bug", "coder", "Fixed that too.")

    assert len(calls) == 1


def test_a_session_whose_core_went_before_its_name_came_is_named_by_the_next(agent_factory):
    """The desktop app runs a core for each message and sends one off when the next message comes."""
    first = agent_factory()
    first._start_title_generation = lambda *_args: None
    first._add_to_session_history("fix the login bug", "coder", "Fixed it.")

    second = agent_factory()
    second._load_session()
    calls: list[tuple] = []
    second._start_title_generation = lambda *args: calls.append(args)
    second._add_to_session_history("now also the logout bug", "coder", "Fixed that too.")
    second._add_to_session_history("thanks", "coder", "You are welcome.")

    assert calls == [(second.current_session, "fix the login bug", "Fixed it.")]


def test_a_session_still_nameless_after_five_answers_is_named_by_all_of_them(agent_factory):
    """By then a name made from the first message alone is refused as late, and each message would ask for one."""
    first = agent_factory()
    first._start_title_generation = lambda *_args: None
    for number in range(1, 6):
        first._add_to_session_history(f"question {number}", "coder", f"Answer {number}.")

    last = agent_factory()
    last._load_session()
    calls: list[tuple] = []
    last._start_title_generation = lambda *args: calls.append(args)
    last._request_session_title("question 6")
    assert calls == []
    last._add_to_session_history("question 6", "coder", "Answer 6.")

    [(session, goal, reply, review)] = calls
    assert (session, goal, reply, review.current) == (last.current_session, "", "", None)
    assert [asked for asked, _answer in review.turns] == [f"question {number}" for number in range(1, 7)]
    assert last._store_session_title(session, "Six questions", review)
    last._add_to_session_history("question 7", "coder", "Answer 7.")
    assert len(calls) == 1


def test_a_core_that_ends_with_its_answer_waits_for_the_name_until_it_is_sent_off(agent_factory):
    agent = agent_factory()
    named = threading.Event()
    agent._title_thread = threading.Thread(target=named.wait, args=(10,), daemon=True)
    agent._title_thread.start()
    threading.Timer(0.2, named.set).start()
    agent.finish_listening()
    assert named.is_set()

    agent._title_thread = threading.Thread(target=threading.Event().wait, args=(10,), daemon=True)
    agent._title_thread.start()
    started = time.monotonic()
    threading.Timer(0.05, agent.stop_listening).start()
    agent.finish_listening()
    assert time.monotonic() - started < 5


def test_stopped_turn_does_not_start_generation(agent_factory):
    agent = agent_factory()
    calls: list[tuple] = []
    agent._start_title_generation = lambda *args: calls.append(args)

    agent._add_to_session_history(
        "fix the login bug", "coder", "Stopped.", stopped_by_user=True
    )

    assert calls == []


def test_rename_before_first_turn_blocks_generation(agent_factory):
    agent = agent_factory()
    calls: list[tuple] = []
    agent._start_title_generation = lambda *args: calls.append(args)

    agent.rename_session("My custom title")
    agent._add_to_session_history("fix the login bug", "coder", "Fixed it.")

    assert calls == []
    assert agent._session_title == "My custom title"
    assert _read_session(agent, agent.current_session)["title_manual"] is True


def test_store_session_title_never_overwrites_a_manual_title(agent_factory):
    agent = agent_factory()
    agent.rename_session("My custom title")

    agent._store_session_title(agent.current_session, "Generated title")

    assert _read_session(agent, agent.current_session)["title"] == "My custom title"
    assert agent._session_title == "My custom title"


def test_resuming_a_named_session_does_not_name_it_again(agent_factory):
    agent = agent_factory()
    agent._session_history = [{"goal": "earlier turn", "role": "coder", "result": "ok"}]
    agent._session_title = "Earlier turn"
    calls: list[tuple] = []
    agent._start_title_generation = lambda *args: calls.append(args)

    agent._add_to_session_history("continue the work", "coder", "Done.")

    assert calls == []


def test_early_request_names_the_session_from_the_goal_alone(agent_factory):
    agent = agent_factory()
    calls: list[tuple] = []
    agent._start_title_generation = lambda *args: calls.append(args)

    agent._request_session_title("fix the login bug")

    assert calls == [(agent.current_session, "fix the login bug", "")]


def test_early_request_is_not_repeated_by_the_end_of_turn_hook(agent_factory):
    agent = agent_factory()
    calls: list[tuple] = []
    agent._start_title_generation = lambda *args: calls.append(args)

    agent._request_session_title("fix the login bug")
    agent._add_to_session_history("fix the login bug", "coder", "Fixed it.")

    assert len(calls) == 1


def test_early_request_respects_a_manual_title(agent_factory):
    agent = agent_factory()
    calls: list[tuple] = []
    agent._start_title_generation = lambda *args: calls.append(args)

    agent.rename_session("Mine")
    agent._request_session_title("fix the login bug")

    assert calls == []


def test_reviews_use_every_exchange_across_resume_and_ignore_runtime_activity(agent_factory, monkeypatch):
    from kernel.plan.end_session import next_message_id

    agent = agent_factory()
    agent._session_title = "Initial"
    for i in range(4):
        agent._state.message_id = next_message_id(agent, from_person=True)
        agent._add_to_session_history(f"question {i}", "coder", f"answer {i}")
    agent._state.message_id = next_message_id(agent, from_person=False)
    agent._add_to_session_history("wake", "coder", "background")
    agent._add_to_session_history("cancelled", "chat", "stopped", stopped_by_user=True)
    agent._session_history.append({"goal": "service", "role": "tool", "result": "tool output"})
    agent.save_session()

    agent = agent_factory(fast_model="flash", smart_model="expensive")
    agent._load_session()
    monkeypatch.setenv("AGENT_SESSION_TITLES", "1")
    events = []
    agent._ui.print_session_title = lambda name, title: events.append((name, title))
    agent.client.content = "KEEP"
    for i in range(4, 10):
        agent._state.message_id = next_message_id(agent, from_person=True)
        agent._state.step_logs = [{"command": "tool output"}]
        agent._add_to_session_history(f"question {i}", "chat", f"answer {i}")
        agent.wait_for_session_title()
        assert len(agent.client.requests) == (i + 1) // 5
        if i == 4:
            assert events == []
            assert agent._session_title == "Initial"
            agent.client.content = "New topic"

    request = agent.client.requests[-1]
    assert request["model"] == "flash"
    prompt = json.loads(request["messages"][-1]["content"])
    assert prompt["current_title"] == "Initial"
    assert prompt["conversation"] == [{"user": f"question {i}", "assistant": f"answer {i}"} for i in range(10)]
    assert events == [(agent.current_session, "New topic")]
    assert _read_session(agent, agent.current_session)["title"] == "New topic"


def test_manual_rename_during_review_blocks_write_and_notification(agent_factory):
    agent = agent_factory()
    agent._session_title = "Initial"
    requests = []
    events = []
    agent._start_title_generation = lambda *args: requests.append(args)
    agent._ui.print_session_title = lambda *args: events.append(args)
    for _ in range(5):
        agent._add_to_session_history("question", "chat", "answer")
    agent.rename_session("Mine")
    agent.client.content = "Late"
    agent._generate_and_store_title(*requests[0])
    for _ in range(5):
        agent._add_to_session_history("question", "chat", "answer")
    assert len(requests) == 1
    assert events == []
    assert agent._session_title == _read_session(agent, agent.current_session)["title"] == "Mine"


def test_obsolete_review_and_empty_reply_leave_current_title_alone(agent_factory):
    agent = agent_factory()
    agent._session_title = "Initial"
    requests = []
    events = []
    agent._start_title_generation = lambda *args: requests.append(args)
    agent._ui.print_session_title = lambda *args: events.append(args)
    for _ in range(10):
        agent._add_to_session_history("question", "chat", "answer")
    agent.client.content = ""
    agent._generate_and_store_title(*requests[1])
    agent.client.content = "Obsolete"
    agent._generate_and_store_title(*requests[0])
    assert events == []
    assert agent._session_title == _read_session(agent, agent.current_session)["title"] == "Initial"
