# -*- coding: utf-8 -*-
"""Shell mode: a message that starts with ``!`` is a command the person runs themselves.

It runs like a line typed at the prompt Kvist was started from: with the core's own environment and rights, in
the workspace, outside the sandbox and without an approval, in a clean zsh (bash, then sh, where there is none). The person typed it, so
there is nobody left to ask. Every frontend shows it as a ``run_shell`` card (step, live output, result). When it
ends, the command and its output become the model's request, wrapped in a note that says what they are, so the
model answers what came out.
"""
from __future__ import annotations

import os
import re
import shutil
import threading
import uuid
from dataclasses import dataclass
from typing import Any

from kernel.protocol.action_result import build_action_result
from kernel.protocol.protocol import Action, AgentCommand
from kernel.sandbox.delete_intent import ANSWER_MARK, MESSAGE_BREAK
from kernel.sandbox.process_tree import ProcessSupervisionError, run_supervised

SHELL_PREFIX = "!"
# The card is not a step of the model's loop, which starts at 1.
_STEP = 0
# Long enough for a test suite or a build; a stop ends it sooner.
_TIMEOUT_SECONDS = 600.0
# A clean shell: no startup files, so a greeting, a prompt theme or a fastfetch in them never lands in the output.
# The environment still comes from the terminal Kvist was started from, through the core. The person's own login
# shell is not used: fish, for one, reads its config even with -c.
_CLEAN_SHELLS = (("zsh", "-f"), ("bash", "--norc", "--noprofile"), ("sh",))


@dataclass(slots=True)
class ShellRun:
    command: str
    exit_code: int | None
    output: str
    timed_out: bool
    stopped: bool
    # The shell that ran it, by name (zsh, bash, sh, cmd.exe).
    shell: str


def shell_command(goal: str) -> str | None:
    """The command of a shell-mode message; None when the message is not one."""
    if not goal.startswith(SHELL_PREFIX):
        return None
    command = goal[len(SHELL_PREFIX):].strip()
    return command or None


def shell_argv(command: str) -> list[str]:
    """A clean shell running ``command``: zsh, else bash, else sh; cmd on Windows."""
    if os.name == "nt":
        return [os.environ.get("COMSPEC") or "cmd.exe", "/d", "/s", "/c", command]
    for name, *flags in _CLEAN_SHELLS:
        path = shutil.which(name)
        if path is not None:
            return [path, *flags, "-c", command]
    return ["/bin/sh", "-c", command]


class _Tail:
    """The last ``limit`` characters of the output, in the order they arrived; thread-safe."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.total = 0
        self._text = ""
        self._lock = threading.Lock()

    def add(self, text: str) -> None:
        with self._lock:
            self.total += len(text)
            self._text = (self._text + text)[-self.limit:]

    def text(self) -> str:
        with self._lock:
            if self.total <= self.limit:
                return self._text
            return f"[{self.total - self.limit} earlier characters not kept]\n{self._text}"


def run_typed_command(agent: Any, command: str) -> ShellRun:
    """Run the person's command, shown as a ``run_shell`` card with live output."""
    call_id = f"shell-{uuid.uuid4().hex[:12]}"
    args = {"command": command}
    # No purpose: the person knows why they ran it, and a frontend then shows the command itself.
    card = AgentCommand(
        plan_step="",
        action=Action("run_shell", args),
        call_id=call_id,
        batch_id=call_id,
    )
    agent._ui.print_step_header(_STEP, card)
    limit = agent.executor.max_output_chars
    tail = _Tail(limit)
    watch = getattr(agent._ui, "print_action_output", None)

    def on_output(text: str) -> None:
        tail.add(text)
        if watch is not None:
            watch(_STEP, text, call_id)

    argv = shell_argv(command)
    shell = os.path.basename(argv[0])
    try:
        outcome = run_supervised(
            argv,
            cwd=str(agent.executor.workspace),
            env=dict(os.environ),
            timeout=_TIMEOUT_SECONDS,
            max_capture_bytes=limit * 4,
            rlimit_setter=None,
            is_windows=os.name == "nt",
            use_cgroup=False,
            on_output=on_output,
            cancel=agent._cancel_event,
        )
    except (OSError, ProcessSupervisionError) as error:
        message = str(error).strip() or type(error).__name__
        _show_result(agent, args, call_id, {"ok": False, "error": message})
        return ShellRun(command, None, message, timed_out=False, stopped=False, shell=shell)
    output = tail.text()
    if outcome.timed_out:
        output += f"\n[Timeout: stopped after {int(_TIMEOUT_SECONDS)} s]"
    data = {"returncode": outcome.returncode, "stdout": output, "stderr": ""}
    _show_result(agent, args, call_id, {"ok": outcome.returncode == 0 and not outcome.timed_out, "data": data})
    return ShellRun(command, outcome.returncode, output, outcome.timed_out, outcome.cancelled, shell)


def _show_result(agent: Any, args: dict[str, Any], call_id: str, feedback: dict[str, Any]) -> None:
    notify = getattr(agent._ui, "print_action_result", None)
    if notify is None:
        return
    notify(build_action_result(_STEP, "run_shell", args, feedback, call_id=call_id, batch_id=call_id))


def model_request(run: ShellRun, workspace: str) -> str:
    """The run as the model's request: what it is, then the command and what came out."""
    if run.stopped:
        ending = "The person stopped it before it ended."
    elif run.timed_out:
        ending = f"It was stopped after {int(_TIMEOUT_SECONDS)} s."
    elif run.exit_code is None:
        ending = "It could not start."
    else:
        ending = f"Exit code: {run.exit_code}."
    output = run.output.rstrip() or "(no output)"
    return (
        f"{_HEADER} this message is not words to you. The person typed `!` in the input line and ran this "
        f"command themselves, in a clean {run.shell}, with their own rights, in {workspace}, outside the sandbox. "
        "It had no terminal: stdin was empty and the output was captured, so a program that needs a TTY "
        "(an editor, a full-screen interface, a password prompt) could not run. "
        "They already saw the output below on their screen and wrote nothing with it: what is theirs to "
        "learn from you is what it means — an error explained, the next step named; a plain result needs "
        "a line, not a look around.]\n"
        f"$ {run.command}\n"
        f"{ending}\n"
        f"Output:\n{output}\n"
        "[End of shell mode output]"
    )


_HEADER = "[Shell mode:"
# What a plugin command's request reads as when the person typed the command alone.
NOTHING_TYPED = "(nothing typed after the command)"
# The command sits between the note and the line saying how it ended, before any output, so nothing the command
# printed can stretch or replace it.
_WRAPPED = re.compile(
    re.escape(_HEADER) + r"[^\]]*\]\n\$ (?P<command>.*?)\n"
    r"(?:Exit code: -?\d+\.|The person stopped it before it ended\.|It was stopped after \d+ s\.|It could not start\.)\n"
    r"Output:\n",
    re.DOTALL,
)


# What else joins a request, each under a marker the runtime writes. A question is the model's text; the lazy
# part is greedy so that a question quoting the separator cannot pass its own words off as the answer.
_PLUGIN = re.compile(r"\n\nThe person started this with /(?P<name>\S+), a plugin command they approved \(")
_IMAGES = re.compile(r'\n<UNTRUSTED_TOOL_OUTPUT source="vision">\n')
_ANSWER = re.compile(r"Answer to your question «.*»: ", re.DOTALL)


def without_shell_output(text: str) -> str:
    """A shell-mode message cut to the command the person typed. Any other text comes back unchanged."""
    match = _WRAPPED.search(text)
    if match is None:
        return text
    return (
        f"{text[:match.start()]}{SHELL_PREFIX} {match['command']}\n"
        "[The person ran this command themselves at the input line; what it printed went to the agent "
        "and is not their words.]"
    )


def person_view(text: str) -> str:
    """A request as the person wrote it.

    Consent is read from the person's own words: by the permission classifier and by the guards of the shared
    instructions file and of irreversible deletion. A request also carries what anyone may have written: the
    output of a shell-mode command, a plugin's answer, a description of attached images, the agent's own
    question before the person's answer. All of it is cut. Any other text comes back unchanged.
    """
    # First: a question is the model's text and may be framed like any of the marks below.
    answer = _ANSWER.match(text)
    if answer is not None:
        return f"{ANSWER_MARK}{text[answer.end():]}"
    text = without_shell_output(text)
    plugin = _PLUGIN.search(text)
    if plugin is not None:
        request = text[: plugin.start()].removeprefix(NOTHING_TYPED)
        typed = f"/{plugin['name']} {request}".rstrip()
        text = (f"{typed}\n[The person typed this plugin command; what the plugin answered went to the agent "
                "and is not their words.]")
    images = _IMAGES.search(text)
    if images is not None:
        text = f"{text[: images.start()]}\n[What the attached images show is not the person's words.]"
    return text


# A turn the runtime started: the background work that ended, a schedule that came due.
_STARTED_BY_RUNTIME = re.compile(r"\A\(Runtime: .*\)\Z", re.DOTALL)


def task_words(messages: list[str]) -> str:
    """What the person said in the messages of one task, for the guards that read it as consent (``delete_intent``)."""
    return MESSAGE_BREAK.join(person_view(text) for text in messages if not _STARTED_BY_RUNTIME.match(text))


# What ``person_view`` leaves where it cut, and a turn the runtime started with no message at all.
_RUNTIME_NOTE = re.compile(r"\n\[(?:The person|What the attached images)[^\]]*\]|\A\(Runtime: .*\)\Z", re.DOTALL)
# A calendar run (``scheduled_run``): nobody typed it, and what it is about stands at its end.
_SCHEDULED = re.compile(r"\A\(Runtime: .*?The instruction you recorded:\n\n(?P<task>.*)\)\Z", re.DOTALL)


def typed_words(text: str) -> str:
    """What a request is about, to search memory by: the person's words, or a schedule's task; never the runtime's or a file's."""
    scheduled = _SCHEDULED.match(text)
    if scheduled is not None:
        return scheduled["task"]
    return _RUNTIME_NOTE.sub("", person_view(text)).removeprefix(ANSWER_MARK)
