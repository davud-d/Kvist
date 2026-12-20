# -*- coding: utf-8 -*-
"""The core's fork server (kernel/zygote.py) against a client that speaks its wire form.

Each test runs a real zygote process with a stand-in entry in place of the core, so a fork, the descriptors
and the exit code are the real ones; Linux only.
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the fork server is Linux only")

SERVER = """
import json, os, sys, threading
sys.path.insert(0, {root!r})
from rich.console import Console
from kernel import zygote
console = Console()
import kernel.config.user_config as user_config

{prelude}

def entry():
    line = sys.stdin.readline()
    print(json.dumps({{
        "argv": sys.argv, "x": os.environ.get("X"), "cwd": os.getcwd(), "line": line.strip(), "pid": os.getpid(),
        "ppid": os.getppid(), "sid": os.getsid(0),
        "config": str(user_config.get_user_config_path()), "no_color": console.no_color, "width": console.width,
        "stdout": [sys.stdout.encoding, sys.stdout.errors], "stdin": [sys.stdin.encoding, sys.stdin.errors],
        "stderr": [sys.stderr.encoding, sys.stderr.errors], "threads": threading.active_count(),
    }}), flush=True)
    print("to stderr", file=sys.stderr, flush=True)
    if os.environ.get("HOLD"):
        sys.stdin.read()
    code = os.environ.get("EXIT", "0")
    if code == "raise":
        raise SystemExit("goodbye")
    return int(code)

raise SystemExit(zygote.serve(
    {path!r}, idle_seconds={idle}, check_seconds=0.2, preload=False, entry=entry{extra}))
"""


class Zygote:
    def __init__(self, tmp_path: Path, *, idle: float = 60, prelude: str = "", extra: str = "") -> None:
        # A short path: a socket's own limit is about a hundred bytes.
        self.folder = Path(os.environ.get("TMPDIR", "/tmp")) / f"zy-{os.getpid()}-{time.monotonic_ns() % 10**6}"
        self.path = str(self.folder / "z.sock")
        script = tmp_path / "server.py"
        script.write_text(SERVER.format(root=str(ROOT), path=self.path, idle=idle, prelude=prelude, extra=extra), encoding="utf-8")
        env = dict(os.environ)
        self.process = subprocess.Popen(
            [sys.executable, str(script)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
        )
        deadline = time.monotonic() + 15
        while not os.path.exists(self.path):
            if self.process.poll() is not None or time.monotonic() > deadline:
                raise AssertionError(f"zygote did not start: {self.process.stderr.read().decode()}")
            time.sleep(0.01)

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
        self.process.wait(10)
        self.process.stderr.close()
        if self.folder.exists():
            for child in self.folder.iterdir():
                child.unlink()
            self.folder.rmdir()


@pytest.fixture
def start(tmp_path):
    started: list[Zygote] = []

    def make(**options) -> Zygote:
        started.append(Zygote(tmp_path, **options))
        return started[-1]

    yield make
    for zygote in started:
        zygote.stop()


ARGV = [sys.executable, "script.py", "--frontend", "stdio-multi", "--workspace", "w"]


def ask(path: str, *, argv=None, env=None, cwd="/", fds=None, umask=0o022, raw: bytes | None = None):
    """One start as the gateway makes it; the pipes of the core and the connection."""
    stdin_r, stdin_w = os.pipe()
    stdout_r, stdout_w = os.pipe()
    stderr_r, stderr_w = os.pipe()
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    connection.settimeout(10)
    connection.connect(path)
    message = raw if raw is not None else json.dumps(
        {"argv": argv or ARGV, "env": env if env is not None else {"PATH": os.environ["PATH"]}, "cwd": cwd, "umask": umask}
    ).encode() + b"\n"
    sent = fds if fds is not None else [stdin_r, stdout_w, stderr_w]
    try:
        socket.send_fds(connection, [message], sent)
    except BrokenPipeError:
        # A zygote that refuses the connection may close it before the descriptors are sent.
        pass
    os.close(stdin_r)
    os.close(stdout_w)
    os.close(stderr_w)
    return connection, os.fdopen(stdin_w, "w", encoding="utf-8"), os.fdopen(stdout_r, encoding="utf-8"), os.fdopen(stderr_r, encoding="utf-8")


def closed_without_answer(connection: socket.socket) -> bool:
    try:
        return connection.recv(100) == b""
    except ConnectionResetError:
        return True


def lines(connection: socket.socket) -> list[dict]:
    data = b""
    while chunk := connection.recv(4096):
        data += chunk
    return [json.loads(line) for line in data.splitlines()]


def test_the_copy_gets_its_own_command_line_environment_folder_and_pipes(start, tmp_path):
    zygote = start()
    work = tmp_path / "work"
    work.mkdir()
    connection, stdin, stdout, stderr = ask(
        zygote.path, env={"PATH": os.environ["PATH"], "X": "from the client", "EXIT": "3"}, cwd=str(work)
    )
    stdin.write("a line\n")
    stdin.flush()
    report = json.loads(stdout.readline())
    assert report["argv"][1:] == ARGV[2:]
    assert report["x"] == "from the client"
    assert report["cwd"] == str(work)
    assert report["line"] == "a line"
    assert stderr.readline() == "to stderr\n"
    # Its own process, in its own session, a child of the zygote, and the only thread in it.
    assert report["pid"] != zygote.process.pid
    assert report["ppid"] == zygote.process.pid
    assert report["sid"] == report["pid"]
    assert report["threads"] == 1
    answers = lines(connection)
    assert answers[0] == {"pid": report["pid"]}
    assert answers[-1] == {"exit": 3}


def test_a_zygote_serves_one_start_after_another(start):
    zygote = start()
    pids = set()
    for _ in range(3):
        connection, stdin, stdout, _stderr = ask(zygote.path)
        stdin.write("x\n")
        stdin.flush()
        pids.add(json.loads(stdout.readline())["pid"])
        assert lines(connection)[-1] == {"exit": 0}
    assert len(pids) == 3


def test_a_copy_that_exits_with_a_message_exits_one(start):
    zygote = start()
    connection, stdin, stdout, stderr = ask(zygote.path, env={"PATH": os.environ["PATH"], "EXIT": "raise"})
    stdin.write("x\n")
    stdin.flush()
    stdout.readline()
    assert lines(connection)[-1] == {"exit": 1}
    assert "goodbye" in stderr.read()


def test_the_config_folder_of_the_client_is_what_the_copy_uses(start, tmp_path):
    # user_config was imported by the zygote; its config path is looked up at call time.
    zygote = start()
    folder = tmp_path / "their config"
    connection, stdin, stdout, _stderr = ask(zygote.path, env={"PATH": os.environ["PATH"], "KVIST_CONFIG_DIR": str(folder)})
    stdin.write("x\n")
    stdin.flush()
    assert json.loads(stdout.readline())["config"] == str(folder / "config.json")
    lines(connection)


def test_a_console_made_by_the_imports_reads_the_clients_environment(start):
    zygote = start()
    connection, stdin, stdout, _stderr = ask(zygote.path, env={"PATH": os.environ["PATH"], "NO_COLOR": "1", "COLUMNS": "33"})
    stdin.write("x\n")
    stdin.flush()
    report = json.loads(stdout.readline())
    assert report["no_color"] is True
    assert report["width"] == 33
    lines(connection)


@pytest.mark.parametrize(
    "extra_env",
    [{}, {"PYTHONUTF8": "1"}, {"LC_ALL": "C.UTF-8"}, {"LC_ALL": "C"}, {"LANG": "en_US.UTF-8"}, {"PYTHONIOENCODING": "latin-1:replace"}],
)
def test_standard_streams_are_what_a_plain_start_gets(start, extra_env):
    zygote = start()
    clean = {key: value for key, value in os.environ.items() if not key.startswith(("LC_", "LANG", "PYTHON"))}
    env = {**clean, **extra_env}
    plain = subprocess.run(
        [sys.executable, "-c",
         "import sys, json; print(json.dumps({'stdout': [sys.stdout.encoding, sys.stdout.errors],"
         " 'stdin': [sys.stdin.encoding, sys.stdin.errors], 'stderr': [sys.stderr.encoding, sys.stderr.errors]}))"],
        env=env, capture_output=True, text=True, check=True, input="",
    )
    expected = json.loads(plain.stdout)
    connection, stdin, stdout, _stderr = ask(zygote.path, env=env)
    stdin.write("x\n")
    stdin.flush()
    report = json.loads(stdout.readline())
    lines(connection)
    for name in ("stdout", "stdin", "stderr"):
        assert report[name] == expected[name], name


def test_a_client_of_another_user_is_dropped_without_a_core(start):
    zygote = start(extra=", uid_of=lambda connection: os.getuid() + 1")
    connection, stdin, stdout, _stderr = ask(zygote.path)
    assert closed_without_answer(connection)
    # No core was started: its stdout closed without a line.
    assert stdout.read() == ""
    stdin.close()


def test_with_another_thread_running_nothing_is_forked_and_the_client_is_told(start):
    prelude = "import time\nthreading.Thread(target=time.sleep, args=(600,), daemon=True).start()"
    zygote = start(prelude=prelude)
    connection, stdin, stdout, _stderr = ask(zygote.path)
    answer = lines(connection)
    assert answer == [{"error": "threads are running"}]
    assert stdout.read() == ""
    stdin.close()


@pytest.mark.parametrize("flag", ["--session-op", "--tray-op", "--zygote"])
def test_an_early_mode_of_the_entry_point_is_refused(start, flag):
    zygote = start()
    connection, stdin, stdout, _stderr = ask(zygote.path, argv=[*ARGV, flag, "x"])
    answer = lines(connection)
    assert list(answer[0]) == ["error"]
    assert stdout.read() == ""
    stdin.close()


def test_a_start_that_is_not_stdio_multi_is_refused(start):
    zygote = start()
    connection, stdin, stdout, _stderr = ask(zygote.path, argv=[sys.executable, "script.py", "--workspace", "w"])
    assert list(lines(connection)[0]) == ["error"]
    stdin.close()


def test_a_wrong_number_of_descriptors_or_bad_json_is_refused_and_the_zygote_goes_on(start):
    zygote = start()
    connection, *_ = ask(zygote.path, raw=b"{not json\n")
    assert closed_without_answer(connection)
    connection, *_ = ask(zygote.path, fds=[0])
    assert list(lines(connection)[0]) == ["error"]
    connection, stdin, stdout, _stderr = ask(zygote.path)
    stdin.write("x\n")
    stdin.flush()
    assert json.loads(stdout.readline())["line"] == "x"
    lines(connection)


def test_a_zygote_that_nobody_asks_leaves_by_itself_and_takes_its_socket(start):
    zygote = start(idle=0.5)
    assert zygote.process.wait(10) == 0
    assert not os.path.exists(zygote.path)


def test_a_zygote_waits_for_its_cores_before_going_idle(start):
    zygote = start(idle=0.3)
    connection, stdin, stdout, _stderr = ask(zygote.path, env={"PATH": os.environ["PATH"], "HOLD": "1"})
    stdin.write("x\n")
    stdin.flush()
    stdout.readline()
    time.sleep(1.0)
    # The core is still reading: the zygote that forked it is still there to say how it ended.
    assert zygote.process.poll() is None
    stdin.close()
    assert lines(connection)[-1] == {"exit": 0}
    assert zygote.process.wait(10) == 0


def test_a_zygote_leaves_when_a_new_build_is_installed(start):
    zygote = start(extra=", build_replaced=lambda: os.path.exists('/nonexistent-kvist-marker') or True")
    assert zygote.process.wait(10) == 0
    assert not os.path.exists(zygote.path)


def test_a_second_zygote_for_the_same_socket_does_not_start(start, tmp_path):
    first = start()
    script = tmp_path / "server.py"
    second = subprocess.run([sys.executable, str(script)], timeout=15, capture_output=True)
    assert second.returncode == 0
    assert first.process.poll() is None
    connection, stdin, stdout, _stderr = ask(first.path)
    stdin.write("x\n")
    stdin.flush()
    stdout.readline()
    lines(connection)


def test_the_flags_of_the_early_branches_are_the_ones_the_entry_point_has():
    from kernel.zygote import EARLY_FLAGS

    source = (ROOT / "kernel" / "__main__.py").read_text(encoding="utf-8")
    in_entry_point = set(re.findall(r'"(--[a-z-]+)" in sys\.argv', source))
    assert in_entry_point <= EARLY_FLAGS
    assert {"--tray-op", "--session-op", "--config-op", "--config-info"} <= in_entry_point


def test_every_console_made_at_import_is_a_plain_one():
    # _refresh_consoles builds them again with no arguments.
    modules = [ROOT / "kernel" / "main.py", ROOT / "frontends" / "tui" / "classic" / "banner.py"]
    for module in modules:
        for line in module.read_text(encoding="utf-8").splitlines():
            if re.match(r"^\w+\s*=\s*Console\(", line):
                assert re.match(r"^\w+\s*=\s*Console\(\)\s*$", line), line


def test_the_imports_start_no_thread(tmp_path):
    """What the zygote imports before it forks must leave it one thread."""
    script = (
        "import importlib, os, sys\n"
        f"sys.path.insert(0, {str(ROOT)!r})\n"
        "from kernel import zygote\n"
        "zygote._warm_up(True)\n"
        "print(len(os.listdir('/proc/self/task')))\n"
    )
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=60, check=True)
    assert done.stdout.strip() == "1"
