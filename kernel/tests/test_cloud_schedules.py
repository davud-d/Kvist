# -*- coding: utf-8 -*-
"""In Kvist Cloud schedules are the server's: the tool asks it, and a run it starts reports into the chat it is in."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from kernel.agent import scheduled_report
from kernel.agent.cloud_schedules import KEY_ENV, URL_ENV, CloudSchedules, make_scheduler
from kernel.agent.scheduled_run import run_errand
from kernel.agent.scheduler import Scheduler, ScheduleError
from kernel.protocol.event_session import EventSession
from kernel.protocol.event_stdio import serve_session_multi
from kernel.protocol.event_stream_ui import EventStreamUI
from kernel.protocol.frontend_protocol import FrontendChannel
from kernel.tests.conftest import request_text
from kernel.tests.test_event_stdio_multi import _Collector, _ScriptedReader


@pytest.fixture
def server(monkeypatch):
    """The cloud's endpoint: answers what ``answers`` holds, keeps what it was asked."""
    asked: list[dict] = []
    answers: dict[str, tuple[int, dict]] = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args) -> None:
            return

        def do_POST(self) -> None:  # noqa: N802 - http.server's spelling
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            asked.append({**body, "_key": self.headers["Authorization"]})
            status, payload = answers[body["op"]]
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    http = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    monkeypatch.setenv("KVIST_CLOUD_WORKSPACE", "1")
    monkeypatch.setenv("KVIST_USER_TZ", "Asia/Bishkek")
    monkeypatch.setenv(URL_ENV, f"http://127.0.0.1:{http.server_port}/gateway/schedules")
    monkeypatch.setenv(KEY_ENV, "7.secret")
    yield asked, answers
    http.shutdown()
    http.server_close()


def test_only_the_cloud_asks_a_server(tmp_path, monkeypatch):
    monkeypatch.delenv("KVIST_CLOUD_WORKSPACE", raising=False)
    assert type(make_scheduler(tmp_path)) is Scheduler
    monkeypatch.setenv("KVIST_CLOUD_WORKSPACE", "1")
    assert isinstance(make_scheduler(tmp_path), CloudSchedules)


def test_the_operations_are_the_servers(tmp_path, server):
    asked, answers = server
    answers |= {"add": (200, {"scheduled": {"id": "e4"}}), "update": (200, {"updated": {}}),
                "cancel": (404, {"error": {"code": "no_schedule", "message": "No schedule e9."}})}
    schedules = CloudSchedules(tmp_path)
    assert schedules.add("check", {"op": "add", "time": "09:00", "weekdays": ["mon"]}, origin="s")["scheduled"]["id"] == "e4"
    schedules.update("e4", {"paused": False})
    with pytest.raises(ScheduleError, match="No schedule e9"):
        schedules.cancel("e9")
    assert asked[0] == {"op": "add", "task": "check", "time": "09:00", "weekdays": ["mon"], "_key": "Bearer 7.secret"}
    assert asked[1] == {"op": "update", "id": "e4", "paused": False, "_key": "Bearer 7.secret"}
    assert not (tmp_path / ".kvist" / "schedules.json").exists()


def test_a_wait_or_a_schedule_nobody_would_carry_out_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("KVIST_CLOUD_WORKSPACE", "1")
    monkeypatch.delenv(URL_ENV, raising=False)
    schedules = CloudSchedules(tmp_path)
    schedules.set_listener(lambda: None)
    try:
        with pytest.raises(ScheduleError, match="nothing wakes you"):
            schedules.start_wait(60, "x")
        with pytest.raises(ScheduleError, match="not available"):
            schedules.add("x", {"time": "09:00"})
    finally:
        schedules.set_listener(None)


def _claimed(answers) -> None:
    # 2026-12-28 03:00 UTC is 09:00 in Bishkek.
    answers["claim"] = (200, {"task": "check the kettle's price", "due_at": 1798426800.0, "run": 3, "late": False})


def test_a_run_reports_into_the_chat_it_was_started_in(agent_factory, server):
    _asked, answers = server
    _claimed(answers)
    agent = agent_factory(max_steps=4, stream=False)
    agent._state.native_tools = False
    agent.new_session("task-12")
    seen: list[str] = []

    def model(prompt) -> str:
        seen.append(request_text(prompt))
        return "1990 roubles, no change."

    agent._call_action_model = model
    assert run_errand(agent, "e4") == "1990 roubles, no change."
    assert "check the kettle's price" in seen[0] and "2026-12-28 09:00" in seen[0]
    assert agent.current_session == "task-12"
    [report] = [entry for entry in agent._session_history if "scheduled_report" in entry]
    assert report["scheduled_report"]["run"] == 3 and report["result"] == "1990 roubles, no change."
    assert not [name for name in agent._list_sessions() if name.startswith(scheduled_report.SESSION_PREFIX)]


def test_the_command_is_a_turn_and_only_in_the_cloud(agent_factory, server, monkeypatch):
    _asked, answers = server
    _claimed(answers)

    def serve() -> list[dict]:
        channel = FrontendChannel()
        agent = agent_factory(max_steps=4, stream=False)
        agent._ui = EventStreamUI(channel)
        agent._state.native_tools = False
        agent._call_action_model = lambda _prompt: "1990 roubles."
        out, reader = _Collector(), _ScriptedReader()
        served = threading.Thread(target=serve_session_multi, args=(EventSession(channel, agent),),
                                  kwargs={"out_stream": out, "in_reader": reader}, daemon=True)
        served.start()
        reader.push(json.dumps({"type": "command", "name": "scheduled-run", "args": ["e4"]}) + "\n")
        out.wait_for(lambda event: event["type"] in ("turn_end", "command_result"), timeout=15)
        reader.eof()
        served.join(15)
        return out.events()

    events = [event["type"] for event in serve()]
    assert "turn_end" in events and "command_result" not in events
    monkeypatch.delenv("KVIST_CLOUD_WORKSPACE")
    [refused] = [event for event in serve() if event["type"] == "command_result"]
    assert refused["ok"] is False


def test_a_task_in_the_cloud_uses_its_own_key_and_leaves_none(tmp_path, monkeypatch):
    from kernel.config.user_config import ensure_provider_credentials, load_user_config

    path = tmp_path / "config.json"
    monkeypatch.setenv("KVIST_CLOUD_WORKSPACE", "1")
    path.write_text(json.dumps({"deepseek_api_key": "of-the-first-task"}), encoding="utf-8")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "of-this-task")
    given = ensure_provider_credentials("deepseek", "m", ("deepseek_api_key",), path)
    assert given["deepseek_api_key"] == "of-this-task"
    assert load_user_config(path)["deepseek_api_key"] == "of-the-first-task"
    monkeypatch.delenv("KVIST_CLOUD_WORKSPACE")
    assert ensure_provider_credentials("deepseek", "m", ("deepseek_api_key",), path)["deepseek_api_key"] == "of-the-first-task"
