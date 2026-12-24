# -*- coding: utf-8 -*-
"""Cross-platform terminal module for safe process execution.

TerminalExecutor lives here; the types, rules, validation and executable
binding it composes are in kernel/terminal_*.py. Names that other modules
import from kernel.sandbox.terminal are re-exported below.
"""
from __future__ import annotations

import contextlib
import functools
import json
import math
import os
import re
import shlex
import shutil  # noqa: F401  re-exported: tests patch shutil.which through this module
import stat
import subprocess  # noqa: F401  spawn boundary lives in process_tree; kept as the patch target
import sys
import tempfile
import threading
import time
from dataclasses import fields
from pathlib import Path
from typing import Any, Callable, Iterator

from kernel.sandbox.command_policy import (
    CommandAssessment,
    RiskLevel,
    assess_command,
    canonical_executable_name,
    is_bare_executable_token,
    is_exact_version_probe,
    unwrap_command,
)
from kernel.sandbox.approvals import (
    ApprovalGate,
    ApprovalTimedOut,
    TerminalApprovalGate,
    confirm_command_in,
    offer_script_rules,
    one_line,
    show_code,
    nobody_answers,
    person_confirms,
    shown_command,
)
from kernel.sandbox.git_ownership import GitReview, writes_git
from kernel.sandbox.auto_approval import refusal_note
from kernel.agent.background_jobs import BackgroundLaunch, JobLimitError
from kernel.sandbox.permission_policy import (
    PermissionPolicy,
    append_allow_rules,
    grants,
    literal_pattern,
    load_policy,
)
from kernel.sandbox.process_tree import (
    ProcessSupervisionError,
    cgroup_supervision_available,
    run_supervised,
)
from kernel.sandbox.redaction import redact_text, sanitize_display_text
from kernel.sandbox.terminal_handoff import FOREGROUND_HANDOFF_SECONDS, ForegroundRun
from kernel.sandbox.sandbox import (
    NETWORK_UNENFORCED_NOTE,
    SandboxMode,
    detect_sandbox_mode,
    host_network_launcher,
    normalize_sandbox_request,
    resolve_bubblewrap_path,
    sandbox_network_allowed,
    user_home,
    validated_external_tool_path,
    wrap_command_for_sandbox,
)
from kernel.sandbox.scratchpad import Scratchpad
from kernel.sandbox.script_commands import commands_of
from kernel.sandbox.script_effects import Effects
from kernel.sandbox.secret_paths import UnsafeSecretPathError, enumerate_secret_targets
from kernel.sandbox.self_info import ancestor_chain, detect_host
from kernel.sandbox.terminal_bindings import ExecutableBindingMixin
from kernel.sandbox.terminal_env import (
    _DESKTOP_SESSION_ENV,
    _ENV_NAME_RE,
    _SAFE_CHILD_ENV_NAMES,
    _controlled_child_path,
    _explicit_child_env_names,
    _external_tool_paths,
    _is_blocked_child_env_name,
    _validate_windows_private_directory,
    git_identity_env,
)
from kernel.sandbox.terminal_git import GitValidationMixin, hardened_git_env
from kernel.sandbox.terminal_hitl import _alt_screen, _enter_hitl, _exit_hitl, is_hitl_active  # noqa: F401  is_hitl_active is re-exported
from kernel.sandbox.terminal_interpreters import InterpreterValidationMixin
from kernel.config.system_workspace import is_system_workspace, is_system_workspace_project
from kernel.sandbox.git_output import ARCHIVE_NOTE, GitHiding, deny_unseen_git, patch_hiding
from kernel.sandbox.gpu import describe_gpu_access
from kernel.sandbox.host_programs import protect_workspace
from kernel.sandbox.terminal_limits import (
    HEAVY_TIMEOUT_SECONDS,
    _MAX_COMMAND_CHARS,
    _MAX_COMMAND_ITEMS,
    _TIMEOUT_CEILINGS,
    ResourceLimits,  # noqa: F401  re-exported
    _unix_resource_limits,
    heavy_limits,
    resolve_resource_limits,
)
from kernel.sandbox.terminal_rules import (
    _COMMON_ALLOWED,
    _DEV_COMMON_ALLOWED,
    _DEV_UNIX_ALLOWED,
    _DEV_WINDOWS_ALLOWED,
    _FALLBACK_READ_ONLY_EXECUTABLES,
    _FORBIDDEN_EXECUTABLES,
    _RESTRICTED_EXTRA_FORBIDDEN,
    _TERMINAL_PROFILES,
    _UNIX_ALLOWED,
    _WINDOWS_ALLOWED,
    chain_line,
    is_chain,
    is_script,
)
from kernel.sandbox.terminal_sudo import (
    PASSWORD_HELP,
    PASSWORD_TITLE,
    SUDO_REASON,
    AskpassFeed,
    sudo_accepts,
    sudo_argv,
)
from kernel.sandbox.terminal_trust import (
    _is_trusted_system_executable,  # noqa: F401  re-exported
    _parse_shebang,  # noqa: F401  re-exported
    venv_interpreter_links,
    venv_interpreter_roots,
)
from kernel.sandbox.terminal_paths import _is_relative_to
from kernel.sandbox.terminal_types import (
    ApprovalRequiredError,  # noqa: F401  re-exported
    CommandNotAllowedError,
    ExecutableBinding,
    ExecutionContext,
    HardDenyError,
    TerminalError,
    TerminalResult,
)
from kernel.sandbox.terminal_validation import ArgumentValidationMixin


# Sandbox note is printed at most once per process to avoid log spam
# when many TerminalExecutor instances are created (tests, delegation).
_sandbox_note_shown = False

_GIT_DECLINED = (
    "Not run: it would include or discard changes made outside this task, and the person did not approve that. "
    "Do not retry or work around it. Continue with this task's own files, or tell the person what is in the way. / "
    "Не выполнено: команда затронула бы чужие правки, и человек этого не разрешил."
)
_UNCONFINED_SCRIPT = (
    "nothing limits what this script reads or changes: it runs outside the sandbox with your rights / "
    "скрипт ничем не ограничен: он работает вне песочницы и с твоими правами"
)
_HOME_WORKSPACE_REASON = (
    "Kvist works in your home directory, so every command runs outside the sandbox / "
    "Kvist работает в домашнем каталоге, поэтому каждая команда запускается вне песочницы"
)


class TerminalExecutor(
    ArgumentValidationMixin,
    GitValidationMixin,
    InterpreterValidationMixin,
    ExecutableBindingMixin,
):
    """Cross-platform safe process execution within workspace.

    Capabilities:
    - Command allowlists with platform profiles
    - Argument validation without false positives
    - Blocking dangerous commands and shell operators
    - Working directory strictly within workspace
    - Env overrides for child processes
    - Configurable timeout and stdout/stderr limits
    - Resource limits on Unix (CPU, memory, files)
    - CREATE_NO_WINDOW on Windows
    """

    # Human-in-the-Loop callbacks — set by SafeExecutor at init time.
    _hitl_suspend_fn: Callable[[], None] | None = None
    _hitl_resume_fn: Callable[[], None] | None = None

    @classmethod
    def set_hitl_callbacks(
        cls,
        suspend_fn: Callable[[], None],
        resume_fn: Callable[[], None],
    ) -> None:
        """Register UI pause/resume hooks for HITL prompts."""
        cls._hitl_suspend_fn = suspend_fn
        cls._hitl_resume_fn = resume_fn

    def __init__(
        self,
        workspace: Path,
        timeout: float = 15.0,
        max_output_chars: int = 12000,
        profile: str = "dev",
        extra_allowed: dict[str, set[str] | None] | None = None,
        extra_forbidden: set[str] | None = None,
        approvals: ApprovalGate | None = None,
        scratch: Scratchpad | None = None,
        workspace_inside_kvist: bool = False,
        mentioned: Callable[[], frozenset[Path]] = frozenset,
        git_review: Callable[[list[str], Path], GitReview | None] | None = None,
        rules_from: Path | None = None,
        copy_of: Path | None = None,
    ) -> None:
        self._git_review = git_review
        # A best-of attempt's worktree holds no rules of its own: it reads the project's.
        self._rules_from = rules_from
        # Where the person's rules are read and saved: the project, also for a session's own copy of it.
        self._rules_home = Path(copy_of or workspace).resolve()
        # Paths the person named with @file:, bound into every run without a question.
        self._mentioned = mentioned
        self._approvals = approvals or TerminalApprovalGate()
        self.scratch = scratch
        # See SafeExecutor: the .kvist rule reads paths below the workspace, not the workspace's own location.
        self.workspace_inside_kvist = workspace_inside_kvist or is_system_workspace_project(workspace)
        # Set by the caller around one command to watch its output live; the
        # captured, bounded result is unaffected.
        self.output_sink: Callable[[str], None] | None = None
        # Set by the caller around one command: a stop from another thread, where Ctrl+C does not reach, ends it.
        self.cancel_event: threading.Event | None = None
        self.workspace = workspace.resolve()
        protect_workspace(self.workspace)
        self.max_output_chars = max(1000, min(max_output_chars, 200_000))
        self._is_windows = os.name == "nt"
        normalized_profile = (profile or "dev").strip().lower()
        if normalized_profile not in _TERMINAL_PROFILES:
            normalized_profile = "dev"
        self.profile = normalized_profile
        self._timeout_ceiling = _TIMEOUT_CEILINGS[self.profile]
        self.timeout = max(1.0, min(timeout, self._timeout_ceiling))
        self._resource_limits = resolve_resource_limits(self.profile)
        self._authorization_lock = threading.Lock()
        self._authorized_context_ids: set[int] = set()
        # Per thread: one_secret_walk() on one thread never lends its walk to another.
        self._shared_walk = threading.local()
        self._run_lock = threading.RLock()
        self._ask_user = True
        self._run_sandbox = "default"
        # A sandbox over the whole home directory binds ~ writable anyway, and
        # masking its secrets means walking millions of entries per command.
        self.workspace_is_home = self.workspace == user_home()
        # sudo exists only in the system folder, where the person asks about the computer itself.
        self._sudo_available = os.name != "nt" and is_system_workspace(self.workspace)
        self._sudo_password: str | None = None
        # Set for the length of one sudo run.
        self._sudo_feed: AskpassFeed | None = None
        self._run_network: bool | None = None
        # The subfolder of the run being approved; "" for the workspace root.
        self._run_folder = ""
        # True while a command runs where nothing can cut it off the network.
        self._run_network_unenforced = False
        self._run_justification = ""
        # True when the person's "host" rule, not the model, put this run outside the sandbox.
        self._host_by_rule = False
        # The person's real home for this run instead of the empty private one.
        self._run_home = False
        # Long work (an encode, a big build): this run gets no CPU-time, memory or file-size cap.
        self._run_heavy = False
        # The graphics card for this run, and what the model is told about it.
        self._run_gpu = False
        self._run_gpu_note = ""
        # A shell file changed after this may hold a piece of what the session is doing.
        self._started = time.time()
        # What the run's commands do together, and whether the person already said yes to exactly that.
        self._run_effects = Effects()
        self._person_agreed = False
        # Paths outside the workspace: gathered by the run's first validation, then the
        # ones the person or the classifier allowed, which every later check requires.
        self._run_outside: set[Path] | None = None
        self._run_granted: frozenset[Path] = frozenset()
        self._run_background: BackgroundLaunch | None = None
        self._run_handoff: BackgroundLaunch | None = None
        self._child_home_manager: tempfile.TemporaryDirectory[str] | None = None
        self._child_home = Path()
        self._rotate_child_home()

        # Project permission policy (.kvist/permissions.json). A broken
        # file yields an empty policy plus a note surfaced by the UI layer.
        self._policy, self._policy_note = self._load_rules()

        # Build allowlist: common + platform-specific + user-provided
        self._allowed = self._build_allowed_commands()
        if extra_allowed:
            self._allowed.update(extra_allowed)

        # Build forbidden set
        self._forbidden: set[str] = set(_FORBIDDEN_EXECUTABLES)
        if self.profile == "restricted":
            self._forbidden.update(_RESTRICTED_EXTRA_FORBIDDEN)
        if extra_forbidden:
            self._forbidden.update(extra_forbidden)

        # Capture requested/effective sandbox state.  Auto selects bwrap when
        # available; its no-bwrap fallback gets stricter approval semantics.
        global _sandbox_note_shown
        self.sandbox_request = normalize_sandbox_request()
        self.sandbox_mode, self._sandbox_note = detect_sandbox_mode()
        self._bwrap_path = resolve_bubblewrap_path() if self.sandbox_mode is SandboxMode.BUBBLEWRAP else None
        self._sandbox_required_unavailable = (
            self.sandbox_request == "bubblewrap" and self.sandbox_mode is not SandboxMode.BUBBLEWRAP
        )
        # A refused container request lands here too and must get the strict
        # fallback, not the explicit (weaker) workspace mode.
        self._automatic_restricted_fallback = (
            self.sandbox_request in {"auto", "invalid", "container"}
            and self.sandbox_mode is SandboxMode.WORKSPACE_ONLY
        )
        self._external_tool_paths = _external_tool_paths(self.workspace)
        # The processes Kvist runs inside, fixed for the life of this process.
        self.host_chain = ancestor_chain()
        self.host = detect_host(self.host_chain)
        # Process-tree teardown of detached (setsid) descendants needs either
        # the Bubblewrap PID namespace or a cgroup v2 scope.
        self._cgroup_available = cgroup_supervision_available()
        self._tree_control_available = (
            self.sandbox_mode is SandboxMode.BUBBLEWRAP or self._cgroup_available
        )
        if self._sandbox_note and _sandbox_note_shown:
            self._sandbox_note = ""
        elif self._sandbox_note:
            _sandbox_note_shown = True

    @property
    def allowed_commands(self) -> list[str]:
        """Sorted list of allowed commands."""
        return sorted(self._allowed)

    def run(
        self,
        command: list[str],
        cwd: str | None = None,
        env_overrides: dict[str, str] | None = None,
        timeout: float | None = None,
        role: str = "coder",
        ask_user: bool = True,
        sandbox: str = "default",
        network: bool | None = None,
        justification: str | None = None,
        background: BackgroundLaunch | None = None,
        handoff: BackgroundLaunch | None = None,
        home: bool = False,
        heavy: bool = False,
        gpu: bool = False,
    ) -> TerminalResult:
        """Execute one serialized run with a fresh, private child HOME.

        With ``ask_user=False`` a command that needs approval is denied without
        a dialog, for runs the person did not request (prompt-context lookups).
        ``network=None`` preserves the configured policy for internal callers;
        model-facing run_shell always supplies an explicit boolean.
        ``background`` runs the same validation and approval, then starts the
        process under ``background.jobs`` and returns a result carrying only
        its ``job_id``; the run lock is released as soon as it has started.
        ``handoff`` lets a foreground command that outlives
        ``FOREGROUND_HANDOFF_SECONDS`` continue as a job under ``handoff.jobs``.
        ``home`` gives a sandboxed command the person's real home, its credential
        stores hidden; a host run has it anyway. ``heavy`` lifts the CPU-time,
        memory and file-size caps for long work; it grants no access. ``gpu``
        gives a sandboxed command the graphics card's render and compute nodes;
        the result's ``gpu_note`` says which card, or why there was none.
        """
        with self._run_lock:
            if not isinstance(sandbox, str) or sandbox not in {"default", "host"}:
                raise HardDenyError("sandbox must be 'default' or 'host'")
            if network is not None and not isinstance(network, bool):
                raise HardDenyError("network must be a boolean")
            if justification is not None and not isinstance(justification, str):
                raise HardDenyError("justification must be a string")
            if not isinstance(home, bool):
                raise HardDenyError("home must be a boolean")
            if not isinstance(heavy, bool):
                raise HardDenyError("heavy must be a boolean")
            if not isinstance(gpu, bool):
                raise HardDenyError("gpu must be a boolean")
            if (
                sandbox == "default"
                and self.workspace_is_home
                and self.sandbox_mode is not SandboxMode.CONTAINER
            ):
                sandbox = "host"
                justification = justification or _HOME_WORKSPACE_REASON
            if self._is_sudo_command(command):
                if background is not None:
                    raise HardDenyError("Hard security denial: sudo runs in the foreground only")
                # setuid sudo cannot work under Bubblewrap's no-new-privileges.
                sandbox = "host"
                justification = SUDO_REASON
                self._sudo_feed = AskpassFeed()
            if (sandbox == "host" or network or home) and not (justification or "").strip():
                raise HardDenyError("Host, home or network access requires a justification")
            self._rotate_child_home()
            self._ask_user = ask_user
            self._run_sandbox = sandbox
            self._run_network = network
            self._run_justification = justification or ""
            # A host run and a container both have a real home already.
            self._run_home = (
                home and sandbox != "host" and self.sandbox_mode is not SandboxMode.CONTAINER
            )
            # The restricted profile is the person's choice of tight limits; the model's flag does not undo it.
            self._run_heavy = heavy and self.profile == "dev"
            self._run_gpu = gpu
            self._run_background = background
            self._run_handoff = handoff
            try:
                result = self._run_once(command, cwd, env_overrides, timeout, role)
                result.gpu_note = self._run_gpu_note
                return result
            finally:
                if self._sudo_feed is not None:
                    self._sudo_feed.close()
                    self._sudo_feed = None
                self._run_sandbox = "default"
                self._run_network = None
                self._run_network_unenforced = False
                self._run_justification = ""
                self._run_effects = Effects()
                self._person_agreed = False
                self._host_by_rule = False
                self._run_home = False
                self._run_heavy = False
                self._run_gpu = False
                self._run_gpu_note = ""
                self._run_outside = None
                self._run_granted = frozenset()
                self._run_background = None
                self._run_handoff = None

    def _effective_sandbox(self) -> tuple[SandboxMode, bool, str | None]:
        if self.sandbox_mode is SandboxMode.CONTAINER:
            # The container decides what the network reaches; nothing here can narrow it.
            return SandboxMode.CONTAINER, True, None
        network = bool(self._run_network)
        if self._run_sandbox == "host" or (
            self._run_network is not None and self.sandbox_mode is not SandboxMode.BUBBLEWRAP
        ):
            try:
                launcher = host_network_launcher(network)
            except ValueError:
                # Nothing on this OS (Windows, Linux without Bubblewrap) can cut a command off the
                # network. Refusing every command left the agent without a shell there, so the
                # command runs with network it cannot be denied, and the person is told so.
                self._run_network_unenforced = True
                if self._run_sandbox == "host":
                    return SandboxMode.HOST, True, None
                return self.sandbox_mode, True, self._bwrap_path
            return SandboxMode.HOST, network, launcher
        if self._run_network is None:
            network = sandbox_network_allowed()
        return self.sandbox_mode, network, self._bwrap_path

    def _confirm_run_capabilities(
        self, command: list[str], context: ExecutionContext,
    ) -> bool:
        if self.sandbox_mode is SandboxMode.CONTAINER:
            # Host and network are what these questions guard, and in a container
            # both belong to the container, not to a person.
            return True
        body = (
            f"Command / Команда: {shown_command(command)}\n"
            f"Directory / Каталог: {context.cwd}\n"
            f"Reason / Причина: {one_line(self._run_justification)}\n"
        )
        if self._run_home and not self._confirm_home(body):
            return False
        if self._run_granted and not self._confirm_outside_paths(body):
            return False
        # A sudo command is asked about once, as a command that runs as root.
        if self._run_sandbox == "host" and not self._host_by_rule and self._sudo_feed is None:
            approved = self._ask_access(
                "Host execution / Запуск вне песочницы",
                body + "This command can access and change host files with your permissions and runs "
                "with your real HOME, so git, gh, ssh and similar tools act under your logins; "
                "sandbox file masking is disabled. Network access is a separate permission.\n"
                "Команда получит доступ к файлам системы с вашими правами и запустится с вашим "
                "настоящим HOME: git, gh, ssh и подобные инструменты будут работать под вашими "
                "логинами. Доступ к сети разрешается отдельно."
                + (f"\n{NETWORK_UNENFORCED_NOTE}." if self._run_network_unenforced else ""),
                "Allow this host command once? / Разрешить этот запуск вне песочницы?",
            )
            if approved is not True:
                return False
        if self._run_network:
            return self._ask_access(
                "Network access / Доступ к сети",
                body + "Allow network access for this command and its child processes only.\n"
                "Разрешение на сеть только для этой команды и её дочерних процессов.",
                "Allow network access once? / Разрешить сеть для этого запуска?",
            ) is True
        return True

    def _person_agrees_first(self, command: list[str], sandbox_mode: SandboxMode, assessment: CommandAssessment) -> bool:
        """In auto mode, a command found to do something dangerous gets an answer of its own, whatever rule allows it.

        The classifier gives it while the sandbox keeps the harm inside the project. Where nothing confines the command,
        where it reaches the home folder or other paths, or where it or a new file it runs holds a command dangerous in
        itself, only the person does.
        Without auto mode the questions that follow reach the person anyway, with the same sentences in them.
        """
        reasons = self._run_effects.warnings()
        confined = sandbox_mode in (SandboxMode.BUBBLEWRAP, SandboxMode.CONTAINER)
        if not confined and any(is_script(segment) for segment in self._split_pipe_segments(command)):
            reasons.append(_UNCONFINED_SCRIPT)
        if not reasons or not getattr(self._approvals, "auto_active", False):
            return True
        # This yes stands for the question about the command's risk as well, so it has to hold all that one would say.
        reasons.append(assessment.reason)
        beyond = not confined or self._run_home or bool(self._run_granted)
        if not beyond and not self._run_effects.person_only and assessment.risk is not RiskLevel.DANGEROUS:
            show_code(self._approvals, self._run_effects.warnings(), self._run_effects.texts)
            self._person_agreed = self._ask_user and self._request_user_approval(command, "; ".join(reasons))
            return self._person_agreed
        where = f"Directory / Каталог: {self._run_folder}\n" if self._run_folder else ""
        self._person_agreed = self._ask_user and person_confirms(
            self._approvals,
            "Only you decide this / Это решаешь только ты",
            f"{shown_command(command)}\n{where}\n" + "\n".join(f"• {reason}" for reason in reasons),
            "Run this once? / Выполнить один раз?",
        )
        return self._person_agreed

    def _ask_access(self, title: str, body: str, question: str) -> bool:
        """A question about what the command may reach, with the new code that would reach it."""
        if not self._ask_user:
            return False
        show_code(self._approvals, self._run_effects.warnings(), self._run_effects.texts)
        return self._approvals.confirm(title, body, question)

    def _confirm_home(self, body: str) -> bool:
        home = user_home()
        return self._ask_access(
            "Home folder / Домашняя папка",
            body + f"This command sees and can change your home folder ({home}) and runs with it as "
            "HOME, so tools read their settings from it. Keys and logins stay hidden (~/.ssh, ~/.aws, "
            "~/.gnupg, gh, docker, keyrings, browser profiles, Kvist's own settings); .env files in "
            "your other projects do not. Network access is a separate permission.\n"
            f"Команда увидит вашу домашнюю папку ({home}), сможет её менять и запустится с ней как "
            "с HOME: программы прочитают свои настройки. Ключи и логины останутся скрыты (~/.ssh, "
            "~/.aws, ~/.gnupg, gh, docker, связки ключей, профили браузеров, настройки самой Kvist); "
            "файлы .env в других ваших проектах — нет. Доступ к сети разрешается отдельно.",
            "Give this command your home folder once? / Дать этой команде домашнюю папку один раз?",
        ) is True

    def _confirm_outside_paths(self, body: str) -> bool:
        paths = "\n".join(f"  {path}" for path in sorted(map(str, self._run_granted)))
        return self._ask_access(
            "Access outside the workspace / Доступ вне рабочей папки",
            body + f"Paths / Пути:\n{paths}\n"
            "The command will see these paths and can change what your account may change there; "
            "secret files in them stay hidden.\n"
            "Команда увидит эти пути и сможет менять в них то, что может ваша учётная запись; "
            "секретные файлы в них останутся скрыты.",
            "Allow these paths for this command once? / Разрешить эти пути для этой команды один раз?",
        ) is True

    def _run_once(
        self,
        command: list[str],
        cwd: str | None = None,
        env_overrides: dict[str, str] | None = None,
        timeout: float | None = None,
        role: str = "coder",
    ) -> TerminalResult:
        """Execute through the non-bypassable validation and approval pipeline."""
        if not isinstance(command, list) or not command or not all(isinstance(item, str) for item in command):
            raise HardDenyError("Hard security denial: command must be a non-empty list of strings")
        # The cap keeps a command short enough for a person to read before approving
        # it; in a container nobody approves, so only the OS limit applies.
        if self.sandbox_mode is not SandboxMode.CONTAINER and (
            len(command) > _MAX_COMMAND_ITEMS
            or sum(len(item) for item in command) + len(command) - 1
            > _MAX_COMMAND_CHARS
        ):
            raise HardDenyError(
                "Hard security denial: command is too large for safe validation and approval"
            )
        # Own the mutable argv so callers cannot race our checks by retaining
        # and mutating their list from another thread.
        command = list(command)
        role = role if role in {"coder", "devops", "chat", "universal"} else "coder"
        self._refresh_policy()

        # Project deny has first precedence and is itself non-approvable.
        decision = self._policy_decision(command)
        if decision == "deny":
            raise HardDenyError(
                "Hard security denial: command blocked by the project permission policy (deny rule)"
            )
        # Before any approval dialog: approving this would cut the turn off
        # mid-step, so the step goes to the person, never to a yes/no prompt.
        self._deny_self_termination(command)
        if decision == "allow" and self._run_sandbox != "host" and self._runs_on_host(command):
            self._run_sandbox = "host"
            self._run_justification = "project rule: this command is set to always run outside the sandbox"
            self._host_by_rule = True
            self._run_home = False

        work_dir = self._resolve_cwd(cwd)
        self._run_folder = self._folder_of(work_dir)
        if self._sandbox_required_unavailable and self._run_sandbox != "host":
            raise HardDenyError(
                "Hard security denial: mandatory Bubblewrap sandbox is unavailable"
            )
        environment = self._command_env(command, env_overrides)
        sandbox_mode, network_allowed, launcher = self._effective_sandbox()
        bindings = self._resolve_executable_bindings(command, work_dir, environment)
        if self._host_by_rule and not self._host_rule_covers_programs(command, bindings, work_dir, environment):
            # Still a host run, but the person is asked about this one as about any other.
            self._host_by_rule = False
            self._run_justification = (
                "a project host rule names this command, but its program is a file in the workspace / "
                "host-правило проекта называет команду, но её программа — файл из рабочей папки"
            )
        if (
            self._automatic_restricted_fallback
            and self._run_sandbox != "host"
            and not self._cgroup_available
            and self._command_needs_arbitrary_code(command, bindings)
        ):
            raise HardDenyError(
                "Hard security denial: automatic fallback cannot control detached "
                "descendants without a Bubblewrap PID namespace or cgroup v2 scope; "
                "arbitrary-code execution is refused"
            )
        self._run_outside = set()
        try:
            self._validate_executable_boundaries(command, work_dir, bindings)
            self._hard_validate(command, work_dir, bindings)
            self._deny_unseen_git(command)
        finally:
            requested, self._run_outside = self._run_outside, None
        decision = self._decision_with_files(command, work_dir, decision)
        # Bound into the approved context now; nothing runs unless the question below allows them.
        self._run_granted = frozenset(requested)
        initial_targets = self._validation_secret_targets(sandbox_mode)
        initial_context = self._build_execution_context(
            command,
            work_dir,
            role,
            environment,
            bindings,
            sandbox_mode=sandbox_mode,
            network_allowed=network_allowed,
            bwrap_path=launcher,
            secret_targets=initial_targets,
        )
        # The capability check below asks the person only about host or
        # network runs; without either, nothing waits between this walk and
        # the spawn, so the spawn may reuse it instead of walking again.
        unasked_targets = (
            initial_targets
            if not self._run_network and self._run_sandbox != "host"
            and not self._run_home and not self._run_granted
            else None
        )
        assessment = self._assess_risk(command, role)
        self._run_effects = self._command_effects(command, work_dir)
        ruled, decision = decision, self._decision_with_text(command, work_dir, decision, self._run_effects)
        if ruled != decision and self._host_by_rule:
            self._host_by_rule = False
            self._run_justification = (
                "a project host rule names this command, but code it runs is new in this session / "
                "host-правило проекта называет команду, но код, который она запускает, появился в этой сессии"
            )
        # A rule the person wrote for this very command already answered for what it does.
        if decision != "allow" and not self._person_agrees_first(command, sandbox_mode, assessment) or not self._confirm_run_capabilities(
            command, initial_context
        ):
            return TerminalResult(
                command=command, returncode=-1, stdout="",
                stderr=refusal_note(self._approvals)
                or "Permission denied (host, home folder, network or a path outside the workspace). "
                "Do not retry this request or bypass the denial.",
                denied=True,
            )

        allowlist_error: CommandNotAllowedError | None = None
        try:
            self._validate_allowlist(command, bindings)
        except CommandNotAllowedError as error:
            allowlist_error = error

        fallback_approval = self._fallback_requires_approval(command, bindings)
        origin_approval = self._requires_executable_origin_approval(command, bindings)
        review = None
        if self._git_review and writes_git(command):
            if self._run_background is not None:
                raise TerminalError("Run Git writes in the foreground. / Запусти запись Git на переднем плане.")
            review = self._git_review(command, work_dir)
            if review and review.holds_lock:
                # Moved to the background, the command would outlive the lock.
                self._run_handoff = None
        authorization_token = object()

        def execute_authorized(
            expected_context: ExecutionContext,
            secret_targets: tuple[list[Path], list[Path]] | None = None,
        ) -> TerminalResult:
            """Mint a one-shot spawn capability inside this validated run only."""
            token_id = id(authorization_token)
            with self._authorization_lock:
                self._authorized_context_ids.add(token_id)
            try:
                with review.checked() if review else contextlib.nullcontext():
                    return self._execute_validated(
                        command,
                        cwd,
                        env_overrides,
                        timeout,
                        role,
                        expected_context=expected_context,
                        authorization_token=authorization_token,
                        secret_targets=secret_targets,
                    )
            finally:
                with self._authorization_lock:
                    self._authorized_context_ids.discard(token_id)

        if review and review.initial.warnings:
            # An allow rule or a classifier can authorize the command, never
            # what it does to somebody else's edits. No persistent exception.
            body = sanitize_display_text(json.dumps(command, ensure_ascii=False)) + "\n" + "\n".join(review.initial.warnings)
            if not self._ask_user or not person_confirms(
                self._approvals, "Git — changes outside this task / Git — правки вне задачи", body,
                "Run it on these changes too, this time? / Выполнить и для этих правок, один раз?",
            ):
                return TerminalResult(command, -1, "", _GIT_DECLINED, denied=True)
            if not (fallback_approval or origin_approval or allowlist_error or assessment.risk is RiskLevel.DANGEROUS):
                return execute_authorized(initial_context)

        # Intrinsic DANGEROUS always wins over ask/allow and is never
        # persistable as a repository allow rule.
        if assessment.risk is RiskLevel.DANGEROUS:
            return self._approve_or_deny(
                command,
                f"Risk assessment: {assessment.reason}",
                lambda: execute_authorized(initial_context),
                offer_rule=False,
            )

        if decision == "ask":
            return self._approve_or_deny(
                command,
                "Project permission policy requires confirmation (ask rule)",
                lambda: execute_authorized(initial_context),
                offer_rule=False,
            )

        if fallback_approval:
            return self._approve_or_deny(
                command,
                "Automatic sandbox fallback (no Bubblewrap: no secret masking or "
                ".kvist isolation) requires per-execution approval for arbitrary-code "
                "commands",
                lambda: execute_authorized(initial_context),
                offer_rule=False,
            )

        if origin_approval:
            return self._approve_or_deny(
                command,
                "Executable origin is not eligible for trusted-name or project-allow suppression",
                lambda: execute_authorized(initial_context),
                offer_rule=False,
            )

        # A project allow may suppress approval only after hard validation and
        # only for non-dangerous, non-fallback execution.
        if decision == "allow":
            return execute_authorized(initial_context, unasked_targets)

        if allowlist_error is not None:
            return self._approve_or_deny(
                command,
                str(allowlist_error),
                lambda: execute_authorized(initial_context),
                offer_rule=False,
            )

        if assessment.requires_approval:
            return self._approve_or_deny(
                command,
                f"Risk assessment: {assessment.reason}",
                lambda: execute_authorized(initial_context),
                offer_rule=assessment.risk is RiskLevel.MODERATE,
            )

        if self._run_effects.warnings():
            return self._approve_or_deny(
                command, "The command is harmless by name, not by what it does here",
                lambda: execute_authorized(initial_context), offer_rule=False,
            )

        return execute_authorized(initial_context, unasked_targets)

    def _approve_or_deny(
        self,
        command: list[str],
        reason: str,
        execute_authorized: Callable[[], TerminalResult],
        offer_rule: bool,
    ) -> TerminalResult:
        """HITL gate: run on approval, denied TerminalResult otherwise.

        ``offer_rule`` — after an approval of a risk-graded command, offer
        to persist a project allow-rule. Never offered for hard validation
        failures: those are non-interactive hard denials.
        """
        if effects := self._run_effects.text():
            reason = f"{reason}. {effects}"
        if self._run_network_unenforced:
            reason = f"{reason}. {NETWORK_UNENFORCED_NOTE}"
        if self._sudo_feed is not None:
            reason = f"{SUDO_REASON}. {reason}"
        rules = self._rules_for_script(command, self.workspace / self._run_folder) if offer_rule else ()
        offer_script_rules(self._approvals, rules)
        if not self._person_agreed:
            show_code(self._approvals, self._run_effects.warnings(), self._run_effects.texts)
        if not (self._person_agreed or self._ask_user and self._request_user_approval(command, reason)):
            return TerminalResult(
                command=command,
                returncode=-1,
                stdout="",
                stderr=refusal_note(self._approvals) or denial_text(reason, asked=self._ask_user and not nobody_answers(self._approvals)),
                denied=True,
            )
        if self._sudo_feed is not None:
            refusal = self._feed_sudo_password(command)
            if refusal is not None:
                return refusal
        result = execute_authorized()
        # A rule that outlives the session is never the classifier's to grant.
        if offer_rule and not getattr(self._approvals, "auto_active", False):
            self._offer_allow_rule(command, rules)
        self._approvals.commit_remembered_rule()
        return result

    def _is_sudo_command(self, command: object) -> bool:
        return (
            self._sudo_available
            and self.sandbox_mode is not SandboxMode.CONTAINER
            and isinstance(command, list)
            and bool(command)
            and isinstance(command[0], str)
            and canonical_executable_name(command[0]) == "sudo"
        )

    def _feed_sudo_password(self, command: list[str]) -> TerminalResult | None:
        """Hand the session's password to this run's sudo, asking for it the first time; a refusal when there is none."""
        password = self._sudo_password or self._ask_sudo_password()
        if password is None:
            return TerminalResult(
                command=command, returncode=-1, stdout="",
                stderr="sudo did not run: the person gave no password for it (or this frontend cannot ask for one).",
                denied=True,
            )
        sudo_path = shutil.which("sudo")
        if sudo_path is None:
            raise TerminalError("Executable not found before process creation: sudo")
        if self._sudo_password is None and not sudo_accepts(sudo_path, password):
            return TerminalResult(
                command=command, returncode=-1, stdout="",
                stderr="sudo did not run: sudo did not accept the password the person typed. "
                "They can type it again when the command is retried.",
                denied=True,
            )
        self._sudo_password = password
        self._sudo_feed.serve(password)
        return None

    def _ask_sudo_password(self) -> str | None:
        ask = getattr(self._approvals, "ask_secret", None)
        if ask is None or not self._ask_user:
            return None
        return ask(PASSWORD_TITLE, PASSWORD_HELP)

    def _command_needs_arbitrary_code(
        self, command: list[str], bindings: tuple[ExecutableBinding, ...] | None = None
    ) -> bool:
        for index, segment in enumerate(self._split_pipe_segments(command)):
            binding = bindings[index] if bindings is not None else None
            if is_exact_version_probe(segment) and (
                binding is None or binding.trusted_system
            ):
                continue
            if canonical_executable_name(segment[0]) not in _FALLBACK_READ_ONLY_EXECUTABLES:
                return True
        return False

    def _fallback_requires_approval(
        self, command: list[str], bindings: tuple[ExecutableBinding, ...] | None = None
    ) -> bool:
        if not self._automatic_restricted_fallback or self._run_sandbox == "host":
            return False
        for index, segment in enumerate(self._split_pipe_segments(command)):
            binding = bindings[index] if bindings is not None else None
            if is_exact_version_probe(segment) and (
                binding is None or binding.trusted_system
            ):
                continue
            if canonical_executable_name(segment[0]) not in _FALLBACK_READ_ONLY_EXECUTABLES:
                return True
        return False

    def explain_command(self, command: list[str], role: str = "coder") -> dict:
        """Read-only explanation of the allow/ask/deny decision for a command.

        Mirrors ``_run_once``'s decision order without executing anything and
        without prompting, so ``/permissions`` can answer "what would the
        sandbox do with this command?" exactly as the executor would decide it.
        """
        role = role if role in {"coder", "devops", "chat", "universal"} else "coder"

        def _deny(reason: str) -> dict:
            return {"verdict": "deny", "reasons": [reason], "risk": None}

        effects = Effects()

        def _ask(reason: str, risk: str | None = None) -> dict:
            reasons = [reason, *([effects.text()] if effects.text() else [])]
            return {
                "verdict": "ask", "reasons": reasons, "risk": risk, "found": (effects.warnings(), effects.texts),
                "person_only": effects.person_only,
            }

        def _allow(reason: str, risk: str | None = None) -> dict:
            return {"verdict": "allow", "reasons": [reason], "risk": risk}

        if (
            not isinstance(command, list)
            or not command
            or not all(isinstance(item, str) for item in command)
        ):
            return _deny("command must be a non-empty list of strings")
        if (
            len(command) > _MAX_COMMAND_ITEMS
            or sum(len(item) for item in command) + len(command) - 1
            > _MAX_COMMAND_CHARS
        ):
            return _deny("command is too large for safe validation and approval")

        command = list(command)
        self._refresh_policy()

        decision = self._policy_decision(command)
        if decision == "deny":
            return _deny("blocked by a project permission policy deny rule")

        try:
            self._deny_self_termination(command)
        except HardDenyError as error:
            return _deny(str(error))

        try:
            work_dir = self._resolve_cwd(None)
        except HardDenyError as error:
            return _deny(str(error))

        if self._sandbox_required_unavailable:
            return _deny("mandatory Bubblewrap sandbox is unavailable")

        try:
            environment = self._command_env(command, None)
            bindings = self._resolve_executable_bindings(command, work_dir, environment)
        except HardDenyError as error:
            return _deny(str(error))

        if (
            self._automatic_restricted_fallback
            and not self._cgroup_available
            and self._command_needs_arbitrary_code(command, bindings)
        ):
            return _deny(
                "automatic fallback cannot control detached descendants without "
                "a Bubblewrap PID namespace or cgroup v2 scope"
            )

        # The run lock: a command running meanwhile owns the collection of outside paths.
        with self._run_lock:
            self._run_outside = set()
            try:
                self._validate_executable_boundaries(command, work_dir, bindings)
                self._hard_validate(command, work_dir, bindings)
                self._deny_unseen_git(command)
                decision = self._decision_with_files(command, work_dir, decision)
            except HardDenyError as error:
                return _deny(str(error))
            finally:
                outside, self._run_outside = self._run_outside, None
        effects = self._command_effects(command, work_dir)
        decision = self._decision_with_text(command, work_dir, decision, effects)
        if outside:
            return _ask(
                "paths outside the workspace are asked about for each run: "
                + ", ".join(sorted(map(str, outside)))
            )

        assessment = self._assess_risk(command, role)

        allowlist_error: str | None = None
        try:
            self._validate_allowlist(command, bindings)
        except CommandNotAllowedError as error:
            allowlist_error = str(error)

        fallback_approval = self._fallback_requires_approval(command, bindings)
        origin_approval = self._requires_executable_origin_approval(command, bindings)

        if assessment.risk is RiskLevel.DANGEROUS:
            return _ask(
                f"risk assessment: {assessment.reason} "
                "(intrinsic DANGEROUS is never auto-allowed)",
                "dangerous",
            )
        if decision == "ask":
            return _ask("project permission policy requires confirmation (ask rule)")
        if fallback_approval:
            return _ask(
                "automatic sandbox fallback requires per-execution approval "
                "for arbitrary-code commands"
            )
        if origin_approval:
            return _ask(
                "executable origin is not eligible for trusted-name or "
                "project-allow suppression"
            )
        if decision == "allow" and self._runs_on_host(command) and self._host_run_will_ask(command, work_dir):
            return _ask("a project host rule names this command, but its program is a file in the workspace")
        if decision == "allow":
            return _allow(
                f"project allow rule matches (risk: {assessment.risk.value})",
                assessment.risk.value,
            )
        if allowlist_error is not None:
            return _ask(allowlist_error, assessment.risk.value)
        if assessment.requires_approval:
            return _ask(
                f"risk assessment: {assessment.reason}",
                assessment.risk.value,
            )
        if effects.warnings():
            return _ask("the command is harmless by name, not by what it does here", assessment.risk.value)
        return _allow(f"risk assessment: {assessment.reason}", assessment.risk.value)

    def _policy_decision(self, command: list[str]) -> str | None:
        """Worst-per-segment policy decision: deny > ask > allow.

        "allow" requires EVERY pipe segment to match an allow-rule; one
        deny/ask segment decides for the whole pipeline. A malformed pipe
        is left for _validate to report.
        """
        if not command:
            return None
        try:
            segments = self._split_pipe_segments(command)
        except TerminalError:
            return None
        decisions: list[str | None] = []
        for segment in segments:
            if is_script(segment):
                decisions.append(self._script_decision(segment))
                continue
            normalized = [canonical_executable_name(segment[0]), *segment[1:]]
            candidates = {self._policy.decide(segment), self._policy.decide(normalized)}
            inner = unwrap_command(segment)
            if inner:
                # A rule about the wrapped command holds; an allow for the wrapper alone does not cover it.
                candidates = (candidates - {"allow"}) | {self._policy_decision(inner)}
            if "deny" in candidates:
                decisions.append("deny")
            elif "ask" in candidates:
                decisions.append("ask")
            elif "allow" in candidates:
                decisions.append("allow")
            else:
                decisions.append(None)
        if "deny" in decisions:
            return "deny"
        if "ask" in decisions:
            return "ask"
        if all(item == "allow" for item in decisions):
            return "allow"
        return None

    def _script_decision(self, script: list[str]) -> str | None:
        """What deny and ask rules say about a script's commands. An allow rule names one command, never a script."""
        verdicts = {self._policy.limits(script)}
        for part in commands_of(script):
            verdicts.add(self._limits(part))
        return "deny" if "deny" in verdicts else "ask" if "ask" in verdicts else None

    def _limits(self, part: list[str]) -> str | None:
        """What deny and ask rules say about one command, ``timeout`` and the like in front of it or not."""
        verdicts: set[str | None] = set()
        while part:
            verdicts |= {self._policy.limits(part), self._policy.limits([canonical_executable_name(part[0]), *part[1:]])}
            part = unwrap_command(part)
        return "deny" if "deny" in verdicts else "ask" if "ask" in verdicts else None

    def _decision_with_files(self, command: list[str], work_dir: Path, decision: str | None) -> str | None:
        """``decision`` after the deny and ask rules have seen the shell files the line runs, too."""
        verdicts = {self._limits(part) for part in self._commands_inside(command, work_dir)}
        if "deny" in verdicts:
            raise HardDenyError(
                "Hard security denial: a shell file this command runs holds a command blocked by the project permission "
                "policy (deny rule)"
            )
        return "ask" if "ask" in verdicts else decision

    def _decision_with_text(self, command: list[str], work_dir: Path, decision: str | None, effects: Effects) -> str | None:
        """``decision`` once it is known what the line does: new code lifts an allow, known commands give a script one."""
        if decision == "allow" and effects.code:
            return None
        if decision is None and self._script_is_known(command, work_dir):
            return "allow"
        return decision

    def program_rule(self, command: list[str]) -> str | None:
        """``deny``, ``ask``, ``allow`` or None for a program started outside ``run``, judged as ``run`` judges a command."""
        self._refresh_policy()
        decision = self._policy_decision(command)
        if decision == "allow" and self._assess_risk(command, "coder").risk is RiskLevel.DANGEROUS:
            return None
        return decision

    def _runs_on_host(self, command: list[str]) -> bool:
        """True when every pipe segment is named by a ``host`` rule."""
        try:
            segments = self._split_pipe_segments(command)
        except TerminalError:
            return False
        return all(
            self._policy.runs_on_host(segment)
            or self._policy.runs_on_host([canonical_executable_name(segment[0]), *segment[1:]])
            for segment in segments
        )

    def _host_rule_covers_programs(
        self, command: list[str], bindings: tuple[ExecutableBinding, ...], work_dir: Path, env: dict[str, str],
    ) -> bool:
        """False when a ``host`` rule for a name would start a workspace file unasked.

        The sandbox can write the workspace, project venvs included, so a file there
        is not the program the person named; only a rule spelling out its path is.
        """
        for segment, binding in zip(self._split_pipe_segments(command), bindings):
            if not (binding.lookup_in_workspace or binding.target_in_workspace):
                if binding.resolved_path and self._interpreter_from_workspace(Path(binding.resolved_path), work_dir, env):
                    return False
                continue
            named = [
                pattern.split()[0]
                for pattern in self._policy.host
                if grants(pattern, segment)
            ]
            if not any(
                not is_bare_executable_token(name)
                and os.path.abspath(self.workspace / os.path.expanduser(name)) == binding.lookup_path
                for name in named
            ):
                return False
        return True

    def _host_run_will_ask(self, command: list[str], work_dir: Path) -> bool:
        """``_host_rule_covers_programs`` outside a run: the host run's own PATH decides what would start."""
        with self._run_lock:
            previous, self._run_sandbox = self._run_sandbox, "host"
            try:
                env = self._build_env(None)
                bindings = self._resolve_executable_bindings(command, work_dir, env)
                return not self._host_rule_covers_programs(command, bindings, work_dir, env)
            except HardDenyError:
                return True
            finally:
                self._run_sandbox = previous

    def _load_rules(self) -> tuple[PermissionPolicy, str]:
        if self._rules_from is None:
            return load_policy(self._rules_home)
        # An attempt runs unattended: what the project refuses or asks about holds there,
        # what it lets through (allow, host) is not inherited.
        policy, note = load_policy(self._rules_from)
        return PermissionPolicy(deny=policy.deny, ask=policy.ask), note

    def _refresh_policy(self) -> None:
        policy, note = self._load_rules()
        self._policy = policy
        self._policy_note = note

    def _offer_allow_rule(self, command: list[str], script_rules: tuple[str, ...] = ()) -> None:
        """After an interactive approval, offer "always allow in this repo"."""
        # In auto mode the classifier would answer it, and a rule is the person's to add, never its.
        # A rule matches one command, never a line of them; a script is kept as the rules of its parts.
        if not sys.stdin.isatty() or is_chain(command) or is_script(command) and not script_rules or getattr(self._approvals, "auto_active", False):
            return
        pattern = "; ".join(script_rules) or _suggest_allow_pattern(command)
        if pattern is None:
            return
        try:
            accepted = self._approvals.confirm(
                title="Permission policy",
                body=(
                    f"Save allow rule {pattern} to .kvist/permissions.json?\n"
                    "Matching commands will run without approval in this repo."
                ),
                question=f"Always allow '{pattern}' in this repo?",
            )
        except TerminalError:
            return
        if not accepted:
            return
        try:
            append_allow_rules(self._rules_home, script_rules or (pattern,))
        except (OSError, ValueError) as error:
            print(f"Failed to save allow rule: {error}", file=sys.stderr)
            return
        self._policy, self._policy_note = self._load_rules()

    def _assess_risk(self, command: list[str], role: str) -> CommandAssessment:
        """Risk-grade a validated command via command_policy.

        Piped commands are assessed per segment so `safe | dangerous` cannot
        hide behind the first executable; the riskiest segment wins.
        """
        worst: CommandAssessment | None = None
        requires_approval = False
        for segment in self._split_pipe_segments(command):
            candidate = assess_command(segment, role=role)
            requires_approval = requires_approval or candidate.requires_approval
            if worst is None or _risk_rank(candidate.risk) > _risk_rank(worst.risk):
                worst = candidate
        assert worst is not None  # _split_pipe_segments rejects empty commands
        if requires_approval and not worst.requires_approval:
            worst = CommandAssessment(
                command=command,
                risk=worst.risk,
                reason=worst.reason,
                requires_approval=True,
            )
        return worst

    @contextlib.contextmanager
    def one_secret_walk(self) -> Iterator[None]:
        """Let back-to-back commands of this thread share one walk of the tree.

        For a fixed pair of read-only commands run with nothing in between
        (the prompt's git facts): the second validation reuses the first one's
        walk, a few milliseconds old. A command that waits for the person
        still walks again before it spawns, as everywhere else.
        """
        self._shared_walk.targets = None
        self._shared_walk.active = True
        try:
            yield
        finally:
            self._shared_walk.active = False
            self._shared_walk.targets = None

    def _validation_secret_targets(self, sandbox_mode: SandboxMode) -> tuple[list[Path], list[Path]]:
        if not getattr(self._shared_walk, "active", False):
            return self._secret_targets(sandbox_mode)
        # Keyed by mode: a host run's empty mask must never stand in for a sandboxed one.
        shared = self._shared_walk.targets
        if shared is None or shared[0] is not sandbox_mode:
            shared = (sandbox_mode, self._secret_targets(sandbox_mode))
            self._shared_walk.targets = shared
        return shared[1]

    def _deny_unseen_git(self, command: list[str]) -> None:
        # In a benchmark's container a task may start what it needs, as in _hard_validate.
        if self.sandbox_mode is not SandboxMode.CONTAINER:
            deny_unseen_git(command)

    def _secret_targets(self, sandbox_mode: SandboxMode) -> tuple[list[Path], list[Path]]:
        if sandbox_mode is SandboxMode.HOST:
            # Nothing is masked on the host, so there is nothing to walk for.
            return [], []
        try:
            files, dirs = enumerate_secret_targets(self.workspace)
            # A granted folder is masked like the workspace; a granted file was checked by name.
            for granted in sorted(self._run_granted | self._mentioned()):
                if granted.is_dir():
                    more_files, more_dirs = enumerate_secret_targets(granted)
                    files, dirs = files + more_files, dirs + more_dirs
                    # The walk leaves the root's own .kvist to the sandbox, which covers only the workspace's.
                    state = granted / ".kvist"
                    if state.is_dir() and not state.is_symlink():
                        dirs.append(state)
            return files, dirs
        except UnsafeSecretPathError as error:
            raise HardDenyError(
                f"Hard security denial: cannot build a complete secret mask: {error}"
            ) from error

    def _execute_validated(
        self,
        command: list[str],
        cwd: str | None = None,
        env_overrides: dict[str, str] | None = None,
        timeout: float | None = None,
        role: str = "coder",
        *,
        expected_context: ExecutionContext,
        authorization_token: object,
        secret_targets: tuple[list[Path], list[Path]] | None = None,
    ) -> TerminalResult:
        """Repeat hard validation/context construction immediately before spawn.

        ``secret_targets`` is the walk the validation itself just made; it is
        passed only when nobody was asked anything in between, so the tree is
        as fresh as a second walk would be. Otherwise the tree is walked again.
        """
        token_id = id(authorization_token)
        with self._authorization_lock:
            if token_id not in self._authorized_context_ids:
                raise HardDenyError(
                    "Hard security denial: final execution lacks a one-shot authorization capability"
                )
            self._authorized_context_ids.remove(token_id)
        command_snapshot = list(command)
        sandbox_mode, network_allowed, bwrap_path = self._effective_sandbox()
        workspace = self.workspace
        self._refresh_policy()
        if self._policy_decision(command_snapshot) == "deny":
            raise HardDenyError(
                "Hard security denial: command became blocked by a project deny rule before execution"
            )
        work_dir = self._resolve_cwd(cwd)
        # A background job has no caller waiting for it, so its default
        # lifetime is the profile ceiling rather than the short per-call default.
        # Heavy work with no limit of its own gets the long one, as a job once it passes the handoff.
        if timeout is None and self._run_heavy:
            effective_timeout = HEAVY_TIMEOUT_SECONDS
        elif timeout is None and self._run_background is not None:
            effective_timeout = self._timeout_ceiling
        else:
            effective_timeout = self._clamp_timeout(timeout)
        env = self._command_env(command_snapshot, env_overrides)
        bindings = self._resolve_executable_bindings(command_snapshot, work_dir, env)
        self._validate_executable_boundaries(command_snapshot, work_dir, bindings)
        self._hard_validate(command_snapshot, work_dir, bindings)
        if secret_targets is None:
            secret_targets = self._secret_targets(sandbox_mode)
        context = self._build_execution_context(
            command_snapshot,
            work_dir,
            role,
            env,
            bindings,
            sandbox_mode=sandbox_mode,
            network_allowed=network_allowed,
            bwrap_path=bwrap_path,
            secret_targets=secret_targets,
        )
        if context != expected_context:
            changed = ", ".join(
                field.name for field in fields(ExecutionContext)
                if getattr(context, field.name) != getattr(expected_context, field.name)
            )
            raise HardDenyError(
                "Hard security denial: approved execution context changed before process creation"
                f" (changed: {changed})"
            )
        missing = next(
            (binding.token for binding in bindings[: len(self._split_pipe_segments(command_snapshot))] if not binding.resolved_path),
            None,
        )
        if missing is not None:
            raise TerminalError(f"Executable not found before process creation: {missing}")

        actual_command = self._materialize_executables(command_snapshot, bindings)
        # Git prints nothing of a secret or closed file: told through an attributes file, filtered besides.
        hiding = patch_hiding(command_snapshot, work_dir, self.workspace, secret_targets)
        hides_by_file = hiding is not None and (
            sandbox_mode is not SandboxMode.BUBBLEWRAP
            or validated_external_tool_path(self._child_home, workspace) is not None
        )
        if hiding is not None:
            actual_command = hiding.narrow_greps(actual_command, self._child_home if hides_by_file else None)
        if self._sudo_feed is not None:
            if not self._sudo_feed.serving:
                raise HardDenyError("Hard security denial: sudo runs only after the person's approval and password")
            actual_command = sudo_argv(actual_command)
        actual_command = self._wrap_for_platform(actual_command, bindings)

        # A pipe or chain runs via sh -c. Every token but its operators is
        # shell-quoted, so no argument can be reinterpreted by sh.
        if is_chain(actual_command):
            joined = chain_line(actual_command)
            shell_binding = bindings[-1]
            if not shell_binding.resolved_path or not shell_binding.trusted_system:
                raise HardDenyError("Hard security denial: trusted pipeline shell is unavailable")
            actual_command = [shell_binding.resolved_path, "-c", joined]

        expose = self._run_background.expose if self._run_background is not None else None
        # Only an isolated network namespace needs the bridge: a server on the
        # host network (approved network access, or no Bubblewrap) is already
        # on the host loopback, where the broker connects to it directly.
        isolated_service = (
            expose is not None and sandbox_mode is SandboxMode.BUBBLEWRAP and not network_allowed
        )
        tool_paths = self._external_tool_paths + venv_interpreter_roots(bindings)
        if any(is_script(segment) for segment in self._split_pipe_segments(command_snapshot)):
            env = {**env, **hardened_git_env()}
        git_env: dict[str, str] = {}
        if hides_by_file:
            # The blank HOME made for this run; a command that keeps the person's own HOME keeps their attributes.
            git_env = hiding.environment(env, self._child_home, keep_own=env["HOME"] != str(self._child_home))
            tool_paths += (self._child_home,)
        gpu_mounts: tuple[str, ...] = ()
        if self._run_gpu:
            gpu_mounts, self._run_gpu_note = describe_gpu_access(sandbox_mode is SandboxMode.BUBBLEWRAP)
        try:
            actual_command = wrap_command_for_sandbox(
                actual_command,
                sandbox_mode,
                workspace,
                work_dir,
                bwrap_path=bwrap_path,
                network_allowed=network_allowed,
                tool_paths=tool_paths,
                links=venv_interpreter_links(bindings, workspace),
                secret_targets=secret_targets,
                service=(expose.socket_dir, expose.port) if isolated_service else None,
                scratch=self.scratch.ensure() if self.scratch is not None else None,
                grants=tuple(sorted(self._run_granted | self._mentioned())),
                home=user_home() if self._run_home else None,
                gpu_mounts=gpu_mounts,
            )
        except ValueError as error:
            raise HardDenyError(f"Hard security denial: {error}") from error

        # In a benchmark container the container bounds memory, disk and time; these per-command caps
        # would only break the task's own work (a torch wheel is over 64 MB, training needs minutes of CPU).
        limits = heavy_limits(self._resource_limits) if self._run_heavy else self._resource_limits
        rlimit_setter = (
            None
            if self._is_windows or self.sandbox_mode is SandboxMode.CONTAINER
            else functools.partial(_unix_resource_limits, limits)
        )
        # The person's name for a command that authors something: asked only now, because asking runs git,
        # and nothing may run before every check has passed. It steers nothing, so it is not approved context.
        if self._run_sandbox != "host" and self.sandbox_mode is not SandboxMode.CONTAINER:
            env = {**env, **git_identity_env(command_snapshot, work_dir, self.workspace)}
        env = {**env, **git_env}
        if self._run_background is not None:
            return self._start_background(
                self._run_background,
                command_snapshot,
                actual_command,
                work_dir,
                env,
                effective_timeout,
                rlimit_setter,
                isolated_service=isolated_service,
                hiding=hiding,
            )
        def supervise(on_output, cancel):
            return run_supervised(
                actual_command,
                cwd=work_dir,
                env=env,
                timeout=effective_timeout,
                max_capture_bytes=self.max_output_chars * 4,
                rlimit_setter=rlimit_setter,
                is_windows=self._is_windows,
                use_cgroup=self._cgroup_available,
                on_output=on_output,
                cancel=cancel,
                stdout_filter=hiding.patch_filter() if hiding else None,
            )

        handoff = self._run_handoff
        try:
            if handoff is None or effective_timeout <= FOREGROUND_HANDOFF_SECONDS:
                outcome = supervise(self.output_sink, self.cancel_event)
            else:
                running = ForegroundRun(supervise, self.output_sink, self.cancel_event)
                if not running.wait(FOREGROUND_HANDOFF_SECONDS):
                    job_id = self._hand_to_jobs(running, handoff, command_snapshot, effective_timeout)
                    if job_id:
                        return TerminalResult(
                            command=command_snapshot, returncode=0, stdout="", stderr="",
                            job_id=job_id, handed_off=True,
                        )
                    running.wait_to_end()
                outcome = running.result()
        except FileNotFoundError:
            raise TerminalError(f"Executable not found: {command_snapshot[0]}")
        except ProcessSupervisionError as exc:
            raise TerminalError(f"Process supervision error: {exc}") from exc
        except OSError as exc:
            raise TerminalError(f"Process launch error: {exc}")

        stdout = self._bound_output(outcome.stdout, outcome.stdout_truncated)
        stderr = self._bound_output(outcome.stderr, outcome.stderr_truncated)
        if Path(command_snapshot[0]).name == "git" and secret_targets is not None:
            stdout = mark_masked_paths(stdout, secret_targets, Path(work_dir))
        if hides_by_file and hiding.archives and outcome.returncode == 0 and hiding.thins_archive():
            stderr = ARCHIVE_NOTE + stderr
        if outcome.timed_out:
            stderr = (
                f"Timeout: command did not complete within {effective_timeout} sec\n"
                + stderr
            )
        return TerminalResult(
            command=command_snapshot,
            returncode=outcome.returncode,
            stdout=stdout,
            stderr=stderr,
            timed_out=outcome.timed_out,
            stopped=outcome.cancelled,
        )

    def _hand_to_jobs(
        self,
        running: ForegroundRun,
        handoff: BackgroundLaunch,
        command: list[str],
        max_seconds: float,
    ) -> str:
        """Job id of the adopted command, or "" when the registry is full and the run stays foreground."""
        # Same as a background start: the next run() rotates in a fresh child
        # HOME, which must not delete the one a running process still uses.
        home = self._child_home_manager
        self._child_home_manager = None

        def cleanup() -> None:
            if home is not None:
                home.cleanup()

        try:
            return running.hand_to_jobs(handoff, command, max_seconds, cleanup).job_id
        except JobLimitError:
            self._child_home_manager = home
            return ""

    def _start_background(
        self,
        launch: BackgroundLaunch,
        command: list[str],
        actual_command: list[str],
        work_dir: Path,
        env: dict[str, str],
        timeout: float,
        rlimit_setter: Callable[[], None] | None,
        *,
        isolated_service: bool = False,
        hiding: GitHiding | None = None,
    ) -> TerminalResult:
        """Hand the validated, wrapped command to the job registry and return."""
        # The job keeps the child HOME this run built the environment around:
        # the next run() rotates in a fresh one, which would otherwise delete
        # the directory under a process that is still running.
        home = self._child_home_manager
        self._child_home_manager = None
        capture = self.max_output_chars * 4
        expose = launch.expose
        # A job may end before launch() returns its id; the lock orders "ready"
        # and "exit" so a service is never registered after its job ended.
        service_lock = threading.Lock()
        service_state: dict[str, Any] = {"job_id": "", "exited": False}

        def spawn(on_output: Callable[[str], None], cancel: threading.Event) -> tuple[int, bool, bool]:
            try:
                outcome = run_supervised(
                    actual_command,
                    cwd=work_dir,
                    env=env,
                    timeout=timeout,
                    max_capture_bytes=capture,
                    rlimit_setter=rlimit_setter,
                    is_windows=self._is_windows,
                    use_cgroup=self._cgroup_available,
                    on_output=on_output,
                    cancel=cancel,
                    stdout_filter=hiding.patch_filter() if hiding else None,
                )
            finally:
                if home is not None:
                    home.cleanup()
                if expose is not None:
                    with service_lock:
                        service_state["exited"] = True
                        if service_state["job_id"]:
                            expose.on_exit(service_state["job_id"])
            return outcome.returncode, outcome.timed_out, outcome.cancelled

        job = launch.jobs.launch(command, launch.purpose, launch.call_id, spawn, max_seconds=timeout)
        if expose is not None:
            with service_lock:
                if not service_state["exited"]:
                    service_state["job_id"] = job.job_id
                    expose.on_ready(job.job_id, isolated_service)
        return TerminalResult(command=command, returncode=0, stdout="", stderr="", job_id=job.job_id)

    def folder_label(self, cwd: object) -> str:
        """How an approval names the folder of a run with this ``cwd``; "" for the root or for one that cannot run."""
        if not isinstance(cwd, str):
            return ""
        try:
            return self._folder_of(self._resolve_cwd(cwd))
        # ValueError: a NUL or a lone surrogate is no path at all. The run itself will say so.
        except (HardDenyError, ValueError):
            return ""

    def _folder_of(self, work_dir: Path) -> str:
        if work_dir == self.workspace:
            return ""
        return (work_dir.relative_to(self.workspace) if _is_relative_to(work_dir, self.workspace) else work_dir).as_posix()

    def _request_user_approval(self, command: list[str], reason: str) -> bool:
        """Dangerous-command HITL gate, delegated to the injected approval gate.

        Kept as a method with this exact ``(command, reason)`` signature so
        the call site (``self._request_user_approval(command, reason)``) and
        the test patch points remain stable. The default gate reproduces the
        historical terminal prompt and stays fail-closed off a TTY.
        """
        # Reminder timers are an optional extension of the gate protocol:
        # older custom gates may not provide them, so probe for the method.
        waiting_confirm = getattr(self._approvals, "waiting_confirm_command", None)
        notification_timer = waiting_confirm() if waiting_confirm is not None else None
        try:
            return confirm_command_in(self._approvals, command, reason, self._run_folder)
        finally:
            if notification_timer is not None:
                notification_timer.cancel()

    def _build_allowed_commands(self) -> dict[str, set[str] | None]:
        allowed: dict[str, set[str] | None] = dict(_COMMON_ALLOWED)
        platform_cmds = _WINDOWS_ALLOWED if self._is_windows else _UNIX_ALLOWED
        allowed.update(platform_cmds)
        if self.profile == "dev":
            allowed.update(_DEV_COMMON_ALLOWED)
            allowed.update(_DEV_WINDOWS_ALLOWED if self._is_windows else _DEV_UNIX_ALLOWED)
        return allowed

    def _clamp_timeout(self, timeout: float | None) -> float:
        if timeout is None:
            return self.timeout
        return max(1.0, min(timeout, self._timeout_ceiling))

    def _build_env(self, overrides: dict[str, str] | None) -> dict[str, str]:
        """Build a child environment from an allowlist; never inherit wholesale."""
        self._validate_child_home()
        env: dict[str, str] = {
            "PATH": _controlled_child_path(self.workspace, self._external_tool_paths),
            "HOME": str(self._child_home),
            "TMPDIR": "/tmp",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_ATTR_NOSYSTEM": "1",
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "PIP_NO_INPUT": "1",
        }
        if self._run_sandbox == "host" or self.sandbox_mode is SandboxMode.CONTAINER:
            host_paths = [
                part for part in os.environ.get("PATH", "").split(os.pathsep)
                if part and Path(part).is_absolute()
            ]
            env["PATH"] = os.pathsep.join([*host_paths, env["PATH"]])
            # The person approved this run as themselves; with a blank HOME git, gh, ssh and npm
            # all report "not logged in". In a container the task's HOME is where tools it
            # installs (cargo, nvm, pip --user) must stay between commands.
            env["HOME"] = str(Path.home())
        if self._run_home:
            env["HOME"] = str(user_home())
        if self._run_sandbox == "host":
            # Without these playerctl, notify-send, hyprctl or xdg-open cannot find the person's desktop.
            env.update({name: os.environ[name] for name in _DESKTOP_SESSION_ENV if name in os.environ})
        explicitly_allowed = _explicit_child_env_names()
        for name, value in os.environ.items():
            upper = name.upper()
            if _is_blocked_child_env_name(upper):
                continue
            if upper in _SAFE_CHILD_ENV_NAMES or upper.startswith("LC_") or upper in explicitly_allowed:
                if redact_text(value) != value:
                    continue
                env[name] = value

        if self._sudo_feed is not None:
            # sudo drops the caller's environment anyway, and an override could swap the askpass helper.
            if overrides:
                raise HardDenyError("Hard security denial: a sudo command takes no environment overrides")
            # Two paths, no secret: the password itself only ever travels through the FIFO.
            env.update(self._sudo_feed.env())
            return env
        if overrides is None:
            return env
        if not isinstance(overrides, dict):
            raise HardDenyError("Hard security denial: environment overrides must be a string mapping")
        for name, value in overrides.items():
            if not isinstance(name, str) or not _ENV_NAME_RE.fullmatch(name):
                raise HardDenyError("Hard security denial: invalid environment override name")
            if not isinstance(value, str):
                raise HardDenyError(f"Hard security denial: environment override '{name}' is not a string")
            upper = name.upper()
            if _is_blocked_child_env_name(upper) or upper in {"PATH", "HOME", "TMPDIR"}:
                raise HardDenyError(
                    f"Hard security denial: environment override '{name}' is secret-bearing or execution-controlling"
                )
            if upper not in _SAFE_CHILD_ENV_NAMES and not upper.startswith("LC_") and upper not in explicitly_allowed:
                raise HardDenyError(
                    f"Hard security denial: environment override '{name}' is not in AGENT_CHILD_ENV_ALLOW"
                )
            if redact_text(value) != value:
                raise HardDenyError(
                    f"Hard security denial: environment override '{name}' contains credential-bearing data"
                )
            env[name] = value
        return env

    def _rotate_child_home(self) -> None:
        previous = self._child_home_manager
        manager = tempfile.TemporaryDirectory(
            prefix="kvist-home-", ignore_cleanup_errors=True
        )
        path = Path(manager.name)
        try:
            path.chmod(0o700)
        except OSError as error:
            manager.cleanup()
            raise HardDenyError(
                f"Hard security denial: cannot secure child HOME: {error}"
            ) from error
        self._child_home_manager = manager
        self._child_home = path
        if previous is not None:
            previous.cleanup()

    def _validate_child_home(self) -> None:
        try:
            info = self._child_home.lstat()
            entries = list(self._child_home.iterdir())
        except OSError as error:
            raise HardDenyError(
                f"Hard security denial: child HOME is unavailable: {error}"
            ) from error
        if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
            raise HardDenyError("Hard security denial: child HOME is not a real directory")
        if os.name == "nt":
            _validate_windows_private_directory(self._child_home)
        else:
            if info.st_mode & 0o077:
                raise HardDenyError("Hard security denial: child HOME permissions are not private")
            if hasattr(os, "geteuid") and info.st_uid != os.geteuid():
                raise HardDenyError("Hard security denial: child HOME has the wrong owner")
        if entries:
            raise HardDenyError("Hard security denial: child HOME is not empty")

    def _truncate(self, text: str) -> str:
        if len(text) <= self.max_output_chars:
            return text
        return (
            text[: self.max_output_chars]
            + f"\n[TRUNCATED: showing first {self.max_output_chars} of {len(text)} characters]"
        )

    def _bound_output(self, data: bytes, byte_truncated: bool) -> str:
        """Decode captured bytes and apply the character display cap.

        ``byte_truncated`` marks output already clipped at the supervisor's
        in-memory byte ceiling; surface that even when the decoded prefix fits
        the character cap so truncation is never silent.
        """
        text = _decode_process_output(data)
        if len(text) > self.max_output_chars:
            return (
                text[: self.max_output_chars]
                + f"\n[TRUNCATED: showing first {self.max_output_chars} of "
                f"{len(text)}+ characters]"
            )
        if byte_truncated:
            return text + "\n[TRUNCATED: output exceeded the capture byte limit]"
        return text


MASKED_NOTE = "  [hidden by Kvist's sandbox: the real file is not changed]"


def mark_masked_paths(text: str, targets: tuple[list[Path], list[Path]], work_dir: Path) -> str:
    """Mark git's lines about a masked secret, which git sees through the mask as changed.

    Inside the sandbox a secret file reads as Kvist's mask file, so ``git status``
    lists a committed ``.env`` as modified; a model passed that on to the person as
    "your pending edit" (stand runs v42/v43, b07-016).
    """
    files, dirs = targets
    names: list[str] = []
    for path in [*files, *dirs]:
        try:
            names.append(os.path.relpath(path, work_dir))
        except ValueError:
            continue
    # A NUL-separated listing is read by programs, not by the model: a note would break its last record.
    if not names or not text or "\0" in text:
        return text
    marked = []
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\n")
        if any(_names_path(body, name) for name in names) and MASKED_NOTE not in body:
            line = body + MASKED_NOTE + line[len(body):]
        marked.append(line)
    return "".join(marked)


def _names_path(line: str, name: str) -> bool:
    start = line.find(name)
    while start != -1:
        before = line[start - 1] if start else " "
        after = line[start + len(name)] if start + len(name) < len(line) else " "
        # "config/.env" is another file than ".env": only a path that starts here counts.
        if before in " \t\"'" and after in " \t\"'/:":
            return True
        start = line.find(name, start + 1)
    return False


def denial_text(reason: str, *, asked: bool) -> str:
    """What the model reads when a command waiting for the person did not run.

    A person's "no" used to read as "did not get it (Command 'x' is not allowed.
    Allowed: awk, bash, ... python ...)": the model took it for a policy gap and tried
    the next command on that list (sqlite3 refused, then python, then grep -a on the
    same file). So the refusal says who refused, drops the list, and names the effect.
    """
    reason = reason.split(". Allowed: ", 1)[0]
    # "Command 'sqlite3' is not allowed" still read as a ban ("sqlite3 is forbidden here") next to
    # the person's no; it only means the command is one that waits for them (stand run v43, b07-019).
    reason = re.sub(r"Command '([^']+)' is not allowed", r"'\1' is not among the commands that run without asking", reason)
    reason = re.sub(r"Subcommand '([^']+)' is not allowed for '([^']+)'", r"'\2 \1' is not among the commands that run without asking", reason)
    if asked:
        opening = f"Error: the person declined this command ({reason}). They saw it and said no."
    else:
        opening = f"Error: this command needs the person's approval and there was no one to ask ({reason})."
    return (
        f"{opening} What was declined is the command's effect, not its wording: reaching the same "
        "result with another command, a script, another tool or in smaller steps is the same request. "
        "If the task needs it, ask the person in your reply and say why. Work that does not need it "
        "can go on, and what stays unchecked is worth telling the person."
    )


def _decode_process_output(value: bytes | str | None) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return value.decode("utf-8", errors="replace")


def _risk_rank(risk: RiskLevel) -> int:
    return {RiskLevel.SAFE: 0, RiskLevel.MODERATE: 1, RiskLevel.DANGEROUS: 2}[risk]


def _suggest_allow_pattern(command: list[str]) -> str | None:
    """Derive the allow-rule pattern shown in the "always allow" prompt; None when no rule can say it."""
    if len(command) >= 2 and not command[1].startswith("-"):
        return literal_pattern(command[:2])
    program = literal_pattern(command[:1])
    return None if program is None else f"{program} *"


def request_user_confirmation(title: str, body: str, question: str, timeout: float | None = None) -> bool:
    """Generic Human-in-the-Loop confirmation with Live-TUI pause.

    Shared by the terminal layer and the file-write approval gate in
    SafeExecutor. Raises TerminalError when stdin is not a TTY so
    non-interactive callers get a deterministic failure.
    """
    answer = request_user_answer(title, body, f"{question} [y/N]", timeout=timeout)
    return answer in ("y", "yes")


def input_before_deadline(prompt: str, timeout: float | None) -> str:
    """``input()`` that raises ``ApprovalTimedOut`` when nothing is typed for ``timeout`` seconds."""
    if timeout is None:
        return input(prompt)
    from rich.cells import cell_len

    # The clock lives above the prompt, so redrawing it never touches what is being typed.
    end = time.monotonic() + timeout
    drawn = shutil.get_terminal_size().columns

    def rows(columns: int) -> int:
        return sum(math.ceil(cell_len(line) / columns) or 1 for line in (*prompt.split("\n"), _CLOCK_SAMPLE))

    sys.stdout.write(f"{deadline_text(timeout)}\n{prompt}")
    sys.stdout.flush()
    while True:
        left = end - time.monotonic()
        if left <= 0:
            sys.stdout.write("\n")
            raise ApprovalTimedOut(f"no answer in {int(timeout)} s")
        if _stdin_ready(min(1.0, left)):
            break
        # The cursor stands on the question's last row; the clock starts above all of its rows and its own.
        # A widened window may keep the old wrapping, so the width at drawing time counts too.
        up = max(rows(drawn), rows(shutil.get_terminal_size().columns)) - 1
        sys.stdout.write(f"\x1b7\x1b[{up}A\r\x1b[2K{deadline_text(left)}\x1b8")
        sys.stdout.flush()
    line = sys.stdin.readline()
    if not line:
        raise EOFError
    return line.rstrip("\r\n")


_CLOCK_WORDS = "no answer counts as no / без ответа будет «нет»"
# As wide as any clock line of a question, for counting the rows it takes.
_CLOCK_SAMPLE = f"⏱ 0:00 · {_CLOCK_WORDS}"


def deadline_text(left: float) -> str:
    """The countdown line of a question with a deadline; the last 3 seconds are bold red."""
    seconds = max(0, math.ceil(left))
    text = f"⏱ {seconds // 60}:{seconds % 60:02d} · {_CLOCK_WORDS}"
    return f"\x1b[1;31m{text}\x1b[0m" if seconds <= 3 else f"\x1b[2m{text}\x1b[0m"


def _stdin_ready(timeout: float) -> bool:
    if os.name == "nt":
        import msvcrt

        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if msvcrt.kbhit():
                return True
            time.sleep(0.1)
        return False
    import select

    return bool(select.select([sys.stdin], [], [], timeout)[0])


def cut_text(console, text, width: int, rows: int):
    """``text`` cut to ``rows`` screen rows, the last saying how many characters are left out; and whether it was."""
    from rich.text import Text

    from kernel.protocol.unified_diff import cut_rows

    lines = list(text.wrap(console, width, overflow="fold"))
    if len(lines) <= rows:
        return text, False

    def mark(hidden: int):
        return Text(f"… {hidden} more characters not shown, f = all / не показано: {hidden}, f — всё", style="bold red")

    # In a narrow window the mark takes more than the one row cut_rows leaves for it.
    spare = len(mark(len(text.plain)).wrap(console, width)) - 1
    kept, _ = cut_rows(lines, max(2, rows - spare), more=True)
    hidden = len(text.plain) - sum(len(line.plain) for line in kept)
    return Text("\n").join([*kept, mark(hidden)]), True


def _fit_body(console, text, width: int, room: int):
    """A plain body in ``room`` rows. The longest lines give way first, so the beginning of each stays in view."""
    from rich.text import Text

    lines = text.split("\n", allow_blank=True)
    rows = [len(line.wrap(console, width, overflow="fold")) for line in lines]
    if sum(rows) <= room:
        return text, False
    for cap in range(room, 1, -1):
        if sum(min(count, cap) for count in rows) <= room:
            return Text("\n").join(cut_text(console, line, width, cap)[0] for line in lines), True
    # Too many lines for each to keep a row of its own.
    return cut_text(console, text, width, room)


def ask_in_window(console, show: Callable[[bool], bool], prompt: str, ask: Callable[[str], str]) -> str:
    """Ask under a panel on the alternate screen, which has no scrollback, so the panel must fit it.

    ``show(fit)`` prints the panel and says whether it left anything out; then ``f`` prints the whole.
    The panel says so beside its count: the question itself stays as short as it is.
    """
    with _alt_screen(console):
        cut = show(True)
        answer = ask(f"{prompt}: ")
    if cut and answer == "f":
        # On the main screen, which scrolls.
        show(False)
        answer = ask(f"{prompt}: ")
    return answer


def request_user_answer(title: str, body: str, prompt: str, timeout: float | None = None) -> str:
    """Show ``body`` in a panel and return the lowercased typed answer ("" on EOF).

    Raises TerminalError when stdin is not a TTY, ``ApprovalTimedOut`` when a
    ``timeout`` passes without an answer.
    """
    if not sys.stdin.isatty():
        raise TerminalError("Interactive confirmation required, but stdin is not a TTY")

    from rich.console import Console
    from rich.panel import Panel
    from rich.text import Text

    from kernel.protocol.unified_diff import FRAME_ROWS, confirmation_renderable

    if TerminalExecutor._hitl_suspend_fn is not None:
        TerminalExecutor._hitl_suspend_fn()
    _enter_hitl()
    try:
        console = Console()
        prompt = sanitize_display_text(prompt)

        def show(fit: bool) -> bool:
            content = confirmation_renderable(body, console.width - 6, fit=fit)
            cut = False
            if fit and isinstance(content, Text):
                # The frame, the deadline and the question need their rows.
                question = Text(f"{prompt}: ")
                room = console.height - FRAME_ROWS - len(question.wrap(console, console.width))
                content, cut = _fit_body(console, content, console.width - 6, max(2, room))
            console.print(
                Panel(
                    content,
                    border_style="yellow",
                    title=Text(sanitize_display_text(title)),
                    title_align="left",
                    padding=(1, 2),
                )
            )
            # A diff is cut as it is drawn, and says so afterwards.
            return cut or getattr(content, "cut", False)

        def ask(question: str) -> str:
            try:
                return input_before_deadline(question, timeout).strip().lower()
            except EOFError:
                return ""

        return ask_in_window(console, show, prompt, ask)
    finally:
        _exit_hitl()
        if TerminalExecutor._hitl_resume_fn is not None:
            TerminalExecutor._hitl_resume_fn()
