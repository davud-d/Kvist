# -*- coding: utf-8 -*-
"""The runner: one outbound WebSocket to the server, a heartbeat, and a Kvist process per task.

Messages to the server: hello, heartbeat, event (a Kvist event, unchanged, with its task id),
task_reason, task_exit, export_done, message_undelivered, screen_frame (a picture of the agent's screen, only
while the owner watches), page_answer (what an order page said), connections (the sites the person is signed in to,
connections.py). From the server: start_task, message, input_response, control, export, screen_watch,
screen_input and screen_done (the owner's pointer, keys and "done" while Kvist handed them its browser),
page_call (the owner's order page, pages.py), forget_connection, chatgpt_access,
upload_chunk (a file the person uploaded; answered with upload_done). Updates in place
(release.py): from the server update (stage a release) and apply_release; to it update_ready and update_failed.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections import deque

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

from . import connections, release, screens
from .chatgpt import AccessError, lend
from .config import RunnerConfig
from .export import run_export
from .incoming import Incoming
from .task import Limits, TaskProcess
from .workspace import WorkspaceError, prepare

log = logging.getLogger("kvist_runner")
VERSION = "0.1.0"
# What this runner can do that older ones cannot; the server asks before it sends a message an old runner would drop.
FEATURES = ["upload", "connections", "pages", "errands"]
OUTBOX_LIMIT = 20_000
FRAME_BACKLOG_LIMIT = 100
MAX_MESSAGE_BYTES = 32 * 1024 * 1024
RECONNECT_MAX_SECONDS = 30.0
# What may have changed which sites the person is signed in to.
SIGN_IN_EVENTS = frozenset({"turn_end", "command_result", "screen"})
# Kvist's own commands that sign the person in (the server starts a task with one).
CONNECT_GOALS = {"/food": "eda", "/wildberries": "wb"}
# A running Kvist gets this long to stop on its own before it is killed for a switch to a new release; its
# session is kept on disk either way, and the next run continues it.
SWITCH_GRACE_SECONDS = 5.0


class Runner:
    def __init__(self, config: RunnerConfig) -> None:
        self.config = config
        self.tasks: dict[int, TaskProcess] = {}
        self._chatgpt_token = ""
        self._jobs: set[asyncio.Task] = set()
        self._runs: dict[int, asyncio.Task] = {}
        # The start that waits for the task's run before it to end; the last one asked for counts.
        self._next: dict[int, dict] = {}
        self._outbox: deque[dict] = deque(maxlen=OUTBOX_LIMIT)
        self._wakeup = asyncio.Event()
        self._connected = False
        self._stopping = False
        # Set when the process must start again to run a release it has just switched to (__main__ does it).
        self.restart = asyncio.Event()
        self._staging = False
        self._switching = False
        self.preview_lock = asyncio.Lock()
        self.exporter = run_export
        self.incoming = Incoming(config.work_dir)
        # What the server was last told the person is signed in to.
        self._connections: list[dict] = []
        # A site forgotten while tasks were running is forgotten again as each of them ends: service -> those tasks.
        self._forget_again: dict[str, set[asyncio.Task]] = {}
        # Both sites' lines are in one file: two deletions at once would bring one of them back.
        self._forgetting = asyncio.Lock()

    # -- outgoing -------------------------------------------------------------------------

    def emit(self, message: dict) -> None:
        """Queued in order; kept while the connection is down and sent after it is back."""
        self._outbox.append(message)
        self._wakeup.set()
        self._watch_connections(message)

    def _watch_connections(self, message: dict) -> None:
        if message.get("type") == "task_exit":
            self._report_connections()
            return
        event = message.get("event") if message.get("type") == "event" else None
        if not isinstance(event, dict) or event.get("type") not in SIGN_IN_EVENTS:
            return
        if event.get("purpose") == "sign_in":
            # The person is signing in anew: what they disconnected earlier must not be deleted under them.
            self._forget_again.pop(str(event.get("service")), None)
        self._report_connections()

    def _report_connections(self, *, always: bool = False) -> None:
        current = connections.read(self.config)
        if current == self._connections and not always:
            return
        self._connections = current
        self.emit({"type": "connections", "connections": current})

    def emit_frame(self, message: dict) -> bool:
        """A screen picture is worth nothing late: never queued behind a dead connection or a backlog."""
        if not self._connected or len(self._outbox) > FRAME_BACKLOG_LIMIT:
            return False
        # At 60 frames a second a queue of pictures is seconds of lag: one waits per screen, the newest.
        key = (message.get("task_id"), message.get("screen_id"))
        for index, queued in enumerate(self._outbox):
            if queued.get("type") == "screen_frame" and (queued.get("task_id"), queued.get("screen_id")) == key:
                self._outbox[index] = message
                return True
        self.emit(message)
        return True

    def heartbeat_now(self) -> None:
        # A heartbeat queued while disconnected would describe the past; the server bills by
        # receive time, so only live ones are sent.
        if self._connected:
            self.emit(self._heartbeat())

    def _heartbeat(self) -> dict:
        return {
            "type": "heartbeat",
            "running": sorted(task_id for task_id, task in self.tasks.items() if task.running),
            "background": sorted(task_id for task_id, task in self.tasks.items() if task.in_background),
        }

    # -- connection -----------------------------------------------------------------------

    async def run_forever(self) -> None:
        delay = 1.0
        while not self._stopping:
            try:
                async with connect(
                    self.config.gateway_url,
                    additional_headers={"Authorization": f"Bearer {self.config.token}"},
                    max_size=MAX_MESSAGE_BYTES,
                    open_timeout=15,
                ) as socket:
                    delay = 1.0
                    await self._session(socket)
            except InvalidStatus as error:
                log.error("the server refused this machine (HTTP %s)", error.response.status_code)
            except (OSError, InvalidHandshake, ConnectionClosed, TimeoutError) as error:
                log.warning("connection to the server lost: %s", type(error).__name__)
            finally:
                self._connected = False
            if self._stopping:
                return
            await asyncio.sleep(delay)
            delay = min(delay * 2, RECONNECT_MAX_SECONDS)

    async def _session(self, socket: ClientConnection) -> None:
        await asyncio.to_thread(self.incoming.reset)
        self._connected = True
        # A heartbeat queued for the old connection is stale now, and so is a list of sign-ins: hello carries it.
        self._outbox = deque((m for m in self._outbox if m.get("type") not in ("heartbeat", "connections")),
                             maxlen=OUTBOX_LIMIT)
        self._connections = connections.read(self.config)
        await socket.send(
            json.dumps(
                {
                    "type": "hello",
                    "runner_version": VERSION,
                    "features": FEATURES,
                    "connections": self._connections,
                    "release": release.current(self.config),
                    "tasks": [{"task_id": task_id, "running": task.running} for task_id, task in self.tasks.items()],
                }
            )
        )
        for task_id, task in self.tasks.items():
            for event in (*task.screens.open_events(), *task.pages.open_events()):
                await socket.send(json.dumps({"type": "event", "task_id": task_id, "event": event}))
        self.heartbeat_now()
        workers = [
            asyncio.create_task(self._send_loop(socket)),
            asyncio.create_task(self._receive_loop(socket)),
            asyncio.create_task(self._beat_loop()),
        ]
        try:
            done, _pending = await asyncio.wait(workers, return_when=asyncio.FIRST_COMPLETED)
            for worker in done:
                worker.result()
        finally:
            for worker in workers:
                worker.cancel()

    async def _send_loop(self, socket: ClientConnection) -> None:
        while True:
            while self._outbox:
                message = self._outbox[0]
                await socket.send(json.dumps(message))
                self._outbox.popleft()
            self._wakeup.clear()
            await self._wakeup.wait()

    async def _beat_loop(self) -> None:
        while True:
            await asyncio.sleep(self.config.heartbeat_seconds)
            self.heartbeat_now()

    async def _receive_loop(self, socket: ClientConnection) -> None:
        async for raw in socket:
            try:
                message = json.loads(raw)
            except json.JSONDecodeError:
                log.warning("a message from the server that is not JSON")
                continue
            if isinstance(message, dict):
                await self.handle(message)

    # -- incoming -------------------------------------------------------------------------

    async def handle(self, message: dict) -> None:
        kind = message.get("type")
        task = self.tasks.get(int(message.get("task_id") or 0))
        if kind == "migration_ping":
            self.emit({"type": "migration_pong", "nonce": message.get("nonce")})
        elif kind == "start_task":
            access = message.pop("chatgpt", None)
            if isinstance(access, dict):
                self._lend_chatgpt(access)
            self._start(message)
        elif kind == "chatgpt_access":
            # A renewed token for the tasks that are running: Kvist reads it from its config the next time it asks.
            self._lend_chatgpt({name: value for name, value in message.items() if name != "type"})
        elif kind == "input_response" and task is not None:
            await task.answer(message.get("response") or {})
        elif kind == "control" and task is not None:
            if message.get("action") == "cancel":
                self._next.pop(task.task_id, None)
            await task.control(str(message.get("action", "")))
        elif kind == "prepare_project":
            self._spawn(self._prepare_project(message))
        elif kind == "update":
            self._spawn(self._stage(message))
        elif kind == "apply_release":
            self._spawn(self._switch(str(message.get("release", ""))))
        elif kind == "message":
            task_id = int(message.get("task_id") or 0)
            await self._message(task_id, str(message.get("text") or ""), bool(message.get("command")))
        elif kind == "screen_watch" and task is not None:
            task.screens.watch(str(message.get("screen_id", "")), float(message.get("lease_seconds") or 0),
                               float(message.get("fps") or screens.DEFAULT_FPS),
                               int(message.get("width") or screens.FRAME_WIDTH))
        elif kind == "screen_input" and task is not None:
            await task.screens.send_input(str(message.get("screen_id", "")), message.get("events") or [])
        elif kind == "screen_done" and task is not None:
            await task.screens.send_done(str(message.get("screen_id", "")))
        elif kind == "page_call":
            # Spawned: the page can take half a minute, and other messages must not wait behind it.
            self._spawn(self._page_call(task, message))
        elif kind == "forget_connection":
            self._spawn(self._forget(str(message.get("service", ""))))
        elif kind == "upload_chunk":
            reply = await asyncio.to_thread(self.incoming.chunk, message)
            if reply is not None:
                self.emit(reply)
        elif kind == "export" and self.exporter is not None:
            self._spawn(self.exporter(self, message))
        elif kind == "control" and message.get("action") == "cancel":
            # Nothing runs here for it (the machine restarted, say): tell the server, or it waits for ever.
            log.info("cancel for a task this runner does not have: %s", message.get("task_id"))
            self.emit({"type": "task_exit", "task_id": int(message.get("task_id") or 0), "exit_code": None,
                       "reason": "cancelled"})
        elif kind in ("input_response", "control", "screen_watch", "screen_input", "screen_done"):
            log.info("message for a task this runner does not have: %s", kind)
        else:
            log.warning("unknown message from the server: %r", kind)

    async def _page_call(self, task: TaskProcess | None, message: dict) -> None:
        status, data = 404, None
        if task is not None:
            status, data = await task.pages.call(str(message.get("page_id", "")), str(message.get("name", "")),
                                                 message.get("body"))
        self.emit({"type": "page_answer", "task_id": message.get("task_id"), "call_id": message.get("call_id"),
                   "status": status, "data": data})

    async def _forget(self, service: str) -> None:
        """Deletes a sign-in and says what is left. A browser still open writes its files back when it closes, so the
        same is done again as each task running now ends."""
        running = {run for task_id in self.tasks if (run := self._runs.get(task_id)) is not None and not run.done()}
        if running:
            self._forget_again[service] = set(running)
        await self._delete_sign_in(service)
        self._report_connections(always=True)
        while running:
            _done, running = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
            if service not in self._forget_again:
                return  # signed in again meanwhile
            await self._delete_sign_in(service)
            self._report_connections()

    async def _delete_sign_in(self, service: str) -> None:
        async with self._forgetting:
            await asyncio.to_thread(connections.forget, self.config, service)

    async def _stage(self, message: dict) -> None:
        """Install a release beside the running one. Tasks are untouched; the server decides when to switch."""
        if self._staging:
            return
        self._staging = True
        try:
            staged = await release.stage(self.config, message)
        except release.ReleaseError as error:
            log.error("release %s not staged: %s", message.get("release"), error)
            self.emit({"type": "update_failed", "release": str(message.get("release", "")), "reason": str(error)})
        else:
            self.emit({"type": "update_ready", "release": staged})
        finally:
            self._staging = False

    async def _switch(self, wanted: str) -> None:
        """Stop every Kvist within seconds, point at the staged release and restart. The server resumes the tasks.

        Each stopped task reports ``core_updated`` before the connection goes, so the server continues the same
        session on the new release once this runner says hello again.
        """
        if self._switching:
            return
        if not release.is_ready(self.config, wanted):
            self.emit({"type": "update_failed", "release": wanted, "reason": "the release is not staged"})
            return
        self._switching = True
        try:
            live = list(self.tasks.values())
            runs = [run for task_id in self.tasks if (run := self._runs.get(task_id)) is not None]
            await asyncio.gather(*(task.stop("core_updated", SWITCH_GRACE_SECONDS) for task in live),
                                 return_exceptions=True)
            if runs:
                await asyncio.wait(runs, timeout=SWITCH_GRACE_SECONDS)
            release.activate(self.config, wanted)
            release.prune(self.config)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._drain(), 3.0)
            self.restart.set()
        except (release.ReleaseError, OSError) as error:
            self._switching = False
            log.error("switch to release %s failed: %s", wanted, error)
            self.emit({"type": "update_failed", "release": wanted, "reason": str(error)})

    def _lend_chatgpt(self, access: dict) -> None:
        try:
            lend(self.config.home_dir / ".kvist", access)
        except (AccessError, OSError) as error:
            log.warning("the ChatGPT token was not written: %s", error)
            return
        self._chatgpt_token = str(access["access_token"])
        for task in self.tasks.values():
            task.hide(self._chatgpt_token)

    async def _prepare_project(self, message: dict) -> None:
        """A project was added: make its folder (or clone its repository) now, so it is there before any task."""
        try:
            await prepare(
                self.config.work_dir, 0, str(message.get("repo_url") or ""), bool(message.get("allow_local")),
                str(message.get("folder") or ""), str(message.pop("github_token", "") or ""),
            )
        except WorkspaceError as error:
            # The first task tries again and tells the person; nothing waits on this.
            log.warning("project folder not ready: %s %s", error.reason, error.detail)

    async def _message(self, task_id: int, text: str, command: bool = False) -> None:
        task = self.tasks.get(task_id)
        # A run that is being stopped would take it into the work the person stopped.
        if task is not None and not task.stop_reason and await task.follow_up(text, command):
            return
        # Nobody to take it: the run ended a moment ago. The server starts the next run with this message.
        self.emit({"type": "message_undelivered", "task_id": task_id, "text": text, "command": command})

    def _start(self, message: dict) -> None:
        if self._switching:
            # The server dispatches nothing during a switch; one that crossed it is sent again after hello.
            log.info("task %s: start dropped, the runner is switching releases", message.get("task_id"))
            return
        task_id = int(message["task_id"])
        existing = self.tasks.get(task_id)
        if existing is not None:
            self._start_again(existing, message)
            return
        task = TaskProcess(
            task_id=task_id,
            goal=str(message.get("goal", "")),
            repo_url=str(message.get("repo_url", "")),
            github_token=str(message.pop("github_token", "") or ""),
            resume=bool(message.get("resume")),
            env={str(k): str(v) for k, v in (message.get("env") or {}).items()},
            secrets=[self._chatgpt_token] if self._chatgpt_token else [],
            limits=Limits.from_message(message["limits"]),
            session=str(message.get("session") or ""),
            folder=str(message.get("folder") or ""),
            follow_up=bool(message.get("follow_up")),
            command=bool(message.get("command")),
            commands_off=[str(name) for name in message.get("commands_off") or []],
            config=self.config,
            emit=self.emit,
            on_change=self.heartbeat_now,
            send_frame=self.emit_frame,
        )
        # The message carried the key; nothing here keeps it past the task's own copy.
        message.pop("env", None)
        if task.command:
            self._forget_again.pop(CONNECT_GOALS.get(task.goal.split(" ")[0], ""), None)
        self.tasks[task_id] = task
        run = self._spawn(self._run_task(task))
        self._runs[task_id] = run

    async def _run_task(self, task: TaskProcess) -> None:
        try:
            await task.run()
        finally:
            self.tasks.pop(task.task_id, None)
            self.heartbeat_now()

    def _start_again(self, existing: TaskProcess, message: dict) -> None:
        """A start for a task this runner already has: the same start twice, the conversation's next message, or the
        person's "continue" to a run that has paused and not left yet."""
        if message.get("resume"):
            # Of a run at work it is a repeated start; the next run would do the same work again.
            if existing.over:
                self._spawn(existing.leave())
                self._start_after(existing, message)
            return
        if existing.accepts_goals and not existing.stop_reason:
            message.pop("env", None)  # not needed: the running process already holds the key
            if message.get("follow_up"):
                # Still up (its turn is finishing, or background work keeps it): it takes the message itself.
                text = str(message.get("goal") or "")
                self._spawn(self._message(existing.task_id, text, bool(message.get("command"))))
            return
        # On its way out: the next run begins when this one has ended, so the two never overlap. One that is only
        # starting has this very message already.
        if existing.over:
            self._start_after(existing, message)

    def _start_after(self, existing: TaskProcess, message: dict) -> None:
        run = self._runs.get(existing.task_id)
        if run is None or run.done():
            return
        waiting = existing.task_id in self._next
        self._next[existing.task_id] = message
        if not waiting:
            self._spawn(self._start_next(run, existing.task_id))

    async def _start_next(self, run: asyncio.Task, task_id: int) -> None:
        await asyncio.wait({run})
        message = self._next.pop(task_id, None)
        if message is not None:
            self._start(message)

    def _spawn(self, coroutine) -> asyncio.Task:
        job = asyncio.create_task(coroutine)
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)
        return job

    async def shutdown(self) -> None:
        self._stopping = True
        await asyncio.gather(*(task.stop() for task in list(self.tasks.values())), return_exceptions=True)
        # Let the exits reach the server if the connection is still up.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._drain(), 3.0)

    async def _drain(self) -> None:
        while self._outbox and self._connected:
            await asyncio.sleep(0.05)
