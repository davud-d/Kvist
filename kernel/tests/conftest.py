from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.text import Text

from kernel.agent.native_tools import text_protocol_messages
from kernel.agent.agent import LocalAgent
from kernel.agent.agent_state import AgentConfig
from kernel.sandbox.executor import SafeExecutor
from kernel.protocol.protocol import Action, AgentCommand
from kernel.sandbox.terminal import (
    _controlled_child_path,
    _is_trusted_system_executable,
)


def last_json_line(completed) -> dict:
    """The JSON object a child script printed last; a failure shows all of its output."""
    lines = completed.stdout.strip().splitlines()
    try:
        return json.loads(lines[-1])
    except (IndexError, json.JSONDecodeError) as error:
        raise AssertionError(
            f"no JSON on the last stdout line.\n--- stdout:\n{completed.stdout}"
            f"\n--- stderr:\n{completed.stderr}"
        ) from error


def _system_binary(name: str) -> str:
    """Path of a system binary: /usr/bin on Linux, /bin on macOS (no /usr/bin/bash there)."""
    for directory in ("/usr/bin", "/bin"):
        candidate = os.path.join(directory, name)
        if os.path.exists(candidate):
            return candidate
    return os.path.join("/usr/bin", name)


SYSTEM_BASH = _system_binary("bash")
SYSTEM_SH = _system_binary("sh")
SYSTEM_CAT = _system_binary("cat")

requires_posix = pytest.mark.skipif(
    os.name != "posix",
    reason="POSIX-specific behavior (permission bits, Unix-only commands, "
    "process groups, symlinks) not exercised on Windows",
)


class AllowAllApprovals:
    """An approval gate that always says yes, for a test that is not about approvals.

    On Windows a path's mode bits cannot say "only an admin writes this", so
    no executable reaches trusted-system status and every allowlisted command
    stops at the executable-origin approval gate — which raises instead of
    answering when stdin is not a TTY.
    """

    def confirm_command(self, command: list[str], reason: str) -> bool:
        return True

    def confirm(self, title: str, body: str, question: str) -> bool:
        return True

    def commit_remembered_rule(self) -> None:
        pass

    def waiting_confirm_command(self) -> None:
        return None


class CommandOnlyApprovals(AllowAllApprovals):
    """Approve individual test commands without saving project allow rules.

    Inject explicitly into execution tests, never into approval/denial tests.
    This replaces only the human answer; validation and sandboxing stay real.
    """

    def confirm(self, title: str, body: str, question: str) -> bool:
        return False


class NullUI:
    def start_live(self):
        pass

    def stop_live(self):
        pass

    def update_live(self, *args, **kwargs):
        pass

    def print_plan(self, *args, **kwargs):
        pass

    def print_step_header(self, *args, **kwargs):
        pass

    @contextlib.contextmanager
    def live_markdown(self):
        def update(message):
            _ = message

        update.reasoning = lambda message: None
        yield update

    def print_final(self, *args, **kwargs):
        pass

    def render_user_markdown(self, message, fallback_style=""):
        _ = fallback_style
        return Text(message)

    def print_user_markdown(self, *args, **kwargs):
        pass

    def print_sandbox_notice(self, *args, **kwargs):
        pass

    def print_result(self, *args, **kwargs):
        pass

    def print_error(self, *args, **kwargs):
        pass

    def debug_print(self, *args, **kwargs):
        pass


class NullPerfLogger:
    def log_api_request(self, **kwargs):
        pass

    def log_render(self, **kwargs):
        pass

    def log_event_loop_lag(self, **kwargs):
        pass

    def flush(self):
        pass

    def close(self):
        pass


class FakeLLMClient:
    def __init__(self, content: str = '{"ok": true}', stream_chunks: list[str] | None = None):
        self.requests: list[dict] = []
        self.content = content
        self.stream_chunks = stream_chunks or []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.requests.append(kwargs)
        if kwargs.get("stream"):
            return [
                SimpleNamespace(
                    choices=[
                        SimpleNamespace(delta=SimpleNamespace(content=chunk))
                    ]
                )
                for chunk in self.stream_chunks
            ]
        return SimpleNamespace(
            choices=[
                SimpleNamespace(message=SimpleNamespace(content=self.content))
            ]
        )


@pytest.fixture(autouse=True)
def _isolate_home(request, monkeypatch, tmp_path):
    """Redirect every test's notion of the user's home directory into tmp_path.

    Without this, a test that reaches user_config.py (directly or through
    build_agent/main.py) reads and writes the real ``~/.kvist/config.json`` on
    the machine running the suite — nondeterministic across machines and
    liable to corrupt the developer's own saved settings. ``Path.home()`` is
    patched too, alongside the env vars, in case some future call site caches
    it instead of re-deriving it from HOME/USERPROFILE per call.

    Exception: tests marked ``live_llm`` (tests/test_role_router_live.py)
    intentionally read the real ``~/.kvist/config.json`` to exercise a live
    provider, so this fixture is a no-op for them.
    """
    if request.node.get_closest_marker("live_llm") is not None:
        return
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    # On POSIX user_home() reads the passwd entry and ignores HOME, so tmp_path is never "the home
    # directory" of a test workspace there. Windows has only USERPROFILE, which this fixture just
    # pointed at tmp_path, so every test workspace would count as the home and run outside the sandbox.
    monkeypatch.setattr("kernel.sandbox.terminal.user_home", lambda: None)


@pytest.fixture(autouse=True)
def _no_kept_model_lists():
    """A model list this process kept for one test must not answer the next one."""
    from kernel.llm import model_list_cache

    model_list_cache.forget_memory()
    yield
    model_list_cache.forget_memory()


@pytest.fixture(autouse=True)
def _no_price_download(monkeypatch):
    """Every agent a test builds would otherwise ask LiteLLM's repository for the price file."""
    from kernel.llm import price_source

    def offline() -> dict:
        raise OSError("tests do not touch the network")

    monkeypatch.setattr(price_source, "_download", offline)


@pytest.fixture(autouse=True)
def _no_model_name_download(monkeypatch):
    """The same for the model names of models.dev; the names one test kept must not reach the next."""
    from kernel.llm import model_name_source, model_names

    def offline(etag: str) -> tuple[None, str]:
        raise OSError("tests do not touch the network")

    monkeypatch.setattr(model_name_source, "_download", offline)
    model_names.forget_kept()
    yield
    model_names.forget_kept()


@pytest.fixture(autouse=True)
def _shared_tiktoken_cache(monkeypatch):
    """Kvist keeps tiktoken's table under the config folder, which every test isolates; an empty one there would
    send each run to the network. Tests share tiktoken's own default cache instead."""
    monkeypatch.setenv(
        "TIKTOKEN_CACHE_DIR",
        os.environ.get("TIKTOKEN_CACHE_DIR") or os.path.join(tempfile.gettempdir(), "data-gym-cache"),
    )


@pytest.fixture(autouse=True)
def _no_trajectory_recording(monkeypatch):
    """A developer collecting training data sets KVIST_TRAJECTORY_DIR in their shell; fake runs must not land in it."""
    monkeypatch.delenv("KVIST_TRAJECTORY_DIR", raising=False)


@pytest.fixture(autouse=True)
def _short_config_dir_for_daemon_sockets(request, monkeypatch):
    """A Unix socket path is limited to about 100 bytes, and macOS puts pytest's tmp_path far past that.

    The ssh tests that start a daemon on a socket under the config folder get a short folder instead. The real-sshd
    modules are left alone: their server side is told its own config folder explicitly.
    """
    module = request.module.__name__.rsplit(".", 1)[-1]
    if os.name != "posix" or not module.startswith("test_ssh_") or module in {"test_ssh_real_sshd", "test_ssh_install"}:
        yield
        return
    folder = Path(tempfile.mkdtemp(prefix="kv", dir="/tmp")).resolve()  # macOS: /tmp is a link, and storage compares real paths
    monkeypatch.setenv("KVIST_CONFIG_DIR", str(folder))
    yield
    shutil.rmtree(folder, ignore_errors=True)


@pytest.fixture(autouse=True)
def _openssh_is_the_default_client_in_ssh_tests(request, monkeypatch):
    """A Windows computer without ssh would pick plink by itself; a test that wants plink says so (it sets KVIST_SSH after this)."""
    if request.module.__name__.rsplit(".", 1)[-1].startswith("test_ssh_"):
        monkeypatch.setenv("KVIST_SSH", "ssh")


@pytest.fixture(autouse=True)
def _never_start_the_tray(monkeypatch):
    """Keep any agent a test builds from launching the real tray daemon.

    ``main()`` marks the process as a terminal host in ``os.environ`` itself, so
    the marker would leak into every later test; each leaked agent would start
    an Electron process under the test's temporary HOME, where the daemon's
    single-instance lock does not see the others. The launcher is replaced by
    a command that exits at once, and the marker is removed after the test.
    """
    monkeypatch.setenv("KVIST_TRAY_CMD", json.dumps(["true"]))
    monkeypatch.delenv("KVIST_TRAY_HOST", raising=False)
    yield
    os.environ.pop("KVIST_TRAY_HOST", None)


@pytest.fixture(autouse=True)
def _never_open_the_computer_to_phones(monkeypatch):
    """A test that builds an agent must not start the web controller for phones (a port, a beacon, a window)."""
    monkeypatch.setenv("KVIST_PHONE", "0")


@pytest.fixture(autouse=True)
def _close_cached_sqlite_connections():
    """The memory and skill-storage stores keep one connection per path open for the thread's life.

    Every test uses a fresh tmp path, so over a whole run they pile up (3 descriptors each: database,
    WAL, shared memory). NetBSD's select() refuses a descriptor past 256, which broke prompt_toolkit's
    input reader late in the run.
    """
    yield
    from kernel.memory import store as memory_store
    from kernel.plugins import storage as skill_storage

    memory_store.close_connections()
    skill_storage.close_connections()


@pytest.fixture(autouse=True)
def _walk_for_secrets_in_python(monkeypatch):
    """Tests count process spawns and fake the filesystem under the walk; test_secret_walk_native.py runs the program."""
    from kernel.sandbox import secret_paths

    monkeypatch.setattr(secret_paths, "_native_targets", lambda workspace: None)


@pytest.fixture(autouse=True)
def _find_files_in_python(monkeypatch):
    """find_files' native walk skips .gitignored files; test_find_files_native.py runs the program."""
    from kernel.sandbox.executor import SafeExecutor

    monkeypatch.setattr(SafeExecutor, "_native_find_files", lambda self, base_dir, patterns: None)


@pytest.fixture(autouse=True)
def _disable_session_titles(monkeypatch):
    """Keep background session-title generation from firing in ordinary tests.

    ``LocalAgent._start_title_generation`` spawns a real daemon thread that
    calls the configured LLM client and writes the session document as soon
    as the first turn completes. Against ``FakeLLMClient`` that thread still
    races the test's own assertions and tmp_path teardown, which is a source
    of flakes unrelated to what a given test is checking. Tests that exercise
    the titler itself opt back in with ``monkeypatch.setenv("AGENT_SESSION_TITLES", "1")``.
    """
    monkeypatch.setenv("AGENT_SESSION_TITLES", "0")


@pytest.fixture(autouse=True)
def _disable_write_approval_gate(monkeypatch):
    """Tests run without a TTY; the overwrite gate would deny every edit.

    Tests that exercise the gate itself re-enable it explicitly via
    AGENT_WRITE_APPROVAL=1.
    """
    monkeypatch.setenv("AGENT_WRITE_APPROVAL", "0")
    # General unit tests exercise policy/terminal behavior without depending
    # on the host's bwrap installation. Sandbox tests opt into auto/bwrap
    # explicitly when that behavior is under test.
    monkeypatch.setenv("AGENT_SANDBOX_MODE", "workspace")
    monkeypatch.setenv("AGENT_SANDBOX_NET", "deny")


def _find_trusted_system_python(tmp_path) -> tuple[str, Path] | None:
    controlled_path = _controlled_child_path(tmp_path)
    for name in ("python3", "python", "py"):
        found = shutil.which(name, path=controlled_path)
        if found is None:
            continue
        lookup = Path(found)
        try:
            resolved = lookup.resolve(strict=True)
        except OSError:
            continue
        if _is_trusted_system_executable(lookup, resolved):
            return name, resolved
    return None


@pytest.fixture
def trusted_python_name(tmp_path):
    """Return a Python command whose resolved binary passes terminal trust checks."""
    found = _find_trusted_system_python(tmp_path)
    if found is None:
        pytest.skip("no trusted system Python executable is available")
    name, _resolved = found
    return name


@pytest.fixture
def trusted_python_path(tmp_path):
    """Return the resolved path of a trusted-root system Python executable.

    Unlike ``trusted_python_name`` (a bare command for PATH lookup), this is
    the real target a venv launcher symlink must point at — CI runners that
    install Python outside the trusted system roots (e.g. hostedtoolcache)
    have no such binary, so tests depending on this fixture skip there.
    """
    found = _find_trusted_system_python(tmp_path)
    if found is None:
        pytest.skip("no trusted system Python executable is available")
    _name, resolved = found
    # macOS /usr/bin/python3 is an Xcode shim that looks its target up by the
    # name it is started under, so a venv symlink named "python" cannot start.
    probe = tmp_path / "python-launcher-probe"
    probe.symlink_to(resolved)
    started = subprocess.run(
        [str(probe), "-c", "pass"], capture_output=True, timeout=30, check=False
    )
    probe.unlink()
    if started.returncode != 0:
        pytest.skip("the trusted system Python cannot start through a differently named symlink")
    return resolved


def adopt_kvist(workspace) -> None:
    """Treat a ``.kvist`` a test made or planted by hand as the person's own, the way answering YES does.

    A link or a file named ``.kvist`` cannot be adopted; the test is then about what happens after the person decided,
    so the folder is only marked decided for this process.
    """
    from kernel.sandbox import workspace_state

    try:
        if workspace_state.classify(workspace) == workspace_state.FOREIGN:
            workspace_state.adopt(workspace)
        else:
            workspace_state.ensure(workspace)
    except workspace_state.ForeignStateError:
        workspace_state.mark_decided(workspace)


@pytest.fixture
def agent_factory(tmp_path):
    def build(**config_overrides):
        adopt_kvist(tmp_path)
        config_values = {
            "persist_logs": False,
            "cache_enabled": True,
            "api_request_interval": 0,
            "retry_base_delay": 0,
        }
        config_values.update(config_overrides)
        config = AgentConfig(**config_values)
        agent = LocalAgent(
            client=FakeLLMClient(),
            executor=SafeExecutor(tmp_path),
            config=config,
            ui=NullUI(),
        )
        agent._perf_logger = NullPerfLogger()
        return agent

    return build


def commands_from_response(text: str, language: str = "en") -> list[AgentCommand]:
    """A response read the way the runtime reads it; raises on the first call it would refuse."""
    from kernel.protocol.parser import build_command, parse_model_response, plan_step_for_calls

    response = parse_model_response(text)
    plan_step = plan_step_for_calls([call.name for call in response.calls], False)
    return [
        build_command(call, text=response.text, batch_id="batch", plan_step=plan_step, language=language)
        for call in response.calls
    ]


def make_command(action_type: str, args: dict, plan_step: str = "inspect", text: str = "") -> AgentCommand:
    return AgentCommand(plan_step=plan_step, action=Action(type=action_type, args=args), text=text)


def request_text(messages: list[dict]) -> str:
    """Everything a text-protocol request carries besides the system prompt."""
    return "\n\n".join(message["content"] for message in text_protocol_messages(messages)[1:])
