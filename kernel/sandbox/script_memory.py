# -*- coding: utf-8 -*-
""""Don't ask again" for scripts: the person's yes is kept command by command, not line by line.

A script made only of commands that were allowed, or that run unasked when written alone, runs without a question, in
whatever order they stand. The order can
still turn harmless pieces into a dangerous whole, so what they do together is judged anew each time: a script with
anything to warn about, or with a word only the run knows, is asked about however well its commands are known.

A yes to ``npm test`` was given for that command, in that folder, as the project stood. So nothing else in the script
may decide what it does: no text the script itself writes, no input, no variable, no other folder.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from kernel.sandbox.command_policy import RiskLevel, assess_command, canonical_executable_name
from kernel.sandbox.permission_policy import grants, literal_pattern
from kernel.sandbox.sandbox import SandboxMode
from kernel.sandbox.script_commands import COMPUTED, Invocation, ScriptError, ScriptPlan, plan_of_line
from kernel.sandbox.terminal_rules import is_script
from kernel.sandbox.terminal_types import HardDenyError

# What a script writes is kept as a rule of this form; no command can have that name.
WRITE_RULE = ">"
# Commands of the shell itself that change nothing outside the script.
_QUIET_BUILTINS = frozenset({
    ":", "[", "test", "true", "false", "echo", "printf", "print", "pwd", "cd", "pushd", "popd", "dirs", "shift", "set",
    "return", "exit", "break", "continue", "wait", "read", "let", "type", "whence", "getopts",
})
# No option of theirs writes, deletes or starts anything.
_HARMLESS_WITH_ANY_OPTION = frozenset({"", "ls", "cat", "head", "wc", "grep", "echo", "printf", "print", "[", "test"})
_NOWHERE = frozenset({"/dev/null", "/dev/stdout", "/dev/stderr"})
_MAX_RULES = 12


class ScriptMemoryMixin:
    """Uses ``workspace``, ``sandbox_mode``, ``_run_sandbox`` and ``_policy`` of TerminalExecutor, its ``_policy_decision``
    and ``_command_effects``, ``_code_runs`` of ScriptEffectsMixin, the bindings of ExecutableBindingMixin.
    """

    def _script_is_known(self, command: list[str], work_dir: Path) -> bool:
        """Every command of a script line is allowed already, and together they do nothing to warn about."""
        parts = self._script_parts(command, work_dir)
        return parts is not None and all(self._is_free(part) or self._is_granted(part) for part in parts)

    def _rules_for_script(self, command: list[str], work_dir: Path) -> tuple[str, ...]:
        """The rules that make this script known; none when no rule can."""
        parts = self._script_parts(command, work_dir)
        if parts is None:
            return ()
        needed = [part for part in parts if not self._is_free(part)]
        patterns = [literal_pattern(part) for part in needed if not self._is_granted(part)]
        if None in patterns or len(patterns) > _MAX_RULES:
            return ()
        return tuple(dict.fromkeys(pattern for pattern in patterns if pattern is not None))

    def _script_parts(self, command: list[str], work_dir: Path) -> list[list[str]] | None:
        """What a rule has to cover, one item for a command or a written file; None when no rule may."""
        if self.sandbox_mode is not SandboxMode.BUBBLEWRAP or self._run_sandbox == "host":
            return None  # nothing confines it there: each script is the person's to read
        if not is_script(command):
            return None
        try:
            plan = plan_of_line(command)
        except ScriptError:
            return None
        # Harmless programs have settings of this kind too: FFREPORT makes ffmpeg write a file.
        if any(name.isupper() for name, _values in plan.variables) or any(item.own_environment for item in plan.invocations):
            return None
        if self._command_effects(command, work_dir).warnings():
            return None
        # A function that puts itself into the background multiplies without end.
        if plan.functions and re.search(r"(?<![&>|])&(?![&>\d])", command[2]):
            return None
        parts: list[list[str]] = []
        for item in plan.invocations:
            found = self._parts_of(item, plan, work_dir)
            if found is None:
                return None
            parts += found
        steered = self._is_steered(plan, work_dir)
        return None if steered and not all(self._is_free(part) or part[0] == WRITE_RULE for part in parts) else parts

    def _is_steered(self, plan: ScriptPlan, work_dir: Path) -> bool:
        """Whether something in the script may change what an allowed program in it does."""
        from kernel.sandbox.script_effects import folder_of

        # A group or a function that is given input hands it to whatever runs inside.
        if any(item.reads_input and (not item.argv or item.argv[0] in plan.functions) for item in plan.invocations):
            return True
        if any(folder_of(item, work_dir) != self.workspace for item in plan.invocations):
            return True
        written: set[str] = set()
        for item in plan.invocations:
            kept = self._kept_writes(item, work_dir)
            # Text the script chooses (echo, cat, a heredoc) may be a program's settings under any name.
            chosen = not item.argv or item.argv[0] in plan.built_in or item.argv[0] in plan.functions
            if kept and (chosen or all(self._is_free(list(form)) for form in item.forms())):
                return True
            written.update(kept)
        return any(str(path) in written for _item, path, _before in self._code_runs(plan, work_dir))

    def _kept_writes(self, item: Invocation, work_dir: Path) -> list[str]:
        """The files its redirects leave behind, by full path."""
        from kernel.sandbox.script_effects import folder_of

        folder = folder_of(item, work_dir) or work_dir
        paths = (os.path.normpath(folder / name) for name, _append, _said in item.writes)
        return [
            path for path in paths
            if path not in _NOWHERE and (Path(path).is_relative_to(self.workspace) or not self._is_wiped(Path(path)))
        ]

    def _parts_of(self, item: Invocation, plan: ScriptPlan, work_dir: Path) -> list[list[str]] | None:
        from kernel.sandbox.script_effects import SOURCE, folder_of

        folder = folder_of(item, work_dir)
        if folder is None or not item.complete or item.home_path or COMPUTED in item.targets:
            return None
        if self._names_may_be_options(item):
            return None
        written = [
            [WRITE_RULE, os.path.relpath(path, self.workspace) if Path(path).is_relative_to(self.workspace) else path]
            for path in self._kept_writes(item, work_dir)
        ]
        if not item.argv or self._calls_function(item.argv[0], plan):
            return written
        if item.argv[0] in SOURCE or item.argv[0] in plan.built_in and item.argv[0] not in _QUIET_BUILTINS:
            return None
        if item.argv[0] in plan.built_in:
            return written
        parts: list[list[str]] = []
        for form in item.forms():
            words = list(form)
            if COMPUTED in words or not self._is_rememberable(words, folder, fed=item.reads_input):
                return None
            parts.append(words)
        return parts + written

    def _names_may_be_options(self, item: Invocation) -> bool:
        """``sort *`` takes a file named ``-onotes.txt`` for an option; which files there are is known only at run time."""
        name = canonical_executable_name(item.argv[0]) if item.argv else ""
        if name == "uniq" and item.globs:
            return True  # its second file is the one it writes
        return name not in _HARMLESS_WITH_ANY_OPTION and any(text[:1] in "*?[-" for text in item.globs)

    def _is_rememberable(self, words: list[str], folder: Path, *, fed: bool) -> bool:
        assessment = assess_command(words)
        # What reads its orders from other commands does something else when those change; a rule cannot see that.
        if assessment.risk is RiskLevel.DANGEROUS or fed and assessment.requires_approval:
            return False
        try:
            bindings = self._resolve_executable_bindings(words, folder, self._build_env(None))
        except HardDenyError:
            return False
        # A program that lies in the project is asked about each time when it runs alone, so in a script as well.
        return not self._requires_executable_origin_approval(words, bindings) and all(
            binding.trusted_system or binding.venv_launcher or not binding.target_in_workspace for binding in bindings
        )

    def _is_free(self, part: list[str]) -> bool:
        if part[0] == WRITE_RULE:
            return False
        assessment = assess_command(part)
        return assessment.risk is RiskLevel.SAFE and not assessment.requires_approval

    def _is_granted(self, part: list[str]) -> bool:
        """Allowed word for word: ``manage.py`` says nothing about ``manage.py flush``, unless the rule ends with ``*``."""
        decided = self._policy.decide(part) if part[0] == WRITE_RULE else self._policy_decision(part)
        named = [canonical_executable_name(part[0]), *part[1:]]
        return decided == "allow" and any(
            (pattern.split()[-1] == "*" or len(pattern.split()) == len(part)) and (grants(pattern, part) or grants(pattern, named))
            for pattern in self._policy.allow
        )
