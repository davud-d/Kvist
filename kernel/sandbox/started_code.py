# -*- coding: utf-8 -*-
"""New code that a harmless name starts: ``make``, ``npm test``, ``node x.js``, a program another program calls.

``make`` says nothing about a Makefile written a minute ago. What the new file starts is judged as if it stood in the
command itself, and its text goes to whoever answers. A language nobody here reads is said to be unread.
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

from kernel.sandbox.command_policy import canonical_executable_name
from kernel.sandbox.python_effects import launched
from kernel.sandbox.script_commands import COMPUTED, Invocation, ScriptError, ScriptPlan, plan_script
from kernel.sandbox.self_info import script_commands
from kernel.sandbox.terminal_types import HardDenyError

if TYPE_CHECKING:
    from kernel.sandbox.script_effects import Effects, Texts

BUILD_INPUTS = {
    "make": ("GNUmakefile", "makefile", "Makefile"), "cmake": ("CMakeLists.txt",), "ninja": ("build.ninja",),
    "cargo": ("Cargo.toml", "build.rs", ".cargo/config.toml"), "npm": ("package.json",), "npx": ("package.json",),
    "pnpm": ("package.json",), "yarn": ("package.json",), "bun": ("package.json",), "pytest": ("conftest.py",),
}
_PACKAGE_RUNNERS = frozenset({"npm", "pnpm", "yarn", "bun"})
_RULE = re.compile(r"^([^\s:=#][^:=#]*)::?(?!=)([^=]*)$")
_MAKE_VARIABLE = re.compile(r"\$[({][^(){}]*[)}]|\$[@<^+*?%]")
_MAX_STEPS = 200


def shell_text(text: str) -> str:
    """A started command as a script the reader follows: unknown words as a variable, ``bash -lc`` as ``bash -c``."""
    return re.sub(r"^((?:/\S*/)?(?:ba|z)?sh) -[a-z]{1,8}c(?= )", r"\1 -c", text.replace(COMPUTED, '"$UNKNOWN_VALUE"'))


def recipe_lines(program: str, args: list[str], name: str, text: str) -> list[str]:
    """The shell text a build file runs for this call; more than that when it cannot be told which part runs."""
    if program == "make":
        return _make_lines(args, text)
    if program in _PACKAGE_RUNNERS and name == "package.json":
        return _package_lines(program, args, text)
    return []


def _make_lines(args: list[str], text: str) -> list[str]:
    needs: dict[str, list[str]] = {}
    lines: dict[str, list[str]] = {}
    order: list[str] = []
    targets: list[str] = []
    computed: list[str] = []
    for line in text.replace("\\\n", " ").splitlines():
        if line.startswith("\t"):
            for target in targets:
                lines[target].append(_shell_text(line))
            continue
        # $(shell ...) and != run while the file is read, whatever the target is.
        computed += re.findall(r"\$\(shell\s+([^()]*(?:\([^()]*\)[^()]*)*)\)", line)
        computed += [line.partition("!=")[2]] if "!=" in line else []
        rule = _RULE.match(line.split("#")[0])
        if rule is None:
            targets = [] if line.strip() else targets
            continue
        head, _semicolon, inline = rule[2].partition(";")
        targets = rule[1].split()
        for target in targets:
            needs.setdefault(target, []).extend(head.replace("|", " ").split())
            lines.setdefault(target, []).extend([_shell_text(inline)] if inline.strip() else [])
        order += targets
    wanted = [arg for arg in args if not arg.startswith("-") and "=" not in arg]
    first = next((target for target in order if not target.startswith(".")), None)
    pending = wanted or ([first] if first else [])
    everything = "include " in text or any("%" in name or "$" in name for name in needs) or any(name not in needs for name in pending)
    if everything:
        return [*computed, *(line for found in lines.values() for line in found)][:_MAX_STEPS]
    seen: list[str] = []
    while pending:
        target = pending.pop()
        if target not in seen and target in needs:
            seen.append(target)
            pending += needs[target]
    return [*computed, *(line for target in seen for line in lines[target])][:_MAX_STEPS]


def _shell_text(line: str) -> str:
    """A recipe line as the shell gets it; make's own variables stay unknown."""
    return _MAKE_VARIABLE.sub("$MAKE_VALUE", line.strip().lstrip("@-+ ")).replace("$$", "$")


def _package_lines(program: str, args: list[str], text: str) -> list[str]:
    try:
        scripts = json.loads(text).get("scripts") or {}
    except (json.JSONDecodeError, AttributeError):
        return []
    if not isinstance(scripts, dict):
        return []
    named = [arg for arg in args if not arg.startswith("-")]
    asked = named[1:2] if named[:1] in (["run"], ["run-script"]) else named[:1]
    called = {"t": "test", "tst": "test", "i": "install", "ci": "install", "add": "install"}
    names = [called.get(name, name) for name in asked] or ["install"]
    wanted = {f"{prefix}{name}" for name in names for prefix in ("pre", "", "post")}
    if "install" in names:
        wanted |= {"prepare", "prepublish"}
    return [line for name, line in scripts.items() if name in wanted and isinstance(line, str)]


class StartedCodeMixin:
    """The part of ScriptEffectsMixin for files a command starts without showing them.

    Calls ``_program_calls``, ``_add_plan_effects``, ``_referenced_files_for_segment`` and ``_shown_name`` of the
    other mixins.
    """

    def _new_files_started(
        self, plan: ScriptPlan, work_dir: Path, written: dict[Path, Texts],
    ) -> Iterator[tuple[Invocation, list[str], Path, Path, str | None]]:
        """(command, its words, folder, file, text) of each file of this session that a command runs or builds by."""
        from kernel.sandbox.script_effects import SOURCE, _changed_since, _text_of, bare, code_file, folder_of

        for item in self._program_calls(plan):
            if item.argv[0] in SOURCE:
                continue
            folder = folder_of(item, work_dir) or work_dir
            words = launched(bare(item.argv))
            files = [folder / name for name in BUILD_INPUTS.get(canonical_executable_name(words[0]), ())]
            try:
                files += self._referenced_files_for_segment(words, folder)
            except HardDenyError:
                pass  # a path it may not resolve: the run itself is refused for that
            started = code_file(words, folder)
            for path in dict.fromkeys([*files, *([started] if started else [])]):
                if path in written:
                    yield from ((item, words, folder, path, text) for text in written[path] or (None,))
                elif path.is_file() and _changed_since(path, self._started):
                    yield item, words, folder, path, _text_of(path)

    def _add_started_code(
        self, effects: Effects, plan: ScriptPlan, work_dir: Path, written: dict[Path, Texts], where: str, depth: int,
    ) -> None:
        from kernel.sandbox.script_effects import _language, code_file

        for _item, words, folder, path, text in self._new_files_started(plan, work_dir, written):
            name = self._shown_name(path)
            is_started = path == code_file(words, folder)
            if text is None:
                effects.notes.append(f"{where}{name} is new and is no text to read / {name} новый, и прочитать его как текст нельзя")
                continue
            if is_started and _language(words, text) in ("shell", "python"):
                continue  # read by its own reader
            effects.texts[name] = text
            lines = recipe_lines(canonical_executable_name(words[0]), words[1:], path.name, text)
            for line in lines:
                self._judge_started(effects, line, folder, written, f"{where}{path.name}: ", depth, recent=True)
            if not lines:
                effects.notes.append(
                    f"{where}{name} is new, and nothing here can judge what it does but its text / "
                    f"{name} новый, судить о нём можно только по тексту"
                )

    def _judge_started(
        self, effects: Effects, text: str, folder: Path, written: dict[Path, Texts], where: str, depth: int, *, recent: bool,
    ) -> None:
        """A command line that code starts, held to what would be said of it standing alone."""
        from kernel.sandbox.script_effects import _MAX_FILE_DEPTH, Effects, _is_dangerous

        said = Effects()
        text = shell_text(text)
        try:
            plan = plan_script(text)
            commands = [list(form) for call in plan.invocations if call.argv for form in call.forms()]
            if depth < _MAX_FILE_DEPTH:
                self._add_plan_effects(said, plan, folder, written, where, depth + 1, recent=recent)
        except ScriptError:
            commands = script_commands(text)
        dangerous = [" ".join(words)[:80] for words in commands if words and _is_dangerous(words)]
        if dangerous and recent:
            said.code.append(f"{where}it runs / выполняет: {'; '.join(dict.fromkeys(dangerous))}")
            said.person_only = True
        # What the person's own older code does is its affair, unless a new file stands behind it.
        if recent or said.texts:
            effects.code += [*said.dangers, *said.code]
            effects.notes += said.notes
            effects.texts.update(said.texts)
            effects.person_only = effects.person_only or said.person_only

    def _new_recipes(self, plan: ScriptPlan, work_dir: Path, written: dict[Path, Texts]) -> list[str]:
        return [
            line for _item, words, _folder, path, text in self._new_files_started(plan, work_dir, written) if text
            for line in recipe_lines(canonical_executable_name(words[0]), words[1:], path.name, text)
        ]


def fresh_scripts(folder: Path, started: float, skipped: frozenset[str], limit: int) -> dict[str, Path]:
    """The scripts of this session under ``folder``, by name: an older program may start one without importing it."""
    from kernel.sandbox.script_effects import _changed_since

    found: dict[str, Path] = {}
    looked_at = 0
    for place, folders, names in os.walk(folder):
        folders[:] = sorted(name for name in folders if not name.startswith(".") and name not in skipped)
        for name in names:
            if name.endswith((".sh", ".py", ".js", ".mjs", ".cjs", ".ts", ".rb", ".pl", ".php")):
                looked_at += 1
                if _changed_since(Path(place, name), started):
                    found[name] = Path(place, name)
        if looked_at > limit:
            break
    return found
