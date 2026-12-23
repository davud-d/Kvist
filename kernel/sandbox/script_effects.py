# -*- coding: utf-8 -*-
"""What commands do together, when each of them alone looks harmless.

Three things no single command shows: a line that writes a file and then runs it, one that loses files without a
command for deleting, and a file that holds what the command line only calls by name. The text of the first is held
to the rules of the line itself. The other two are said in the question, and auto mode leaves them to the person.

What cannot be told is said too: a file whose name or text only the run knows counts as one that may be lost or
replaced. A list of dangerous tricks would always be one trick short.
"""
from __future__ import annotations

import glob
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from kernel.sandbox.command_policy import (
    _ALWAYS_SAFE,
    COMMAND_WRAPPERS,
    RiskLevel,
    assess_command,
    canonical_executable_name,
    is_find_action_token,
    unwrap_command,
)
from kernel.sandbox.python_effects import PythonEffectsMixin, launched
from kernel.sandbox.sandbox import SandboxMode
from kernel.sandbox.script_commands import COMPUTED, Invocation, ScriptError, ScriptPlan, plan_of_line, plan_script
from kernel.sandbox.self_info import script_commands
from kernel.sandbox.started_code import BUILD_INPUTS, StartedCodeMixin
from kernel.sandbox.terminal_interpreters import _interpreter_target
from kernel.sandbox.terminal_rules import _FORBIDDEN_EXECUTABLES
from kernel.sandbox.terminal_types import HardDenyError

INTERPRETERS = frozenset({"python", "python3", "py", "node", "ruby", "perl", "php"})
SOURCE = frozenset({"source", "."})
_PYTHONS = frozenset({"python", "python3", "py"})
_SHELLS = frozenset({"bash", "sh"})
_FETCHERS = frozenset({"curl", "wget", "nc", "ncat", "netcat", "scp", "sftp", "rsync", "ftp", "aria2c"})
# Programs that write the files they are given by name.
_WRITERS = frozenset({
    "curl", "wget", "aria2c", "nc", "ncat", "netcat", "tee", "patch", "gunzip", "base64", "xxd", "openssl", "split",
})
# Programs that put files somewhere: the last name is the place.
_COPIERS = frozenset({"cp", "mv", "ln", "install", "rsync", "scp"})
# Programs that write files their command line does not name.
_UNPACKERS = frozenset({"tar", "unzip", "7z", "7za", "bsdtar", "cpio", "patch"})
_UNPACKING_GIT = frozenset({"clone", "pull", "checkout", "switch", "merge", "reset", "restore", "apply", "am", "stash"})
# Options by which an archiver or a copier deletes what it read, shortened forms included.
_REMOVING_OPTIONS = {
    "rsync": re.compile(r"--del|--remove-s"), "tar": re.compile(r"--remove-f"), "bsdtar": re.compile(r"--remove-f"),
    "zip": re.compile(r"-[a-zA-Z]*m|--mov"), "7z": re.compile(r"-sdel"), "7za": re.compile(r"-sdel"),
    "gzip": re.compile(r"-[a-zA-Z]*f|--fo"), "ln": re.compile(r"-[a-zA-Z]*f|--fo"),
}
_SHEBANG = re.compile(r"#!\s*(?:\S*/env\s+(?:-\S+\s+)*)?(?:\S*/)?([\w.+-]+)")
_WILDCARDS = "*?["
_MAX_SCRIPT_BYTES = 256 * 1024
_MAX_NAMED = 5
_MAX_FILE_DEPTH = 3
_MAX_TEXTS = 32
_MAX_MATCHES = 500

# Each text a file may hold when it is run; None when the line does not say it.
Texts = tuple[str, ...] | None


@dataclass(slots=True)
class Effects:
    """Sentences for the question. ``dangers`` always need an answer of their own; ``notes`` only inform.

    ``code`` holds what a program's own text of this session does: a danger that no allow rule answers for, since the
    rule was given to a name and the text behind the name is new. ``texts`` holds that text, by file, for auto mode's
    classifier: a name like ``python3 tool.py`` gives it nothing to judge by.
    """

    dangers: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    code: list[str] = field(default_factory=list)
    texts: dict[str, str] = field(default_factory=dict)
    # New code starts what only the person may allow when it stands alone (rm, git push), or cannot be read: a file
    # around a command gives it no more rights than it has.
    person_only: bool = False

    def warnings(self) -> list[str]:
        return list(dict.fromkeys([*self.dangers, *self.code]))

    def text(self) -> str:
        return "; ".join(dict.fromkeys([*self.dangers, *self.code, *self.notes]))


def folder_of(item: Invocation, work_dir: Path) -> Path | None:
    """Where a command runs when every ``cd`` before it succeeds; None when one is known only at run time."""
    folder = work_dir
    for step in item.folder:
        if step == COMPUTED:
            return None
        folder = Path(os.path.normpath(folder / step))
    return folder


def bare(argv: tuple[str, ...] | list[str]) -> list[str]:
    """Without ``timeout``, ``env`` and the like in front."""
    words = list(argv)
    while inner := unwrap_command(words):
        words = inner
    return words


def _name(argv: tuple[str, ...] | list[str]) -> str:
    return canonical_executable_name(bare(argv)[0])


def code_file(argv: tuple[str, ...] | list[str], folder: Path) -> Path | None:
    """The file whose text ``argv`` runs: ``bash x.sh``, ``. x.sh``, ``python x.py``, ``./x``, ``uv run bash x.sh``."""
    words = launched(bare(argv))
    executable = canonical_executable_name(words[0])
    name: str | None = None
    if words[0] in SOURCE or executable in _SHELLS and len(words) == 2:
        name = words[1] if len(words) > 1 else None
    elif executable in INTERPRETERS:
        try:
            mode, target = _interpreter_target(words, executable)
        except HardDenyError:
            return None  # refused by its own check
        name = target if mode == "script" else None
    elif "/" in words[0]:
        name = words[0]
    return None if name is None or name == COMPUTED else Path(os.path.normpath(folder / name))


def _is_read_as_text(argv: tuple[str, ...]) -> bool:
    """``bash x`` and ``python x`` read x; ``./x`` may be a program the line has just built."""
    return "/" not in bare(argv)[0]


def _places(argv: tuple[str, ...] | list[str]) -> tuple[list[str], str]:
    """(sources, place) of a ``cp``, ``mv`` or the like; the place is "" when there is none."""
    words = bare(argv)
    place, names = "", []
    index = 1
    while index < len(words):
        word = words[index]
        if word in ("-t", "--target-directory") and index + 1 < len(words):
            place, index = words[index + 1], index + 1
        elif word.startswith("--target-directory="):
            place = word.partition("=")[2]
        elif not word.startswith("-") or word == "-":
            names.append(word)
        index += 1
    if place:
        return names, place
    return (names[:-1], names[-1]) if len(names) > 1 else (names, "")


def _is_open(name: str) -> bool:
    return name == COMPUTED or any(char in name for char in _WILDCARDS)


def _brings_files(item: Invocation) -> bool:
    """Whether a command may write files the line does not name: a download, an archive, a copy of a folder."""
    if any(name == COMPUTED for name, _append, _said in item.writes):
        return True
    for argv in item.forms() if item.argv else ():
        words = bare(argv)
        name = canonical_executable_name(words[0])
        if name in _FETCHERS | _UNPACKERS or name == "git" and len(words) > 1 and words[1] in _UNPACKING_GIT:
            return True
        if name == "tee" and any(map(_is_open, words[1:])):
            return True
        if name in _COPIERS:
            sources, place = _places(words)
            folders = any(re.fullmatch(r"-[a-zA-Z]*[rRa][a-zA-Z]*|--recursive|--archive", word) for word in words[1:])
            if folders or place and (_is_open(place) or any(map(_is_open, sources))):
                return True
    return False


def _may_make_files(calls: list[Invocation]) -> bool:
    return any(call.writes or _name(call.argv) not in _ALWAYS_SAFE for call in calls)


def _files_written_by(argv: tuple[str, ...]) -> list[str]:
    """The files among a command's own arguments that it writes."""
    words = bare(argv)
    name = canonical_executable_name(words[0])
    if name in _WRITERS:
        # "-ofile" and "--output=file" name one too.
        return [part for word in words[1:] for part in (word, word[2:] if word.startswith("-") else "", word.partition("=")[2]) if part]
    if name not in _COPIERS:
        return []
    sources, place = _places(words)
    return [place, *(os.path.join(place, os.path.basename(source)) for source in sources)] if place else []


def _copied_file(argv: tuple[str, ...], folder: Path) -> tuple[Path | None, Path]:
    """(source, copy) of a plain ``cp a b`` or ``mv a b`` of one file that is there now."""
    words = bare(argv)
    if canonical_executable_name(words[0]) not in ("cp", "mv") or len(words) != 3 or words[1].startswith("-"):
        return None, folder
    source, copy = (Path(os.path.normpath(folder / word)) for word in words[1:])
    if copy.is_dir():
        copy /= source.name
    return (source if source.is_file() else None), copy


def _language(argv: tuple[str, ...] | list[str], text: str) -> str:
    """"shell", "python" or "other": who reads the text of the file ``argv`` runs."""
    words = launched(bare(argv))
    executable = canonical_executable_name(words[0])
    if words[0] in SOURCE or executable in _SHELLS:
        return "shell"
    if executable in INTERPRETERS:
        return "python" if executable in _PYTHONS else "other"
    shebang = _SHEBANG.match(text)
    reader = canonical_executable_name(shebang.group(1)) if shebang else "sh"
    return "shell" if reader in _SHELLS else "python" if reader in _PYTHONS else "other"


class ScriptEffectsMixin(StartedCodeMixin, PythonEffectsMixin):
    """Checks of a command line as a whole, for TerminalExecutor.

    Instance attributes expected from TerminalExecutor.__init__: ``workspace``, ``sandbox_mode``, ``_run_sandbox`` and
    ``_started``. Calls ``_program_calls`` and ``_validate_plan`` from ScriptValidationMixin, ``_hard_validate_single``,
    ``_validate_common_tokens`` and ``_names_scratch_path`` from ArgumentValidationMixin and
    ``_referenced_files_for_segment`` from ExecutableBindingMixin.
    """

    # -- code the line itself makes ---------------------------------------------------------------------

    def _validate_written_code(
        self, plan: ScriptPlan, work_dir: Path, written: dict[Path, Texts] | None = None, depth: int = 0,
    ) -> None:
        """A file the line writes and then runs is part of the line: its text meets the same checks.

        ``written`` holds what the script that wrote this one has written, for a file that runs another.
        """
        written = {**(written or {}), **self._written_files(plan, work_dir)}
        for item, path, before in self._code_runs(plan, work_dir):
            if path not in written:
                self._validate_code_exists(item, path, before)
                continue
            texts = written[path]
            if texts is None or depth >= _MAX_FILE_DEPTH:
                raise HardDenyError(
                    f"Hard security denial: the script runs '{path.name}' and also changes it in a way its text does not "
                    f"show; write the file with: cat > {path.name} <<'EOF', or run it by a command of its own afterwards"
                )
            for text in texts:
                self._validate_visible_code(item.argv, path, text, work_dir, written, depth)

    def _code_runs(self, plan: ScriptPlan, work_dir: Path) -> Iterator[tuple[Invocation, Path, list[Invocation]]]:
        """Each command that runs the text of a file, with that file and the commands before it."""
        calls = {id(item) for item in self._program_calls(plan)}
        for place, item in enumerate(plan.invocations):
            path = code_file(item.argv, folder_of(item, work_dir) or work_dir) if id(item) in calls else None
            if path is not None:
                yield item, path, list(plan.invocations[:place])

    def _validate_code_exists(self, item: Invocation, path: Path, before: list[Invocation]) -> None:
        made = [call for call in before if call.argv or call.writes]
        if os.path.lexists(path) or not self._is_own_path(path) or not _may_make_files([call for call in made if call.argv]):
            return
        # In a script, a program built from sources (make > log; ./app) is only described; text from elsewhere is not run.
        if any(map(_brings_files, made)) or _is_read_as_text(item.argv):
            raise HardDenyError(
                f"Hard security denial: '{path.name}' does not exist yet and the script does not show what will be in it; "
                "make the file first, then run it by a command of its own"
            )

    def _copied_code(self, command: list[str], work_dir: Path) -> list[Path]:
        """Files whose text a line runs under another name, so they are bound to the approval like the ones it runs."""
        if self.sandbox_mode is SandboxMode.CONTAINER:
            return []
        plan = plan_of_line(command)
        copies: dict[Path, Path] = {}
        for item in plan.invocations:
            folder = folder_of(item, work_dir) or work_dir
            for argv in item.forms() if item.argv else ():
                source, copy = _copied_file(argv, folder)
                if source is not None:
                    copies[copy] = source
        run = {path for _item, path, _before in self._code_runs(plan, work_dir)}
        return [source for copy, source in copies.items() if copy in run]

    def _is_own_path(self, path: Path) -> bool:
        return path.is_relative_to(self.workspace) or path.is_relative_to("/tmp")

    def _validate_visible_code(
        self, argv: tuple[str, ...], path: Path, text: str, work_dir: Path, written: dict[Path, Texts], depth: int,
    ) -> None:
        language = _language(argv, text)
        try:
            if language == "shell":
                self._validate_plan(plan_script(text), work_dir, written, depth + 1)
            elif language == "python":
                self._hard_validate_single(["python3", "-c", text or "pass"], work_dir)
            else:
                self._validate_common_tokens([text], work_dir=work_dir)
        except (HardDenyError, ScriptError) as error:
            raise HardDenyError(f"Hard security denial: in '{path.name}', which the script writes and runs: {error}") from error

    def _written_files(self, plan: ScriptPlan, work_dir: Path) -> dict[Path, Texts]:
        """Each file the line writes, with every text it may then hold: any one write may also not happen."""
        written: dict[Path, Texts] = {}
        for item in plan.invocations:
            folder = folder_of(item, work_dir) or work_dir
            for name, append, said in item.writes:
                if name == COMPUTED:
                    continue
                path = Path(os.path.normpath(folder / name))
                if path in written:
                    before = written[path]
                else:
                    there = _text_of(path) if append else ""
                    before = None if there is None else (there,) if there else ()
                if said is None or before is None or len(before) >= _MAX_TEXTS:
                    written[path] = None
                    continue
                # What stood there first is the project's own, checked where such a file is described.
                known = before if path in written else ()
                fresh = tuple(text + said for text in before or ("",)) if append else (said,)
                written[path] = tuple(dict.fromkeys([*known, *fresh, *([said] if append else [])]))
            for argv in item.forms() if item.argv else ():
                for name in _files_written_by(argv):
                    written[Path(os.path.normpath(folder / name))] = None
                source, copy = _copied_file(argv, folder)
                if source is not None and source not in written:
                    # The text is known: it is that of the file it is made from.
                    text = _text_of(source)
                    written[copy] = None if text is None else (text,)
        return written

    def _commands_inside(self, command: list[str], work_dir: Path) -> list[list[str]]:
        """The commands of the shell files a line runs, written by the line or there before, for the project's rules."""
        found: list[list[str]] = []
        if self.sandbox_mode is SandboxMode.CONTAINER:
            return found
        try:
            plan = plan_of_line(command)
        except ScriptError:
            return found  # refused by the validation
        pending = [(plan, self._written_files(plan, work_dir), 0)]
        while pending:
            plan, written, depth = pending.pop()
            found += self._python_commands(plan, work_dir, written)
            for line in self._new_recipes(plan, work_dir, written):
                try:
                    inner = plan_script(line)
                except ScriptError:
                    found += script_commands(line)
                    continue
                found += [list(form) for call in inner.invocations if call.argv for form in call.forms()]
                if depth < _MAX_FILE_DEPTH:
                    pending.append((inner, written, depth + 1))
            for item, path, _before in self._code_runs(plan, work_dir):
                texts = written[path] if path in written else (_text_of(path) or "",)
                for text in texts or ():
                    if _language(item.argv, text) != "shell" or not text:
                        continue
                    try:
                        inner = plan_script(text)
                    except ScriptError:
                        found += script_commands(text)
                        continue
                    found += [list(form) for call in inner.invocations if call.argv for form in call.forms()]
                    if depth < _MAX_FILE_DEPTH:
                        pending.append((inner, {**written, **self._written_files(inner, work_dir)}, depth + 1))
        return found

    # -- what the question says -------------------------------------------------------------------------

    def _command_effects(self, command: list[str], work_dir: Path) -> Effects:
        effects = Effects()
        if self.sandbox_mode is not SandboxMode.CONTAINER:
            self._add_plan_effects(effects, plan_of_line(command), work_dir, {}, "", 0)
        return effects

    def _add_plan_effects(
        self, effects: Effects, plan: ScriptPlan, work_dir: Path, outer: dict[Path, Texts], where: str, depth: int,
        *, recent: bool = False,
    ) -> None:
        """``where`` names the file the plan was read from, ``recent`` says it is of this session; "" is the command itself."""
        written = {**outer, **self._written_files(plan, work_dir)}
        for item in plan.invocations:
            folder = folder_of(item, work_dir)
            for sentence in self._losses(item, folder, work_dir):
                effects.dangers.append(f"{where}{sentence}")
            for name in self._overwritten_own(item, folder or work_dir):
                effects.notes.append(f"{where}it writes over {name} / перезаписывает {name}")
        for item, path, before in self._code_runs(plan, work_dir):
            if any(_brings_files(call) for call in before if call.argv or call.writes):
                effects.dangers.append(
                    f"files arrive before {path.name} is run and may replace it / "
                    f"до запуска {path.name} приходят новые файлы и могут его подменить"
                )
            if path in written:
                for text in written[path] or ():
                    self._describe_code(effects, item.argv, path, text, work_dir, written, depth, recent=True)
            elif os.path.lexists(path):
                self._describe_code(
                    effects, item.argv, path, _text_of(path), work_dir, written, depth,
                    recent=recent or _changed_since(path, self._started),
                )
            elif _may_make_files([call for call in before if call.argv]):
                effects.dangers.append(
                    f"{path.name} does not exist yet, nobody can see what it will do / "
                    f"{path.name} ещё не существует, увидеть заранее, что он сделает, нельзя"
                )
        self._add_build_effects(effects, plan, work_dir, written)
        self._add_started_code(effects, plan, work_dir, written, where, depth)
        python = self._python_effects(plan, work_dir, written, depth)
        effects.texts.update(python.texts)
        effects.code += [f"{where}{sentence}" for sentence in python.code]
        effects.notes += python.notes
        effects.person_only = effects.person_only or python.person_only

    def _add_build_effects(self, effects: Effects, plan: ScriptPlan, work_dir: Path, written: dict[Path, Texts]) -> None:
        for item in self._program_calls(plan):
            if item.argv[0] in SOURCE:
                continue
            folder = folder_of(item, work_dir) or work_dir
            inputs = [folder / name for name in BUILD_INPUTS.get(_name(item.argv), ())]
            try:
                inputs += self._referenced_files_for_segment(bare(item.argv), folder)
            except HardDenyError:
                pass  # a path it may not resolve: the run itself is refused for that
            for used in dict.fromkeys(inputs):
                if used in written and used != code_file(item.argv, folder):
                    effects.dangers.append(
                        f"{item.argv[0]} runs what the script itself writes into {used.name} / "
                        f"{item.argv[0]} выполняет то, что скрипт сам записывает в {used.name}"
                    )

    def _losses(self, item: Invocation, known_folder: Path | None, work_dir: Path) -> Iterator[str]:
        """Files of the person that are gone after the command: emptied, written over, moved away."""
        folder = known_folder or work_dir
        for name, append, _said in item.writes:
            if append:
                continue
            if name == COMPUTED or known_folder is None and not os.path.isabs(name):
                yield _OVER_UNKNOWN
            else:
                yield from (_writes_over(name) for name in self._persons_files(name, folder))
        for argv in item.forms() if item.argv else ():
            words = bare(argv)
            program = canonical_executable_name(words[0])
            option = _REMOVING_OPTIONS.get(program)
            if option is not None and any(option.match(word) for word in words[1:]):
                yield f"{program} deletes files here / {program} здесь удаляет файлы"
            if program == "tee" and not any(re.fullmatch(r"-[a-z]*a[a-z]*|--append", word) for word in words[1:]):
                targets = [word for word in words[1:] if not word.startswith("-")]
            elif program in _COPIERS - {"scp"}:
                sources, place = _places(words)
                yield from self._move_losses(program, sources, place, folder)
                targets = [name for name in _files_written_by(tuple(words)) if name]
            elif program == "ffmpeg":
                # Every file it is given but not to read: outputs, -progress, -passlogfile.
                targets = [word for before, word in zip(words, words[1:]) if before != "-i" and not word.startswith("-")]
            elif program in _WRITERS:
                targets = [name for name in _files_written_by(tuple(words)) if name != COMPUTED]
            else:
                continue
            for name in targets:
                if COMPUTED in name or known_folder is None and not os.path.isabs(name):
                    yield _OVER_UNKNOWN
                else:
                    yield from (_writes_over(found) for found in self._persons_files(name, folder))

    def _move_losses(self, program: str, sources: list[str], place: str, folder: Path) -> Iterator[str]:
        if not place or program != "mv":
            return
        path = Path(os.path.normpath(folder / place))
        if COMPUTED in place:
            yield (
                "it moves files to a place known only at run time / "
                "переносит файлы в место, которое станет известно только при запуске"
            )
        elif self._is_wiped(path):
            yield (
                "it moves files to a folder that is gone after this run: that deletes them / "
                "переносит файлы в папку, которая исчезнет после запуска: это удаление"
            )
        elif not path.is_dir() and not place.endswith("/") and (len(sources) > 1 or any(map(_is_open, sources))):
            yield (
                f"it may move several files onto one name, {place}, and keep only the last / "
                f"может перенести несколько файлов в одно имя, {place}, и оставить только последний"
            )

    def _is_wiped(self, path: Path) -> bool:
        """The sandbox's own /tmp and home: what is put there is gone when the command ends."""
        if self._run_sandbox == "host" or self.sandbox_mode is not SandboxMode.BUBBLEWRAP:
            return path == Path("/dev/null")
        kept = path.is_relative_to(self.workspace) or self._names_scratch_path(str(path))
        return not kept and (path == Path("/dev/null") or path.is_relative_to("/tmp"))

    def _persons_files(self, name: str, folder: Path) -> list[str]:
        """The files ``name`` (or a pattern) stands for that hold something and are older than this session."""
        return [found for found in _matches(name, folder) if _holds_something(folder / found)
                and not _changed_since(folder / found, self._started)][:_MAX_NAMED]

    def _overwritten_own(self, item: Invocation, folder: Path) -> list[str]:
        return [
            found for name, append, _said in item.writes if not append and name != COMPUTED
            for found in _matches(name, folder)
            if _holds_something(folder / found) and _changed_since(folder / found, self._started)
        ][:_MAX_NAMED]

    def _describe_code(
        self, effects: Effects, argv: tuple[str, ...], path: Path, text: str | None, work_dir: Path,
        written: dict[Path, Texts], depth: int, *, recent: bool,
    ) -> None:
        """What a shell file does that its name does not say. One changed in this session may be a piece of a whole."""
        if text is None or not text or _language(argv, text) != "shell":
            return
        said = Effects()
        try:
            plan = plan_script(text)
            commands = [list(form) for call in plan.invocations if call.argv for form in call.forms()]
            if depth < _MAX_FILE_DEPTH:
                self._add_plan_effects(said, plan, work_dir, written, f"{path.name}: ", depth + 1, recent=recent)
        except ScriptError as error:
            commands = script_commands(text)
            effects.person_only = effects.person_only or recent
            if recent:
                said.dangers.append(f"{path.name} cannot be read in full ({error}) / {path.name} не удалось прочитать целиком")
        found = [" ".join(words)[:80] for words in commands if words and _is_dangerous(words)]
        if found:
            said.dangers.append(f"{path.name} runs / {path.name} выполняет: {'; '.join(list(dict.fromkeys(found))[:_MAX_NAMED])}")
        # New text is new whatever the name of its file was allowed for, so no rule answers for it.
        (effects.code if recent else effects.notes).extend(said.dangers)
        effects.person_only = effects.person_only or said.person_only or recent and bool(found)
        effects.texts.update(said.texts)
        if recent or said.dangers or said.code:
            effects.texts[self._shown_name(path)] = text
        effects.notes.extend(said.notes)
        effects.code.extend(said.code)


_OVER_UNKNOWN = (
    "it may write over files whose names are known only at run time / "
    "может перезаписать файлы, имена которых станут известны только при запуске"
)


def _writes_over(name: str) -> str:
    return f"it writes over {name}, and /revert cannot bring it back / перезаписывает {name}, и /revert это не вернёт"


def _matches(name: str, folder: Path) -> list[str]:
    if not any(char in name for char in _WILDCARDS):
        return [name]
    try:
        return sorted(glob.glob(name, root_dir=folder))[:_MAX_MATCHES]
    except ValueError:
        return []


def _is_dangerous(words: list[str]) -> bool:
    words = bare(words)
    name = canonical_executable_name(words[0])
    if name in {"xargs", "parallel", "setsid"} and len(words) > 1:
        return any(canonical_executable_name(word) in _FORBIDDEN_EXECUTABLES - {name} for word in words[1:])
    if name in _FORBIDDEN_EXECUTABLES - COMMAND_WRAPPERS:
        return True
    if name == "find":
        return any(is_find_action_token(word) for word in words[1:])
    return assess_command(words).risk is RiskLevel.DANGEROUS


def _text_of(path: Path) -> str | None:
    """The text of a file that stands there now: "" for none, None for one that is no text or too long to read."""
    try:
        if not os.path.lexists(path):
            return ""
        if not path.is_file() or path.stat().st_size > _MAX_SCRIPT_BYTES:
            return None
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _holds_something(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _changed_since(path: Path, moment: float) -> bool:
    try:
        return path.lstat().st_ctime >= moment
    except OSError:
        return False
