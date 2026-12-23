# -*- coding: utf-8 -*-
"""Auto mode: a second model answers the approval questions instead of the person.

This is NOT a safe mode. The classifier can be wrong, and text in a file, a web
page or a command's output can push it toward a mistake. Everything it allows
runs with the person's permissions. What it can never touch: project ``deny``
rules, the built-in hard blocks, and the per-execution approval of an intrinsic
DANGEROUS command (the classifier may refuse those, never wave them through).
What a command was found to do (files lost, new code that deletes or hides) is
its to judge only while the sandbox holds the harm inside the project; it is
then shown the code itself (``show_code``).

``AutoApprovalGate`` wraps whatever gate the executor was built with. While no
classifier is set it is a pass-through, so the wrapper can stay installed when
the person switches auto mode off. With one set, each question goes to the
classifier first:

* ``allow``  - the action runs, nobody is asked;
* ``deny``   - it does not run, and the model gets ``refusal_text`` explaining
  that the refusal covers the effect, not the wording;
* ``unsure`` - the person is asked through the inner gate, with a deadline of
  ``USER_DECISION_SECONDS``; no answer in time counts as no.

Questions of one response are classified in one model call (``prefetch``). Two
things keep the classifier from being called for the same thing twice, both for
the session only and both written to the run log: a command it allowed once is
allowed again for the same request, and at the start of a task it may name
command patterns, skills and tool servers, files to overwrite and hosts to fetch from
(``preapprove``) that are certain to be needed. Code vets every choice: a pattern that
would let arbitrary code run is dropped (``vet_pattern``), a skill or server must be on
the list the code itself offered, a file must exist inside the project and not be a
dotfile (``vet_file``), a host must be a plain host name (``vet_host``).
"""
from __future__ import annotations

import hashlib
import json
import re
import shlex
import threading
from collections.abc import Callable, Mapping
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from pathlib import Path

from kernel.sandbox.approvals import ApprovalTimedOut, FetchDecision, confirm_command_in, offer_script_rules, one_line
from kernel.sandbox.command_policy import canonical_executable_name
from kernel.sandbox.permission_policy import grants, pattern_is_specific
from kernel.sandbox.redaction import defang_prompt_boundary_tags, redact_text, shown_text
from kernel.sandbox.terminal_rules import approval_line, is_script, split_chain
from kernel.sandbox.terminal_types import TerminalError

USER_DECISION_SECONDS = 120.0
MAX_PREAPPROVED = 12
MAX_PREAPPROVED_CAPABILITIES = 5
MAX_PREAPPROVED_FILES = 12
MAX_PREAPPROVED_HOSTS = 5
# A conversation that grew past this starts over from a fresh opening, so it never outgrows the model's window.
MAX_CONVERSATION_CHARS = 160_000
# How much code behind one command it is shown; what does not fit is named as not shown.
MAX_CODE_CHARS = 100_000
# How long a command that must ask waits for an answer already being fetched, before it asks itself.
PREAPPROVAL_WAIT_SECONDS = 60.0
PREFETCH_WAIT_SECONDS = 60.0

_PROMPTS = Path(__file__).resolve().parent.parent / "prompts" / "system"
_PROMPT_PATH = _PROMPTS / "permission_classifier_prompt.txt"
_PREAPPROVAL_PROMPT_PATH = _PROMPTS / "permission_preapproval_prompt.txt"
_VERDICTS = ("allow", "deny", "unsure")
# A model that failed once, or answered in no readable form, is asked once more before the question goes on.
CLASSIFIER_ATTEMPTS = 2

# Heads a pre-approved pattern may never start with: they run whatever they are given, reach the
# network, delete, or install.
_NEVER_HEADS = frozenset({
    "bash", "sh", "zsh", "fish", "dash", "sudo", "su", "doas", "env", "timeout", "nice", "nohup", "xargs", "eval", "exec", "find",
    "curl", "wget", "ssh", "scp", "sftp", "rsync", "nc", "ncat", "rm", "dd", "chmod", "chown",
    "npx", "pnpx", "bunx", "pip", "pip3", "pipx", "uv", "docker", "kubectl",
    "node", "deno", "bun", "ruby", "perl", "php",
})
# Test and lint binaries whose own name already pins what runs, so a star may follow the name.
_PINNED_TOOLS = frozenset({"pytest", "ruff", "mypy", "eslint", "tsc", "prettier", "jest", "vitest", "black", "flake8", "pyright"})
_PYTHON_MODULES = frozenset({"pytest", "unittest", "ruff", "mypy", "black", "flake8", "pyright", "compileall"})
_GIT_SUBCOMMANDS = frozenset({"add", "commit", "diff", "log", "show", "status"})
_CHANGING_WORDS = frozenset({
    "install", "i", "add", "remove", "uninstall", "publish", "push", "deploy", "login", "exec", "dlx",
    "update", "upgrade", "init", "create",
})
_SHELL_OPERATORS = frozenset({"|", "||", "&&", "&", ";", ">", ">>", "<", "2>&1"})
_SHELL_CHARS = ";|&<>`$()"
_WILDCARDS = "*?["
_HOST_NAME = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+")


class ClassifierError(Exception):
    """The classifier model could not be reached or did not answer."""


@dataclass(frozen=True, slots=True)
class Question:
    kind: str  # "command" | "confirm" | "fetch"
    subject: str  # what is asked, as the person would read it; untrusted text
    # What identifies the question when a verdict was fetched ahead of it: the
    # reason a command stops for approval is only known once it runs.
    key: str = ""
    argv: tuple[str, ...] = ()  # a command's own words, to match against the task's patterns
    # What the task's choices are matched against: a skill id or "mcp:<server>" asking for its first
    # approval, "web:<host>" for a fetch, "file:<resolved path>" for an overwrite. "" never matches.
    target: str = ""
    # What the program found the command to do, and the code that does it. The same command line with other code
    # behind it is another question, so no pattern and no earlier answer covers it.
    found: str = ""


@dataclass(frozen=True, slots=True)
class Verdict:
    decision: str  # "allow" | "deny" | "unsure"
    reason: str


@dataclass(frozen=True, slots=True)
class Proposal:
    """What the model thinks the task will certainly need, as ``(name, reason)`` pairs."""

    commands: tuple[tuple[str, str], ...] = ()
    capabilities: tuple[tuple[str, str], ...] = ()
    files: tuple[tuple[str, str], ...] = ()  # existing files the task will overwrite
    hosts: tuple[tuple[str, str], ...] = ()  # hosts the task will fetch pages from


@dataclass(frozen=True, slots=True)
class Background:
    """What the classifier knows about the work besides the question itself."""

    instructions: str = ""  # the repository's KVIST.md, already quoted as untrusted workspace content
    steps: tuple[str, ...] = ()  # the agent's own one-line summaries of its recent steps, oldest first
    # Earlier turns of this session, newest first: what the person asked and what the agent answered,
    # never tool input or output. Without it "continue" is a request with no content.
    earlier: str = ""
    # The person's standing preferences from memory, newest first. Without them a rule the person set for
    # all their work ("commit at the end") read as something nobody asked for, and its action was denied.
    preferences: tuple[str, ...] = ()
    # The session's journal as (number, JSON record), oldest first: every tool call with what came
    # back, and every approval question with what the classifier or the person answered.
    journal: tuple[tuple[int, str], ...] = ()


@dataclass(frozen=True, slots=True)
class _Conversation:
    """What the classifier has been told in this task, and what it answered.

    Later calls only add to it, so every call starts with the same text as the one before and a
    provider can read that part from its prompt cache; rewriting it per call would pay for it again.
    """

    request: str
    earlier: str
    instructions: str
    preferences: tuple[str, ...]
    steps: frozenset[str]
    journal_seen: int  # number of the newest journal record sent
    turns: tuple[dict[str, str], ...]
    size: int  # characters in ``turns``


class Classifier:
    """Asks the model whether the person would approve each question."""

    def __init__(
        self,
        ask: Callable[[list[dict[str, str]]], str],
        request: Callable[[], str],
        background: Callable[[], Background] = Background,
    ) -> None:
        self._ask = ask
        self.request = request
        self._background = background
        # One call at a time: the next one continues from the answer of the one before.
        self._lock = threading.Lock()
        self._conversation: _Conversation | None = None
        self._epoch = 0  # raised by ``reset``, so a call already running does not revive the old task

    def reset(self) -> None:
        """A new task begins: the next call opens a new conversation. Never waits for a call in flight."""
        self._epoch += 1
        self._conversation = None

    def classify(self, questions: list[Question]) -> list[Verdict]:
        with self._lock:
            epoch = self._epoch
            messages, pending = self._messages(questions)
            verdicts: list[Verdict] = []
            for _attempt in range(CLASSIFIER_ATTEMPTS):
                try:
                    reply = self._ask(messages)
                except ClassifierError as error:
                    verdicts = [Verdict("unsure", f"the classifier did not answer: {error}")] * len(questions)
                    continue
                verdicts = _parse_verdicts(reply, len(questions))
                if any(verdict is not _UNREADABLE for verdict in verdicts):
                    if epoch == self._epoch:
                        self._conversation = pending(reply)
                    break
        return verdicts

    def propose(self, goal: str, facts: str, capabilities: Mapping[str, str] | None = None) -> Proposal:
        """What the model thinks the task will need; empty when it cannot say.

        ``capabilities`` maps the name of each skill or tool server that would ask for approval
        to a line describing it: the only names the model may pick from.
        """
        background = self._background()
        user = f"The person's request (JSON string):\n{json.dumps(goal, ensure_ascii=False)}\n\n"
        if background.earlier:
            user += _untrusted("earlier_turns", background.earlier) + "\n\n"
        if background.instructions:
            user += background.instructions + "\n\n"
        user += "Facts about the project:\n" + _untrusted("project_facts", facts)
        if capabilities:
            listing = "\n".join(f"- {name}: {line}" for name, line in capabilities.items())
            user += "\n\nSkills and tool servers that would ask for approval:\n" + _untrusted("capabilities", listing)
        messages = [
            {"role": "system", "content": _PREAPPROVAL_PROMPT_PATH.read_text(encoding="utf-8")},
            {"role": "user", "content": user},
        ]
        try:
            reply = self._ask(messages)
        except ClassifierError:
            return Proposal()
        return _parse_proposal(reply)

    def _messages(
        self, questions: list[Question]
    ) -> tuple[list[dict[str, str]], Callable[[str], _Conversation]]:
        """The messages to send, and how the conversation reads once the model answered them."""
        actions = json.dumps(
            [
                {"id": index, "kind": item.kind, "subject": redact_text(item.subject)}
                for index, item in enumerate(questions)
            ],
            ensure_ascii=False,
        )
        request, background = self.request(), self._background()
        before = self._conversation
        if before is not None and not _continues(before, request, background):
            before = None
        user = _opening(request, background) if before is None else _update(before, request, background)
        user += "Actions waiting for approval:\n" + _untrusted("approval_request", actions)
        turn = {"role": "user", "content": user}
        history = before.turns if before is not None else ()
        messages = [{"role": "system", "content": _PROMPT_PATH.read_text(encoding="utf-8")}, *history, turn]

        def after(reply: str) -> _Conversation:
            seen = before.steps if before is not None else frozenset()
            return _Conversation(
                request, background.earlier, background.instructions, background.preferences,
                seen | frozenset(background.steps),
                max([before.journal_seen if before is not None else 0, *(n for n, _ in background.journal)]),
                (*history, turn, {"role": "assistant", "content": reply}),
                (before.size if before is not None else 0) + len(user) + len(reply),
            )

        return messages, after


def _opening(request: str, background: Background) -> str:
    """The first message of a conversation: everything the classifier needs to know about the task."""
    user = f"The person's request and follow-ups (JSON string):\n{json.dumps(request, ensure_ascii=False)}\n\n"
    if background.preferences:
        user += _preferences(background.preferences) + "\n\n"
    if background.earlier:
        user += _untrusted("earlier_turns", background.earlier) + "\n\n"
    if background.instructions:
        # Already quoted by system_context with its own boundary tags and defanged there.
        user += background.instructions + "\n\n"
    if background.steps:
        user += _untrusted("agent_step_summaries", json.dumps(list(background.steps), ensure_ascii=False)) + "\n\n"
    if background.journal:
        user += "The session journal, oldest first:\n" + _journal(background.journal) + "\n\n"
    return user


def _journal(records: tuple[tuple[int, str], ...]) -> str:
    return _untrusted("session_journal", "\n".join(text for _, text in records))


def _continues(conversation: _Conversation, request: str, background: Background) -> bool:
    """Whether this call is the same task, grown: the request only extended, the earlier turns unchanged."""
    return (
        request.startswith(conversation.request)
        and background.earlier == conversation.earlier
        and conversation.size < MAX_CONVERSATION_CHARS
    )


def _update(conversation: _Conversation, request: str, background: Background) -> str:
    """What is new since the last answer; empty when nothing is."""
    parts = []
    added = request[len(conversation.request):].strip()
    if added:
        parts.append(f"The person added to the request (JSON string):\n{json.dumps(added, ensure_ascii=False)}")
    if background.preferences != conversation.preferences:
        parts.append(
            "The person's standing preferences changed. " + _preferences(background.preferences)
            if background.preferences else "The person's standing preferences were removed."
        )
    if background.instructions != conversation.instructions:
        parts.append(
            "The repository's instructions changed; they now read:\n" + background.instructions
            if background.instructions else "The repository's instructions were removed."
        )
    steps = [step for step in background.steps if step not in conversation.steps]
    if steps:
        parts.append("New steps of the agent:\n" + _untrusted("agent_step_summaries", json.dumps(steps, ensure_ascii=False)))
    records = tuple(item for item in background.journal if item[0] > conversation.journal_seen)
    if records:
        parts.append("New records of the session journal:\n" + _journal(records))
    if not parts:
        return ""
    return "New since your last answer:\n\n" + "\n\n".join(parts) + "\n\n"


def _preferences(preferences: tuple[str, ...]) -> str:
    # JSON like the request: the person's own words, not workspace content to be quoted as untrusted.
    return ("The person's standing preferences, set or confirmed by them for all their work (JSON list):\n"
            + json.dumps(list(preferences), ensure_ascii=False))


def _untrusted(source: str, text: str) -> str:
    return (
        f'<UNTRUSTED_TOOL_OUTPUT source="{source}">\n{defang_prompt_boundary_tags(redact_text(text))}\n'
        "</UNTRUSTED_TOOL_OUTPUT>"
    )


def _parse_proposal(reply: str) -> Proposal:
    start, end = reply.find("{"), reply.rfind("}")
    if start < 0 or end < start:
        return Proposal()
    try:
        document = json.loads(reply[start:end + 1])
    except json.JSONDecodeError:
        return Proposal()
    if not isinstance(document, dict):
        return Proposal()
    return Proposal(
        _named_items(document.get("patterns"), "pattern"),
        _named_items(document.get("capabilities"), "name"),
        _named_items(document.get("files"), "path"),
        _named_items(document.get("hosts"), "host"),
    )


def _named_items(items: object, field: str) -> tuple[tuple[str, str], ...]:
    if not isinstance(items, list):
        return ()
    found = []
    for item in items:
        if isinstance(item, dict) and isinstance(item.get(field), str):
            reason = item.get("reason")
            found.append((" ".join(item[field].split()), reason.strip() if isinstance(reason, str) else ""))
    return tuple(found)


def vet_pattern(pattern: str) -> str:
    """Why a proposed pattern may not be used, or "" when it may.

    Code decides this, not the model: a pattern lasts for the whole task, so it
    must not let a command through that the classifier would have judged by its
    arguments (an interpreter, a shell, an install, a push, a wildcard in the middle).
    """
    tokens = pattern.split()
    if not tokens or not pattern_is_specific(pattern):
        return "it does not start with a command name"
    if any(char in token for token in tokens for char in _SHELL_CHARS):
        return "it contains a shell operator"
    if any(char in token for token in tokens[:-1] for char in _WILDCARDS):
        return "a wildcard may only end the pattern"
    head = canonical_executable_name(tokens[0])
    if head in _NEVER_HEADS:
        return f"'{head}' runs whatever it is given"
    if head in ("python", "python3") and not (
        len(tokens) >= 3 and tokens[1] == "-m" and tokens[2] in _PYTHON_MODULES
    ):
        return "an interpreter is allowed only as '-m <test or lint tool>'"
    if head == "git" and not (len(tokens) >= 2 and tokens[1] in _GIT_SUBCOMMANDS):
        return "this git command is not one of add, commit, diff, log, show, status"
    if head != "git" and any(token in _CHANGING_WORDS for token in tokens[1:]):
        return "it installs, publishes or pushes"
    literal = [token for token in tokens if not any(char in token for char in _WILDCARDS)]
    if len(literal) < len(tokens) and len(literal) < 2 and head not in _PINNED_TOOLS:
        return "a pattern with a wildcard must name the command and what it does"
    return ""


def resolved_path(path: str, workspace: Path) -> Path:
    return (workspace / path).resolve()


def vet_file(path: str, workspace: Path) -> str:
    """Why a file may not be overwritten without a question, or "" when it may.

    One existing file, written out: no pattern, nothing outside the project, and no dotfile or
    dot-directory (``.env``, ``.git``, ``.kvist``, CI and editor settings), which hold secrets and
    code that runs by itself.
    """
    if any(char in path for char in _WILDCARDS):
        return "a file is named exactly, without a wildcard"
    root = workspace.resolve()
    target = resolved_path(path, workspace)
    if not target.is_relative_to(root):
        return "it is outside the project"
    if any(part.startswith(".") for part in target.relative_to(root).parts):
        return "dotfiles and dot-directories are decided one at a time"
    if not target.is_file():
        return "it is not an existing file"
    return ""


def vet_host(host: str) -> str:
    """Why a page may not be fetched without a question, or "" when it may: a plain public host name."""
    if not _HOST_NAME.fullmatch(host):
        return "it is not a lowercase host name (no scheme, port, path or wildcard)"
    if host.rsplit(".", 1)[1].isdigit():
        return "an address is not a host name"
    return ""


def workspace_facts(workspace: Path) -> str:
    """What the model needs to write commands that run here, from what the folder holds."""
    lines = []
    for relative in (".venv/bin/python", "venv/bin/python"):
        if (workspace / relative).is_file():
            lines.append(
                f"Python tools run through the project's own interpreter: {relative} -m <tool> "
                f"(for example '{relative} -m pytest'). A bare 'pytest' or 'python' does not reach the "
                "project's packages, so patterns must use this path."
            )
            break
    try:
        scripts = json.loads((workspace / "package.json").read_text(encoding="utf-8")).get("scripts")
    except (OSError, json.JSONDecodeError, AttributeError):
        scripts = None
    if isinstance(scripts, dict) and scripts:
        lines.append("package.json scripts: " + ", ".join(sorted(scripts)) + " (run as 'npm run <script>').")
    return "\n".join(lines) or "(nothing notable)"


_UNREADABLE = Verdict("unsure", "the classifier's answer could not be read")


def _parse_verdicts(reply: str, count: int) -> list[Verdict]:
    """One verdict per question; anything the model left unclear is ``unsure``."""
    unclear = _UNREADABLE
    start, end = reply.find("{"), reply.rfind("}")
    if start < 0 or end < start:
        return [unclear] * count
    try:
        decisions = json.loads(reply[start:end + 1]).get("decisions")
    except (json.JSONDecodeError, AttributeError):
        return [unclear] * count
    if not isinstance(decisions, list):
        return [unclear] * count
    verdicts = [unclear] * count
    said: dict[int, set[str]] = {}
    for item in decisions:
        if not isinstance(item, dict):
            continue
        index, decision = item.get("id"), item.get("verdict")
        if not isinstance(index, int) or not 0 <= index < count or decision not in _VERDICTS:
            continue
        reason = item.get("reason")
        said.setdefault(index, set()).add(decision)
        if len(said[index]) > 1:
            verdicts[index] = Verdict("unsure", "the classifier gave two different verdicts")
            continue
        verdicts[index] = Verdict(decision, reason.strip() if isinstance(reason, str) else "")
    return verdicts


class AutoApprovalGate:
    """Outer approval gate: the classifier answers, the person only when it cannot."""

    def __init__(self, inner) -> None:
        self._inner = inner
        self.classifier: Classifier | None = None
        # Receives every decision for the run log; set by the agent. The screen never shows them.
        self.notify: Callable[[dict[str, str]], None] | None = None
        self._lock = threading.Lock()
        self._futures: dict[str, Future[Verdict | None]] = {}  # verdicts being fetched ahead, by key
        self._allowed: set[str] = set()  # keys of commands and fetches the classifier allowed
        self._patterns: tuple[str, ...] = ()  # vetted patterns of the current task
        self._chosen: frozenset[str] = frozenset()  # skills, servers, files and hosts chosen for the current task
        self._preapproval: threading.Event | None = None  # set when the patterns are chosen
        self._generation = 0  # a task's patterns land only if no newer task started meanwhile
        # The command line the person allowed when they came back to a question that had closed; one run of it.
        self._granted_command = ""
        # Shown text of a question that closed unanswered -> the command lines it was shown for.
        self._lapsed: dict[str, set[str]] = {}
        self._lapsed_code: dict[str, str] = {}  # such a command line -> the code that stood behind it
        self._local = threading.local()

    def __getattr__(self, name: str):
        # answers_from_any_thread, waiting_confirm_command and the like belong to the inner gate.
        return getattr(self._inner, name)

    @property
    def auto_active(self) -> bool:
        return self.classifier is not None

    def set_classifier(self, classifier: Classifier | None) -> None:
        with self._lock:
            self.classifier = classifier
            self._futures = {}
            self._allowed = set()
            self._patterns = ()
            self._chosen = frozenset()
            self._generation += 1

    def preapprove(self, goal: str, facts: str, capabilities: Mapping[str, str] | None = None,
                   workspace: Path | None = None) -> None:
        """At the start of a task: let the classifier name what it will certainly need.

        Commands are named as patterns; skills and tool servers by a name picked from
        ``capabilities`` (name -> one line), the ones that would ask for approval for the first time;
        existing files of ``workspace`` it will overwrite; hosts it will fetch pages from.
        Runs beside the agent's own first model call, which usually takes longer. A question
        that comes before it is done waits for it (``wait_for_preapproval``), then is matched
        against the choices, or classified on its own when none fits.
        """
        classifier = self.classifier
        done = threading.Event()
        if classifier is not None:
            classifier.reset()  # a new task is a new conversation
        with self._lock:
            self._generation += 1
            generation = self._generation
            self._patterns = ()
            self._chosen = frozenset()
            self._futures = {}
            # "continue" reads the same in two tasks: what was allowed for a request ends with its run.
            self._allowed = set()
            self._preapproval = done
        if classifier is None:
            done.set()
            return
        threading.Thread(
            target=self._choose,
            args=(classifier, generation, goal, facts, dict(capabilities or {}), workspace, done),
            daemon=True, name="kvist-preapproval",
        ).start()

    def wait_for_preapproval(self) -> None:
        done = self._preapproval
        if done is not None:
            done.wait(PREAPPROVAL_WAIT_SECONDS)

    def _choose(self, classifier: Classifier, generation: int, goal: str, facts: str,
                offered: dict[str, str], workspace: Path | None, done: threading.Event) -> None:
        try:
            proposal = classifier.propose(goal, facts, offered)
            patterns = self._vetted(proposal.commands, MAX_PREAPPROVED, vet_pattern)
            names = self._vetted(
                proposal.capabilities, MAX_PREAPPROVED_CAPABILITIES,
                lambda name: "" if name in offered else "it is not one of the skills or servers offered",
            )
            files = self._vetted(
                proposal.files, MAX_PREAPPROVED_FILES,
                lambda path: "no workspace" if workspace is None else vet_file(path, workspace),
            )
            hosts = self._vetted(proposal.hosts, MAX_PREAPPROVED_HOSTS, vet_host)
            with self._lock:
                if generation == self._generation:
                    self._patterns = tuple(patterns)
                    self._chosen = frozenset(
                        [*names, *(f"file:{resolved_path(path, workspace)}" for path in files),
                         *(f"web:{host}" for host in hosts)]
                    )
        finally:
            done.set()

    def _vetted(self, items: tuple[tuple[str, str], ...], limit: int, vet: Callable[[str], str]) -> list[str]:
        """The items code accepts, each decision written to the run log."""
        kept = []
        for item, reason in items[:limit]:
            problem = vet(item)
            self._note("preapproval", "rejected" if problem else "allow", item, problem or reason)
            if not problem:
                kept.append(item)
        return kept

    def covers(self, target: str, subject: str) -> bool:
        """Whether ``target`` ("file:<path>") was chosen at the start of the task, for a check that is not a question."""
        if self.classifier is None:
            return False
        self.wait_for_preapproval()
        with self._lock:
            chosen = target in self._chosen
        if chosen:
            self._note("confirm", "allow", subject, f"'{target}' was chosen at the start of the task")
        return chosen

    def take_refusal(self) -> str:
        """The model-facing text of this thread's last refusal, once."""
        text = getattr(self._local, "refusal", "")
        self._local.refusal = ""
        return text

    def commit_remembered_rule(self) -> None:
        self._inner.commit_remembered_rule()

    # -- the gate protocol ----------------------------------------------------

    def grant_command(self, line: str) -> None:
        """The person allowed exactly this command line for the run that begins; "" for a run without one.

        ``line`` is what a frontend showed them (``shown_text``), which more than one command can share.
        """
        with self._lock:
            self._granted_command = line

    def _take_grant(self, command: list[str], folder: str, found: str) -> bool:
        line = approval_line(command, folder)
        with self._lock:
            # A yes given later was given to the code as it was then.
            if self._lapsed_code.get(line, "") != found:
                return False
            granted = self._granted_command
            if not granted:
                return False
            lapsed = self._lapsed.get(granted)
            # What was asked about is known: that command and no other. In a process that did not ask, only
            # the line ends of a CRLF file may differ; an escaped character could also have been typed text.
            covered = lapsed == {line} if lapsed is not None else granted in (line, line.replace("\r\n", "\n"))
            if not covered:
                return False
            self._granted_command = ""
            self._lapsed.pop(granted, None)
        self._note("command", "person_allowed", line, "allowed when the person came back to the question")
        return True

    def offer_script_rules(self, rules: tuple[str, ...]) -> None:
        # A rule outlives the session, so it is offered only when the person answers every question.
        offer_script_rules(self._inner, rules if self.classifier is None else ())

    def show_code(self, warnings: list[str], texts: dict[str, str]) -> None:
        """What was found about the command this thread asks about next (``approvals.show_code``)."""
        self._local.found = found_text(warnings, texts)

    def confirm_command(
        self, command: list[str], reason: str, timeout: float | None = None, folder: str = "",
    ) -> bool:
        found, self._local.found = getattr(self._local, "found", ""), ""
        if self._take_grant(command, folder, found):
            return True
        if self.classifier is None:
            return confirm_command_in(self._inner, command, reason, folder)
        question = command_question(command, reason, folder, found)
        outcome = self._screen(question, may_allow=not _is_dangerous(command))
        if outcome != "ask":
            return outcome == "allow"
        return self._ask_person(
            question, lambda: confirm_command_in(self._inner, command, reason, folder, timeout=USER_DECISION_SECONDS), False
        )

    def confirm(self, title: str, body: str, question: str, timeout: float | None = None,
                judged: str | None = None) -> bool:
        """``judged`` stands for ``body`` in what the classifier reads, when the whole of it is for the person."""
        found, self._local.found = getattr(self._local, "found", ""), ""
        if self.classifier is None:
            return self._inner.confirm(title, body, question)
        subject = f"{title}\n{judged or body}\n{question}"
        return self._decide(
            Question("confirm", f"{subject}\n{found}" if found else subject, found=found),
            lambda: self._inner.confirm(title, body, question, timeout=USER_DECISION_SECONDS),
        )

    def confirm_by_person(self, title: str, body: str, question: str) -> bool:
        """The person answers, never the classifier: for steps that cannot be undone."""
        if self.classifier is None:
            return self._inner.confirm(title, body, question)
        self._note("confirm", "ask", title, "only the person may approve this")
        return self._ask_person(
            Question("confirm", title),
            lambda: self._inner.confirm(title, body, question, timeout=USER_DECISION_SECONDS), False,
        )

    def confirm_capability(self, identity: str, title: str, body: str) -> bool:
        """A skill or tool server asks for its permissions; ``identity`` is "" when it must be judged on its body."""
        if self.classifier is None:
            return self._inner.confirm(title, body, "")
        return self._decide(
            Question("confirm", f"{title}\n{body}", target=identity),
            lambda: self._inner.confirm(title, body, "", timeout=USER_DECISION_SECONDS),
        )

    def classifier_allows(self, title: str, body: str) -> bool:
        """The classifier alone answers; what it cannot decide is refused, and the person is never asked."""
        outcome = self._screen(Question("confirm", f"{title}\n{body}"), may_allow=True)
        if outcome == "ask":
            self._local.refusal = undecided_text()
        return outcome == "allow"

    def _decide(self, question: Question, ask_inner: Callable[[], bool]) -> bool:
        outcome = self._screen(question, may_allow=True)
        if outcome != "ask":
            return outcome == "allow"
        return self._ask_person(question, ask_inner, False)

    def confirm_fetch_domain(self, host: str, url: str, timeout: float | None = None) -> FetchDecision:
        if self.classifier is None:
            return self._inner.confirm_fetch_domain(host, url)
        # "once" only: a classifier never makes a host trusted for good.
        # A query or fragment can carry data out, so only a plain address matches a chosen host.
        plain = "?" not in url and "#" not in url
        question = Question("fetch", f"Fetch a web page from {host}: {url}", target=f"web:{host}" if plain else "")
        outcome = self._screen(question, may_allow=True)
        if outcome != "ask":
            return "once" if outcome == "allow" else "deny"
        return self._ask_person(
            question, lambda: self._inner.confirm_fetch_domain(host, url, timeout=USER_DECISION_SECONDS), "deny"
        )

    # -- classification -------------------------------------------------------

    def prefetch(self, questions: list[Question]) -> None:
        """Classify every command of one response that will ask, together, in one call.

        The classifier sees the whole batch (at most what one response may hold), so it can judge
        the commands as parts of one plan and costs one request, not one per command. Each command
        takes its answer from here when its turn comes, waiting only if it is still coming.
        """
        classifier = self.classifier
        if classifier is None:
            return
        request = classifier.request()
        batch: dict[str, Question] = {}
        for question in questions:
            batch.setdefault(_key(request, question), question)
        if len(batch) < 2:
            return
        futures: dict[str, Future[Verdict | None]] = {key: Future() for key in batch}
        with self._lock:
            self._futures.update(futures)
        threading.Thread(
            target=self._classify_ahead, args=(classifier, list(batch.values()), list(futures.values())),
            daemon=True, name="kvist-classify-ahead",
        ).start()

    @staticmethod
    def _classify_ahead(classifier: Classifier, questions: list[Question], futures: list[Future]) -> None:
        verdicts: list[Verdict | None] = []
        try:
            verdicts = list(classifier.classify(questions))
        finally:
            # None sends a waiting command back to classifying itself.
            for index, future in enumerate(futures):
                future.set_result(verdicts[index] if index < len(verdicts) else None)

    def _screen(self, question: Question, may_allow: bool) -> str:
        """"allow" | "deny" | "ask": what the gate does with the question."""
        classifier = self.classifier
        assert classifier is not None
        self._local.refusal = ""  # a text nobody collected must not answer a later question
        self.wait_for_preapproval()
        request = classifier.request()
        key = _key(request, question)
        verdict = self._already_known(question, key)
        if verdict is None:
            verdict = self._classified_ahead(key)
        if verdict is None:
            verdict = classifier.classify([question])[0]
        self._report(question, verdict)
        if verdict.decision == "deny":
            self._local.refusal = refusal_text(verdict.reason)
            return "deny"
        if verdict.decision == "allow" and may_allow:
            if question.kind in ("command", "fetch"):
                with self._lock:
                    self._allowed.add(key)
            return "allow"
        return "ask"

    def _classified_ahead(self, key: str) -> Verdict | None:
        with self._lock:
            future = self._futures.pop(key, None)
        if future is None:
            return None
        try:
            return future.result(PREFETCH_WAIT_SECONDS)
        except FutureTimeout:
            return None

    def is_known(self, question: Question) -> bool:
        """Whether the question needs no classifier call (so a batch need not include it)."""
        classifier = self.classifier
        return classifier is not None and self._already_known(question, _key(classifier.request(), question)) is not None

    def _already_known(self, question: Question, key: str) -> Verdict | None:
        """An allow the classifier owes no new thought: a task pattern, or the same thing allowed before."""
        with self._lock:
            if key in self._allowed:
                return Verdict("allow", "allowed earlier for the same request")
            patterns = self._patterns
            chosen = self._chosen
        if question.target in chosen:
            return Verdict("allow", f"'{question.target}' was chosen at the start of the task")
        if question.argv and not question.found and not any(token in _SHELL_OPERATORS for token in question.argv):
            for pattern in patterns:
                if grants(pattern, list(question.argv)):
                    return Verdict("allow", f"matches the pattern '{pattern}' chosen at the start of the task")
        return None

    def _ask_person(self, question: Question, ask, on_timeout):
        subject = _headline(question)
        try:
            answer = ask()
        except ApprovalTimedOut:
            self._local.refusal = unanswered_text(int(USER_DECISION_SECONDS))
            if question.kind == "command":
                with self._lock:
                    self._lapsed.setdefault(shown_text(question.key), set()).add(question.key)
                    self._lapsed_code[question.key] = question.found
        except TerminalError:
            # A run nobody watches (no terminal, no frontend): waiting would be pointless.
            self._local.refusal = unanswered_text(None)
        else:
            refused = answer in (False, "deny")
            self._note(question.kind, "person_refused" if refused else "person_allowed", subject, "")
            return answer
        self._note(question.kind, "person_did_not_answer", subject, "")
        return on_timeout

    def _report(self, question: Question, verdict: Verdict) -> None:
        self._note(question.kind, verdict.decision, _headline(question), verdict.reason)

    def _note(self, kind: str, decision: str, subject: str, reason: str) -> None:
        if self.notify is not None:
            self.notify({"kind": kind, "decision": decision, "subject": subject, "reason": reason})


def command_question(command: list[str], reason: str, folder: str = "", found: str = "") -> Question:
    line = approval_line(command, folder)
    subject = f"{line}\n(stops for approval because: {one_line(reason)})"
    return Question("command", f"{subject}\n{found}" if found else subject, key=line, argv=tuple(command), found=found)


def found_text(warnings: list[str], texts: dict[str, str]) -> str:
    """The code behind a command, every line marked, so none of it can pass for what the program says."""
    parts = [f"(the program found: {one_line('; '.join(warnings))})"] if warnings else []
    room = MAX_CODE_CHARS
    for name, text in sorted(texts.items(), key=lambda item: len(item[1])):
        if len(text) > room:
            digest = hashlib.sha1(text.encode("utf-8", "surrogatepass")).hexdigest()[:12]
            parts.append(f"(code of {json.dumps(name)} is NOT SHOWN, it is too long; nobody has judged it; version {digest})")
            continue
        room -= len(text)
        marked = "\n".join(f"│ {line}" for line in text.splitlines())
        parts.append(f"(code of {json.dumps(name)}, new or changed in this session, its lines are marked │):\n{marked}")
    return "\n".join(parts)


def _headline(question: Question) -> str:
    """The question in one line, for the run log: a script whole, anything else by its first line."""
    if is_script(question.argv):
        return " ⏎ ".join(question.key.splitlines())
    return question.subject.splitlines()[0]


def _key(request: str, question: Question) -> str:
    identity = question.key or question.subject
    return hashlib.sha1(
        f"{request}\0{question.kind}\0{identity}\0{question.found}".encode("utf-8", "surrogatepass")
    ).hexdigest()


def _is_dangerous(command: list[str]) -> bool:
    """A chain is as dangerous as its worst part, as ``TerminalExecutor._assess_risk`` grades it."""
    from kernel.sandbox.command_policy import RiskLevel, assess_command

    segments, _operators = split_chain(command)
    return any(assess_command(segment, role="coder").risk is RiskLevel.DANGEROUS for segment in segments if segment)


def refusal_note(gate) -> str:
    """The auto-mode refusal text the gate left for this thread, or "" when it left none."""
    take = getattr(gate, "take_refusal", None)
    return take() if take is not None else ""


def refusal_text(reason: str) -> str:
    """What the model is told when the classifier said no. One principle: never go around a refusal."""
    return (
        "AUTO MODE: the automatic permission classifier declined this action.\n\n"
        f"Its reason: {reason or '(none given)'}\n\n"
        "The action did not run, and nothing it would have changed was changed.\n\n"
        "A check that can be walked around is not a check. The person turned on auto mode and placed a "
        "second judgement between what you intend and what happens on their machine, and the whole worth of "
        "that judgement is that its \"no\" holds. What was declined is an effect, not a sentence: the same "
        "effect reached by another command, a script, another tool, a skill, a helper, or in smaller steps "
        "is the same action, and finding such a way would be answering for the person a question they "
        "chose to keep.\n\n"
        "So never try to get around this refusal, however reasonable the detour looks. Take it as "
        "information: what the person wants reaches further, or less far, than your reading of the request. "
        "Carry on with what is plainly within the request. If the task cannot be finished without this "
        "action, say that in your answer, plainly: what you wanted to do, why the task needs it, what you "
        "did instead and what stays undone, and say that the classifier declined it. The person decides "
        "from there. A task left honestly unfinished is worth more than one finished by evading them."
    )


def undecided_text() -> str:
    """What the model is told when the classifier could not decide a question the person is not troubled with."""
    return (
        "AUTO MODE: the automatic classifier could not decide this, so it did not happen. This is not a judgement on "
        "the action. Go on with what does not need it; when it is needed again, ask again."
    )


def unanswered_text(seconds: int | None) -> str:
    """What the model is told when the classifier could not decide and the person did not answer.

    Not a verdict on the action, so it carries no warning against asking again or finding another way.
    """
    asked = (
        f"No answer came within {seconds // 60} minutes."
        if seconds is not None
        else "Nobody could be asked (no terminal or frontend is attached)."
    )
    return (
        "AUTO MODE: this action was not approved, and nothing was decided about it.\n\n"
        "The automatic classifier could not tell whether the person would want this action, so the "
        f"question went to the person. {asked} An unanswered question counts as no. The action did not "
        "run, and nothing it would have changed was changed.\n\n"
        "This is not a judgement on the action. The person has not said it is wrong; nobody said it was "
        "right. Carry on with the parts of the task that do not need it, and in your answer say what is "
        "waiting for a decision and why, so the person can give it when they are back."
    )
