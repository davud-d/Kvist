# -*- coding: utf-8 -*-
"""What the Python of a command line does, said in the question before it runs.

``python tool.py`` names one file, while a module it imports may have been written a minute ago. Code of this session
that deletes, starts programs or hides what it does is told to the person, and no "don't ask again" covers it: that
answer was given to other text. The person's own older code is their program, so what it does only informs.
"""
from __future__ import annotations

import os
import re
import shlex
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

from kernel.sandbox.command_policy import RiskLevel, assess_command, canonical_executable_name
from kernel.sandbox.approvals import one_line
from kernel.sandbox.python_reader import (
    DELETES,
    HIDDEN,
    MOVES,
    STARTS,
    UNNAMED_CODE,
    WRITES,
    CodeFiles,
    Entry,
    Finding,
    PythonReport,
    Told,
    linked_files,
    module_files,
    read_python,
)
from kernel.sandbox.script_reader import COMPUTED
from kernel.sandbox.script_commands import Invocation, ScriptError, ScriptPlan, plan_script
from kernel.sandbox.terminal_interpreters import _interpreter_target
from kernel.sandbox.terminal_types import HardDenyError

if TYPE_CHECKING:
    from kernel.sandbox.script_effects import Effects

PYTHONS = frozenset({"python", "python3", "py"})
_TEST_RUNNERS = frozenset({"pytest", "unittest", "py.test"})
_LAUNCHERS = frozenset({"uv", "poetry", "pipenv", "pdm", "hatch", "rye", "coverage"})
# What a launcher may start whose code is in a file.
_STARTERS = frozenset({"bash", "sh", "make", "npm", "npx", "pnpm", "yarn", "bun", "node", "ruby", "perl", "php", "rm", "git", "curl"})
# Installed modules that read or check the files they are given and do not run them.
_READING_MODULES = frozenset({
    "ast", "black", "compileall", "flake8", "isort", "json", "mypy", "pip", "py_compile", "pyflakes", "pylint", "pyright",
    "ruff", "tokenize", "venv", "build", "http",
})
_LOADING = re.compile(
    r"\b(?:exec|eval|__import__|import_module|run_path|run_module|spec_from_file_location|addsitedir|iter_modules|walk_packages"
    r"|SourceFileLoader)\s{0,20}\(|\bsys\.path\b"
)
_MAX_SHOWN = 120
_MAX_NAMED = 3
_MAX_LOOKED_AT = 5000
_SKIPPED_FOLDERS = frozenset({"node_modules", "__pycache__", "site-packages", "venv", "env", "build", "dist", "target"})

_SAID = {
    DELETES: ("deletes files", "удаляет файлы"),
    MOVES: ("moves or replaces files", "переносит или заменяет файлы"),
    HIDDEN: ("does something its text does not show", "делает то, чего не видно по тексту"),
    STARTS: ("starts programs", "запускает программы"),
    WRITES: ("writes over files", "перезаписывает файлы"),
}


class PythonEffectsMixin:
    """The Python part of ScriptEffectsMixin.

    Uses ``workspace`` and ``_started`` of TerminalExecutor, ``_program_calls`` of ScriptValidationMixin and
    ``_persons_files`` of ScriptEffectsMixin.
    """

    def _python_reports(
        self, plan: ScriptPlan, work_dir: Path, written: dict[Path, tuple[str, ...] | None],
    ) -> Iterator[tuple[Invocation, Path, PythonReport, bool]]:
        """Each command that runs Python worth reading: (command, its folder, what was read, whether it runs tests)."""
        from kernel.sandbox.script_effects import folder_of

        files = CodeFiles(self._started, written)
        for item in self._program_calls(plan):
            folder = folder_of(item, work_dir) or work_dir
            start = self._python_start(item.argv, folder, files)
            if start is None:
                continue
            entries, roots, tests = start
            added = _import_folders(plan, folder)
            hidden = [] if added is not None else [
                Told(Finding(HIDDEN, "PYTHONPATH known only at run time", 0), None, True)
            ]
            roots = [*roots, *(added or ())]
            # Python imports these two by itself when it starts.
            entries = [*entries, *(
                Entry(path) for name in ("sitecustomize", "usercustomize") for path in module_files(name, added or [], files)
            )]
            if not tests and not hidden:
                linked = linked_files(entries, roots, files)
                if not self._worth_reading(entries, linked, files):
                    # What it consists of is still bound to the answer, and a new file it names may be one it starts.
                    yield item, folder, self._older_program(linked, folder, files), False
                    continue
            try:
                report = read_python(entries, roots, files, everything_runs=tests, folder=folder)
                if not tests and any(entry.path for entry in entries) and _hides_what_it_loads(report):
                    more = [*entries, *self._fresh_code(folder, files)]
                    report = read_python(more, roots, files, folder=folder)
            except (OSError, RecursionError, ValueError) as error:
                report = PythonReport(told=[Told(Finding(HIDDEN, f"the code cannot be read ({error})", 0), None, True)])
            report.told += hidden
            yield item, folder, report, tests

    def _older_program(self, linked: list[Path], folder: Path, files: CodeFiles) -> PythonReport:
        from kernel.sandbox.started_code import fresh_scripts

        report = PythonReport(files=linked)
        fresh = fresh_scripts(folder, self._started, _SKIPPED_FOLDERS, _MAX_LOOKED_AT)
        for path in linked if fresh else ():
            for text in files.texts(path) or ():
                named = [name for name in fresh if name in text and re.search(rf"(?<![\w.-]){re.escape(name)}(?!\w)", text)]
                report.told += [Told(Finding(HIDDEN, f"it names the new file {name}", 0), path, True) for name in named]
                report.named += [fresh[name] for name in named if fresh[name] not in report.named]
        return report

    def _python_start(
        self, argv: tuple[str, ...], folder: Path, files: CodeFiles,
    ) -> tuple[list[Entry], list[Path], bool] | None:
        from kernel.sandbox.script_effects import _language, bare, code_file

        words = launched(bare(argv))
        name = canonical_executable_name(words[0])
        if name in _TEST_RUNNERS:
            return self._fresh_code(folder, files), [folder, self.workspace], True
        if name in PYTHONS:
            try:
                mode, target = _interpreter_target(words, name)
            except HardDenyError:
                return None  # refused by its own check
            if mode == "inline":
                return [Entry(None, target or "")], [folder], False
            if mode == "module" and target in _TEST_RUNNERS:
                return self._fresh_code(folder, files), [folder, self.workspace], True
            if mode == "module" and target:
                own = [Entry(path) for path in module_files(target, [folder], files)]
                rest = words[words.index(target) + 1:]
                return own or _handed_on(target, rest, folder, files), [folder], False
        path = code_file(tuple(words), folder)
        if path is None or name not in PYTHONS and _language(words, "".join((files.texts(path) or ("",))[:1])) != "python":
            return None
        if path.is_dir():
            return [Entry(path / "__main__.py")], [path], False
        # Python looks for modules beside the file itself, not beside a link to it.
        return [Entry(path)], list(dict.fromkeys([path.resolve().parent, path.parent])), False

    def _fresh_code(self, folder: Path, files: CodeFiles) -> list[Entry]:
        """The Python files of this session: tests are found by the runner, not named by the command."""
        found: list[Entry] = []
        looked_at = 0
        for place, folders, names in os.walk(folder):
            folders[:] = sorted(name for name in folders if not name.startswith(".") and name not in _SKIPPED_FOLDERS)
            for name in names:
                if not name.endswith(".py"):
                    continue
                looked_at += 1
                path = Path(place, name)
                if files.is_changed(path) and not files.is_installed(path):
                    found.append(Entry(path))
            if looked_at > _MAX_LOOKED_AT:
                break
        return found

    def _worth_reading(self, entries: list[Entry], linked: list[Path], files: CodeFiles) -> bool:
        """Not the person's own older program: that one runs as it did before the session."""
        return any(entry.path is None for entry in entries) or any(map(files.is_fresh, linked)) or _loads_unnamed(linked, files)

    def _python_files(self, command_plan: ScriptPlan, work_dir: Path) -> list[Path]:
        """The files the judged Python consists of, bound to the approval: a module swapped meanwhile stops the run."""
        return [
            path for _item, _folder, report, _tests in self._python_reports(command_plan, work_dir, {})
            for path in report.files if path.is_file() and path.resolve().is_relative_to(self.workspace)
        ]

    def _python_commands(self, plan: ScriptPlan, work_dir: Path, written: dict[Path, tuple[str, ...] | None]) -> list[list[str]]:
        """The commands Python code of this session starts, as far as its text names them, for the project's rules."""
        return [
            words for _item, _folder, report, _tests in self._python_reports(plan, work_dir, written)
            for told in report.told if told.fresh and told.finding.kind == STARTS
            for words in _commands(told.finding.what)
        ]

    def _python_effects(
        self, plan: ScriptPlan, work_dir: Path, written: dict[Path, tuple[str, ...] | None], depth: int,
    ) -> Effects:
        from kernel.sandbox.script_effects import Effects

        effects = Effects()
        code, notes, texts = effects.code, effects.notes, effects.texts
        for _item, folder, report, tests in self._python_reports(plan, work_dir, written):
            fresh = [told for told in report.told if told.fresh and self._matters(told.finding, folder)]
            # A program is judged by all its new code: sending files away is no finding here. A test runner's new files
            # may be the whole project, so of those only the ones with findings are shown, or all when they may send something.
            texts.update({
                self._shown_name(path): text for path, text in report.texts.items()
                if not tests or self._run_network or any(told.path == path for told in fresh)
            })
            # Tests delete and start things as a matter of course, so what they do informs and is no reason to stop.
            (notes if tests else code).extend(_sentences(fresh))
            for told in report.told if not tests else ():
                if told.finding.kind == STARTS and told.finding.what:
                    where = f"{told.path.name if told.path else '-c'}: "
                    self._judge_started(effects, told.finding.what, folder, written, where, depth, recent=told.fresh)
            for path in report.named:
                line = f"{'bash' if path.suffix == '.sh' else 'python3' if path.suffix == '.py' else 'node'} {shlex.quote(str(path))}"
                self._judge_started(effects, line, folder, written, "", depth, recent=True)
            older = {told.path.name for told in report.told if not told.fresh and told.path and told.finding.kind == DELETES}
            if older:
                named = ", ".join(sorted(older)[:_MAX_NAMED])
                notes.append(f"older code it uses can delete files: {named} / старый код, который он использует, умеет удалять файлы: {named}")
            if report.new_packages:
                named = ", ".join(report.new_packages)
                notes.append(
                    f"it uses packages installed in this session, their code was not read: {named} / "
                    f"использует пакеты, установленные в этой сессии, их код не прочитан: {named}"
                )
            if report.partly:
                notes.append("only a part of the older code was read / старый код прочитан не весь")
        return effects

    def _shown_name(self, path: Path) -> str:
        return str(path.relative_to(self.workspace)) if path.is_relative_to(self.workspace) else str(path)

    def _matters(self, finding: Finding, folder: Path) -> bool:
        if finding.kind == STARTS:
            commands = _commands(finding.what)
            return not commands or any(assess_command(words).risk is not RiskLevel.SAFE for words in commands)
        if finding.kind == WRITES and finding.what:
            from kernel.sandbox.script_effects import _changed_since, _holds_something

            path = folder / finding.what  # Python reads no patterns: "a[1].txt" is a name
            return _holds_something(path) and not _changed_since(path, self._started)
        return True


def launched(words: list[str]) -> list[str]:
    """What ``uv run``, ``poetry run`` or ``coverage run`` starts, written as if it were started alone."""
    name = canonical_executable_name(words[0])
    if not (name in _LAUNCHERS and "run" in words[1:3]):
        return words
    rest = words[words.index("run") + 1:]
    for place, word in enumerate(rest):
        known = canonical_executable_name(word)
        if known in _STARTERS or word.endswith(".sh") or word.startswith("./"):
            return rest[place:]
        if known in PYTHONS | _TEST_RUNNERS or known in _LAUNCHERS and place + 1 < len(rest):
            return launched(rest[place:])
        if word.endswith(".py"):
            return ["python3", *rest[place:]]
        if word in ("-m", "--module") and place + 1 < len(rest):
            return ["python3", "-m", *rest[place + 1:]]
    return words


def _handed_on(module: str, rest: list[str], folder: Path, files: CodeFiles) -> list[Entry]:
    """The project's code among the arguments of an installed module: ``-m cProfile x.py``, ``-m timeit "code"``."""
    if module.partition(".")[0] in _READING_MODULES:
        return []
    if module == "timeit":
        return [Entry(None, word) for word in rest if not word.startswith("-")]
    found = [Entry(Path(os.path.normpath(folder / word))) for word in rest if word.endswith(".py")]
    named = [word for word in rest if re.fullmatch(r"[A-Za-z_][\w.]*", word) and not word.endswith(".py")]
    return found + [Entry(path) for word in named for path in module_files(word, [folder], files)]


def _loads_unnamed(linked: list[Path], files: CodeFiles) -> bool:
    """Whether a program loads code its import lines do not name, so any new file may be part of it."""
    return any(_LOADING.search(text) for path in linked for text in files.texts(path) or ())


def _hides_what_it_loads(report: PythonReport) -> bool:
    """Whether a file it runs or a folder it imports from is known only at run time."""
    return any(told.finding.kind == HIDDEN and told.finding.what.startswith(UNNAMED_CODE) for told in report.told)


def _import_folders(plan: ScriptPlan, folder: Path) -> list[Path] | None:
    """The folders a script's own PYTHONPATH adds; None when its text does not say them."""
    found: list[Path] = []
    for name, values in plan.variables:
        if name != "PYTHONPATH":
            continue
        if values is None:
            return None
        found += [Path(os.path.normpath(folder / part)) for value in values for part in value.split(os.pathsep) if part]
    return found


def _commands(text: str) -> list[list[str]]:
    """The commands a string starts; none when that cannot be told."""
    if not text:
        return []
    try:
        plan = plan_script(text.replace(COMPUTED, '"$UNKNOWN_VALUE"'))
    except ScriptError:
        return []
    forms = [list(form) for call in plan.invocations if call.argv for form in call.forms()]
    writes = any(call.writes for call in plan.invocations)
    return [] if writes or any(COMPUTED in words for words in forms) else forms


def _sentences(told: list[Told]) -> list[str]:
    sentences: list[str] = []
    for kind, (english, russian) in _SAID.items():
        places = list(dict.fromkeys(_place(item) for item in told if item.finding.kind == kind))
        if places:
            more = f", +{len(places) - _MAX_NAMED}" if len(places) > _MAX_NAMED else ""
            named = ", ".join(places[:_MAX_NAMED]) + more
            sentences.append(f"the Python code {english}: {named} / код на Python {russian}: {named}")
    return sentences


def _place(told: Told) -> str:
    where = told.path.name if told.path else "-c"
    what = one_line(told.finding.what.replace(COMPUTED, "?"))[:_MAX_SHOWN] or "?"
    return f"{where}:{told.finding.line} {what}" if told.finding.line else f"{where} {what}"
