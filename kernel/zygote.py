# -*- coding: utf-8 -*-
"""The core's fork server: ``kvist-core --zygote <socket>`` keeps one imported core and forks it per start.

Starting the core costs about 0.15 s for the interpreter and 0.26 s for the imports before it does any
work of its own. This process pays both once, ahead of time, and hands every later start a copy: the
native gateway (``kernel/session-rs/src/zygote.rs``) connects to the socket and sends one JSON line
``{"argv": [...], "env": {...}, "cwd": "...", "umask": N}`` with three descriptors (stdin, stdout, stderr
of the core) attached through ``SCM_RIGHTS``. The zygote forks; the copy becomes the core as if it had
been started with that command line. The zygote answers ``{"pid": N}`` at once, and ``{"exit": N}`` when
the core is gone, or ``{"error": "..."}`` instead of both when it will not fork: the client then starts
the core the ordinary way.

Everything here keeps the zygote single-threaded: a fork of a process with another thread running
would copy locks that no thread in the copy owns. Waiting for the cores is a ``SIGCHLD`` wake-up on
the poll loop, and the idle and build timers are poll timeouts.

What the imports leave behind that depends on the start (environment, working directory, locale,
temporary folder, the random generator, standard streams) is reset in the copy: ``_become_core``.
"""
from __future__ import annotations

import codecs
import errno
import fcntl
import json
import os
import select
import signal
import socket
import struct
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

IDLE_SECONDS = 30 * 60
BUILD_CHECK_SECONDS = 60
# A client sends its line at once; one that does not is dropped so the single loop never waits on it.
CLIENT_TIMEOUT_SECONDS = 2.0
MAX_MESSAGE_BYTES = 1 << 20

# Every early branch of kernel/__main__.py: a start with one of these is not the core, so it is not served.
# (test_zygote.py keeps this list in step with that file.)
EARLY_FLAGS = frozenset({
    "--tray-op", "--session-op", "--config-op", "--config-info", "--blender-mcp", "--cloud-mail-mcp",
    "--browser-bridge", "--browser-relay", "--browser-mcp", "--web-controller", "--web-bridge", "--zygote",
})

# What a start imports after ``kernel.main`` itself, found by comparing ``sys.modules`` before and after a
# ``stdio-multi`` start that sends one request to a model: the model client and its HTTP stack are the bulk
# of it, and are imported inside functions, so ``kernel.main`` does not bring them.
PRELOAD = (
    "openai",
    "httpx",
    "requests",
    "tiktoken",
    "asyncio",
    "http.cookiejar",
    "netrc",
    "rich.live",
    "rich.progress",
    "rich.syntax",
    "kernel.agent.compaction_command",
    "kernel.config.theme",
    "kernel.llm.request_log",
    "kernel.memory.legacy",
    "kernel.plugins.service_browser",
    "kernel.plugins.service_connect",
    "kernel.protocol.approved_goal",
    "kernel.protocol.core_manifest",
    "kernel.ssh.entry",
    "kernel.ssh.command",
    "kernel.ssh.machines",
    "kernel.vision.media",
)


def can_serve(args: list[str]) -> str | None:
    """Why this command line must not be served from the zygote, or None when it can."""
    if any(argument in EARLY_FLAGS for argument in args):
        return "not the core"
    if "--frontend" not in args or args[args.index("--frontend") + 1 : args.index("--frontend") + 2] != ["stdio-multi"]:
        return "not stdio-multi"
    return None


def _thread_count() -> int:
    """Threads of this process as the kernel counts them: a C extension's thread is not in ``threading``."""
    try:
        return len(os.listdir("/proc/self/task"))
    except OSError:
        return threading.active_count()


def peer_uid(connection: socket.socket) -> int | None:
    """The user id of the process on the other end (Linux ``SO_PEERCRED``); None where that is not known."""
    if not sys.platform.startswith("linux"):
        return None
    credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    return struct.unpack("3i", credentials)[1]


def _read_request(connection: socket.socket) -> tuple[dict, list[int]]:
    """One JSON line and the descriptors sent with it."""
    connection.settimeout(CLIENT_TIMEOUT_SECONDS)
    data, fds, _flags, _address = socket.recv_fds(connection, 65536, 3)
    try:
        while b"\n" not in data:
            if len(data) > MAX_MESSAGE_BYTES:
                raise ValueError("message too long")
            chunk = connection.recv(65536)
            if not chunk:
                raise ValueError("connection closed before the end of the message")
            data += chunk
        request = json.loads(data.split(b"\n", 1)[0])
    except (ValueError, OSError):
        for fd in fds:
            os.close(fd)
        raise
    return request, fds


def _validate(request: object, fds: list[int]) -> str | None:
    """What is wrong with a request, or None."""
    if len(fds) != 3:
        return "three descriptors are needed"
    if not isinstance(request, dict):
        return "not an object"
    argv, env, cwd = request.get("argv"), request.get("env"), request.get("cwd")
    if not (isinstance(argv, list) and argv and all(isinstance(item, str) for item in argv)):
        return "bad argv"
    if not (isinstance(env, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in env.items())):
        return "bad env"
    if not isinstance(cwd, str) or not isinstance(request.get("umask", 0), int):
        return "bad cwd or umask"
    return can_serve(_core_arguments(argv))


def _core_arguments(argv: list[str]) -> list[str]:
    """The arguments after the program (and, from a checkout, after the script)."""
    return argv[1:] if getattr(sys, "frozen", False) else argv[2:]


def _reply(connection: socket.socket, message: dict) -> None:
    try:
        connection.sendall(json.dumps(message).encode("utf-8") + b"\n")
    except OSError:
        # The client is gone; its core finds that out from its closed stdin.
        pass


def _exit_code(status: int) -> int:
    return os.waitstatus_to_exitcode(status) if os.WIFEXITED(status) else 128 + os.WTERMSIG(status)


def _own_socket_replaced(path: str, inode: int) -> bool:
    try:
        return os.stat(path).st_ino != inode
    except FileNotFoundError:
        return True


def _build_replaced() -> bool:
    """Whether a newer unpacked build is installed: ``<lib>/unpacked`` no longer points at this folder."""
    if not getattr(sys, "frozen", False):
        return False
    executable = Path(sys.executable)
    if not (executable.parent / "_internal").is_dir():
        return False
    current = executable.parent.parent / "unpacked" / executable.name
    try:
        return current.resolve() != executable.resolve()
    except OSError:
        return True


def _prepare_directory(directory: str) -> None:
    """The socket's folder: ours, private. Anything else is refused: a socket there could be put by someone else."""
    os.makedirs(directory, mode=0o700, exist_ok=True)
    info = os.lstat(directory)
    if not os.path.isdir(directory) or os.path.islink(directory) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError(f"{directory} is not a private folder of this user")


def _listen(path: str) -> socket.socket:
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    previous = os.umask(0o177)
    try:
        listener.bind(path)
    finally:
        os.umask(previous)
    listener.listen(16)
    return listener


def _take_lock(path: str):
    """One zygote per socket: the lock is held for as long as it lives, and covers the time it still imports."""
    handle = open(path + ".lock", "ab")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def _warm_up(preload: bool) -> None:
    if not preload:
        return
    import importlib

    import kernel.main  # noqa: F401  - everything a start imports
    for name in PRELOAD:
        importlib.import_module(name)
    import gc

    # Out of the collector's way, so a copy touching its counters does not copy the pages of the imports.
    gc.collect()
    gc.freeze()


def _core_entry() -> int:
    """What the copy runs: the core as ``python -m kernel`` runs it."""
    import kernel.main

    kernel.main.main()
    return 0


def serve(
    socket_path: str,
    *,
    idle_seconds: float = IDLE_SECONDS,
    check_seconds: float = BUILD_CHECK_SECONDS,
    preload: bool = True,
    entry: Callable[[], int] = _core_entry,
    build_replaced: Callable[[], bool] = _build_replaced,
    uid_of: Callable[[socket.socket], int | None] = peer_uid,
) -> int:
    """Serve starts on ``socket_path`` until idle for ``idle_seconds`` or until a new build is installed."""
    _prepare_directory(os.path.dirname(socket_path))
    lock = _take_lock(socket_path)
    if lock is None:
        return 0
    _warm_up(preload)
    if os.path.lexists(socket_path):
        os.unlink(socket_path)
    listener = _listen(socket_path)
    inode = os.stat(socket_path).st_ino
    wake_read, wake_write = os.pipe()
    os.set_blocking(wake_read, False)
    os.set_blocking(wake_write, False)
    signal.set_wakeup_fd(wake_write, warn_on_full_buffer=False)
    signal.signal(signal.SIGCHLD, lambda *_: None)
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, _stop)
    children: dict[int, socket.socket] = {}
    poller = select.poll()
    poller.register(listener.fileno(), select.POLLIN)
    poller.register(wake_read, select.POLLIN)
    last_request = last_check = time.monotonic()
    try:
        while True:
            now = time.monotonic()
            if now - last_check >= check_seconds:
                last_check = now
                if not children and (build_replaced() or _own_socket_replaced(socket_path, inode)):
                    return 0
            if not children and now - last_request >= idle_seconds:
                return 0
            for fd, _event in poller.poll(1000 * max(0.05, min(check_seconds, idle_seconds, 1.0))):
                if fd == wake_read:
                    _drain(wake_read)
                    continue
                accepted, _ = listener.accept()
                last_request = time.monotonic()
                started = _handle(accepted, listener, wake_read, wake_write, children, entry, uid_of)
                if started:
                    children[started[0]] = started[1]
            _reap(children)
    finally:
        signal.set_wakeup_fd(-1)
        listener.close()
        try:
            os.unlink(socket_path)
        except FileNotFoundError:
            pass
        lock.close()


def _stop(_number: int, _frame: object) -> None:
    raise SystemExit(0)


def _drain(fd: int) -> None:
    try:
        while os.read(fd, 512):
            pass
    except BlockingIOError:
        pass


def _reap(children: dict[int, socket.socket]) -> None:
    """Tell each client its core is gone, and close the connection."""
    while children:
        try:
            pid, status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid == 0:
            return
        connection = children.pop(pid, None)
        if connection is not None:
            _reply(connection, {"exit": _exit_code(status)})
            connection.close()


def _handle(
    connection: socket.socket,
    listener: socket.socket,
    wake_read: int,
    wake_write: int,
    children: dict[int, socket.socket],
    entry: Callable[[], int],
    uid_of: Callable[[socket.socket], int | None],
) -> tuple[int, socket.socket] | None:
    """Fork a core for one client; the pid and the connection to keep, or None when it was refused."""
    try:
        if uid_of(connection) != os.getuid():
            connection.close()
            return None
        request, fds = _read_request(connection)
    except (OSError, ValueError):
        connection.close()
        return None
    refusal = _validate(request, fds)
    if refusal is None and _thread_count() != 1:
        refusal = "threads are running"
    if refusal is not None:
        for fd in fds:
            os.close(fd)
        _reply(connection, {"error": refusal})
        connection.close()
        return None
    pid = os.fork()
    if pid == 0:
        code = 1
        try:
            keep = {fd for fd in (_lock_descriptor(),) if fd is not None}
            for other in (listener, connection, *children.values()):
                other.close()
            os.close(wake_read)
            os.close(wake_write)
            _become_core(request, fds, keep)
            code = _run_entry(entry)
        finally:
            _finish(code)
    for fd in fds:
        os.close(fd)
    connection.settimeout(CLIENT_TIMEOUT_SECONDS)
    _reply(connection, {"pid": pid})
    return pid, connection


_HELD: list[object] = []


def _lock_descriptor() -> int | None:
    """The descriptor of the shared build lock (``kernel/__main__.py``), which every core keeps."""
    main = sys.modules.get("__main__")
    handle = getattr(main, "_build_lock", None)
    return handle.fileno() if handle is not None else None


def _become_core(request: dict, fds: list[int], keep: set[int]) -> None:
    """Make this copy the process a plain start with ``request`` would have been."""
    os.setsid()
    for target, fd in enumerate(fds):
        if fd != target:
            os.dup2(fd, target)
    keep = keep | {0, 1, 2}
    # Nothing else of the zygote's: not the other clients' sockets, not a file an import left open.
    for fd in _open_descriptors():
        if fd not in keep:
            try:
                os.close(fd)
            except OSError as error:
                if error.errno != errno.EBADF:
                    raise
    signal.set_wakeup_fd(-1)
    signal.pthread_sigmask(signal.SIG_SETMASK, [])
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    signal.signal(signal.SIGHUP, signal.SIG_DFL)
    signal.signal(signal.SIGINT, signal.default_int_handler)
    os.chdir(request["cwd"])
    os.umask(request.get("umask", 0o022))
    os.environ.clear()
    os.environ.update(request["env"])
    time.tzset()
    argv = request["argv"]
    sys.argv = list(argv) if getattr(sys, "frozen", False) else argv[1:]
    main = sys.modules.get("kernel.main")
    # The zygote's own __main__ keeps the build lock's file object in its globals: it must stay alive.
    _HELD.append(sys.modules["__main__"])
    if main is not None:
        # runpy.run_module(..., alter_sys=True) does this: the core's own file is the program.
        sys.argv[0] = getattr(main, "__file__", None) or sys.argv[0]
        sys.modules["__main__"] = main
    _reopen_standard_streams(request["env"])
    _forget_import_state()


def _open_descriptors() -> list[int]:
    try:
        return sorted(int(name) for name in os.listdir("/proc/self/fd"))
    except OSError:
        return list(range(3, 1024))


def _forget_import_state() -> None:
    """Reset what the imports cached about the zygote's own start."""
    import random
    import tempfile

    random.seed()
    # gettempdir() remembers the answer for the TMPDIR of the zygote.
    tempfile.tempdir = None
    _refresh_consoles()
    _refresh_openai()


def _refresh_consoles() -> None:
    """A rich ``Console`` reads the width, colour and terminal variables when it is made; the imports made two."""
    console_module = sys.modules.get("rich.console")
    if console_module is None:
        return
    console_type = console_module.Console
    for module in list(sys.modules.values()):
        for value in list(getattr(module, "__dict__", {}).values()):
            if type(value) is console_type:
                # Both are ``Console()`` with no arguments (test_zygote.py holds that).
                value.__init__()


def _refresh_openai() -> None:
    """The SDK's module-level defaults and its logging read the environment when it is imported."""
    openai = sys.modules.get("openai")
    if openai is None:
        return
    openai.api_type = os.environ.get("OPENAI_API_TYPE")
    openai.api_version = os.environ.get("OPENAI_API_VERSION")
    openai.azure_endpoint = os.environ.get("AZURE_OPENAI_ENDPOINT")
    openai._utils._logs.setup_logging()


def _stream_settings(env: dict[str, str], name: str) -> tuple[str, str]:
    """Encoding and error handler the interpreter would give this standard stream on a plain start.

    ``PYTHONIOENCODING`` wins; otherwise the protocol's own UTF-8, with the escape handler Python uses on
    ``stdin``/``stdout`` in its UTF-8 mode and under the C locale (which it coerces to UTF-8).
    """
    default_errors = "backslashreplace" if name == "stderr" else "strict"
    named = env.get("PYTHONIOENCODING", "")
    if named:
        encoding, _, errors = named.partition(":")
        # stderr keeps its own handler whatever the variable says.
        return codecs.lookup(encoding or "utf-8").name, default_errors if name == "stderr" else errors or default_errors
    locale_name = env.get("LC_ALL") or env.get("LC_CTYPE") or env.get("LANG") or ""
    if name != "stderr" and (env.get("PYTHONUTF8") == "1" or locale_name.split(".")[0] in ("", "C", "POSIX")):
        return "utf-8", "surrogateescape"
    return "utf-8", default_errors


def _reopen_standard_streams(env: dict[str, str]) -> None:
    """New ``sys.stdin/stdout/stderr`` on descriptors 0-2 as the interpreter makes them for a plain start."""
    import io

    unbuffered = bool(env.get("PYTHONUNBUFFERED"))
    for name, fd in (("stdin", 0), ("stdout", 1), ("stderr", 2)):
        encoding, errors = _stream_settings(env, name)
        interactive = os.isatty(fd)
        if name == "stdin":
            raw = io.BufferedReader(io.FileIO(fd, "r", closefd=False))
            stream = io.TextIOWrapper(raw, encoding=encoding, errors=errors, newline="\n", line_buffering=interactive)
        else:
            raw = io.FileIO(fd, "w", closefd=False)
            buffered = raw if unbuffered else io.BufferedWriter(raw)
            # stderr is always line-buffered; stdout is when it is a terminal, and writes through under -u.
            stream = io.TextIOWrapper(
                buffered, encoding=encoding, errors=errors, newline="\n",
                line_buffering=interactive or name == "stderr" or unbuffered, write_through=unbuffered,
            )
        setattr(sys, name, stream)
        setattr(sys, f"__{name}__", stream)


def _run_entry(entry: Callable[[], int]) -> int:
    """Run the core and turn how it ended into an exit code, as the interpreter does for ``SystemExit``."""
    try:
        return entry()
    except SystemExit as stop:
        if stop.code is None:
            return 0
        if isinstance(stop.code, int):
            return stop.code
        print(stop.code, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    except BaseException:  # noqa: BLE001 - last frame of this process: its traceback is the report
        import traceback

        traceback.print_exc()
        return 1


def _finish(code: int) -> None:
    """End the copy without unwinding into the zygote's loop: threads, exit handlers, streams, then the exit."""
    import atexit

    try:
        threading._shutdown()  # type: ignore[attr-defined]  # what the interpreter does before exit handlers
        atexit._run_exitfuncs()
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.flush()
            except (OSError, ValueError):
                pass
    finally:
        os._exit(code & 0xFF)


def main(arguments: list[str]) -> int:
    """``--zygote <socket path>``: serve until idle or replaced."""
    if len(arguments) != 1:
        print("usage: kvist-core --zygote <socket path>", file=sys.stderr)
        return 2
    # A client's descriptors must never land on 0-2 (the copy dup2s them there): fill any that are closed.
    for fd in (0, 1, 2):
        try:
            os.fstat(fd)
        except OSError:
            os.dup2(os.open(os.devnull, os.O_RDWR), fd)
    return serve(arguments[0])
