# -*- coding: utf-8 -*-
"""Keep the text of secret and closed files out of what Git prints.

Inside the sandbox such a file reads as Kvist's mask, so ``git diff`` shows its whole committed text as
removed lines, and ``git show`` or ``git log -p`` print it from history. Two layers hide it in a patch:

* Git itself, through an attributes file that marks those paths ``-diff``: it then prints "Binary files
  differ" for them, also into a pipe.
* A line filter over the command's output, for what overrides an attribute (the repository's own
  ``.gitattributes``, ``--text``, ``--binary``).

``git grep`` and ``git archive`` print no patch and read the committed files, so they are given the open files
only, through the same attributes file: ``export-ignore`` for the archive, and for the search an attribute with a
name of its own, which one pathspec takes out however many files are closed.

A blob shown by its object id (``git show <id>``) carries no path and cannot be told apart.
"""
from __future__ import annotations

import functools
import os
import re
import secrets
import shlex
import shutil
import subprocess
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from kernel.sandbox.command_policy import canonical_executable_name, unwrap_command
from kernel.sandbox.host_programs import host_program
from kernel.sandbox.ignore_file import IgnoreFileError, is_ignored, load_ignore_list
from kernel.sandbox.secret_paths import is_env_name, is_secret_path, secret_name_globs
from kernel.sandbox.script_commands import commands_of
from kernel.sandbox.terminal_rules import is_script, split_chain
from kernel.sandbox.terminal_types import HardDenyError

HIDDEN_LINE = "[hidden by Kvist: a secret or closed file / скрыто Kvist: секретный или закрытый файл]\n"
ARCHIVE_NOTE = (
    "[Kvist leaves secret and closed files out of a git archive: .env, keys, certificates, what KVIST-IGNORE.md lists / "
    "Kvist не кладёт в git archive секретные и закрытые файлы: .env, ключи, сертификаты и то, что названо в KVIST-IGNORE.md]\n"
)

# Subcommands whose output can hold file contents; "stash" and "status" only with the options below.
_PRINTING = frozenset({
    "diff", "diff-index", "diff-tree", "diff-files", "show", "log", "reflog", "whatchanged",
    "format-patch", "range-diff", "grep", "archive",
})
_PATCHLESS = frozenset({"grep", "archive"})
_ATTRIBUTES_FILE = "kvist-git-attributes"
# "git grep" among the arguments of these is text to them, not a command.
_TEXT_PROGRAMS = frozenset({"echo", "printf", "grep", "rg"})
_GIT_RUNNERS = frozenset({"submodule", "bisect", "rebase"})
_RUN_DIRECTLY = (
    "Hard security denial: '{}' started by another command cannot be kept off the closed files; "
    "run it directly, as a command of its own"
)
# -e and -f, alone or behind letters that take no value.
_PATTERN_OPTION = re.compile(r"-[a-zA-Z]*[ef]")
_ARCHIVE_LIST = frozenset({"-l", "--list"})
_STASH_PRINTS = re.compile(r"show|-p|--patch")
_STATUS_PRINTS = re.compile(r"-[a-z]*v[a-z]*|--verbose")
_GIT_WORD = re.compile(r"(?<![\w.-])git(?:\.exe)?(?![\w.-])", re.IGNORECASE)
_GIT_OPTIONS_WITH_VALUE = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace"})
_OPERATORS = frozenset({"|", "&&", "||", ";"})

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_HEADER = re.compile(r"^()diff --(git|cc|combined) (.+)$")
_GRAPH_HEADER = re.compile(r"^([|*\\/_ ]*)diff --(git|cc|combined) (.+)$")
_GRAPH_PREFIX = re.compile(r"^(?:[|*\\/_] ?)+")
# "\ No newline at end of file" behind a graph: its backslash is not a graph line.
_GRAPH_NOTE = re.compile(r"^[|*\\/_ ]*\\ ")
_COMMIT = re.compile(r"^(?:commit )?[0-9a-f]{7,64}(?: |$)")
_FULL_COMMIT = re.compile(r"^commit [0-9a-f]{40,64}(?: \(.*)?$")
_BODY = (
    " ", "+", "-", "\\", "@@", "index ", "new file", "deleted file", "old mode", "new mode", "mode ",
    "similarity ", "dissimilarity ", "rename ", "copy ", "Binary files ", "GIT binary patch",
)
# Under these a line of a patch need not start with a diff marker.
_LOOSE_OPTIONS = ("--word-diff", "--color-words", "--output-indicator")
_QUOTED = re.compile(r'"((?:\\.|[^"\\])*)"')
_ESCAPE = re.compile(rb"\\([0-7]{3}|.)", re.DOTALL)
_ESCAPED = {b"a": b"\a", b"b": b"\b", b"f": b"\f", b"n": b"\n", b"r": b"\r", b"t": b"\t", b"v": b"\v"}
# A longer line is passed on or dropped in pieces, so one huge line cannot fill the memory.
_LINE_LIMIT = 1024 * 1024
_OWN_ATTRIBUTES_LIMIT = 1024 * 1024


class PatchFilter:
    """Replaces the body of every protected file's patch section by ``HIDDEN_LINE``, as the bytes arrive.

    Only "\\n" ends a line, as for Git; lines that are kept come out byte for byte.
    """

    __slots__ = (
        "_protected", "_graph", "_loose", "_line_prefix", "_pending", "_hiding", "_header_prefix", "_binary",
        "_blank", "_continues", "_dropped",
    )

    def __init__(self, protected: Callable[[str, str], bool], *, graph: bool, loose: bool, line_prefix: str) -> None:
        self._protected = protected
        self._graph = graph
        self._loose = loose
        self._line_prefix = line_prefix
        self._pending = b""
        self._hiding = False
        self._header_prefix = ""
        self._binary = False
        self._blank: list[bytes] = []  # Empty lines of a hidden section: kept only if it ends after them.
        self._continues = False  # The next piece belongs to a line already passed on or dropped.
        self._dropped = False

    def feed(self, data: bytes) -> bytes:
        data = self._pending + data
        cut = data.rfind(b"\n") + 1
        block, self._pending = data[:cut], data[cut:]
        kept: list[bytes] = []
        start = 0
        while start < len(block):
            # Outside a hidden section only a header line matters: everything up to the next one goes as it is.
            if not self._hiding and not self._continues:
                found = block.find(b"diff --", start)
                if found < 0:
                    kept.append(block[start:])
                    break
                line_start = max(start, block.rfind(b"\n", start, found) + 1)
                kept.append(block[start:line_start])
                start = line_start
            end = block.find(b"\n", start) + 1
            self._line(block[start:end], kept)
            start = end
        if len(self._pending) > _LINE_LIMIT:
            self._line(self._pending, kept)
            self._pending = b""
        return b"".join(kept)

    def flush(self) -> bytes:
        kept: list[bytes] = []
        if self._pending:
            self._line(self._pending, kept)
            self._pending = b""
        return b"".join(kept)

    def _line(self, raw: bytes, kept: list[bytes]) -> None:
        if self._continues:
            self._continues = not raw.endswith(b"\n")
            if not self._dropped:
                kept.append(raw)
            return
        self._continues = not raw.endswith(b"\n")
        before = len(kept)
        self._whole_line(raw, kept)
        self._dropped = len(kept) == before

    def _whole_line(self, raw: bytes, kept: list[bytes]) -> None:
        if not self._hiding and b"diff --" not in raw:
            kept.append(raw)
            return
        text = _ANSI.sub("", raw.decode("utf-8", errors="replace")).rstrip("\r\n")
        bare = text.lstrip("\0").removeprefix(self._line_prefix)
        header = (_GRAPH_HEADER if self._graph else _HEADER).match(bare)
        # Behind a graph a context line can look like a header: it sits deeper than the section's own header.
        deeper = header is not None and self._hiding and header.group(1) != self._header_prefix \
            and header.group(1).startswith(self._header_prefix)
        if header is not None and not deeper:
            kept += self._blank
            self._blank = []
            self._binary = False
            self._header_prefix = header.group(1)
            self._hiding = self._protected(header.group(2), header.group(3))
            kept.append(raw)
            if self._hiding:
                kept.append(HIDDEN_LINE.encode("utf-8"))
            return
        if not self._hiding:
            kept.append(raw)
            return
        body = bare
        if self._graph:
            body = "\\" if _GRAPH_NOTE.match(bare) else _GRAPH_PREFIX.sub("", bare)
        if not body:
            self._blank.append(raw)
            return
        self._binary = self._binary or body == "GIT binary patch"
        commit = (_FULL_COMMIT if self._loose else _COMMIT).match(body)
        if commit or not (self._loose or self._binary or body.startswith(_BODY)):
            kept += self._blank
            kept.append(raw)
            self._hiding = False
        elif body.startswith("Binary files ") and body.endswith(" differ"):
            self._hiding = False  # Git printed no text for this file, so the section ends here.
        self._blank = []


@dataclass(slots=True, frozen=True)
class GitHiding:
    """What one command needs so that Git prints no text of a protected file."""

    command_words: tuple[str, ...]
    work_dir: Path
    workspace: Path
    targets: tuple[list[Path], list[Path]]
    prints_patches: bool
    archives: bool
    trees: tuple[Path, ...]
    # Git may run in another repository than the one of ``work_dir``: a submodule has its own.
    elsewhere: bool
    # Not a fixed name: a .gitattributes in the project could take a known one off its files.
    mark: str = field(default_factory=lambda: f"kvist-{secrets.token_hex(8)}")

    def narrow_greps(self, command: list[str], folder: Path | None) -> list[str]:
        """``command`` with every ``git grep`` in it kept off the protected files: ``--text`` prints past ``-diff``.

        ``folder`` is where ``environment`` writes the attributes file; None when this run cannot be given one.
        """
        segments, operators = split_chain(command)
        narrowed: list[str] = []
        for index, segment in enumerate(segments):
            narrowed += operators[index - 1:index]
            git = _grep_position(segment)
            if git is None or not _has_pattern(segment[git:]):
                narrowed += segment
                continue
            if folder is None:
                raise HardDenyError(
                    "Hard security denial: closed files cannot be kept out of 'git grep' in this run; use search_code"
                )
            # In the command itself too: a wrapper such as "env -i" or sudo takes the variables away.
            narrowed += [*segment[:git + 1], "-c", f"core.attributesFile={folder / _ATTRIBUTES_FILE}", *segment[git + 1:]]
            narrowed.append(f":(top,exclude,attr:{self.mark})")
        return narrowed

    def _closed_paths(self) -> dict[Path, None]:
        """Every closed or masked path, once: a closed file that exists is among the targets too, and Git matches
        every file against every line. Raises ``IgnoreFileError`` when KVIST-IGNORE.md cannot be read."""
        listed = [self.workspace / rel for rel in load_ignore_list(self.workspace).paths]
        return dict.fromkeys([*listed, *self.targets[0], *self.targets[1]])

    def _roots(self, paths: Iterable[Path]) -> set[Path]:
        """The repositories this command may print from: the one it runs in, or every one around and inside the workspace."""
        if not self.elsewhere:
            return {_repository_root(self.work_dir)}
        starts = {self.work_dir, self.workspace, *(path.parent for path in paths if path.is_relative_to(self.workspace))}
        return {folder for start in starts for folder in (start, *start.parents) if os.path.lexists(folder / ".git")}

    def _name_test(self) -> Callable[[str], bool]:
        """Tells for a path as Git prints it whether that file is protected."""
        try:
            roots = self._roots(self._closed_paths())
        except IgnoreFileError:
            return lambda _name: True
        # Paths in a patch are relative to the repository root, or to the folder --relative names (bare: here).
        relative = _option_values(self.command_words, "--relative")
        files, dirs = set(self.targets[0]), set(self.targets[1])
        bases = {self.work_dir, _repository_root(self.work_dir), *self.trees, *roots}
        bases |= {base / folder for base in bases for folder in relative}
        workspace = self.workspace

        @functools.lru_cache(maxsize=4096)
        def protected_name(name: str) -> bool:
            if any(_is_secret_name(Path(folder) / name) for folder in ("", *relative)):
                return True
            for base in bases:
                path = Path(os.path.normpath(base / name))
                if path in files or not dirs.isdisjoint((path, *path.parents)):
                    return True
                try:
                    if is_ignored(workspace, path):
                        return True
                except IgnoreFileError:
                    return True
            return False

        return protected_name

    def thins_archive(self) -> bool:
        """Whether ``git archive`` in this command had a protected file to leave out; True when that is not known."""
        git = host_program("git")
        protected_name = self._name_test()
        archives = [rest for found, rest in _git_subcommands(list(self.command_words)) if found == "archive"]
        for arguments in archives:
            if _ARCHIVE_LIST.intersection(arguments):
                continue
            listings = [self._tree_names(git, word) for word in arguments if git and not word.startswith("-")]
            known = [names for names in listings if names is not None]
            if not known or any(protected_name(name) for names in known for name in names):
                return True
        return False

    def _tree_names(self, git: str, revision: str) -> list[str] | None:
        """The files of a tree, or None when ``revision`` names none (it is a path, or the value of an option)."""
        done = subprocess.run(
            [git, "--no-optional-locks", "ls-tree", "-r", "-z", "--name-only", "--full-name", revision],
            cwd=self.work_dir, env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
            stdin=subprocess.DEVNULL, capture_output=True, check=False,
        )
        return [os.fsdecode(name) for name in done.stdout.split(b"\0") if name] if done.returncode == 0 else None

    def patch_filter(self) -> PatchFilter | None:
        """The second layer for this command, or None when it prints no patch (``git grep``, ``git archive``)."""
        if not self.prints_patches:
            return None
        words = self.command_words
        prefixes = _option_values(words, "--src-prefix") + _option_values(words, "--dst-prefix")
        protected_name = self._name_test()
        sided = "--no-prefix" not in words

        @functools.lru_cache(maxsize=4096)
        def protected(kind: str, rest: str) -> bool:
            return any(protected_name(name) for name in _header_paths(kind, rest, prefixes, sided=sided))

        line_prefix = _option_values(words, "--line-prefix")
        return PatchFilter(
            protected,
            graph="--graph" in words,
            loose=any(word.startswith(_LOOSE_OPTIONS) for word in words),
            line_prefix=line_prefix[0] if line_prefix else "",
        )

    def environment(self, env: dict[str, str], folder: Path, *, keep_own: bool) -> dict[str, str]:
        """Write the attributes file into ``folder`` and return the variables that make Git read it.

        ``keep_own`` is set when the command sees the person's home: their own global attributes file is
        then copied in front, because ``core.attributesFile`` replaces it.
        """
        own = _own_attributes(env, self.work_dir, self.workspace) if keep_own else b""
        folder.mkdir(mode=0o700, exist_ok=True)
        path = folder / _ATTRIBUTES_FILE
        path.write_bytes(own + self._attribute_lines())
        count = int(env.get("GIT_CONFIG_COUNT", "0"))
        return {
            f"GIT_CONFIG_KEY_{count}": "core.attributesFile",
            f"GIT_CONFIG_VALUE_{count}": str(path),
            "GIT_CONFIG_COUNT": str(count + 1),
        }

    def _attribute_lines(self) -> bytes:
        """The attributes for every secret name at any depth and for every closed or masked path."""
        try:
            paths = self._closed_paths()
        except IgnoreFileError:
            return self._attribute_line("*").encode("utf-8")
        names, suffixes, folders = secret_name_globs()
        patterns = [_caseless(name) for name in names]
        patterns += [f"{_caseless('.env.')}*", *(f"*{_caseless(suffix)}" for suffix in (".env", *suffixes))]
        patterns += [f"**/{_caseless(folder)}/**" for folder in folders]
        # An anchored pattern counts from a repository's root, or from the folder a command names by revision.
        for root in self._roots(paths).union(self.trees):
            for path in paths:
                if path == root or not path.is_relative_to(root):
                    continue
                rel = path.relative_to(root).as_posix()
                for form in {unicodedata.normalize("NFC", rel), unicodedata.normalize("NFD", rel)}:
                    pattern = _caseless(form)
                    patterns += [f"/{pattern}", f"/{pattern}/**"]
        return "".join(map(self._attribute_line, patterns)).encode("utf-8", errors="surrogateescape")

    def _attribute_line(self, pattern: str) -> str:
        """Quoted, so that spaces and a leading "#" or "!" stay part of the pattern."""
        quoted = pattern.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")
        return f'"{quoted}" -diff export-ignore {self.mark}\n'


def patch_hiding(
    command: list[str], work_dir: Path, workspace: Path, targets: tuple[list[Path], list[Path]]
) -> GitHiding | None:
    """What to hide from this command's output, or None when no Git command in it prints file contents.

    ``targets`` is the sandbox's own mask, which also holds other names of a secret file.
    """
    words = _words(command)
    subcommands = [found for found, rest in _git_subcommands(words) if _prints_contents(found, rest)]
    if not subcommands:
        return None
    return GitHiding(
        tuple(words), work_dir, workspace, targets, prints_patches=not _PATCHLESS.issuperset(subcommands),
        archives="archive" in subcommands, trees=tuple(_named_trees(words, work_dir)),
        elsewhere="submodule" in words or _holds_script(command),
    )


def _holds_script(command: list[str]) -> bool:
    """Whether a shell reads any of it: a script can change its folder before it runs Git."""
    return any(is_script(segment) for segment in split_chain(command)[0])


def _grep_position(segment: list[str]) -> int | None:
    """Where the word ``git`` stands in a command that runs ``git grep``, also behind sudo, env, timeout and the like."""
    inner = segment[1:] if segment and canonical_executable_name(segment[0]) == "sudo" else segment
    while unwrapped := unwrap_command(inner):
        inner = unwrapped
    if not inner or not _is_git(inner[0]):
        return None
    subcommands = _git_subcommands(inner)
    return len(segment) - len(inner) if subcommands and subcommands[0][0] == "grep" else None


def _has_pattern(grep: list[str]) -> bool:
    """False for a ``git grep`` with nothing to look for: it would take the added pathspec for its pattern."""
    arguments = _git_subcommands(grep)[0][1]
    return any(not argument.startswith("-") or _PATTERN_OPTION.match(argument) for argument in arguments)


def deny_unseen_git(command: list[str]) -> None:
    """Refuse a ``git grep`` that another program would start: its arguments are not Kvist's to add to."""
    for segment in split_chain(command)[0]:
        # A script is refused for a git grep by its own check (terminal_script.py).
        if canonical_executable_name(segment[0]) in _TEXT_PROGRAMS or _is_git(segment[0]) or is_script(segment):
            continue
        if _grep_position(segment) is None and any(found == "grep" for found, _rest in _git_subcommands(segment)):
            raise HardDenyError(_RUN_DIRECTLY.format("git grep"))


def deny_git_inside_git(arguments: list[str]) -> None:
    """The same for the Git commands that run one: ``submodule foreach``, ``bisect run``, ``rebase --exec``."""
    if arguments[0].casefold() not in _GIT_RUNNERS:
        return
    words = [word for argument in arguments[1:] for word in _shell_words(re.sub(r"^(?:--exec=|-x)", "", argument))]
    for found, rest in _git_subcommands(words):
        if found in _PATCHLESS:
            raise HardDenyError(_RUN_DIRECTLY.format(f"git {found}"))


def _shell_words(text: str) -> list[str]:
    """The words of a line a shell would run, those of a line quoted inside it included."""
    lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        words = list(lexer)
    except ValueError:
        return text.split()
    nested = (_shell_words(word) if word != text and _GIT_WORD.search(word) and re.search(r"\s", word) else [word]
              for word in words)
    return [word for found in nested for word in found]


def _repository_root(work_dir: Path) -> Path:
    return next((folder for folder in (work_dir, *work_dir.parents) if os.path.lexists(folder / ".git")), work_dir)


def _named_trees(words: list[str], work_dir: Path) -> set[Path]:
    """The folders of ``<revision>:<folder>`` arguments: Git counts the paths it prints and matches from there."""
    # Two of them can stand in one word, "A:folder..B:folder"; the word itself is kept for "A:../folder".
    revisions = {part for word in words if ":" in word for part in (word, *re.split(r"\.{2,3}(?!/)", word))}
    names = {revision.partition(":")[2] for revision in revisions} - {""}
    return {Path(os.path.normpath(base / name)) for name in names for base in (work_dir, _repository_root(work_dir))}


def _words(command: list[str]) -> list[str]:
    """The arguments, with a script such as the one of ``bash -c`` split into its words."""
    if _holds_script(command):
        return [word for part in commands_of(command) for word in (*part, ";")]
    words: list[str] = []
    for token in command:
        if not (_GIT_WORD.search(token) and any(char.isspace() for char in token)):
            words.append(token)
            continue
        try:
            words.extend(shlex.split(token))
        except ValueError:
            words.extend(token.split())
    return words


def _is_git(word: str) -> bool:
    return os.path.basename(word).casefold() in ("git", "git.exe")


def _git_subcommands(words: list[str]) -> list[tuple[str, list[str]]]:
    """Every ``git <subcommand>`` among the words, with its own arguments."""
    found = []
    for start, word in enumerate(words):
        if not _is_git(word):
            continue
        index = start + 1
        while index < len(words) and words[index].startswith("-"):
            index += 2 if words[index] in _GIT_OPTIONS_WITH_VALUE else 1
        if index >= len(words):
            continue
        rest = []
        for argument in words[index + 1:]:
            if argument in _OPERATORS:
                break
            rest.append(argument)
        found.append((words[index].casefold(), rest))
    return found


def _prints_contents(subcommand: str, arguments: list[str]) -> bool:
    if subcommand == "stash":
        return any(_STASH_PRINTS.fullmatch(argument) for argument in arguments)
    if subcommand == "status":
        return any(_STATUS_PRINTS.fullmatch(argument) for argument in arguments)
    return subcommand in _PRINTING


def _option_values(words: tuple[str, ...], option: str) -> list[str]:
    """The values of ``--option=value`` and ``--option value``; a bare ``--relative`` has none."""
    values = [word[len(option) + 1:] for word in words if word.startswith(f"{option}=")]
    if option != "--relative":
        values += [words[index + 1] for index, word in enumerate(words[:-1]) if word == option]
    return values


def _is_secret_name(path: Path) -> bool:
    """The names the file tools refuse: secret material and every env file."""
    return is_secret_path(path) or is_env_name(path.name) or path.name.casefold().endswith(".env")


def _unquote(text: str) -> str:
    """The path inside Git's C-style quotes, which spell non-ASCII bytes in octal."""

    def byte(match: re.Match[bytes]) -> bytes:
        code = match.group(1)
        return bytes([int(code, 8) & 0xFF]) if len(code) == 3 else _ESCAPED.get(code, code)

    return _ESCAPE.sub(byte, text.encode("utf-8")).decode("utf-8", errors="replace")


def _header_paths(kind: str, rest: str, prefixes: list[str], *, sided: bool) -> set[str]:
    """Every path the header may name: unquoted names with spaces have no certain split."""
    names = {_unquote(quoted) for quoted in _QUOTED.findall(rest)}
    bare = _QUOTED.sub("", rest).strip()
    names.add(bare)
    if kind == "git":
        for index, char in enumerate(bare):
            if char == " ":
                names.update((bare[:index], bare[index + 1:]))
        # Drop the side prefix (a/, b/, i/, w/ ...), unless --no-prefix says there is none.
        stripped = {name.split("/", 1)[1] for name in names if sided and "/" in name}
        stripped.update(name[len(prefix):] for name in names for prefix in prefixes if name.startswith(prefix))
        names |= stripped
    return {name for name in names if name and "\0" not in name}


def _caseless(name: str) -> str:
    """A glob that matches ``name`` literally, in any letter case."""
    pattern = []
    for char in name:
        if char.isascii() and char.isalpha():
            pattern.append(f"[{char.upper()}{char.lower()}]")
        else:
            pattern.append("\\" + char if char in "*?[\\" else char)
    return "".join(pattern)


def _own_attributes(env: dict[str, str], work_dir: Path, workspace: Path) -> bytes:
    """The person's global attributes file. The repository's own setting is not followed: it could name
    any file, and its lines would be copied to where the command can read them."""
    git = shutil.which("git")
    if git is None or Path(git).resolve().is_relative_to(workspace):
        return b""
    done = subprocess.run(
        [git, "config", "--global", "--includes", "--path", "--get", "core.attributesFile"],
        cwd=work_dir, env=env, stdin=subprocess.DEVNULL, capture_output=True, check=False,
    )
    configured = os.fsdecode(done.stdout.strip())
    config_home = env.get("XDG_CONFIG_HOME") or os.path.join(env.get("HOME", ""), ".config")
    path = Path(configured or os.path.join(config_home, "git", "attributes"))
    try:
        if not path.is_file():
            return b""
        with path.open("rb") as handle:
            return handle.read(_OWN_ATTRIBUTES_LIMIT) + b"\n"
    except OSError:
        return b""  # Git could not read it either.
