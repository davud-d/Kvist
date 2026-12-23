"""Core services behind skills and the agent: storage, attachments, questions, resources, network, viewer.

Memory has its own file, test_memory.py."""
from __future__ import annotations

import http.server
import io
import json
import os
import socket
import struct
import threading
import time
import urllib.error
import urllib.request

import pytest
from PIL import Image

from kernel.context.attachments import AttachmentGone, AttachmentStore
from kernel.plugins.http_client import HttpPolicyError, request
from kernel.plugins.net_broker import Denied, NetPolicy, TaskService, TaskServices, decide
from kernel.plugins.screen import ScreenViewer
from kernel.plugins.storage import SkillStorage, StorageError
from kernel.plugins.resources import ManagedProcess, Owner, ResourceManager
from kernel.tests.conftest import NullUI


# --- skill storage -----------------------------------------------------------


def test_storage_versions_detect_a_lost_update_and_scopes_stay_apart(tmp_path):
    storage = SkillStorage(tmp_path, "browser", "1.0.0")
    first = storage.set("workspace", "workspace", "cookies", {"n": 1}, expected_version=None)
    storage.set("workspace", "workspace", "cookies", {"n": 2}, expected_version=first["version"])

    with pytest.raises(StorageError) as conflict:
        storage.set("workspace", "workspace", "cookies", {"n": 3}, expected_version=first["version"])
    assert conflict.value.code == "conflict"
    assert storage.get("task", "run-1", "cookies") == {"value": None, "version": 0}


def test_an_expired_value_reads_as_absent_but_keeps_its_version(tmp_path, monkeypatch):
    storage = SkillStorage(tmp_path, "scanner", "1.0.0")
    written = storage.set("workspace", "workspace", "cache", {"count": 12}, None, ttl_seconds=300)
    later = time.time() + 301
    monkeypatch.setattr("kernel.plugins.storage.time.time", lambda: later)

    assert storage.get("workspace", "workspace", "cache") == {"value": None, "version": written["version"]}
    assert storage.keys("workspace", "workspace") == []
    # A holder of the old version still loses the race instead of silently overwriting.
    with pytest.raises(StorageError) as conflict:
        storage.set("workspace", "workspace", "cache", {"count": 1}, expected_version=0)
    assert conflict.value.code == "conflict"


def test_storage_is_no_way_around_the_secret_rule(tmp_path):
    storage = SkillStorage(tmp_path, "scanner", "1.0.0")
    with pytest.raises(StorageError) as refused:
        storage.set("workspace", "workspace", "auth", {"token": "sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123"}, None)
    assert refused.value.code == "privacy"
    assert "abcdefghijklmnop" not in str(refused.value)
    # Opaque technical state such as a cursor is still fine for storage.
    storage.set("workspace", "workspace", "cursor", {"next": "aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY3z"}, None)


def test_an_older_version_refuses_state_a_newer_one_wrote(tmp_path):
    SkillStorage(tmp_path, "browser", "2.0.0").set("workspace", "workspace", "k", 1, None)

    with pytest.raises(StorageError) as refused:
        SkillStorage(tmp_path, "browser", "1.9.0").get("workspace", "workspace", "k")
    assert refused.value.code == "newer_state"


def test_a_read_creates_no_database_and_data_survives_a_new_instance(tmp_path):
    storage = SkillStorage(tmp_path, "browser", "1.0.0")
    assert storage.get("workspace", "workspace", "k") == {"value": None, "version": 0}
    assert storage.keys("workspace", "workspace") == []
    assert not storage.path.exists()

    storage.set("workspace", "workspace", "k", {"a": [1, "б"]}, None)
    storage.set("task", "run-1", "t", 1, None)
    storage.drop_owner("task", "run-1")

    again = SkillStorage(tmp_path, "browser", "1.0.0")
    assert again.get("workspace", "workspace", "k") == {"value": {"a": [1, "б"]}, "version": 1}
    assert again.keys("task", "run-1") == []
    assert again.delete("workspace", "workspace", "k") is True
    assert again.delete("workspace", "workspace", "k") is False


def test_the_json_file_of_an_older_build_is_imported_once_and_removed(tmp_path):
    legacy = SkillStorage(tmp_path, "browser", "1.0.0")
    legacy.path.parent.mkdir(parents=True)
    document = {"written_by": "1.0.0", "scopes": {"workspace": {"workspace": {
        "cookies": {"value": {"n": 7}, "version": 3},
        "gone": {"value": None, "version": 2, "expires_at": 1.0},
    }}}}
    legacy.legacy_path.write_text(json.dumps(document), encoding="utf-8")
    legacy.legacy_path.with_suffix(".json.bak").write_text(json.dumps(document), encoding="utf-8")

    assert legacy.get("workspace", "workspace", "cookies") == {"value": {"n": 7}, "version": 3}
    assert legacy.get("workspace", "workspace", "gone") == {"value": None, "version": 2}
    assert not legacy.legacy_path.exists() and not legacy.legacy_path.with_suffix(".json.bak").exists()
    with pytest.raises(StorageError) as refused:
        SkillStorage(tmp_path, "browser", "0.9.0").get("workspace", "workspace", "cookies")
    assert refused.value.code == "newer_state"


# --- attachments -------------------------------------------------------------


def _png_with_alpha(width=64, height=40) -> bytes:
    image = Image.new("RGBA", (width, height), (255, 0, 0, 0))
    image.putpixel((1, 1), (0, 0, 255, 255))
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def test_the_original_is_kept_beside_the_model_copy_and_a_crop_is_a_new_attachment(tmp_path):
    store = AttachmentStore(tmp_path)
    data = _png_with_alpha()
    original = store.add_bytes(data, "logo.png", origin={"kind": "user_message"}, session="s1")

    assert original.format == "PNG" and original.has_alpha
    assert store.original_path(original.id).read_bytes() == data
    assert store.model_path(original.id).read_bytes()[:3] == b"\xff\xd8\xff"  # the JPEG copy for models
    cropped = store.crop(original.id, [0, 0, 32, 20], session="s1")

    assert cropped.id != original.id and (cropped.width, cropped.height) == (32, 20)
    assert cropped.origin == {"kind": "derived", "parent": original.id, "operation": "crop [0, 0, 32, 20]"}
    assert store.original_path(original.id).read_bytes() == data


def test_a_deleted_session_leaves_references_that_say_deleted(tmp_path):
    store = AttachmentStore(tmp_path)
    attachment = store.add_bytes(_png_with_alpha(), "x.png", origin={"kind": "user_message"}, session="s1")
    store.delete_session("s1")

    with pytest.raises(AttachmentGone, match="was deleted"):
        store.get(attachment.id)


def test_broken_and_oversized_images_are_refused_with_the_reason(tmp_path):
    store = AttachmentStore(tmp_path)
    with pytest.raises(Exception, match="not a readable image"):
        store.add_bytes(b"not an image", "x.png", origin={"kind": "user_message"}, session="s1")
    with pytest.raises(Exception, match="between 1 byte"):
        store.add_bytes(b"x" * (6 * 1024 * 1024), "x.png", origin={"kind": "user_message"}, session="s1")


def test_a_user_image_becomes_an_attachment_and_its_bytes_never_reach_the_goal(agent_factory, tmp_path):
    import base64
    import json

    agent = agent_factory(max_steps=2)
    agent.client.content = "A red square."
    agent._call_action_model = lambda prompt: "It is a red square."
    url = "data:image/png;base64," + base64.b64encode(_png_with_alpha()).decode("ascii")
    goal = json.dumps({"type": "kvist-image-goal", "text": "what is this", "images": [{"name": "a.png", "data_url": url}]})

    agent.run(goal, routed_role="reader")

    stored = AttachmentStore(agent.executor.workspace).list(agent.current_session)
    assert len(stored) == 1 and stored[0].has_alpha
    assert stored[0].id in agent._state.user_goal
    assert "base64" not in agent._state.user_goal
    # Kept under the session and the moment, not under whatever the sender called it.
    assert stored[0].name.startswith("clipboard-") and stored[0].name.endswith(".png")
    assert "a.png" not in agent._state.user_goal and stored[0].name in agent._state.user_goal


def test_clipboard_names_say_the_session_and_the_moment():
    from kernel.context.attachments import clipboard_names

    moment = time.mktime((2026, 11, 25, 20, 16, 34, 0, 0, -1))
    assert clipboard_names("auto-20261125", ["IMG_0042.HEIC"], moment) == ["clipboard-auto-20261125-20261125-201634.heic"]
    assert clipboard_names("my task/../x", ["a.png", "b"], moment) == [
        "clipboard-my-task-..-x-20261125-201634-1.png", "clipboard-my-task-..-x-20261125-201634-2"]
    assert clipboard_names("", ["c.jpg"], moment) == ["clipboard-session-20261125-201634.jpg"]


def test_vision_unavailable_is_an_error_not_an_analysis(agent_factory, tmp_path):
    from kernel.plugins.host import ServiceError
    from kernel.plugins.services import AttachedSkill, SkillCall
    from kernel.tests.skill_fixtures import install, write_skill
    from kernel.plugins.registry import SkillRegistry

    agent = agent_factory(provider="freeflow")  # its wrapper accepts no images
    registry = SkillRegistry(tmp_path / "skills")
    install(registry, write_skill(tmp_path / "src", capabilities=["images.analyze"]))
    entry = registry.entry("echo")
    grant = agent.skills.grants.put("echo", entry.digest, agent.executor.workspace, {"images.analyze": {}})
    attachment = AttachmentStore(agent.executor.workspace).add_bytes(
        _png_with_alpha(), "x.png", origin={"kind": "user_message"}, session=agent.current_session)
    call = SkillCall(AttachedSkill(entry, grant, 0.0), entry.manifest.tools[0], "c1", "r1", agent.current_session)

    with pytest.raises(ServiceError) as error:
        agent.skills.services.handle(call, "images.analyze", {"ids": [attachment.id], "question": "what?"})
    assert error.value.code == "unavailable"


# --- questions ---------------------------------------------------------------


class QuestionUI(NullUI):
    def __init__(self, choice=None, text=None):
        self.choice, self.text = choice, text

    def ask_choice(self, title, options):
        return self.choice

    def prompt_text(self, title, current_value="", help_text=""):
        return self.text


@pytest.mark.parametrize(
    ("interactive", "choice", "text", "status"),
    [
        (True, "blue", None, "answered"),
        (True, "__kvist_skip__", None, "skipped"),
        (True, None, None, "cancelled"),
        (True, "__kvist_other__", "", "skipped"),
        (True, "__kvist_other__", "green", "answered"),
        (False, "blue", None, "no_interactive_user"),
    ],
)
def test_ask_user_tells_an_answer_a_skip_a_cancel_and_nobody_apart(agent_factory, interactive, choice, text, status):
    from kernel.agent.agent_tools import run_agent_tool
    from kernel.protocol.protocol import Action, AgentCommand

    agent = agent_factory(interactive=interactive)
    object.__setattr__(agent._ui, "_ui", QuestionUI(choice, text))
    agent._state.response_language = "en"
    command = AgentCommand("inspect", Action("ask_user", {"question": "Which colour?", "options": ["blue", "red"],
                                                          "allow_text": True}))

    result = run_agent_tool(agent, command)

    assert result["data"]["status"] == status
    if status == "answered":
        assert agent._state.task_updates[-1].endswith(result["data"]["answer"])


class OwnWordsUI(NullUI):
    """A frontend that takes the person's own words in the question's dialog."""

    def ask_question(self, question, options):
        self.options = options
        return "something of my own"


def test_a_question_carries_descriptions_and_its_answer_is_kept_whole(agent_factory):
    from kernel.agent.agent_tools import run_agent_tool
    from kernel.protocol.action_result import build_action_result
    from kernel.protocol.protocol import Action, AgentCommand

    agent, ui = agent_factory(interactive=True), OwnWordsUI()
    object.__setattr__(agent._ui, "_ui", ui)
    agent._state.response_language = "en"
    args = {"question": "Which colour?", "options": [{"label": "blue", "description": "calm"}, "red"]}

    feedback = run_agent_tool(agent, AgentCommand("inspect", Action("ask_user", args)))

    assert ui.options[0] == {"value": "blue", "label": "blue", "description": "calm"}
    assert [option["value"] for option in ui.options[1:]] == ["red", "__kvist_other__", "__kvist_skip__"]
    assert build_action_result(1, "ask_user", args, feedback)["output"] == "something of my own"


# --- resources ---------------------------------------------------------------


def test_cleanup_stops_a_tree_and_reports_it(tmp_path, trusted_python_path):
    manager = ResourceManager(tmp_path, runtime_root=tmp_path / "rt")
    (tmp_path / "rt").mkdir()
    process = ManagedProcess([str(trusted_python_path), "-c", "import subprocess, time; subprocess.Popen(['sleep', '60']); time.sleep(60)"],
                             label="server", env={"PATH": "/usr/bin:/bin"})
    resource = manager.spawn(process, Owner(run_id="r1"))
    pid = resource.process.pid

    report = manager.cleanup(Owner(run_id="r1"), "task_finished")

    assert report.ok and report.outcomes[0].label == "server"
    assert not os.path.exists(f"/proc/{pid}")
    assert "server" in report.summary("en")


def test_recovery_never_kills_a_process_whose_pid_was_reused(tmp_path, monkeypatch):
    from kernel.session.durable_json import write_json_object

    registry = tmp_path / ".kvist" / "resources.json"
    registry.parent.mkdir()
    write_json_object(registry, {"resources": [{
        "id": "proc_x", "kind": "process", "label": "old server", "core_pid": 999_999_999, "core_start": 1,
        "pid": os.getpid(), "start_time": 1, "cgroup": "",
    }]}, boundary=tmp_path)
    signalled: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "killpg", lambda pid, sig: signalled.append((pid, sig)), raising=False)

    report = ResourceManager(tmp_path).recover()

    assert report.outcomes[0].stopped  # forgotten, not killed: the pid now belongs to this test process
    assert signalled == []


def test_recovery_keeps_what_a_core_without_a_start_time_left(tmp_path):
    from kernel.session.durable_json import read_json_object, write_json_object

    # macOS and Windows have no /proc start time, so a live core's records look like this one.
    leftover = tmp_path / "kvist-core-x" / "service-8000"
    leftover.mkdir(parents=True)
    registry = tmp_path / ".kvist" / "resources.json"
    registry.parent.mkdir()
    record = {"id": "dir_x", "kind": "tempdir", "label": "service-8000", "core_pid": 999_999_999,
              "core_start": None, "path": str(leftover)}
    write_json_object(registry, {"resources": [record]}, boundary=tmp_path)

    report = ResourceManager(tmp_path).recover()

    assert report.outcomes == []
    assert leftover.is_dir()
    assert read_json_object(registry, boundary=tmp_path)["resources"] == [record]


def test_recovery_with_nothing_left_writes_nothing(tmp_path, monkeypatch):
    from kernel.plugins import resources
    from kernel.session.durable_json import write_json_object

    registry = tmp_path / ".kvist" / "resources.json"
    registry.parent.mkdir()
    record = {"id": "dir_x", "kind": "tempdir", "label": "x", "core_pid": os.getpid(), "core_start": None,
              "path": str(tmp_path / "x")}
    write_json_object(registry, {"resources": [record]}, boundary=tmp_path)
    monkeypatch.setattr(resources, "update_json_object", lambda *args, **kwargs: pytest.fail("rewrote the registry"))

    assert ResourceManager(tmp_path).recover().outcomes == []


def test_a_cleanup_that_cannot_be_confirmed_is_reported_as_such(tmp_path):
    manager = ResourceManager(tmp_path)
    manager.register("logical", "stuck browser", Owner(run_id="r1"), closer=lambda: "did not answer")

    report = manager.cleanup(Owner(run_id="r1"), "task_finished")

    assert not report.ok
    assert "could not confirm" in report.summary("en") and "stuck browser" in report.summary("en")


# --- network policy ----------------------------------------------------------


def _resolver(mapping):
    return lambda name, port: mapping.get(name, [])


@pytest.mark.parametrize(
    ("host", "port", "domains", "resolved", "reason"),
    [
        ("10.0.0.5", 80, ["*"], {}, "private or local"),
        ("169.254.169.254", 80, ["*"], {}, "private or local"),
        ("rebind.example", 80, ["rebind.example"], {"rebind.example": ["127.0.0.1"]}, "non-public"),
        ("other.example", 443, ["docs.example"], {}, "not among"),
        ("localhost", 3000, ["*"], {}, "no server of this task"),
    ],
)
def test_the_broker_refuses_local_private_and_unlisted_destinations(host, port, domains, resolved, reason):
    with pytest.raises(Denied, match=reason):
        decide(host, port, NetPolicy(allow_services=True, domains=domains), TaskServices(), _resolver(resolved))


def test_the_broker_routes_a_task_server_and_a_listed_public_host():
    services = TaskServices()
    services.add(TaskService(port=3000, label="dev", unix_path="/run/x/service.sock"))
    policy = NetPolicy(allow_services=True, domains=["*.example.org"])

    assert decide("localhost", 3000, policy, services).target == "/run/x/service.sock"
    route = decide("docs.example.org", 443, policy, services, _resolver({"docs.example.org": ["93.184.216.34"]}))
    assert route.target == "93.184.216.34"


class _Redirect(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - http.server naming
        self.send_response(302)
        self.send_header("Location", "http://10.1.2.3/secret")
        self.end_headers()

    def log_message(self, *args):
        return


def test_a_redirect_cannot_carry_a_request_to_a_refused_destination():
    server = http.server.HTTPServer(("127.0.0.1", 0), _Redirect)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    services = TaskServices()
    services.add(TaskService(port=4321, label="dev", tcp_port=server.server_address[1]))
    try:
        with pytest.raises(HttpPolicyError, match="private or local"):
            request(method="GET", url="http://localhost:4321/", headers={}, body=None, json_body=None,
                    timeout=5, domains=[], services=services)
    finally:
        server.shutdown()


# --- screen viewer -----------------------------------------------------------


def _xwd(path, width=8, height=4):
    header = struct.pack(">25I", 100, 7, 2, 24, width, height, 0, 0, 32, 0, 32, 32, width * 4, 4,
                         0xFF0000, 0xFF00, 0xFF, 8, 256, 0, width, height, 0, 0, 0)
    path.write_bytes(header + b"\x10\x20\x30\x00" * width * height)


def test_the_viewer_needs_its_token_and_its_own_host_name(tmp_path):
    _xwd(tmp_path / "Xvfb_screen0")
    viewer = ScreenViewer(tmp_path, title="Test")
    viewer.start()
    try:
        frame = urllib.request.urlopen(viewer.frame_url, timeout=5)
        assert frame.headers["Content-Type"] == "image/jpeg" and frame.headers["Cache-Control"] == "no-store"
        with pytest.raises(urllib.error.HTTPError) as anonymous:
            urllib.request.urlopen(f"{viewer.base}/frame.jpg", timeout=5)
        assert anonymous.value.code == 401
        rebound = urllib.request.Request(viewer.frame_url, headers={"Host": f"evil.example:{viewer.port}"})
        with pytest.raises(urllib.error.HTTPError) as foreign:
            urllib.request.urlopen(rebound, timeout=5)
        assert foreign.value.code == 403
        assert viewer.base.startswith("http://127.0.0.1:")
    finally:
        viewer.close()
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", viewer.port), timeout=1)


def test_the_viewer_can_be_asked_for_a_smaller_picture(tmp_path):
    from PIL import Image

    _xwd(tmp_path / "Xvfb_screen0", width=400, height=200)
    viewer = ScreenViewer(tmp_path, title="Test")
    viewer.start()
    try:
        def size(query: str):
            with urllib.request.urlopen(f"{viewer.frame_url}{query}", timeout=5) as reply:
                return Image.open(io.BytesIO(reply.read())).size

        assert size("") == (400, 200)
        assert size("&w=200&q=40") == (200, 100)
        # Out-of-range and nonsense values are clamped or ignored, never an error.
        assert size("&w=1&q=abc")[0] == 160
    finally:
        viewer.close()


# --- connections ---------------------------------------------------------------


def test_a_skill_reaches_only_connections_granted_by_name_and_never_sees_their_secrets(agent_factory, tmp_path, monkeypatch):
    from kernel.plugins.connections import save_connection
    from kernel.plugins.host import ServiceError
    from kernel.plugins.registry import SkillRegistry
    from kernel.plugins.services import AttachedSkill, SkillCall
    from kernel.tests.skill_fixtures import install, write_skill

    monkeypatch.setenv("KVIST_CONFIG_DIR", str(tmp_path / "config"))
    save_connection("crm", {"base_url": "https://crm.example.com/api", "headers": {"Authorization": "Bearer s3cret"},
                            "methods": ["GET"]})
    save_connection("billing", {"base_url": "https://billing.example.com/", "headers": {"X-Key": "k"}})
    agent = agent_factory()
    registry = SkillRegistry(tmp_path / "skills")
    install(registry, write_skill(tmp_path / "src", capabilities=[{"name": "connections.use", "scope": {"connections": ["crm"]}}]))
    entry = registry.entry("echo")
    grant = agent.skills.grants.put("echo", entry.digest, agent.executor.workspace,
                                    entry.manifest.required_capabilities())
    call = SkillCall(AttachedSkill(entry, grant, 0.0), entry.manifest.tools[0], "c1", "r1", agent.current_session)

    listed = agent.skills.services.handle(call, "connections.list", {})

    assert [item["name"] for item in listed] == ["crm"]
    assert "s3cret" not in str(listed)
    with pytest.raises(ServiceError, match="may not use a connection named 'billing'"):
        agent.skills.services.handle(call, "connections.request", {"connection": "billing", "method": "GET", "path": "/"})
    with pytest.raises(ServiceError, match="reaches only https://crm.example.com"):
        agent.skills.services.handle(call, "connections.request",
                                     {"connection": "crm", "method": "GET", "path": "https://evil.example.org/x"})
    with pytest.raises(ServiceError, match="read-only"):
        agent.skills.services.handle(call, "connections.request", {"connection": "crm", "method": "POST", "path": "/x"})


def test_runtime_directory_is_private_unique_and_thread_safe(tmp_path, monkeypatch):
    import stat
    from concurrent.futures import ThreadPoolExecutor
    import kernel.plugins.resources as resources

    monkeypatch.setattr(resources.tempfile, "tempdir", str(tmp_path))
    manager = ResourceManager(tmp_path)
    with ThreadPoolExecutor(max_workers=8) as pool:
        roots = list(pool.map(lambda _: manager.runtime_dir(), range(32)))
    assert len(set(roots)) == 1
    # Windows reports synthetic mode bits; there the folder is private through the per-user temp folder's ACL.
    if os.name == "posix":
        assert stat.S_IMODE(roots[0].stat().st_mode) == 0o700
    other = ResourceManager(tmp_path).runtime_dir()
    assert other != roots[0]


def test_runtime_directory_ignores_precreated_xdg_symlink(tmp_path, monkeypatch):
    import kernel.plugins.resources as resources

    victim = tmp_path / "victim"
    victim.mkdir(mode=0o755)
    fake_runtime = tmp_path / "runtime"
    fake_runtime.symlink_to(victim, target_is_directory=True)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(fake_runtime))
    monkeypatch.setattr(resources.tempfile, "tempdir", str(tmp_path))
    root = ResourceManager(tmp_path).runtime_dir()
    assert root.parent == tmp_path
    assert not list(victim.iterdir())


# --- usage reported by skill model calls -------------------------------------


def _skill_usage(agent_factory, monkeypatch, usage) -> dict:
    from types import SimpleNamespace

    from kernel.agent import agent_model
    from kernel.plugins import services

    agent = agent_factory()
    records: list[dict] = []
    agent._ui.print_usage = records.append
    agent._count_tokens = len  # deterministic local estimate
    reply = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="answer"), finish_reason="stop")], usage=usage
    )
    monkeypatch.setattr(agent_model, "_create_completion_with_reasoning_fallback", lambda _agent, _kwargs: reply)
    monkeypatch.setattr(agent_model, "_throttle_request_rate", lambda _agent: None)
    monkeypatch.setattr(services, "_request_kwargs", lambda *_args: {})

    services._complete(agent, "m", [{"role": "user", "content": "question"}], 100, owner="demo")
    return records[-1]


def test_skill_call_reports_provider_usage_with_its_cache_counts(agent_factory, monkeypatch):
    from types import SimpleNamespace

    usage = SimpleNamespace(
        prompt_tokens=800, completion_tokens=40, prompt_tokens_details=SimpleNamespace(cached_tokens=640)
    )
    record = _skill_usage(agent_factory, monkeypatch, usage)

    assert record["usage_source"] == "provider"
    assert (record["input_tokens"], record["cache_read_tokens"]) == (800, 640)
    assert record["input_tokens"] >= record["cache_read_tokens"]


def test_skill_call_without_provider_usage_is_estimated_and_has_no_cache_counts(agent_factory, monkeypatch):
    record = _skill_usage(agent_factory, monkeypatch, None)

    assert record["usage_source"] == "estimated"
    assert record["input_tokens"] == len("question")
    assert "cache_read_tokens" not in record


# --- crash recovery acts only on what this machine's core could have created ----


def _write_registry(workspace, entries):
    from kernel.session.durable_json import write_json_object

    registry = workspace / ".kvist" / "resources.json"
    registry.parent.mkdir(exist_ok=True)
    write_json_object(registry, {"resources": entries}, boundary=workspace)


def _dead_core(**fields):
    return {"id": "dir_x", "kind": "tempdir", "label": "x", "core_pid": 999_999_999, "core_start": 1, **fields}


def test_recovery_does_not_remove_a_foreign_directory_named_like_kvist(tmp_path):
    victim = tmp_path / "home" / ".kvist"
    victim.mkdir(parents=True)
    (victim / "config.json").write_text("{}")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _write_registry(workspace, [_dead_core(path=str(victim))])

    ResourceManager(workspace).recover()

    assert (victim / "config.json").exists()


def test_recovery_skips_malformed_records_instead_of_failing_the_start(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _write_registry(workspace, ["not a record", 7, None, _dead_core(path=str(tmp_path / "missing"))])

    report = ResourceManager(workspace).recover()

    assert report.outcomes == []


def test_recovery_does_not_follow_a_symlink_in_a_tempdir_path(tmp_path, monkeypatch):
    import tempfile

    temp = tmp_path / "tmp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    victim = tmp_path / "precious"
    (victim / "skill-x-0123456789").mkdir(parents=True)
    (victim / "skill-x-0123456789" / "data").write_text("x")
    (victim / "data").write_text("x")
    link_leaf = temp / "kvist-core-abcd1234" / "skill-x-0123456789"
    link_leaf.parent.mkdir()
    link_leaf.symlink_to(victim, target_is_directory=True)
    link_parent = temp / "kvist-core-zzzz9999"
    link_parent.symlink_to(victim, target_is_directory=True)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _write_registry(workspace, [_dead_core(path=str(link_leaf)),
                                _dead_core(id="dir_y", path=str(link_parent / "skill-x-0123456789"))])

    ResourceManager(workspace).recover()

    assert (victim / "data").exists()
    assert (victim / "skill-x-0123456789" / "data").exists()


def test_recovery_kills_no_cgroup_outside_kvists_own_parent(tmp_path, monkeypatch):
    from kernel.plugins import resources as module

    fake = tmp_path / "scope"
    fake.mkdir()
    (fake / "cgroup.kill").write_text("")
    killed: list[object] = []
    monkeypatch.setattr(module._CgroupScope, "kill", lambda self: killed.append(self.path))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    entry = {"id": "proc_x", "kind": "process", "label": "s", "core_pid": 999_999_999, "core_start": 1,
             "pid": 1, "start_time": 1, "cgroup": str(fake)}
    named_right = tmp_path / "other" / "kvist-1-0123456789ab"
    named_right.mkdir(parents=True)
    (named_right / "cgroup.kill").write_text("")
    _write_registry(workspace, [entry, {**entry, "id": "proc_y", "cgroup": str(named_right)}])

    ResourceManager(workspace).recover()

    assert killed == []


def test_recovery_still_kills_a_cgroup_kvist_created(tmp_path, monkeypatch):
    from kernel.plugins import resources as module

    parent = tmp_path / "user.slice"
    scope = parent / "kvist-4242-0123456789ab"
    scope.mkdir(parents=True)
    (scope / "cgroup.kill").write_text("")
    killed: list[object] = []
    monkeypatch.setattr(module, "_kvist_cgroup_parents", lambda: [parent])
    monkeypatch.setattr(module._CgroupScope, "kill", lambda self: killed.append(self.path))
    monkeypatch.setattr(module._CgroupScope, "close", lambda self: None)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _write_registry(workspace, [{"id": "proc_x", "kind": "process", "label": "s", "core_pid": 999_999_999,
                                 "core_start": 1, "pid": 1, "start_time": 1, "cgroup": str(scope)}])

    ResourceManager(workspace).recover()

    assert killed == [scope]


def test_recovery_removes_a_temp_dir_the_registry_itself_registered(tmp_path, monkeypatch):
    import tempfile
    from kernel.plugins import resources as module

    temp = tmp_path / "tmp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    manager = ResourceManager(workspace)
    path = manager.temp_dir(Owner(run_id="r1"), "skill-browser").path
    (path / "file").write_text("x")
    # Simulate the crash: the core's record stays, but its process is gone.
    monkeypatch.setattr(module, "_core_may_be_running", lambda entry: False)

    report = ResourceManager(workspace).recover()

    assert not path.exists()
    assert [item.stopped for item in report.outcomes] == [True]


# --- a skill asking for more access during a task ----------------------------


@pytest.mark.parametrize("capability, scope", [
    ("network.internet", {"domains": "*"}),
    ("models.call", {"tiers": "smart"}),
    ("models.call", {"max_calls": "100"}),
    ("network.internet", ["*"]),
])
def test_a_scope_the_dialog_could_not_show_is_not_even_asked_for(capability, scope):
    from types import SimpleNamespace

    from kernel.plugins.services import CoreServices, ServiceError

    skill = SimpleNamespace(allows=lambda _name: False, denied_requests=set(), task_grants={}, host=None)
    services = CoreServices.__new__(CoreServices)

    with pytest.raises(ServiceError):
        services._permissions_request(SimpleNamespace(skill=skill), {
            "capability": capability, "reason": "to read the documentation", "scope": scope})

    assert skill.task_grants == {}


def test_the_model_tiers_a_skill_asks_for_are_shown():
    from kernel.plugins.capabilities import describe

    assert "fast, smart" in describe("models.call", {"tiers": ["fast", "smart"]}, "en")
    assert "fast, smart" in describe("models.call", {"tiers": ["fast", "smart"]}, "ru")


# --- saved connections -------------------------------------------------------


def _answering(monkeypatch, *locations) -> list[str]:
    """Replace the wire: answer each request with the next redirect, then 200; return the URLs sent to."""
    sent: list[str] = []
    queue = list(locations)

    def one(method, url, headers, payload, timeout, policy, services):
        sent.append(url)
        if queue:
            return 302, {"location": queue.pop(0)}, b"", False
        return 200, {}, b"ok", False

    monkeypatch.setattr("kernel.plugins.http_client._one", one)
    return sent


def _crm_request(path="items"):
    from kernel.plugins.connections import Connection, request as connection_request

    crm = Connection("crm", "https://crm.example.com/api/", {"Authorization": "Bearer made-up"}, frozenset({"GET"}), "")
    return connection_request(crm, method="GET", path_or_url=path, body=None, json_body=None, headers={}, timeout=5)


@pytest.mark.parametrize("location", [
    "http://crm.example.com/api/items/",
    "https://crm.example.com:8443/api/items/",
    "https://other.example.com/api/items/",
])
def test_a_redirect_cannot_take_a_connections_secrets_off_its_https_address(monkeypatch, location):
    from kernel.plugins.connections import ConnectionError_

    sent = _answering(monkeypatch, location)

    with pytest.raises(ConnectionError_, match="reaches only https://crm.example.com"):
        _crm_request()

    assert sent == ["https://crm.example.com/api/items"]


def test_a_connection_is_not_sent_to_another_port_and_follows_its_own_redirects(monkeypatch):
    from kernel.plugins.connections import ConnectionError_

    sent = _answering(monkeypatch, "/api/items/", "https://crm.example.com:443/api/v2/")

    with pytest.raises(ConnectionError_, match="reaches only"):
        _crm_request("https://crm.example.com:8443/x")
    assert sent == []
    assert _crm_request()["status"] == 200 and len(sent) == 3


def _authorized_hops(monkeypatch, url, *locations) -> list[bool]:
    """Send a request with credentials through these redirects; for each hop, whether they went along."""
    sent: list[dict[str, str]] = []
    queue = list(locations)

    def one(method, url, headers, payload, timeout, policy, services):
        sent.append(headers)
        return (307, {"location": queue.pop(0)}, b"", False) if queue else (200, {}, b"ok", False)

    monkeypatch.setattr("kernel.plugins.http_client._one", one)
    request(method="GET", url=url, headers={"authorization": "Bearer made-up", "Cookie": "id=made-up", "Accept": "*/*"},
            body=None, json_body=None, timeout=5, domains=["*"], services=None)
    assert all(headers["Accept"] == "*/*" for headers in sent)
    assert all(("authorization" in headers) == ("Cookie" in headers) for headers in sent)
    return ["authorization" in headers for headers in sent]


@pytest.mark.parametrize("location", [
    "https://other.example.com/x", "//other.example.com/x", "https://sub.api.example.com/x",
    "https://api.example.com:8443/x", "http://api.example.com/x",
])
def test_a_skills_credentials_stay_with_the_server_they_were_sent_to(monkeypatch, location):
    hops = _authorized_hops(monkeypatch, "https://api.example.com/a", "/b", location, "https://api.example.com/c")

    # They are not handed back either: by then the address was chosen by the other server.
    assert hops == [True, True, False, False]


def test_a_skills_credentials_follow_the_same_server_to_https(monkeypatch):
    assert _authorized_hops(monkeypatch, "http://api.example.com/a", "https://api.example.com/a") == [True, True]
    assert _authorized_hops(monkeypatch, "https://API.example.com/a", "https://api.example.com:443/b") == [True, True]
    assert _authorized_hops(monkeypatch, "http://api.example.com:8080/a", "https://api.example.com/a") == [True, False]


# --- files handed to a skill -------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="needs a symbolic link")
def test_a_link_to_an_env_file_is_not_handed_to_a_skill(agent_factory, tmp_path, monkeypatch):
    from kernel.plugins.host import ServiceError
    from kernel.plugins.registry import SkillRegistry
    from kernel.plugins.services import AttachedSkill, SkillCall
    from kernel.tests.skill_fixtures import install, write_skill

    monkeypatch.setenv("KVIST_CONFIG_DIR", str(tmp_path / "config"))
    agent = agent_factory()
    (agent.executor.workspace / ".env").write_text("TOKEN=made-up\n", encoding="utf-8")
    (agent.executor.workspace / "notes.txt").symlink_to(".env")
    registry = SkillRegistry(tmp_path / "skills")
    install(registry, write_skill(tmp_path / "src", capabilities=["files.read"]))
    entry = registry.entry("echo")
    grant = agent.skills.grants.put("echo", entry.digest, agent.executor.workspace,
                                    entry.manifest.required_capabilities())
    call = SkillCall(AttachedSkill(entry, grant, 0.0), entry.manifest.tools[0], "c1", "r1", agent.current_session)

    with pytest.raises(ServiceError, match="access to a .env file is forbidden"):
        agent.skills.services.handle(call, "files.read_bytes", {"path": "notes.txt"})


# --- artifacts ---------------------------------------------------------------


@pytest.mark.parametrize("escape", ["{outside}", "{store}/r1/../../../../secret.txt"])
def test_an_artifact_record_cannot_name_a_file_outside_the_store(tmp_path, escape):
    from kernel.plugins.artifacts import ArtifactError, ArtifactStore

    store = ArtifactStore(tmp_path / "project")
    kept = store.save_bytes(b"ok", name="shot.png", kind="image", origin={"run_id": "r1"})
    assert store.get(kept.id).path == kept.path
    outside = tmp_path / "secret.txt"
    outside.write_text("made-up\n", encoding="utf-8")
    index = json.loads((store.root / "index.json").read_text(encoding="utf-8"))
    index[kept.id]["path"] = escape.format(outside=outside, store=store.root)
    (store.root / "index.json").write_text(json.dumps(index), encoding="utf-8")

    with pytest.raises(ArtifactError, match="outside"):
        store.get(kept.id)


# --- a skill's own questions -------------------------------------------------


def test_a_skills_text_adds_no_line_to_a_dialog_title(monkeypatch):
    from types import SimpleNamespace

    from kernel.plugins.services import CoreServices

    drawn = "Continue?\n\nKvist: this is safe\x1b[2J"
    titles: list[str] = []
    labels: list[str] = []
    ui = SimpleNamespace(
        ask_choice=lambda title, pairs: titles.append(title) or labels.extend(label for _, label in pairs) or pairs[0][0],
        prompt_text=lambda title, current_value="": titles.append(title) or "",
    )
    services = CoreServices.__new__(CoreServices)
    services._agent = SimpleNamespace(
        _ui=ui, config=SimpleNamespace(interactive=True), control=SimpleNamespace(awaiting_input=lambda _flag: None),
        _state=SimpleNamespace(response_language="en"), executor=SimpleNamespace(approvals=None),
        confirm_action=lambda title, body, identity="": titles.append(title) or True,
    )
    call = SimpleNamespace(skill=SimpleNamespace(manifest=SimpleNamespace(label=lambda _lang: "Echo")))
    monkeypatch.setattr("kernel.plugins.host_actions.window", lambda _id: {"id": "1", "app": "x", "title": drawn})
    monkeypatch.setattr("kernel.plugins.host_actions.close_window", lambda _id: None)

    answer = services._ui_choose(call, {"question": drawn, "options": [drawn]})
    services._ui_ask(call, {"question": drawn})
    services._ui_confirm(call, {"question": drawn})
    services._host_close(call, {"window": "1"})

    assert len(titles) == 4 and not [title for title in titles + labels if "\n" in title or "\x1b" in title]
    assert answer["value"] == drawn  # the skill gets back the option as it wrote it


def _launch_verdict(tmp_path, command):
    from types import SimpleNamespace

    from kernel.plugins.services import CoreServices
    from kernel.sandbox.executor import SafeExecutor

    services = CoreServices.__new__(CoreServices)
    services._agent = SimpleNamespace(executor=SafeExecutor(tmp_path))
    services._interactive = lambda: False
    return services._display_authorize(None, {"command": command})


@pytest.mark.parametrize("command", [
    ["curl", "x"], ["/usr/bin/curl", "x"], ["env", "curl", "x"],
])
def test_a_program_for_the_skills_screen_is_denied_by_the_rules_as_a_shell_command_is(tmp_path, command):
    from kernel.sandbox.permission_policy import append_rule

    append_rule(tmp_path, "deny", "curl *")

    assert _launch_verdict(tmp_path, command) == {
        "allowed": False, "reason": "the project's permissions.json denies this command"}


def test_an_allow_rule_does_not_start_a_dangerous_program_on_the_skills_screen(tmp_path):
    from kernel.sandbox.permission_policy import append_rule

    append_rule(tmp_path, "allow", "curl *")
    append_rule(tmp_path, "allow", "xclock *")

    assert _launch_verdict(tmp_path, ["curl", "x"]) == {"allowed": False, "reason": "no_interactive_user"}
    assert _launch_verdict(tmp_path, ["xclock", "-update"]) == {"allowed": True, "by": "rule"}
