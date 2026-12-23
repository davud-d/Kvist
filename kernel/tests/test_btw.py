# -*- coding: utf-8 -*-
"""``/btw`` on the core's side: the card a question is asked by, and the relay to the native program.

The answer itself is made in Rust and tested in ``kernel/session-rs/rattle-tests``. Here a stand-in program answers
the relay; the last tests run the real one against a local provider and are skipped when it is not built.
"""
from __future__ import annotations

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from kernel.agent import agent_model, btw_card
from kernel.protocol import side_question
from kernel.protocol.event_stdio import CommandResult
from kernel.session import agent_logging
from kernel.session.native import SESSION_BIN_ENV
from kernel.tests.test_event_stdio_commands import _Agent, _command, _finish, _serve
from kernel.tests.test_live_commands import _start_turn

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the stand-in program is a script with a shebang")

BINARY = Path(__file__).resolve().parents[1] / "session-rs" / "target" / "release" / "kvist-session"

STAND_IN = """#!{python}
import json, sys
asked = json.loads(sys.stdin.readline())
def say(**event): print(json.dumps(event), flush=True)
def btw(state, text=""): say(type="btw", btw_id="b1", question=asked["question"], state=state, text=text)
btw("started")
if asked["question"] == "wait":
    sys.stdin.read()
    btw("stopped")
    say(type="command_result", name="btw", ok=False, message="", effects={{}})
    raise SystemExit
if asked["question"] == "die":
    raise SystemExit
say(type="btw_spent", model="m", input_tokens=10, output_tokens=2, cache_read_tokens=8, cache_write_tokens=None)
answer = json.dumps([asked["running"], asked["thinking"], [e["answer"] for e in asked["earlier"]]])
btw("done", answer)
say(type="command_result", name="btw", ok=True, message=answer, effects={{"btw_id": "b1"}})
"""


@pytest.fixture
def stand_in(tmp_path, monkeypatch):
    program = tmp_path / "stand-in"
    program.write_text(STAND_IN.format(python=sys.executable), encoding="utf-8")
    program.chmod(0o755)
    monkeypatch.setenv(SESSION_BIN_ENV, str(program))


class _Talking(_Agent):
    def __init__(self, root: Path) -> None:
        super().__init__()
        self.executor = SimpleNamespace(workspace=root)
        self._state = SimpleNamespace(live_thinking="hm")
        self._run_active = False


@pytest.fixture
def talk(tmp_path, monkeypatch, stand_in):
    monkeypatch.setattr(agent_logging, "session_root", lambda agent: tmp_path)
    counted = []
    monkeypatch.setattr(side_question, "_count", lambda agent, spent: counted.append(spent["input_tokens"]))
    agent, reader, out, thread = _serve({"btw": lambda ctx: CommandResult(False, "never here")}, _Talking(tmp_path))
    yield SimpleNamespace(agent=agent, reader=reader, out=out, counted=counted)
    agent.release.set()
    _finish(reader, thread)


def _answers(out) -> list[dict]:
    return [event for event in out.events() if event["type"] == "command_result"]


def _wait_answers(out, count: int) -> list[dict]:
    deadline = time.time() + 5.0
    while len(_answers(out)) < count and time.time() < deadline:
        time.sleep(0.01)
    assert len(_answers(out)) == count
    return _answers(out)


def test_a_question_is_answered_during_a_turn_and_the_turn_goes_on(talk):
    _start_turn(talk.agent, talk.reader)
    talk.agent._run_active = True
    talk.reader.push(_command("btw", "how", "is", "it"))

    [result] = _wait_answers(talk.out, 1)
    assert result["ok"] and json.loads(result["message"]) == [True, "hm", []]
    assert [event["state"] for event in talk.out.events() if event["type"] == "btw"] == ["started", "done"]
    assert not any(event["type"] == "turn_end" for event in talk.out.events())
    assert talk.counted == [10] and not any(event["type"] == "btw_spent" for event in talk.out.events())


def test_a_question_after_the_turn_knows_the_one_before(talk):
    talk.reader.push(_command("btw", "first"))
    first = _wait_answers(talk.out, 1)[0]["message"]
    talk.reader.push(_command("btw", "second"))
    second = _wait_answers(talk.out, 2)[1]["message"]
    assert json.loads(second) == [False, "hm", [first]]


def test_an_open_question_does_not_hold_the_next_goal_and_can_be_stopped(talk):
    talk.reader.push(_command("btw", "wait"))
    talk.out.wait_for(lambda event: event["type"] == "btw")
    talk.reader.push("next goal")
    talk.out.wait_for(lambda event: event["type"] == "turn_end")

    talk.reader.push(json.dumps({"type": "btw_stop", "btw_id": "b1"}))
    [result] = _wait_answers(talk.out, 1)
    assert result["ok"] is False
    assert [goal for goal, _role in talk.agent.goals] == ["next goal"]


def test_a_program_that_dies_or_is_missing_still_ends_the_command(talk, monkeypatch):
    talk.reader.push(_command("btw", "die"))
    assert "without an answer" in _wait_answers(talk.out, 1)[0]["message"]
    monkeypatch.setenv(SESSION_BIN_ENV, "/nowhere")
    talk.reader.push(_command("btw", "hello"))
    assert "kvist-session" in _wait_answers(talk.out, 2)[1]["message"]


# --- the card -------------------------------------------------------------------


@pytest.fixture
def config(tmp_path, monkeypatch):
    folder = tmp_path / "config"
    folder.mkdir(mode=0o700)
    monkeypatch.setenv("KVIST_CONFIG_DIR", str(folder))
    return folder


@pytest.fixture
def run_agent(config, agent_factory, monkeypatch):
    monkeypatch.setattr(agent_model, "native_tools_verdict", lambda agent, model: (True, "probe_ok"))
    agent = agent_factory(provider="openrouter", fast_model="m", smart_model="m", stream=False, reasoning_effort="high")
    agent._run_id = "r1"
    state = agent._state
    state.selected_action_model = "m"
    state.native_tools = True
    state.native_tool_defs = [{"type": "function", "function": {"name": "ls"}}]
    state.native_messages = [{"role": "system", "content": "S"}, {"role": "user", "content": "task"}]
    return agent


def _card(agent) -> dict:
    return json.loads(agent_logging.get_btw_path(agent, agent.current_session).read_text(encoding="utf-8"))


def test_the_card_names_the_request_and_never_an_address_or_a_key(run_agent):
    btw_card.note_run(run_agent)
    card = _card(run_agent)
    assert (card["kind"], card["run_id"], card["provider"], card["model"], card["protocol"]) == (
        "run", "r1", "openrouter", "m", "chat")
    assert card["tools"] == run_agent._state.native_tool_defs
    assert card["params"]["reasoning"] == {"effort": "high"}, "another level would miss the prompt cache"
    assert not {"base_url", "url", "key", "api_key", "headers"} & set(card)


def test_the_card_is_written_once_while_nothing_changes(run_agent, monkeypatch):
    written = []
    keep = btw_card.update_private_bytes
    monkeypatch.setattr(btw_card, "update_private_bytes", lambda *a, **k: written.append(1) or keep(*a, **k))
    btw_card.note_run(run_agent)
    btw_card.note_run(run_agent)
    assert len(written) == 1
    run_agent._state.selected_action_model = "other"
    btw_card.note_run(run_agent)
    assert len(written) == 2 and _card(run_agent)["model"] == "other"


def test_a_chat_card_carries_the_conversation(run_agent):
    btw_card.note_chat(run_agent, [{"role": "system", "content": "S"}, {"role": "user", "content": "hi"}])
    assert _card(run_agent)["messages"][1] == {"role": "user", "content": "hi"}


def test_the_card_goes_with_its_session(run_agent):
    btw_card.note_run(run_agent)
    path = agent_logging.get_btw_path(run_agent, run_agent.current_session)
    agent_logging._delete_conversations(run_agent, run_agent.current_session)
    assert not path.exists()


# --- the real program -------------------------------------------------------------


class _Provider(ThreadingHTTPServer):
    """Refuses the first ``refusals`` requests, then streams an answer."""

    def __init__(self, refusals: list[int]) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.refusals = refusals
        self.requests: list[dict] = []
        threading.Thread(target=self.serve_forever, daemon=True).start()


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def do_POST(self) -> None:
        self.server.requests.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
        status = self.server.refusals.pop(0) if self.server.refusals else 200
        self.send_response(status)
        self.end_headers()
        if status != 200:
            self.wfile.write(b'{"error": {"message": "bad history, key sk-abcdefghijklmnopqrstuvwxyz123456"}}')
            return
        for word in ("All ", "good."):
            piece = {"choices": [{"index": 0, "delta": {"content": word}}]}
            self.wfile.write(f"data: {json.dumps(piece)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")


@pytest.fixture
def ask_program(run_agent, config, monkeypatch):
    if not BINARY.is_file():
        pytest.skip("kvist-session is not built")
    from kernel.agent.agent_runtime import _persist_native_conversation
    from kernel.sandbox import workspace_state

    monkeypatch.setenv(SESSION_BIN_ENV, str(BINARY))
    servers = []

    def ask(refusals: list[int]):
        server = _Provider(refusals)
        servers.append(server)
        custom = {"mine": {"name": "mine", "base_url": f"http://127.0.0.1:{server.server_port}", "api_key": "k", "protocol": "openai"}}
        path = config / "config.json"
        path.write_text(json.dumps({"custom_providers": custom}), encoding="utf-8")
        path.chmod(0o600)
        run_agent.config.provider = "custom:mine"
        workspace_state.ensure(agent_logging.session_root(run_agent))
        _persist_native_conversation(run_agent)
        events: list[dict] = []
        side_question.SideQuestions(lambda: run_agent, lambda event: events.append(event.to_dict())).ask("how?").join(20)
        return events, server.requests

    yield ask
    for server in servers:
        server.shutdown()
        server.server_close()


def test_the_program_reads_the_conversation_and_answers(ask_program, run_agent):
    events, [request] = ask_program([])
    assert events[-1]["ok"] and events[-1]["message"] == "All good."
    assert request["messages"][:2] == run_agent._state.native_messages
    assert request["tools"] == run_agent._state.native_tool_defs
    assert request["messages"][-1]["content"].endswith("how?")


def test_a_refused_history_is_asked_again_as_text(ask_program):
    events, requests = ask_program([400])
    assert events[-1]["message"] == "All good."
    assert "tools" in requests[0] and "tools" not in requests[1]
    assert "== to you ==\ntask" in requests[1]["messages"][-1]["content"]


def test_an_outage_is_waited_out_once(ask_program):
    events, requests = ask_program([503])
    assert events[-1]["ok"] and requests[0] == requests[1]


def test_a_refusal_is_told_without_its_secrets(ask_program):
    events, requests = ask_program([401])
    assert len(requests) == 1 and not events[-1]["ok"]
    assert "HTTP 401" in events[-1]["message"] and "sk-abcdefghijkl" not in events[-1]["message"]


def test_a_question_in_the_first_seconds_waits_for_the_first_request(ask_program, run_agent, monkeypatch):
    ask_program([])
    path = agent_logging.get_btw_path(run_agent, run_agent.current_session)
    card = path.read_bytes()
    path.unlink()
    monkeypatch.setattr(type(run_agent), "_run_active", True)
    events: list[dict] = []
    asked = side_question.SideQuestions(lambda: run_agent, lambda event: events.append(event.to_dict())).ask("how?")
    time.sleep(0.5)
    assert [event["state"] for event in events] == ["started"]
    path.write_bytes(card)
    path.chmod(0o600)
    asked.join(20)
    assert events[-1]["message"] == "All good."


def test_a_folder_that_is_not_ours_is_not_read(ask_program, run_agent):
    events, requests = ask_program([])
    requests.clear()
    (agent_logging.session_root(run_agent) / ".kvist" / "owner").unlink()
    side_question.SideQuestions(lambda: run_agent, lambda event: events.append(event.to_dict())).ask("how?").join(20)
    assert not events[-1]["ok"] and requests == []


def test_a_transport_that_waits_gets_the_whole_answer(tmp_path, monkeypatch, stand_in):
    from kernel import main

    monkeypatch.setattr(agent_logging, "session_root", lambda agent: tmp_path)
    monkeypatch.setattr(side_question, "_count", lambda agent, spent: None)
    result = main._ask_on_the_side(_Talking(tmp_path), "how?")
    assert result["ok"] and json.loads(result["message"]) == [False, "hm", []]
