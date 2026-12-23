# -*- coding: utf-8 -*-
"""Checks of a shell script: every command in it is held to the rules of a command run alone."""
from __future__ import annotations

import glob
import os
import shutil
from pathlib import Path

from kernel.sandbox.command_policy import (
    _ALWAYS_DANGEROUS,
    _ALWAYS_SAFE,
    _FILE_TOOLS,
    _INTERPRETER_EXECUTABLES,
    _SUBCOMMAND_RULES,
    canonical_executable_name,
    unwrap_command,
)
from kernel.sandbox.git_ownership import _GUARDED
from kernel.sandbox.redaction import redact_text
from kernel.sandbox.sandbox import SandboxMode
from kernel.sandbox.script_commands import (
    COMPUTED,
    SHELL_BUILTINS,
    Invocation,
    ScriptError,
    ScriptPlan,
    plan_of,
)
from kernel.sandbox.script_memory import ScriptMemoryMixin
from kernel.sandbox.script_effects import INTERPRETERS, SOURCE, ScriptEffectsMixin, Texts, folder_of
from kernel.sandbox.script_shells import script_shell
from kernel.sandbox.terminal_env import _controlled_child_path
from kernel.sandbox.terminal_interpreters import _interpreter_target
from kernel.sandbox.terminal_rules import _INTERNAL_TOKEN_RE, _SECRET_TOKEN_RE, is_script, split_chain
from kernel.sandbox.terminal_types import HardDenyError

# Git writes are compared with who made each change, and a search is kept off closed files by its arguments:
# both need the command itself, with nothing before it that could change what it finds.
_OWN_COMMAND_GIT = _GUARDED | {"grep"}
# Names some rule knows.
_JUDGED_BY_NAME = SHELL_BUILTINS | _ALWAYS_SAFE | _ALWAYS_DANGEROUS | _FILE_TOOLS | _INTERPRETER_EXECUTABLES | _SUBCOMMAND_RULES.keys()
_PRIVATE_TMP = Path("/tmp")


def _awk_program(argv: list[str]) -> str:
    """The program among awk's arguments: the first that is neither an option nor the value of one."""
    index = 1
    while index < len(argv) and argv[index].startswith("-"):
        index += 2 if argv[index] in {"-F", "-v", "--field-separator", "--assign"} else 1
    return argv[index] if index < len(argv) else ""


def read_plan(script: list[str]) -> ScriptPlan:
    try:
        return plan_of(script)
    except ScriptError as error:
        raise HardDenyError(f"Hard security denial: this script cannot be checked: {error}") from error


class ScriptValidationMixin(ScriptMemoryMixin, ScriptEffectsMixin):
    """Validation of scripts (``is_script``) for TerminalExecutor.

    Instance attributes expected from TerminalExecutor.__init__: ``workspace``, ``sandbox_mode``, ``_allowed``,
    ``_forbidden``, ``_external_tool_paths``, ``_run_sandbox``, ``_run_home`` and ``_sudo_feed``. Calls ``_build_env``
    of TerminalExecutor, ``_hard_validate_single``, ``_validate_common_tokens`` and ``_validate_script_argument`` from
    ArgumentValidationMixin and ``_referenced_files_for_segment`` from ExecutableBindingMixin.
    """

    # True while the commands of a script are checked: their words were read by a shell's rules, and its /tmp is its own.
    _in_script = False

    def _command_env(self, command: list[str], overrides: dict[str, str] | None) -> dict[str, str]:
        """The child environment of ``command``, with what a script's shell needs on Windows."""
        env = self._build_env(overrides)
        shell = script_shell() if any(is_script(part) for part in split_chain(command)[0]) else None
        return env if shell is None else shell.environment(env)

    def _validate_script(self, command: list[str], work_dir: Path) -> None:
        text = command[2]
        if self._sudo_feed is not None:
            raise HardDenyError("Hard security denial: sudo runs one plain command, never a script")
        # The raw text too: a name put together from parts ("$dir/.env") is no word of any one command.
        if _SECRET_TOKEN_RE.search(text):
            raise HardDenyError("Hard security denial: access to secret files is forbidden")
        if _INTERNAL_TOKEN_RE.search(text) and not self.workspace_inside_kvist:
            raise HardDenyError("Hard security denial: access to internal .kvist paths is forbidden")
        if redact_text(text) != text:
            raise HardDenyError("Hard security denial: credential-bearing command arguments are forbidden")
        self._validate_plan(read_plan(command), work_dir)

    def _validate_plan(
        self, plan: ScriptPlan, work_dir: Path, written: dict[Path, Texts] | None = None, depth: int = 0,
    ) -> None:
        """``written`` and ``depth`` belong to a script another one writes and runs (``_validate_written_code``)."""
        self._validate_function_names(plan.functions)
        outer, self._in_script = self._in_script, True
        try:
            for item in plan.invocations:
                self._validate_invocation(item, plan, work_dir)
            self._validate_written_code(plan, work_dir, written, depth)
        finally:
            self._in_script = outer

    def _validate_invocation(self, item: Invocation, plan: ScriptPlan, work_dir: Path) -> None:
        if item.home_path and self._run_sandbox != "host" and not self._run_home:
            raise HardDenyError(
                "Hard security denial: '~' is an empty folder made for this run, not the person's home; write the "
                "full path of what you need there, or ask for \"home\": true"
            )
        known = folder_of(item, work_dir)
        folder = known or work_dir
        self._validate_not_closed(item, plan, work_dir)
        for target in item.targets:
            if target != COMPUTED:
                self._validate_common_tokens([target], work_dir=folder)
        argv = list(item.argv)
        if not argv:
            return
        if argv[0] in plan.built_in or self._calls_function(argv[0], plan):
            for words in (item.argv, *item.readings):
                self._validate_common_tokens(list(words[1:]), work_dir=folder)
            return
        if known is None:
            self._validate_findable(argv)
        if argv[0] in SOURCE:
            self._validate_sourced(argv, folder)
            return
        self._validate_known_parts(argv)
        self._hard_validate_single(argv, folder)
        self._validate_known_program(argv)
        for reading in item.readings:
            self._validate_reading(reading, folder)

    def _validate_not_closed(self, item: Invocation, plan: ScriptPlan, work_dir: Path) -> None:
        """A name is closed or not in every folder the script may be in: a ``cd`` can fail, or stand in a branch."""
        folders = {folder for other in plan.invocations if (folder := folder_of(other, work_dir)) is not None}
        for word in {word for words in (item.argv, *item.readings) for word in words[1:]}.union(item.targets):
            if word == COMPUTED or word.startswith("-") or os.path.isabs(word):
                continue
            for folder in folders:
                for name in [word, *(glob.glob(word, root_dir=folder) if any(char in word for char in "*?[") else ())]:
                    self._check_not_closed(Path(os.path.normpath(folder / name)))

    def _validate_findable(self, argv: list[str]) -> None:
        """Code from a file is bound to the approval, so where that file lies has to stand in the text."""
        executable = canonical_executable_name(argv[0])
        code = argv[0] if "/" in argv[0] else argv[1] if argv[0] in SOURCE and len(argv) > 1 else None
        if code is None and executable in INTERPRETERS:
            mode, target = _interpreter_target(argv, executable)
            code = target if mode == "script" else None
        if code is None and executable in {"bash", "sh"} and len(argv) == 2:
            code = argv[1]
        if code is not None and not os.path.isabs(code):
            raise HardDenyError(
                f"Hard security denial: '{code}' is looked for in a folder known only at run time; write the cd with a "
                "plain path"
            )

    def _validate_reading(self, reading: tuple[str, ...], folder: Path) -> None:
        """``x=-del; y=ete; find . $x$y`` is held to the rules of ``find . -delete``."""
        argv = list(reading)
        try:
            self._validate_known_parts(argv)
            self._hard_validate_single(argv, folder)
        except HardDenyError as error:
            raise HardDenyError(f"{error} (the script's variables make it: {' '.join(argv)[:200]})") from error

    def _validate_sourced(self, argv: list[str], folder: Path) -> None:
        if len(argv) != 2 or not argv[1].endswith(".sh"):
            raise HardDenyError(
                f"Hard security denial: '{argv[0]}' takes one workspace .sh file; the programs of the project's "
                ".venv/bin and node_modules/.bin are on PATH already, so nothing has to be activated"
            )
        self._validate_script_argument(argv[1], "sh", folder)

    def _validate_known_parts(self, argv: list[str]) -> None:
        """What a command does is decided by words that must stand in the text, not appear at run time."""
        if canonical_executable_name(argv[0]) in {"awk", "gawk"} and _awk_program(argv) == COMPUTED:
            raise HardDenyError(
                f"Hard security denial: the program '{argv[0]}' runs is known only at run time; put it in ' ' quotes and "
                "pass values with -v"
            )
        inner = argv
        while (unwrapped := unwrap_command(inner)):
            inner = unwrapped
        if inner[0] == COMPUTED:
            raise HardDenyError(f"Hard security denial: what '{argv[0]}' starts is known only at run time; write its name")
        if canonical_executable_name(inner[0]) != "git" or len(inner) < 2:
            return
        subcommand = inner[1].casefold()
        if inner[1] == COMPUTED:
            raise HardDenyError("Hard security denial: the git subcommand is known only at run time; write it out")
        if subcommand in _OWN_COMMAND_GIT:
            raise HardDenyError(
                f"Hard security denial: 'git {subcommand}' runs as a command of its own, never in a script: Kvist first "
                "looks at which files it takes. Put a commit message in ' ' quotes; it may have several lines"
            )

    def _validate_known_program(self, argv: list[str]) -> None:
        executable = canonical_executable_name(argv[0])
        if executable in INTERPRETERS and _interpreter_target(argv, executable)[1] == COMPUTED:
            raise HardDenyError(
                f"Hard security denial: the code '{argv[0]}' runs is known only at run time; name the file or write "
                "the code in quotes"
            )

    def _calls_function(self, name: str, plan: ScriptPlan) -> bool:
        """Whether ``name`` can only be a function of the script. One that is a program too is checked as a program."""
        if name not in plan.functions:
            return False
        path = _controlled_child_path(self.workspace, self._external_tool_paths)
        return shutil.which(name, path=os.pathsep.join([path, os.environ.get("PATH", "")])) is None

    def _validate_function_names(self, functions: frozenset[str]) -> None:
        """A name some check knows as a program's must not come to mean something else."""
        for name in sorted(functions):
            if canonical_executable_name(name) in _JUDGED_BY_NAME | self._forbidden | self._allowed.keys():
                raise HardDenyError(
                    f"Hard security denial: the function '{name}' has the name of a program; name it differently"
                )

    def _script_programs(self, command: list[str], work_dir: Path) -> list[tuple[str, Path]]:
        """The programs a script names, each with the folder a relative path to it counts from."""
        if not is_script(command) or self.sandbox_mode is SandboxMode.CONTAINER:
            return []
        plan = read_plan(command)
        found = ((item.argv[0], folder_of(item, work_dir) or work_dir) for item in self._program_calls(plan))
        return list(dict.fromkeys((name, folder) for name, folder in found if name not in SOURCE))

    def _program_calls(self, plan: ScriptPlan) -> list[Invocation]:
        return [
            item for item in plan.invocations
            if item.argv and item.argv[0] not in plan.built_in and not self._calls_function(item.argv[0], plan)
        ]

    def _script_referenced_files(self, command: list[str], work_dir: Path) -> list[Path]:
        """The files a script runs or reads as code, so a change between the approval and the start is seen."""
        if self.sandbox_mode is SandboxMode.CONTAINER:
            return []
        plan = read_plan(command)
        found: list[Path] = []
        outer, self._in_script = self._in_script, True
        try:
            for item in self._program_calls(plan):
                call = ["sh", *item.argv[1:]] if item.argv[0] in SOURCE else list(item.argv)
                found += self._referenced_files_for_segment(call, folder_of(item, work_dir) or work_dir)
        finally:
            self._in_script = outer
        return found

    def _is_private_tmp(self, path: Path) -> bool:
        """A /tmp path a script makes for itself: the sandbox's /tmp is its own, empty at the start and gone after."""
        if not self._in_script or self.sandbox_mode is not SandboxMode.BUBBLEWRAP or self._run_sandbox == "host":
            return False
        return path == _PRIVATE_TMP or _PRIVATE_TMP in path.parents and not os.path.lexists(path)
