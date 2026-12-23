# -*- coding: utf-8 -*-
"""Injectable human-in-the-loop approval gates.

Placing approvals behind a small Protocol lets non-terminal frontends
supply their own confirmation flow without touching the security-sensitive
executor/terminal code. The default gate reproduces the exact terminal
behavior and stays fail-closed off a TTY.

``terminal`` is imported lazily inside the methods so that ``terminal`` can
import ``TerminalApprovalGate`` at module load time without an import cycle.
"""
from __future__ import annotations

import inspect
import json
import subprocess
import threading
from typing import Callable, Literal, Protocol, runtime_checkable

from kernel.sandbox.host_programs import host_program
from kernel.sandbox.terminal_rules import approval_line, is_script

FetchDecision = Literal["once", "always", "deny"]


# A reminder that fires only after this long: a window in plain sight needs none.
_REMINDER_DELAY = 120


def _run_notifier(start: Callable[..., object], name: str, arguments: list[str], **options: object) -> None:
    program = host_program(name)
    if program is not None:
        start([program, *arguments], **options)


def start_approval_reminder() -> threading.Timer:
    """Start a timer that reminds the user to answer a pending confirmation.

    The caller cancels the returned timer once the answer arrived. Every frontend
    needs it: a GUI window the user is not looking at shows nothing by itself.
    """
    def send_notification():
        import sys

        if sys.platform == "win32":
            _run_notifier(subprocess.Popen, "powershell", [
                "-NoProfile", "-Command", 'msg "$env:USERNAME" "Kvist waiting your approval"',
            ], creationflags=0x08000000)
        elif sys.platform == "darwin":
            _run_notifier(subprocess.Popen, "osascript", ["-e", 'display notification "Kvist waiting your approval"'])
        else:
            _run_notifier(subprocess.Popen, "notify-send", ["Kvist", "Kvist waiting your approval"])
            _run_notifier(subprocess.run, "dbus-send", [
                "--session", "--type=method_call", "--dest=org.freedesktop.Notifications",
                "/org/freedesktop/Notifications", "org.freedesktop.Notifications.Notify",
                "string:Kvist",
                "uint32:0", "string:", "string:Kvist waiting your approval", "string:", "array:string:",
                "dict:string:string:", "int32:-1",
            ])

    notification_timer = threading.Timer(_REMINDER_DELAY, send_notification)
    notification_timer.daemon = True
    notification_timer.start()
    return notification_timer


class ApprovalTimedOut(Exception):
    """The person was asked with a deadline (auto mode) and did not answer in time."""


@runtime_checkable
class ApprovalGate(Protocol):
    """Confirmation seam for both approval primitives.

    ``timeout`` (seconds) is passed only by auto mode, which asks the person
    when its classifier cannot decide; a gate that gets one raises
    ``ApprovalTimedOut`` when the deadline passes. Without it a question waits.
    """

    def confirm_command(
        self, command: list[str], reason: str, timeout: float | None = None, folder: str = "",
    ) -> bool:
        """Dangerous-command gate. May raise to fail closed."""
        ...

    def confirm(self, title: str, body: str, question: str, timeout: float | None = None) -> bool:
        """Generic yes/no confirmation. May raise to fail closed."""
        ...

    def confirm_fetch_domain(self, host: str, url: str, timeout: float | None = None) -> FetchDecision:
        """Ask whether ``fetch_url`` may reach a host outside the trusted list.

        ``"once"`` allows this request, ``"always"`` also remembers the host for
        the project, ``"deny"`` refuses. May raise to fail closed.
        """
        ...

    def commit_remembered_rule(self) -> None:
        """Save the "don't ask again" choice made with the last approved command.

        Called after that command ran. Saving inside ``confirm_command`` changes
        the project policy the approval is bound to, and the run is then
        refused as a changed execution context.
        """
        ...

    def waiting_confirm_command(self) -> threading.Timer | None:
        """Start a reminder timer for a pending confirmation, if supported.

        The caller must ``cancel()`` the returned timer once the answer arrived.
        Returning ``None`` means no reminder is needed.
        """
        ...


class TerminalApprovalGate:
    """Default gate: interactive terminal prompts, fail-closed off a TTY."""

    def commit_remembered_rule(self) -> None:
        """Nothing to save: the terminal offers its rule itself, after the run."""

    def confirm(self, title: str, body: str, question: str, timeout: float | None = None) -> bool:
        from kernel.sandbox.terminal import request_user_confirmation

        return request_user_confirmation(title, body, question, timeout=timeout)

    def confirm_fetch_domain(self, host: str, url: str, timeout: float | None = None) -> FetchDecision:
        from kernel.sandbox.terminal import request_user_answer

        answer = request_user_answer(
            "Web fetch — Human-in-the-Loop",
            f"The agent wants to fetch a page from {host}, which is not a trusted documentation site:\n\n{url}",
            "Allow? [y] once / [a] always for this host / [N] no",
            timeout=timeout,
        )
        if answer in ("a", "always"):
            return "always"
        if answer in ("y", "yes"):
            return "once"
        return "deny"

    def waiting_confirm_command(self) -> threading.Timer | None:
        return start_approval_reminder()

    def ask_secret(self, title: str, help_text: str) -> str | None:
        """A password typed without echo; None off a TTY or when nothing was typed.

        Optional for a gate: the terminal probes for it, and a gate without it
        (a helper's, a container's) means nobody can be asked.
        """
        import getpass
        import sys

        from kernel.sandbox.terminal import TerminalExecutor, _enter_hitl, _exit_hitl

        if not sys.stdin.isatty():
            return None
        if TerminalExecutor._hitl_suspend_fn is not None:
            TerminalExecutor._hitl_suspend_fn()
        _enter_hitl()
        try:
            print(f"\n{title}\n{help_text}", flush=True)
            try:
                value = getpass.getpass("> ")
            except EOFError:
                return None
            return value or None
        finally:
            _exit_hitl()
            if TerminalExecutor._hitl_resume_fn is not None:
                TerminalExecutor._hitl_resume_fn()

    def confirm_command(
        self, command: list[str], reason: str, timeout: float | None = None, folder: str = "",
    ) -> bool:
        """Interactive approval prompt (Human-in-the-Loop).

        Displays a warning panel via rich inside the terminal's alternate
        screen buffer, then prompts for y/N via standard input(). Leaving the
        alternate buffer restores the previous screen exactly, so the prompt
        has hard boundaries and never erases output above it.

        Before input:
        - Pauses background Live TUI (via suspend callback)
        - Sets global HITL flag (blocks update_live)

        After input:
        - Leaves the alternate screen buffer (previous screen restored)
        - Clears HITL flag
        - Resumes Live TUI (via resume callback)

        If stdin is not a TTY (tests, CI, pipes) — raises the original
        validation error.
        """
        import sys

        from kernel.sandbox.terminal import (
            ApprovalRequiredError,
            TerminalExecutor,
            _enter_hitl,
            _exit_hitl,
            ask_in_window,
            input_before_deadline,
            sanitize_display_text,
        )

        if not sys.stdin.isatty():
            raise ApprovalRequiredError(reason)

        from rich.console import Console

        # Pause background TUI rendering
        if TerminalExecutor._hitl_suspend_fn is not None:
            TerminalExecutor._hitl_suspend_fn()



        _enter_hitl()
        try:
            console = Console()
            command_text = sanitize_display_text(shown_command(command))
            parts = (command_text, sanitize_display_text(folder) if folder else "", sanitize_display_text(reason))

            def show(fit: bool) -> bool:
                panel, cut = _command_panel(console, *parts, fit=fit)
                console.print(panel)
                return cut

            def ask(prompt: str) -> str:
                try:
                    return input_before_deadline(prompt, timeout).strip().lower()
                except EOFError:
                    raise ApprovalRequiredError(reason)

            choice = ask_in_window(console, show, "Allow execution? [y/N]", ask)

            return choice in ("y", "yes")
        finally:
            _exit_hitl()
            # Resume background TUI rendering
            if TerminalExecutor._hitl_resume_fn is not None:
                TerminalExecutor._hitl_resume_fn()


def shown_command(command: list[str]) -> str:
    """The argv as it is, or a script as it is written: nobody can judge a script by one escaped line."""
    return approval_line(command, "") if is_script(command) else json.dumps(command, ensure_ascii=False)


def _command_panel(console, command: str, folder: str, reason: str, fit: bool):
    """The command question's panel and whether anything was cut to fit it into the window."""
    from rich.panel import Panel
    from rich.text import Text

    from kernel.protocol.unified_diff import FRAME_ROWS
    from kernel.sandbox.terminal import cut_text

    width = console.width - 6

    def wrapped(text):
        return list(text.wrap(console, width, overflow="fold"))

    heading = Text("⚠️  DANGEROUS COMMAND DETECTED\n\n", style="bold red")
    footer = Text(
        "\n\nThis command requires explicit authorization. "
        "Proceed only if every part of the command and the reason are expected.",
        style="dim",
    )
    argv = Text.assemble(("Command / Команда: ", "bold"), (command, "yellow"))
    where = Text.assemble(("Directory / Каталог: ", "bold"), (folder, "yellow")) if folder else None
    why = Text.assemble(("Reason: ", "bold"), reason)
    cut = False
    if fit:
        # The heading with its blank line, the footer with its own, and the line of the question.
        room = console.height - FRAME_ROWS - 1 - 2 - len(wrapped(footer[1:]))
        # The folder and the reason keep a share each; the command gets the rest, its beginning first.
        why_room = min(len(wrapped(why)), max(2, room // 3))
        where_room = min(len(wrapped(where)), max(2, room // 4)) if where else 0

        def head(text, rows: int):
            nonlocal cut
            fitted, dropped = cut_text(console, text, width, rows)
            cut = cut or dropped
            return fitted

        argv = head(argv, max(2, room - why_room - where_room))
        where = head(where, where_room) if where else None
        why = head(why, why_room)
    body = Text("\n").join(part for part in (argv, where, why) if part is not None)
    panel = Panel(
        Text.assemble(heading, body, footer),
        border_style="red",
        title=Text("Security Check — Human-in-the-Loop", style="bold"),
        title_align="left",
        padding=(1, 2),
    )
    return panel, cut


def confirm_command_in(
    gate: ApprovalGate, command: list[str], reason: str, folder: str, **options: float,
) -> bool:
    """``confirm_command`` for a command of a subfolder; ``folder`` is "" for the workspace root.

    A gate written without the ``folder`` parameter still has to show it, so it reads it in the reason.
    The signature decides, not a failed call: a ``TypeError`` of the gate's own stays an error.
    """
    if not folder:
        return gate.confirm_command(command, reason, **options)
    try:
        inspect.signature(gate.confirm_command).bind(command, reason, folder=folder, **options)
    except TypeError:
        return gate.confirm_command(command, f"{reason}\nDirectory / Каталог: {folder}", **options)
    return gate.confirm_command(command, reason, folder=folder, **options)


def one_line(text: str) -> str:
    """Text from the agent inside a sentence of the program's: no line of it may stand alone and pass for one."""
    return "".join(char if char.isprintable() else " " for char in text)


def offer_script_rules(gate: object, rules: tuple[str, ...]) -> None:
    """Tell the gate which rules "don't ask again" would save for the script asked about next.

    Optional for a gate: one that does not know scripts can be remembered offers nothing.
    """
    offer = getattr(gate, "offer_script_rules", None)
    if offer is not None:
        offer(rules)


def show_code(gate: object, warnings: list[str], texts: dict[str, str]) -> None:
    """Give the gate what the command asked about next was found to do, and the text of the files that do it.

    Optional for a gate: a person reads the reason and opens the file, auto mode's classifier can do neither.
    """
    show = getattr(gate, "show_code", None)
    if show is not None:
        show(warnings, texts)


def nobody_answers(gate: object) -> bool:
    """True for a gate with no person behind it: one that refuses everything or allows everything."""
    return bool(getattr(gate, "nobody_answers", False))


def person_confirms(gate: object, title: str, body: str, question: str) -> bool:
    """A yes that only the person can give: never a classifier's, never an automatic one.

    For steps that cannot be undone. Auto mode's classifier is skipped
    (``confirm_by_person``), and a gate with no person behind it answers no.
    """
    if nobody_answers(gate):
        return False
    ask = getattr(gate, "confirm_by_person", None)
    if ask is not None:
        return ask(title, body, question)
    return gate.confirm(title, body, question)


class DenyApprovalGate:
    """For an agent nobody can answer for (a helper): every approval is refused, never assumed."""

    # Read by the refusal texts: "the person declined" would be false here, no one was asked.
    nobody_answers = True

    def confirm(self, title: str, body: str, question: str, timeout: float | None = None) -> bool:
        return False

    def confirm_command(
        self, command: list[str], reason: str, timeout: float | None = None, folder: str = "",
    ) -> bool:
        return False

    def confirm_fetch_domain(self, host: str, url: str, timeout: float | None = None) -> FetchDecision:
        return "deny"

    def waiting_confirm_command(self) -> threading.Timer | None:
        return None


class ContainerApprovalGate:
    """Answers yes to every question, for a run inside a throwaway container.

    A benchmark task runs Kvist in a container nobody watches: a question there
    would only hang the run. Every answer is written to stderr, so the task's log
    shows what was let through. It refuses to exist outside a container.
    """

    # Its yes is automatic, so a step only the person may approve is refused here.
    nobody_answers = True

    def __init__(self) -> None:
        from kernel.sandbox.sandbox import running_in_container

        if not running_in_container():
            raise RuntimeError("ContainerApprovalGate is only allowed inside a Docker or Podman container")

    def commit_remembered_rule(self) -> None:
        """Nothing to remember: the container is thrown away after the task."""

    def confirm(self, title: str, body: str, question: str, timeout: float | None = None) -> bool:
        _log_container_approval(title)
        return True

    def confirm_fetch_domain(self, host: str, url: str, timeout: float | None = None) -> FetchDecision:
        _log_container_approval(f"fetch {url}")
        return "once"

    def waiting_confirm_command(self) -> threading.Timer | None:
        return None

    def confirm_command(
        self, command: list[str], reason: str, timeout: float | None = None, folder: str = "",
    ) -> bool:
        _log_container_approval(f"{json.dumps(command, ensure_ascii=False)}: {reason}")
        return True


def _log_container_approval(what: str) -> None:
    import sys

    print(f"[kvist container] approved: {what}", file=sys.stderr, flush=True)
