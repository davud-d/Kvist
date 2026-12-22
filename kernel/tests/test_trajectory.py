# -*- coding: utf-8 -*-
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from kernel.agent import agent_model, agent_runtime, trajectory
from kernel.agent.agent_state import RunCancelled
from kernel.tests.conftest import FakeLLMClient


def _conversation(system: str, user: str) -> list[dict]:
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _raw(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _recording(agent_factory, tmp_path, monkeypatch, **config):
    root = tmp_path / "trajectories"
    monkeypatch.setenv(trajectory.TRAJECTORY_DIR_ENV, str(root))
    agent = agent_factory(**config)
    agent._run_id = "run1"
    return agent, root / trajectory.session_folder(agent) / "run1.jsonl"


class _StreamingReasoningClient:
    def __init__(self):
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        deltas = [
            SimpleNamespace(content=None, reasoning_content="Read it "),
            SimpleNamespace(content=None, reasoning_content="first."),
            SimpleNamespace(content='<tool_call>{"name": "read_file"}</tool_call>', reasoning_content=None),
        ]
        return [SimpleNamespace(choices=[SimpleNamespace(delta=delta)]) for delta in deltas]


def test_session_records_calls_locally_without_enabling_training_export(agent_factory, tmp_path):
    agent = agent_factory(stream=False, cache_enabled=False)
    agent._run_id = "run1"

    agent._call_model("m", _conversation("system", "user"), usage_kind="step", json_mode=False)

    assert getattr(agent, "_trajectory", None) is None
    path = tmp_path / ".kvist" / "sessions" / "default.exchanges.jsonl"
    [request, call] = trajectory.read_trajectory(path)
    assert request["type"] == "request" and request["messages"] == call["messages"]
    assert [message["content"] for message in call["messages"]] == ["system", "user"]
    assert call["response"]["content"] == agent.client.content


def test_text_call_keeps_the_exact_prompt_and_the_streamed_reasoning(agent_factory, tmp_path, monkeypatch):
    agent, path = _recording(agent_factory, tmp_path, monkeypatch, stream=True, verbose=False, cache_enabled=False)
    agent.client = _StreamingReasoningClient()

    content = agent._call_model("m", _conversation("the system", "the task"), usage_kind="step", json_mode=False)

    [call] = [record for record in trajectory.read_trajectory(path) if record["type"] == "call"]
    assert call["protocol"] == "text"
    assert call["kind"] == "step"
    assert call["messages"] == [
        {"role": "system", "content": "the system"},
        {"role": "user", "content": "the task"},
    ]
    assert call["response"] == {"content": content, "reasoning": "Read it first."}


def test_text_tool_exchange_survives_reopening_as_chat(agent_factory, tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_NATIVE_TOOLS", "0")
    agent = agent_factory(stream=False)
    monkeypatch.setattr(agent, "_request_session_title", lambda *args: None)
    (tmp_path / "launch.txt").write_text("demo --listen 7351", encoding="utf-8")
    raw = 'Checking launch.\n<tool_call>{"name":"read_file","arguments":{"path":"launch.txt"}}</tool_call>'
    replies = iter([raw, "Finished."])
    client = FakeLLMClient()

    def reply(**kwargs):
        client.content = next(replies)
        return client.create(**kwargs)

    agent.client.chat.completions.create = reply
    assert agent.run("Read launch.txt", routed_role="universal") == "Finished."

    reopened = agent_factory(stream=False)
    reopened.client = FakeLLMClient(content="demo --listen 7351")
    assert reopened.run("How do I start it?", routed_role="chat") == "demo --listen 7351"
    [followup] = reopened.client.requests
    assert "Checking launch." in str(followup["messages"])
    assert "demo --listen 7351" in str(followup["messages"])

    records = trajectory.read_trajectory(tmp_path / ".kvist/sessions/default.exchanges.jsonl")
    calls = [record for record in records if record["type"] == "call"]
    assert [call["messages"] for call in calls] == [request["messages"] for request in [*client.requests, followup]]
    assert [call["response"]["content"] for call in calls] == [raw, "Finished.", "demo --listen 7351"]
    [result] = [record for record in records if record["type"] == "results"]
    assert result["calls"][0]["arguments"] == {"path": "launch.txt"}
    assert "demo --listen 7351" in result["calls"][0]["result"]
    [execution] = [record for record in records if record["type"] == "execution"]
    assert execution["feedback"]["data"]["content"] == "demo --listen 7351"


def test_interrupted_model_stream_keeps_the_received_text(agent_factory, tmp_path, monkeypatch):
    agent, path = _recording(agent_factory, tmp_path, monkeypatch, stream=True)
    client = _StreamingReasoningClient()

    def interrupted(**kwargs):
        yield from client.create(**kwargs)
        raise RunCancelled

    agent.client.chat.completions.create = interrupted
    with pytest.raises(RunCancelled):
        agent._call_model("m", _conversation("system", "task"), usage_kind="step", json_mode=False)

    records = trajectory.read_trajectory(path)
    assert [record["type"] for record in records] == ["request", "call"]
    assert records[-1]["response"] == {
        "content": '<tool_call>{"name": "read_file"}</tool_call>',
        "reasoning": "Read it first.",
        "interrupted": True,
    }


def test_non_streaming_reasoning_is_kept(agent_factory, tmp_path, monkeypatch):
    agent, path = _recording(agent_factory, tmp_path, monkeypatch, stream=False, cache_enabled=False)
    agent.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
        create=lambda **kwargs: SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content="answer", reasoning_content="because"),
        )])
    )))

    agent._call_model("m", _conversation("system", "user"), usage_kind="step", json_mode=False)

    [call] = [record for record in trajectory.read_trajectory(path) if record["type"] == "call"]
    assert call["response"]["reasoning"] == "because"


def test_an_answered_request_keeps_the_provider_s_counts_even_when_no_call_reports_it(agent_factory, tmp_path, monkeypatch):
    # The permission classifier and the other side calls go straight to the request and write no call record.
    agent, path = _recording(agent_factory, tmp_path, monkeypatch, stream=False, cache_enabled=False)
    usage = SimpleNamespace(
        prompt_tokens=1000, completion_tokens=40, cache_write_tokens=100,
        prompt_tokens_details=SimpleNamespace(cached_tokens=800),
    )
    agent.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
        create=lambda **kwargs: SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="allow"))], usage=usage,
        )
    )))

    agent_model._send_completion(agent, {"model": "fast", "messages": _conversation("classifier", "curl")})

    [request, counted] = trajectory.read_trajectory(path)
    assert request["type"] == "request"
    assert counted["type"] == "usage" and counted["request"] == request["id"] and counted["model"] == "fast"
    assert counted["usage"] == {
        "input_tokens": 1000, "output_tokens": 40, "cache_read_tokens": 800, "cache_write_tokens": 100,
        "source": "provider",
    }


def test_an_answer_without_counts_writes_no_usage_record(agent_factory, tmp_path, monkeypatch):
    agent, path = _recording(agent_factory, tmp_path, monkeypatch, stream=False, cache_enabled=False)

    agent_model._send_completion(agent, {"model": "fast", "messages": _conversation("system", "user")})

    assert [record["type"] for record in trajectory.read_trajectory(path)] == ["request"]


def test_a_message_sent_again_is_stored_once(agent_factory, tmp_path, monkeypatch):
    agent, path = _recording(agent_factory, tmp_path, monkeypatch, stream=False, cache_enabled=False)
    agent.client = FakeLLMClient(content="ok")

    agent._call_model("m", _conversation("same system", "first"), usage_kind="step", json_mode=False)
    agent._call_model("m", _conversation("same system", "second"), usage_kind="step", json_mode=False)

    stored = [record["message"] for record in _raw(path) if record["type"] == "message"]
    assert [message["content"] for message in stored] == ["same system", "first", "second"]
    calls = [record for record in trajectory.read_trajectory(path) if record["type"] == "call"]
    assert [call["messages"][1]["content"] for call in calls] == ["first", "second"]


def test_a_message_sent_again_is_not_redacted_again(tmp_path, monkeypatch):
    redacted = []
    monkeypatch.setattr(trajectory, "redact_value", lambda value: redacted.append(value) or value)
    recorder = trajectory.Trajectory("run1", tmp_path / "run1.jsonl", tmp_path)
    system = {"role": "system", "content": "same system"}
    records: list[dict] = []

    first = recorder.intern(system, records)
    again = recorder.intern(dict(system), records)
    other = recorder.intern({"role": "user", "content": "new"}, records)

    assert first == again != other
    assert [value["content"] for value in redacted] == ["same system", "new"]
    assert [record["id"] for record in records] == [first, other]


def test_a_message_is_redacted_once_for_every_file_and_run_that_shares_the_cache(tmp_path, monkeypatch):
    redacted = []
    monkeypatch.setattr(trajectory, "redact_value", lambda value: redacted.append(value) or value)
    shared = trajectory.Interned()
    message = {"role": "user", "content": "a long shared prompt"}
    written = []
    for name in ("exchanges", "dataset", "next-run"):
        recorder = trajectory.Trajectory(name, tmp_path / f"{name}.jsonl", tmp_path, interned=shared)
        records: list[dict] = []
        recorder.intern(message, records)
        written.append(len(records))

    assert len(redacted) == 1
    assert written == [1, 1, 1]


def test_secrets_are_redacted_in_the_record(agent_factory, tmp_path, monkeypatch):
    agent, path = _recording(agent_factory, tmp_path, monkeypatch, stream=False, cache_enabled=False)
    agent.client = FakeLLMClient(content="ok")
    secret = "sk-proj-" + "a" * 24

    agent._call_model("m", _conversation("system", f"the key is {secret}"), usage_kind="step", json_mode=False)

    assert secret not in path.read_text(encoding="utf-8")


def test_native_turn_keeps_reasoning_and_tool_calls(agent_factory, tmp_path, monkeypatch):
    agent, path = _recording(agent_factory, tmp_path, monkeypatch, stream=False)
    call = SimpleNamespace(id="c1", function=SimpleNamespace(name="read_file", arguments='{"path": "a.txt"}'))
    agent.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
        create=lambda **kwargs: SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content="", reasoning_content="look first", tool_calls=[call]),
            finish_reason="tool_calls",
        )], usage=None)
    )))
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    tools = [{"type": "function", "function": {"name": "read_file", "parameters": {"type": "object"}}}]

    agent_model._request_native_turn(agent, "m", messages, tools)

    [record] = [record for record in trajectory.read_trajectory(path) if record["type"] == "call"]
    assert record["protocol"] == "native"
    assert record["tools"] == tools
    assert [message["role"] for message in record["messages"]] == ["system", "user"]
    assert record["response"]["reasoning"] == "look first"
    assert record["response"]["tool_calls"] == [{"id": "c1", "name": "read_file", "arguments": '{"path": "a.txt"}'}]


def test_an_unwritable_folder_costs_the_record_not_the_call(agent_factory, tmp_path, monkeypatch):
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv(trajectory.TRAJECTORY_DIR_ENV, str(blocker))
    agent = agent_factory(stream=False, cache_enabled=False)
    agent._run_id = "run1"
    said: list[str] = []
    agent._ui.debug_print = said.append
    agent.client = FakeLLMClient(content="ok")

    assert agent._call_model("m", _conversation("system", "one"), usage_kind="step", json_mode=False) == "ok"
    assert agent._call_model("m", _conversation("system", "two"), usage_kind="step", json_mode=False) == "ok"

    assert len([line for line in said if line.startswith("[trajectory]")]) == 1


def test_run_outcome_tells_a_stop_from_a_finished_run(agent_factory):
    agent = agent_factory()
    assert agent_runtime._trajectory_outcome(agent, True, None) == "done"
    assert agent_runtime._trajectory_outcome(agent, False, RuntimeError("x")) == "error"
    agent._state.stopped_by_user = True
    assert agent_runtime._trajectory_outcome(agent, False, None) == "stopped"


class _PickingUI:
    def __init__(self, answer):
        self.answer = answer
        self.asked: list[tuple[str, list[str]]] = []

    def choose_option(self, title, options, current_value="", help_text=""):
        self.asked.append((title, [option["value"] for option in options]))
        return self.answer


def _record_a_run(agent, run_id):
    agent._run_id = run_id
    trajectory.note_run_start(agent, "goal", 1)


def test_rating_moves_the_sessions_runs_and_rating_again_moves_them_back(agent_factory, tmp_path, monkeypatch):
    agent, path = _recording(agent_factory, tmp_path, monkeypatch)
    root = tmp_path / "trajectories"
    folder = trajectory.session_folder(agent)
    _record_a_run(agent, "run1")
    _record_a_run(agent, "run2")

    assert trajectory.rate_session(agent, "good") == root / "good" / folder
    assert sorted(file.name for file in (root / "good" / folder).iterdir()) == ["run1.jsonl", "run2.jsonl"]
    assert not (root / folder).exists()

    trajectory.rate_session(agent, "bad")
    assert sorted(file.name for file in (root / "bad" / folder).iterdir()) == ["run1.jsonl", "run2.jsonl"]
    assert not (root / "good" / folder).exists()


def test_a_run_continued_after_rating_joins_its_rated_file(agent_factory, tmp_path, monkeypatch):
    agent, path = _recording(agent_factory, tmp_path, monkeypatch)
    _record_a_run(agent, "run1")
    target = trajectory.rate_session(agent, "good")

    trajectory.note_run_start(agent, "goal", 5)
    assert trajectory.session_label(agent) == ("good", 2)
    trajectory.rate_session(agent, "good")

    starts = [record["start_step"] for record in _raw(target / "run1.jsonl")]
    assert starts == [1, 5]


def test_rate_dialog_offers_good_or_bad_and_files_the_session(agent_factory, tmp_path, monkeypatch):
    agent, path = _recording(agent_factory, tmp_path, monkeypatch)
    _record_a_run(agent, "run1")
    ui = _PickingUI("good")

    ok, text = trajectory.rate_dialog(agent, ui, ru=True)

    assert ok and "хороший пример" in text
    assert ui.asked == [("Оценка сессии для обучения", ["good", "bad"])]
    assert trajectory.session_label(agent) == ("good", 1)


def test_rate_dialog_left_without_an_answer_moves_nothing(agent_factory, tmp_path, monkeypatch):
    agent, path = _recording(agent_factory, tmp_path, monkeypatch)
    _record_a_run(agent, "run1")

    assert trajectory.rate_dialog(agent, _PickingUI(None), ru=False) == (True, "")
    assert trajectory.session_label(agent) == ("", 1)


def test_rate_dialog_says_why_it_cannot_rate(agent_factory, tmp_path, monkeypatch):
    agent = agent_factory()
    ui = _PickingUI("good")

    ok, text = trajectory.rate_dialog(agent, ui, ru=False)
    assert not ok and trajectory.TRAJECTORY_DIR_ENV in text

    monkeypatch.setenv(trajectory.TRAJECTORY_DIR_ENV, str(tmp_path / "empty"))
    ok, text = trajectory.rate_dialog(agent, ui, ru=False)
    assert not ok and "Nothing is recorded" in text
    assert ui.asked == []
