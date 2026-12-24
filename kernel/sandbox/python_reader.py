# -*- coding: utf-8 -*-
"""What a Python program does to files and programs, read from its text without running it.

One harmless-looking line can import a module written a minute ago and call a function that wipes the project. So the
reader follows every import that leads to a file it can open, and judges a function when something that runs names it.

A name counts where it is mentioned, not only where it is called: ``f = os.remove`` is the same as the call. What the
text does not say (``exec`` of a computed string, ``getattr`` with a computed name) is reported as hidden, never passed
over. This is advice for the question, not a boundary: installed packages are not read, the sandbox confines them.
"""
from __future__ import annotations

import ast
import base64
import builtins
import csv
import functools
import hashlib
import os
import re
import stat
import tokenize
import warnings
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from kernel.sandbox.script_reader import COMPUTED

DELETES = "deletes"
MOVES = "moves"
STARTS = "starts"
HIDDEN = "hidden"
WRITES = "writes"
# How a hidden finding begins when any new file may be what the program loads.
UNNAMED_CODE = (
    "an import", "sys.path", "exec", "eval", "compile", "runpy", "importlib", "sys.meta_path", "sys.path_hooks",
    "it imports from",
)

# How many files are read in full, and how many are only looked through for their imports.
MAX_FILES = 100
_MAX_LINKED = 2000
_MAX_NESTED_CODE = 3

_DELETING = frozenset({
    "os.remove", "os.unlink", "os.rmdir", "os.removedirs", "os.truncate", "os.ftruncate", "shutil.rmtree",
    "send2trash.send2trash", "distutils.dir_util.remove_tree",
})
_MOVING = frozenset({
    "os.rename", "os.renames", "os.replace", "shutil.move", "pathlib.Path.rename", "pathlib.Path.replace",
    "distutils.file_util.move_file",
})
_STARTING = frozenset({
    *(f"subprocess.{name}" for name in ("run", "call", "check_call", "check_output", "Popen", "getoutput", "getstatusoutput")),
    "os.system", "os.popen", "os.startfile", "os.posix_spawn", "os.posix_spawnp", "os.kill", "os.killpg", "pty.spawn",
    *(f"os.{kind}{ending}" for kind in ("exec", "spawn") for ending in ("l", "le", "lp", "lpe", "v", "ve", "vp", "vpe")),
    "asyncio.create_subprocess_exec", "asyncio.create_subprocess_shell",
    # asyncio.subprocess, by the name _own_name gives it.
    "subprocess.create_subprocess_exec", "subprocess.create_subprocess_shell",
    "pydoc.pipepager", "pydoc.tempfilepager", "platform.popen", "webbrowser.GenericBrowser",
    "webbrowser.BackgroundBrowser", "webbrowser.get", "distutils.spawn.spawn", "subprocess.fork_exec",
    "subprocess._execute_child", "pip.main", "ensurepip.bootstrap", "setuptools.setup",
})
_SHELL_TEXT = frozenset({
    "os.system", "os.popen", "subprocess.getoutput", "subprocess.getstatusoutput", "asyncio.create_subprocess_shell",
    "subprocess.create_subprocess_shell",
})
_STARTING_MODULES = frozenset({"pexpect", "sh", "plumbum", "invoke", "fabric"})
_RUNS_TEXT = frozenset({"builtins.exec", "builtins.eval", "builtins.compile"})
# These take a function or the text of code.
_MAY_RUN_TEXT = frozenset({
    "timeit.timeit", "timeit.repeat", "timeit.Timer", "cProfile.run", "cProfile.runctx", "profile.run", "profile.runctx",
    })
_HIDING = frozenset({
    "runpy.run_path", "runpy.run_module", "types.FunctionType", "types.CodeType", "marshal.load", "marshal.loads",
    "pickle.load", "pickle.loads", "pickle.Unpickler", "dill.load", "dill.loads", "cloudpickle.load",
    "cloudpickle.loads", "joblib.load", "shelve.open", "yaml.unsafe_load", "sys.meta_path", "sys.path_hooks",
    "gc.get_objects", "importlib.util.spec_from_file_location", "importlib.util.module_from_spec",
    "importlib.util.spec_from_loader", "code.interact", "builtins.globals", "builtins.locals", "sys.modules",
    "operator.attrgetter", "operator.methodcaller", "sys.path.extend", "pkgutil.resolve_name",
    "cProfile.Profile", "profile.Profile", "trace.Trace", "doctest.testfile", "timeit.main", "logging.config.dictConfig", "logging.config.fileConfig",
})
_HIDING_MODULES = frozenset({"ctypes", "_ctypes", "cffi", "imp", "zipimport", "codeop", "code", "bdb", "pdb"})
_HIDING_PREFIXES = ("importlib.machinery.", "importlib._", "sys.modules.")
_HIDING_ATTRIBUTES = frozenset({
    "__subclasses__", "__globals__", "__builtins__", "__getattribute__", "__code__", "__loader__", "f_globals", "f_locals",
    "f_builtins", "exec_module", "load_module",
})
_DELETING_ATTRIBUTES = frozenset({"unlink", "rmtree", "rmdir", "removedirs", "truncate", "_rmtree"})
_STARTING_ATTRIBUTES = frozenset({"subprocess_exec", "subprocess_shell"})
# With one argument these are pathlib's; str.replace takes two and pandas' rename takes keywords.
_MOVING_ATTRIBUTES = frozenset({"rename", "replace"})
_WRITING_ATTRIBUTES = frozenset({"write_text", "write_bytes"})
_UNPACKING_ATTRIBUTES = frozenset({"extractall", "extract"})
_OPENING = frozenset({
    "builtins.open", "io.open", "io.FileIO", "codecs.open", "gzip.open", "bz2.open", "lzma.open", "zipfile.ZipFile",
    "tarfile.open", "tarfile.TarFile", "gzip.GzipFile", "logging.FileHandler", "wave.open",
})
# Written whatever the arguments say, as far as this reader goes into them.
_WRITING = frozenset({
    "shutil.unpack_archive", "shutil.make_archive", "venv.EnvBuilder", "zipapp.create_archive", "os.pwrite", "urllib.request.urlretrieve", "venv.create", "argparse.FileType",
    "dbm.dumb.open", "dbm.gnu.open", "dbm.ndbm.open", "dbm.sqlite3.open", "fileinput.input", "fileinput.FileInput", "dbm.open", "pathlib.Path.open",
    "pathlib.Path.write_text", "pathlib.Path.write_bytes",
})
_HARMLESS_FLAGS = frozenset({"O_RDONLY", "O_DIRECTORY", "O_CLOEXEC", "O_NOFOLLOW", "O_NONBLOCK", "O_PATH", "O_NOCTTY"})
_COPYING = frozenset({"shutil.copy", "shutil.copy2", "shutil.copyfile", "shutil.copytree"})
# Handed on as a value, such a module can lose files where its name no longer stands.
_POWERFUL_MODULES = frozenset({"os", "shutil", "subprocess", "builtins", "importlib", "pty", "runpy"})
_SAME_MODULE = {"posix": "os", "nt": "os", "_io": "io", "_posixsubprocess": "subprocess", "_pickle": "pickle"}
_PLAIN_DECORATORS = frozenset({
    "property", "staticmethod", "classmethod", "dataclass", "override", "overload", "abstractmethod", "cached_property",
    "lru_cache", "cache", "wraps", "contextmanager", "final", "setter", "getter", "deleter",
})
_IMPORTING = frozenset({"builtins.__import__", "importlib.import_module"})
_MODE = re.compile(r"[rwaxbtU+]+")
_BUILTINS = frozenset(dir(builtins))
# Every repeat is bounded: a file made to be slow must not hold up the question.
_IMPORT_LINE = re.compile(
    r"^[ \t]{0,200}(?:from[ \t]{1,50}([\w.]{1,300})[ \t]{1,50}import[ \t]{0,50}(\([^()]{0,20000}|[^\n#;(]{1,20000})"
    r"|import[ \t]{1,50}([^\n#;]{1,20000}))|;[ \t]{0,50}import[ \t]{1,50}([^\n#;]{1,20000})"
    r"|;[ \t]{0,50}from[ \t]{1,50}([\w.]{1,300})[ \t]{1,50}import[ \t]{1,50}([^\n#;]{1,20000})"
    r"|(?:import_module|__import__)\([ \t]{0,50}['\"]([\w.]{1,300})['\"]",
    re.MULTILINE,
)

_NATIVE_ENDINGS = (".so", ".pyd")
_BINARY_ENDINGS = (".pyc", *_NATIVE_ENDINGS)
_MAX_FILE_BYTES = 512 * 1024
_MAX_TEXT = 20_000
_MAX_ROOTS = 50
_MAX_NAME_STEPS = 6
# Installed software: the sandbox confines it, and nobody can judge all of it before each run.
_PACKAGE_FOLDERS = frozenset({"site-packages", "dist-packages"})
_MAX_PACKAGE_DEPTH = 12
_SYSTEM = ("/usr/", "/lib/", "/lib64/", "/opt/")


class CodeFiles:
    """The files a program may import: those on disk, and those the same command line writes first."""

    def __init__(self, started: float, written: Mapping[Path, tuple[str, ...] | None] | None = None) -> None:
        self._started = started
        self._written = dict(written or {})
        self._names: dict[Path, frozenset[str]] = {}
        self._texts: dict[Path, tuple[str, ...] | None] = {}
        self._fresh: dict[Path, bool] = {}
        # For each __pycache__, its files by the module they were compiled from.
        self._compiled: dict[Path, dict[str, list[str]]] = {}
        # For each folder, the files its installed packages list, with the hash each had when it was installed.
        self._listed: dict[Path, dict[str, str]] = {}
        # Packages installed in this session that a program uses: nobody here has read them.
        self.new_packages: set[str] = set()

    def names(self, folder: Path) -> frozenset[str]:
        if folder not in self._names:
            self._names[folder] = frozenset(self._list(folder))
        return self._names[folder]

    def _list(self, folder: Path) -> Iterator[str]:
        if f"{folder}/".startswith(_SYSTEM) or "node_modules" in folder.parts:
            return
        for path in self._written:
            if path.is_relative_to(folder) and path != folder:
                yield path.relative_to(folder).parts[0]
        try:
            yield from os.listdir(folder)
        except (OSError, ValueError):
            return  # no such folder, or no name for one: nothing is imported from it

    def is_installed(self, path: Path) -> bool:
        """A file of an installed package, as it was installed: ``pip install --target lib`` puts them in any folder.

        The folder's name proves nothing, so a new file has to be in a package's own list with the same content.
        """
        if path in self._written or self.has_planted_bytecode(path):
            return False
        if _PACKAGE_FOLDERS.intersection(path.parts) and not self.is_changed(path):
            return True
        for folder in list(path.parents)[:_MAX_PACKAGE_DEPTH]:
            listed = self._packages(folder).get(path.relative_to(folder).as_posix())
            if listed is None:
                continue
            try:
                digest = base64.urlsafe_b64encode(hashlib.sha256(path.read_bytes()).digest()).rstrip(b"=").decode()
            except OSError:
                return False
            if digest == listed and self.is_changed(path):
                self.new_packages.add(f"{folder.name}/{path.relative_to(folder).parts[0]}")
            return digest == listed
        return False

    def _packages(self, folder: Path) -> dict[str, str]:
        if folder not in self._listed:
            self._listed[folder] = found = {}
            for name in self.names(folder):
                if not name.endswith(".dist-info"):
                    continue
                try:
                    with open(folder / name / "RECORD", encoding="utf-8", newline="") as file:
                        rows = [row for row in csv.reader(file) if len(row) > 1 and row[1].startswith("sha256=")]
                except (OSError, ValueError, csv.Error):
                    continue
                found.update({row[0]: row[1].removeprefix("sha256=") for row in rows})
        return self._listed[folder]

    def texts(self, path: Path) -> tuple[str, ...] | None:
        """Every text the file may hold when it is read; None when that cannot be told."""
        if path in self._written:
            return self._written[path]
        if path not in self._texts:
            self._texts[path] = self._read(path)
        return self._texts[path]

    def _read(self, path: Path) -> tuple[str, ...] | None:
        if path.suffix in _BINARY_ENDINGS:
            return None
        try:
            if not stat.S_ISREG(path.stat().st_mode):
                return None  # opening a pipe would wait for ever
            with tokenize.open(path) as file:
                text = file.read(_MAX_FILE_BYTES + 1)
        except FileNotFoundError:
            return ()  # nothing there to run
        except (OSError, SyntaxError, ValueError):
            return None
        return (text,) if len(text) <= _MAX_FILE_BYTES else None

    def is_fresh(self, path: Path) -> bool:
        """Written by this very line or changed since the session began."""
        if path in self._written:
            return True
        if path not in self._fresh:
            self._fresh[path] = self.is_changed(path) or self.has_planted_bytecode(path)
        return self._fresh[path]

    def is_changed(self, path: Path) -> bool:
        if path in self._written:
            return True
        try:
            return max(path.stat().st_ctime, path.lstat().st_ctime) >= self._started
        except (OSError, ValueError):
            return True

    def has_planted_bytecode(self, path: Path) -> bool:
        """Compiled code of this session that Python runs without comparing it with the text it stands for."""
        folder = path.parent / "__pycache__"
        if folder not in self._compiled:
            by_source: dict[str, list[str]] = {}
            for name in self.names(folder):
                if name.endswith(".pyc"):
                    by_source.setdefault(name.partition(".")[0], []).append(name)
            self._compiled[folder] = by_source
        for name in self._compiled[folder].get(path.stem, ()):
            if not self.is_changed(folder / name):
                continue
            try:
                with open(folder / name, "rb") as file:
                    flags = int.from_bytes(file.read(8)[4:], "little")
            except OSError:
                return True
            if flags & 1 and not flags & 2:
                return True
        return False


@dataclass(frozen=True, slots=True)
class Finding:
    kind: str
    # The name in the code, a command, or a path; "" for a path known only at run time.
    what: str
    line: int


@dataclass(slots=True)
class _Unit:
    """Code that runs together: a function's body, or what a module does when it is imported."""

    findings: list[Finding] = field(default_factory=list)
    # Names it mentions, each with the module it was imported from ("" when it was not).
    names: set[tuple[str, str]] = field(default_factory=set)


@dataclass(slots=True)
class _Module:
    top: _Unit = field(default_factory=_Unit)
    # What stands under ``if __name__ == "__main__"``: an imported module does not run it.
    main: _Unit = field(default_factory=_Unit)
    units: dict[str, list[_Unit]] = field(default_factory=dict)
    # (dots, module, names) of each import.
    imports: list[tuple[int, str, tuple[str, ...]]] = field(default_factory=list)
    folders: list[str] = field(default_factory=list)
    # What its names stand for, so that ``lib.tidy`` is known for the ``os.remove`` that lib imported under that name.
    exports: dict[str, str] = field(default_factory=dict)
    stars: list[str] = field(default_factory=list)
    # It leaves the folder relative paths count from.
    moves_away: bool = False
    # Modules it assigns into: their constants no longer hold what their text says.
    rebinds: set[str] = field(default_factory=set)

    def unit(self, name: str) -> _Unit:
        made = _Unit()
        self.units.setdefault(name, []).append(made)
        return made


@dataclass(frozen=True, slots=True)
class Told:
    """One finding of a program and where it stands. ``fresh``: code of this session does it, or calls the function that does."""

    finding: Finding
    path: Path | None
    fresh: bool


@dataclass(slots=True)
class PythonReport:
    told: list[Told] = field(default_factory=list)
    files: list[Path] = field(default_factory=list)
    # The files of this session, with their text; every text one may hold, when there are several.
    texts: dict[Path, str] = field(default_factory=dict)
    # New files an older program names in its text and may start.
    named: list[Path] = field(default_factory=list)
    new_packages: list[str] = field(default_factory=list)
    # Fresh files are always read; True when some older ones were left out.
    partly: bool = False


@dataclass(frozen=True, slots=True)
class Entry:
    """Where a program starts: a file, or code given in the command line (``path`` is None)."""

    path: Path | None
    text: str | None = None


def read_python(
    entries: Iterable[Entry], roots: Iterable[Path], files: CodeFiles, *, everything_runs: bool = False,
    folder: Path | None = None,
) -> PythonReport:
    """Follow ``entries`` through the modules found in ``roots``.

    ``everything_runs``: a test runner calls functions nobody names, so every function of an entry counts as called.
    ``folder`` is where the program is started: a relative import folder counts from there.
    """
    return _Program(list(entries), [*roots], files, everything_runs, folder).report()


def linked_files(entries: Iterable[Entry], roots: Iterable[Path], files: CodeFiles) -> list[Path]:
    """The files a program may import, by a quick look at import lines: enough to know what it depends on."""
    searched = list(roots)
    found: dict[Path, None] = {}
    pending: list[tuple[Path | None, str]] = []
    for entry in entries:
        if entry.path is not None:
            found[entry.path] = None
        pending += [(entry.path, text) for text in _texts_of(entry, files)]
    while pending and len(found) < _MAX_LINKED:
        path, text = pending.pop()
        for dots, module, names in _import_lines(text):
            for file in _files_of(dots, module, names, path, searched, files):
                if file not in found:
                    found[file] = None
                    pending += [(file, inner) for inner in files.texts(file) or ()]
    return list(found)


def module_files(module: str, roots: list[Path], files: CodeFiles) -> list[Path]:
    """The files ``python -m module`` runs; none for a module that is no file of the project."""
    return _files_of(0, module, ("__main__",), None, roots, files)


def _texts_of(entry: Entry, files: CodeFiles) -> tuple[str, ...]:
    if entry.path is None:
        return (entry.text or "",)
    return files.texts(entry.path) or ()


def _import_lines(text: str) -> Iterator[tuple[int, str, tuple[str, ...]]]:
    for match in _IMPORT_LINE.finditer(text):
        source, names, plain, after, late, late_names, called = match.groups()
        source, names = source if source is not None else late, names or late_names
        if source is not None:
            bare = source.lstrip(".")
            listed = re.sub(r"#[^\n]*", "", names or "").strip("() \n")
            yield len(source) - len(bare), bare, tuple(re.findall(r"(?:^|,)\s*(\w+)", listed))
        elif called:
            yield 0, called, ()
        else:
            for name in re.findall(r"(?:^|,)\s*([\w.]+)", plain or after or ""):
                yield 0, name, ()


def _files_of(
    dots: int, module: str, names: tuple[str, ...], importer: Path | None, roots: list[Path], files: CodeFiles,
) -> list[Path]:
    """The files an import runs: the packages on the way, the module, and submodules among ``names``."""
    if dots and importer is None:
        return []
    places = [importer.parents[min(dots, len(importer.parents)) - 1]] if dots and importer is not None else roots
    parts = [part for part in module.split(".") if part]
    found = next((found for place in places if (found := _walk_package(place, parts, names, files))), [])
    return [file for file in found if not files.is_installed(file)]


def _walk_package(place: Path, parts: list[str], names: tuple[str, ...], files: CodeFiles) -> list[Path]:
    found: list[Path] = []
    folder = place
    for part in parts:
        if not any(name == part or name.startswith(f"{part}.") for name in files.names(folder)):
            return found
        folder = folder / part
        file = _module_file(folder, files)
        found += [file] if file is not None else []
    if not parts and (start := _file_for("__init__", folder, files)) is not None:
        found.append(start)
    submodules = (_module_file(folder / name, files) for name in names if name != "*")
    return found + [file for file in submodules if file is not None]


def _module_file(base: Path, files: CodeFiles) -> Path | None:
    package = _file_for("__init__", base, files) if base.name in files.names(base.parent) else None
    return package or _file_for(base.name, base.parent, files)


def _file_for(name: str, folder: Path, files: CodeFiles) -> Path | None:
    """The file Python takes for a module, in its own order: native code, text, compiled code."""
    beside = files.names(folder)
    native = next((found for found in sorted(beside) if found.startswith(f"{name}.") and found.endswith(_NATIVE_ENDINGS)), None)
    chosen = native or next((found for found in (f"{name}.py", f"{name}.pyc") if found in beside), None)
    return None if chosen is None else folder / chosen


class _Program:
    def __init__(
        self, entries: list[Entry], roots: list[Path], files: CodeFiles, everything_runs: bool, folder: Path | None,
    ) -> None:
        self._entries = entries
        self._roots = roots
        self._starting_roots = tuple(dict.fromkeys([*roots, *([folder] if folder is not None else [])]))
        self._files = files
        self._everything_runs = everything_runs
        # Several modules for one path: a file may hold one of several texts.
        self._modules: list[tuple[Path | None, _Module, bool]] = []
        self._starts: list[tuple[_Unit, bool, Path | None]] = []
        # Files a fresh one imports: what they do on import was picked by the new code.
        self._picked: set[Path] = set()
        self._local: dict[str, bool] = {}
        # "*" holds every module: what a star import brings has no module in its name.
        self._by_module_name: dict[str, list[_Module]] = {}
        self._report = PythonReport()

    def report(self) -> PythonReport:
        seen = {entry.path for entry in self._entries if entry.path is not None}
        fresh: list[Path] = []
        older: list[Path] = []

        def follow(found: Iterable[Path]) -> None:
            for file in found:
                if file not in seen:
                    seen.add(file)
                    (fresh if self._files.is_fresh(file) else older).append(file)

        for entry in self._entries:
            follow(self._take(entry, is_entry=True))
        # Fresh files first, so the limit never leaves one out for the sake of an older one.
        while fresh or older:
            if not fresh and len(self._modules) >= MAX_FILES:
                self._report.partly = True
                break
            follow(self._take(Entry((fresh or older).pop(0)), is_entry=False))
        self._report.files = sorted(seen)
        self._report.new_packages = sorted(self._files.new_packages)
        self._reach()
        return self._report

    def _take(self, entry: Entry, *, is_entry: bool) -> list[Path]:
        """Read one file; the files its imports lead to."""
        path = entry.path
        is_fresh = path is None or self._files.is_fresh(path)
        if path is not None and self._files.texts(path) is None:
            self._report.told.append(Told(Finding(HIDDEN, "cannot be read as text", 0), path, is_fresh))
            return []
        if path is not None and self._files.has_planted_bytecode(path):
            self._report.told.append(Told(Finding(HIDDEN, "compiled code beside it runs in its place", 0), path, True))
        if path is not None and is_fresh and _texts_of(entry, self._files):
            self._report.texts[path] = "\n\n# --- or ---\n\n".join(_texts_of(entry, self._files))
        found: list[Path] = []
        for text in _texts_of(entry, self._files):
            module = _read_module(text, str(path) if path else "")
            self._modules.append((path, module, is_fresh))
            self._starts.append((module.top, is_fresh, path))
            if is_entry:
                self._starts.append((module.main, is_fresh, path))
            if is_entry and self._everything_runs:
                self._starts += [(unit, is_fresh, path) for units in module.units.values() for unit in units]
            self._add_roots(module, path, is_fresh)
            for dots, name, names in module.imports:
                found += _files_of(dots, name, names, path, self._roots, self._files)
        if is_fresh:
            self._picked.update(found)
        return found

    def _add_roots(self, module: _Module, path: Path | None, is_fresh: bool) -> None:
        """A folder of its own import path; a relative one counts from where the program starts, known or not."""
        for folder in module.folders:
            for start in self._starting_roots if not os.path.isabs(folder) else (Path("/"),):
                root = Path(os.path.normpath(start / folder))
                if root in self._roots:
                    continue
                if len(self._roots) >= _MAX_ROOTS or "\0" in folder or root.is_file():
                    what = f"it imports from {folder}, which is not read"
                    self._report.told.append(Told(Finding(HIDDEN, what, 0), path, is_fresh))
                    return
                self._roots.insert(0, root)
                self._local.clear()

    def _reach(self) -> None:
        """Every unit something that runs leads to.

        ``fresh`` goes one file further than the fresh code itself: what the person's own program does deep inside
        is how it works, while the function called by name was picked by the new code.
        """
        by_name: dict[str, list[tuple[_Unit, bool, Path | None]]] = {}
        for path, module, fresh in self._modules:
            called = "" if path is None else path.parent.name if path.stem == "__init__" else path.stem
            for key in (called, "*"):
                self._by_module_name.setdefault(key, []).append(module)
            for name, units in module.units.items():
                by_name.setdefault(name, []).extend((unit, fresh, path) for unit in units)
        # How the person's own module sets itself up on import is its affair, however hard it is to read.
        setups = {id(module.top) for _path, module, fresh in self._modules if not fresh}
        reached: dict[int, bool] = {}
        new = {path for path, _module, fresh in self._modules if fresh}
        pending = [(unit, fresh or path in self._picked, path) for unit, fresh, path in self._starts]
        followed: set[tuple[str, str, bool, Path | None]] = set()
        while pending:
            unit, fresh, path = pending.pop()
            before = reached.get(id(unit))
            if before is not None and (before or not fresh):
                continue
            reached[id(unit)] = fresh
            self._report.told += [
                Told(finding, path, fresh and not (finding.kind == HIDDEN and id(unit) in setups)) for finding in unit.findings
            ]
            for source, name in unit.names:
                if source and not self._is_local(source) or (source, name, fresh, path) in followed:
                    continue
                followed.add((source, name, fresh, path))
                names = {name}
                for meant in self._meant_by(f"{source}.{name}") if source else ():
                    names.add(meant.rpartition(".")[2])
                    judged = _judged(meant)
                    if judged is not None:
                        self._report.told.append(Told(Finding(judged[0], f"{name} = {judged[1] or meant}", 0), path, fresh))
                pending += [
                    (found, own or path in new or fresh and place == path, place)
                    for called in names for found, own, place in by_name.get(called, ())
                ]
        self._forget_moved_paths()
        self._report.told = _without_repeats(self._report.told)

    def _meant_by(self, dotted: str) -> list[str]:
        """What ``lib.tidy`` is when lib only imported it, or gave another name to it."""
        found: list[str] = []
        pending = [dotted]
        while pending and len(found) < _MAX_NAME_STEPS * 10:
            parts = [part for part in pending.pop().split(".") if part]
            for place in range(1, len(parts)):
                for module in self._by_module_name.get(parts[place - 1], ()):
                    rest = parts[place + 1:]
                    target = module.exports.get(parts[place])
                    targets = [".".join([target, *rest])] if target else [".".join([star, *parts[place:]]) for star in module.stars]
                    fresh = [_own_name(name) for name in targets if _own_name(name) not in found and name != dotted]
                    found += fresh
                    pending += fresh
        return found

    def _forget_moved_paths(self) -> None:
        """A path is where its text says only while nothing changes the folder or the constant it was read from."""
        moved = any(module.moves_away for _path, module, _fresh in self._modules)
        rebound = any(self._is_local(name) for _path, module, _fresh in self._modules for name in module.rebinds)
        if not moved and not rebound:
            return
        self._report.told = [
            replace(told, finding=replace(told.finding, what=""))
            if told.finding.kind == WRITES and (rebound or not os.path.isabs(told.finding.what)) else told
            for told in self._report.told
        ]

    def _is_local(self, module: str) -> bool:
        top = module.partition(".")[0]
        if top == "*":
            return True
        if top not in self._local:
            self._local[top] = not top or any(
                name == top or name.startswith(f"{top}.") for root in self._roots for name in self._files.names(root)
            )
        return self._local[top]


def _without_repeats(told: list[Told]) -> list[Told]:
    """A finding reached both ways is told once, as the fresh one."""
    best: dict[tuple[Finding, Path | None], Told] = {}
    for item in told:
        key = (item.finding, item.path)
        if key not in best or item.fresh:
            best[key] = item
    return list(best.values())


def _own_name(name: str) -> str:
    """``shutil.os.remove`` and ``tempfile._os.remove`` are ``os.remove``: a module reached through another is itself."""
    top, dot, rest = name.partition(".")
    parts = f"{_SAME_MODULE.get(top, top)}{dot}{rest}".split(".")
    for place in range(len(parts) - 1, 0, -1):
        if parts[place].lstrip("_") in _POWERFUL_MODULES:
            return ".".join([parts[place].lstrip("_"), *parts[place + 1:]])
    return ".".join(parts)


def _judged(name: str) -> tuple[str, str] | None:
    """(kind, what) of a full name whose mention alone says something."""
    parts = name.split(".")
    if name in _DELETING:
        return DELETES, name
    if name in _MOVING:
        return MOVES, name
    if name in _STARTING:
        return STARTS, ""
    if name in _HIDING | _RUNS_TEXT or name.startswith(_HIDING_PREFIXES) or parts[-1] in _HIDING_ATTRIBUTES:
        return HIDDEN, name.removeprefix("builtins.")
    if parts[0] in _HIDING_MODULES:
        return HIDDEN, f"{parts[0]} can call anything"
    if name in _POWERFUL_MODULES:
        return HIDDEN, f"the module {name} handed on as a value"
    if parts[0] in _POWERFUL_MODULES and "__dict__" in parts:
        return HIDDEN, name
    if name in _OPENING | _COPYING | _WRITING or parts[-1] in _WRITING_ATTRIBUTES:
        return WRITES, ""
    return (DELETES, name) if parts[-1] in _DELETING_ATTRIBUTES else None


@functools.lru_cache(maxsize=2048)
def _read_module(text: str, path: str) -> _Module:
    """The result is shared: read only."""
    module = _Module()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # remarks about the person's code belong to its own run
            tree = ast.parse(text)
        _Reader(module, tree, path, 0).read(tree)
    except SyntaxError:
        # Python will not run it either, but the one that runs may be newer than the one that reads.
        module.top.findings.append(Finding(HIDDEN, "code that cannot be read", 0))
    except (RecursionError, ValueError, MemoryError):
        module.top.findings.append(Finding(HIDDEN, "code too tangled to read", 0))
    return module


class _Reader:
    """Sorts one file's code into units and notes what each does."""

    def __init__(self, module: _Module, tree: ast.AST, path: str, depth: int) -> None:
        self._module = module
        self._path = path
        self._depth = depth
        self._aliases: dict[str, str] = {}
        self._values: dict[str, ast.expr | None] = {}
        # A name several imports give: which one stands at a use depends on the place, so each is judged.
        self._other_aliases: dict[str, set[str]] = {}
        self._stars: list[str] = []
        self._folding: set[str] = set()
        self._known_texts: dict[str, str | None] = {}
        self._collect(tree)

    def _alias(self, name: str, target: str) -> None:
        before = self._aliases.get(name, target)
        if before != target:
            self._other_aliases.setdefault(name, set()).add(before)
        self._aliases[name] = target

    def _collect(self, tree: ast.AST) -> None:
        """Names given by imports, and those assigned exactly once: what such a name holds is known."""
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for item in node.names:
                    top = item.name.partition(".")[0]
                    self._alias(item.asname or top, item.name if item.asname else top)
            elif isinstance(node, ast.ImportFrom):
                source = "." * node.level + (node.module or "")
                for item in node.names:
                    if item.name == "*":
                        self._stars.append(source)
                    else:
                        self._alias(item.asname or item.name, f"{source}.{item.name}" if node.module else f"{source}{item.name}")
            elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                name = node.targets[0].id
                self._values[name] = None if name in self._values else node.value
            elif isinstance(node, ast.NamedExpr):
                self._values[node.target.id] = None if node.target.id in self._values else node.value
            elif isinstance(node, ast.arg):
                self._values[node.arg] = None
        assigned = [node.targets[0] for node in ast.walk(tree) if isinstance(node, ast.Assign) and len(node.targets) == 1]
        simple = {id(target) for target in assigned} | {
            id(node.target) for node in ast.walk(tree) if isinstance(node, ast.NamedExpr)
        }
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load) and id(node) not in simple:
                self._values[node.id] = None

    # -- units ------------------------------------------------------------------------------------------

    def read(self, tree: ast.Module) -> None:
        self._body(tree.body, self._module.top)
        self._module.stars = list(self._stars)
        self._module.exports = dict(self._aliases)
        for name, value in self._values.items():
            meant = self._dotted(value) if value is not None else None
            if meant is not None:
                self._module.exports[name] = meant
        # ``from package import *`` imports the submodules its __all__ names.
        listed = self._values.get("__all__")
        if isinstance(listed, (ast.List, ast.Tuple)):
            names = tuple(text for item in listed.elts if (text := self._text(item)) is not None)
            self._module.imports.append((1, "", names))

    def _body(self, body: Iterable[ast.stmt], unit: _Unit) -> None:
        for statement in body:
            self._visit(statement, unit)

    def _visit(self, node: ast.AST, unit: _Unit) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            self._function(node, unit, None)
        elif isinstance(node, ast.ClassDef):
            self._class(node, unit)
        elif isinstance(node, ast.If) and unit is self._module.top and _is_main_guard(node.test):
            self._body(node.body, self._module.main)
            self._body(node.orelse, unit)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            self._import(node, unit)
        elif isinstance(node, ast.Assign) and self._is_plain_alias(node):
            return
        elif isinstance(node, ast.expr):
            self._expression(node, unit)
        else:
            if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
                self._note_rebound(node.targets if isinstance(node, ast.Assign) else [node.target])
            for child in ast.iter_child_nodes(node):
                self._visit(child, unit)

    def _note_rebound(self, targets: list[ast.expr]) -> None:
        for target in targets:
            owner = self._dotted(target.value) if isinstance(target, ast.Attribute) else None
            if owner is not None:
                self._module.rebinds.add(owner.lstrip("."))

    def _function(self, node: ast.FunctionDef | ast.AsyncFunctionDef, outer: _Unit, owner: _Unit | None) -> None:
        for part in (*node.decorator_list, node.args, *([node.returns] if node.returns else [])):
            self._visit(part, outer)
        own = owner if owner is not None else self._module.unit(node.name)
        self._body(node.body, own)
        # A decorator may keep the function and call it later (atexit.register), and nobody names it then.
        called_unseen = any(_last_name(item) not in _PLAIN_DECORATORS for item in node.decorator_list)
        if called_unseen or owner is None and _is_dunder(node.name):
            outer.names.add(("", node.name))

    def _class(self, node: ast.ClassDef, outer: _Unit) -> None:
        for part in (*node.decorator_list, *node.bases, *node.keywords):
            self._visit(part, outer)
        own = self._module.unit(node.name)
        for base in node.bases:
            self._visit(base, own)
        # A class of somebody else's calls the methods itself: Thread.run, NodeVisitor.visit, do_GET.
        inherits = any(not (isinstance(base, ast.Name) and base.id == "object") for base in (*node.bases, *node.keywords))
        for statement in node.body:
            if not isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self._visit(statement, outer)
                continue
            self._function(statement, outer, own if _is_dunder(statement.name) else None)
            if inherits:
                own.names.add(("", statement.name))

    def _import(self, node: ast.Import | ast.ImportFrom, unit: _Unit) -> None:
        if isinstance(node, ast.ImportFrom):
            names = tuple(item.name for item in node.names)
            self._module.imports.append((node.level, node.module or "", names))
            sources = [] if node.level else [node.module or ""]
        else:
            sources = [item.name for item in node.names]
            self._module.imports += [(0, name, ()) for name in sources]
        for source in sources:
            top = source.partition(".")[0]
            if top in _HIDING_MODULES:
                self._tell(unit, HIDDEN, f"{top} can call anything", node)
            elif top in _STARTING_MODULES:
                self._tell(unit, STARTS, top, node)

    def _is_plain_alias(self, node: ast.Assign) -> bool:
        """``o = os`` once: ``o`` is read as ``os`` wherever it stands."""
        target = node.targets[0]
        return (
            len(node.targets) == 1 and isinstance(target, ast.Name) and self._values.get(target.id) is node.value
            and self._dotted(node.value) in _POWERFUL_MODULES
        )

    # -- expressions ------------------------------------------------------------------------------------

    def _expression(self, node: ast.expr, unit: _Unit) -> None:
        if isinstance(node, ast.Call):
            self._call(node, unit)
            return
        if isinstance(node, (ast.Name, ast.Attribute, ast.Subscript)):
            self._mention(node, unit)
            return
        for child in ast.iter_child_nodes(node):
            self._visit(child, unit)

    def _call(self, node: ast.Call, unit: _Unit) -> None:
        name = self._dotted(node.func)
        self._judge_alternatives(node.func, unit)
        handled = self._known_call(name, node, unit)
        if not handled:
            looked_up = self._dotted(node)
            if looked_up is not None:
                self._note_imports(node)
                self._judge(looked_up, node, unit)
                return
            self._mention(node.func, unit, node)
        for part in (*node.args, *node.keywords):
            self._visit(part, unit)

    def _known_call(self, name: str | None, node: ast.Call, unit: _Unit) -> bool:
        """Calls whose arguments decide what they do; True when nothing is left to say about the function's name."""
        if name in _RUNS_TEXT:
            self._run_text(node.args[0] if node.args else None, node, unit)
        elif name in _MAY_RUN_TEXT:
            given = [*node.args[:2], *(item.value for item in node.keywords if item.arg in ("stmt", "setup"))]
            texts = [text for code in given if (text := self._text(code)) is not None]
            if texts:
                # The setup and the code share their names, whichever comes first.
                self._run_text(ast.Constant("\n".join(texts)), node, unit)
        elif name in _STARTING:
            self._start(name, node, unit)
        elif name in _IMPORTING:
            module = self._text(node.args[0]) if node.args else None
            if module is None:
                self._tell(unit, HIDDEN, "an import whose name is computed", node)
            else:
                self._note_imports(node)
                # A module that can lose files goes somewhere as a value: judged as a mention.
                return _judged(self._dotted(node) or "") is None
        elif name in ("builtins.getattr", "builtins.setattr", "builtins.delattr") and len(node.args) > 1:
            attribute = self._text(node.args[1])
            if name != "builtins.getattr" and (owner := self._dotted(node.args[0])) is not None:
                self._module.rebinds.add(owner.lstrip("."))
            if attribute is None and name == "builtins.getattr":
                self._tell(unit, HIDDEN, "getattr with a computed name", node)
            elif attribute is not None and name == "builtins.getattr":
                if self._dotted(node) is not None:
                    return False
                unit.names.add(("", attribute))
                self._judge_attribute(attribute, node.args[0], node, unit, None)
        elif name in _OPENING:
            named = _keyword(node, "file") or _keyword(node, "filename") or _keyword(node, "name")
            self._open(node.args[0] if node.args else named, node, 1, unit)
        elif name == "logging.basicConfig":
            self._open(_keyword(node, "filename"), node, len(node.args), unit, "filemode")
        elif name == "os.open":
            self._open_by_flags(node, unit)
        elif name in ("fileinput.input", "fileinput.FileInput"):
            if _keyword(node, "inplace") is not None or len(node.args) > 1:
                self._write(node.args[0] if node.args else None, node, unit)
        elif name == "dbm.open":
            flag = self._text(node.args[1]) if len(node.args) > 1 else "r"
            if flag is None or "n" in flag:
                self._write(node.args[0], node, unit)
        elif name in _COPYING:
            self._write(node.args[1] if len(node.args) > 1 else _keyword(node, "dst"), node, unit)
        elif name in ("sys.path.insert", "sys.path.append", "site.addsitedir"):
            folder = self._text(node.args[-1]) if node.args else None
            if folder is None:
                self._tell(unit, HIDDEN, "an import folder known only at run time", node)
            else:
                self._module.folders.append(folder)
        elif name in ("os.chdir", "os.fchdir", "contextlib.chdir"):
            self._module.moves_away = True
            folder = self._text(node.args[0]) if node.args else None
            if folder is not None:
                self._module.folders.append(folder)
        else:
            return False
        return True

    def _run_text(self, code: ast.expr | None, node: ast.Call, unit: _Unit) -> None:
        text = self._text(code)
        name = _last_name(node.func)
        if text is None or self._depth >= _MAX_NESTED_CODE:
            self._tell(unit, HIDDEN, f"{name} of computed text", node)
            return
        try:
            # eval skips the blanks in front.
            tree = ast.parse(text.strip())
        except (SyntaxError, ValueError):
            self._tell(unit, HIDDEN, f"{name} of text that cannot be read", node)
            return
        inner = _Reader(self._module, tree, self._path, self._depth + 1)
        inner._aliases = {**self._aliases, **inner._aliases}
        inner._values = {**self._values, **inner._values}
        inner._stars += self._stars
        inner._body(tree.body, unit)

    def _start(self, name: str, node: ast.Call, unit: _Unit) -> None:
        first = node.args[0] if node.args else _keyword(node, "args")
        shell = _keyword(node, "shell")
        in_shell = name in _SHELL_TEXT or shell is not None and not (isinstance(shell, ast.Constant) and not shell.value)
        if isinstance(first, ast.Name) and self._values.get(first.id) is not None:
            first = self._values[first.id]
        if _spreads(node) or _keyword(node, "executable") is not None and not in_shell:
            text = None  # another program than the first word names
        elif isinstance(first, (ast.List, ast.Tuple)):
            # An unknown word leaves the known ones: "rm -rf ?" is still rm.
            text = " ".join(_quoted(self._word(item) or COMPUTED) for item in first.elts)
        elif isinstance(first, ast.Call) and isinstance(first.func, ast.Attribute) and first.func.attr == "split":
            text = self._text(first.func.value)
        elif isinstance(first, ast.JoinedStr):
            text = "".join(self._text(ast.JoinedStr([part])) or COMPUTED for part in first.values)
        else:
            text = self._text(first)
        self._tell(unit, STARTS, text or "", node)

    def _open(self, target: ast.expr | None, node: ast.Call, place: int, unit: _Unit, keyword: str = "mode") -> None:
        if _spreads(node):
            self._write(None, node, unit)
            return
        given = node.args[place] if len(node.args) > place else _keyword(node, keyword)
        mode = "r" if given is None else self._text(given)
        if mode is not None and not set(mode) & set("w+"):
            return
        self._write(target, node, unit)

    def _open_by_flags(self, node: ast.Call, unit: _Unit) -> None:
        given = node.args[1] if len(node.args) > 1 else _keyword(node, "flags")
        flags = {name for part in ast.walk(given) if (name := _last_name(part)).startswith("O_")} if given is not None else set()
        keeps = flags and flags <= _HARMLESS_FLAGS or "O_EXCL" in flags or "O_APPEND" in flags and "O_TRUNC" not in flags
        if not keeps:
            self._write(node.args[0] if node.args else None, node, unit)

    def _write(self, target: ast.expr | None, node: ast.AST, unit: _Unit) -> None:
        self._tell(unit, WRITES, self._text(target) or "", node)

    def _mention(self, node: ast.expr, unit: _Unit, call: ast.Call | None = None) -> None:
        name = self._dotted(node)
        self._judge_alternatives(node, unit)
        if name is not None:
            self._note_imports(node)
            self._judge(name, node, unit)
            return
        chain = _chain(node) if self._stars else None
        if chain is not None:
            source, _dot, last = f"*.{chain}".rpartition(".")
            unit.names.add((source, last))
        if isinstance(node, ast.Name):
            unit.names.add(("", node.id))
        elif isinstance(node, ast.Attribute):
            unit.names.add(("", node.attr))
            self._judge_attribute(node.attr, node.value, node, unit, call)
            self._visit(node.value, unit)
        elif isinstance(node, ast.Subscript):
            if self._dotted(node.value) == "sys.path" and not isinstance(node.ctx, ast.Load):
                self._tell(unit, HIDDEN, "sys.path is replaced", node)
            key = self._text(node.slice)
            if key is not None:
                unit.names.add(("", key))
            self._visit(node.value, unit)
            self._visit(node.slice, unit)
        else:
            self._visit(node, unit)

    def _note_imports(self, node: ast.AST) -> None:
        """``__import__("lib").wipe()``: the name says what is called, the call inside it is an import all the same."""
        for part in ast.walk(node):
            if isinstance(part, ast.Call) and part.args and self._dotted(part.func) in _IMPORTING:
                module = self._text(part.args[0])
                if module is not None:
                    self._module.imports.append((len(module) - len(module.lstrip(".")), module.lstrip("."), ()))

    def _judge_alternatives(self, node: ast.expr, unit: _Unit) -> None:
        """The other things the first name of ``node`` stands for elsewhere in the file."""
        chain = _chain(node)
        top = chain.partition(".")[0] if chain else ""
        if top not in self._other_aliases:
            return
        usual = self._aliases[top]
        for other in sorted(self._other_aliases[top]):
            self._aliases[top] = other
            name = self._dotted(node)
            if name is not None:
                self._judge(name, node, unit)
        self._aliases[top] = usual

    def _judge(self, name: str, node: ast.AST, unit: _Unit) -> None:
        parts = name.split(".")
        unit.names.add(("", parts[-1]) if parts[0] == "builtins" or len(parts) == 1 else ("", parts[0]))
        # Every step of it: ``Class.make`` may create the class without naming it again.
        unit.names.update((".".join(parts[:place]), parts[place]) for place in range(1, len(parts)))
        judged = _judged(name)
        if judged is not None:
            self._tell(unit, judged[0], judged[1], node)
        elif name == "sys.path" and isinstance(getattr(node, "ctx", None), ast.Store):
            self._tell(unit, HIDDEN, "sys.path is replaced", node)

    def _judge_attribute(
        self, attribute: str, owner: ast.expr, node: ast.AST, unit: _Unit, call: ast.Call | None,
    ) -> None:
        """A method of something whose kind the text does not say: judged by its name."""
        if attribute in _DELETING_ATTRIBUTES:
            self._tell(unit, DELETES, f".{attribute}", node)
        elif attribute in _STARTING_ATTRIBUTES:
            self._tell(unit, STARTS, "", node)
        elif attribute in _HIDING_ATTRIBUTES:
            self._tell(unit, HIDDEN, f".{attribute}", node)
        elif attribute in _WRITING_ATTRIBUTES:
            self._write(owner, node, unit)
        elif attribute in _UNPACKING_ATTRIBUTES:
            if _last_name(owner) != "str":  # a column of text in pandas
                self._write(None, node, unit)
        elif attribute in _MOVING_ATTRIBUTES and (
            call is None or len(call.args) == 1 and not call.keywords or _keyword(call, "target") is not None or _spreads(call)
        ):
            self._tell(unit, MOVES, f".{attribute}", node)
        elif attribute == "open" and call is not None:
            given = call.args[0] if call.args else _keyword(call, "mode")
            mode = self._text(given)
            if _spreads(call) or given is not None and (mode is None or _MODE.fullmatch(mode)):
                self._open(owner, call, 0, unit)

    def _tell(self, unit: _Unit, kind: str, what: str, node: ast.AST) -> None:
        unit.findings.append(Finding(kind, what, getattr(node, "lineno", 0)))

    # -- what a name or a text is -----------------------------------------------------------------------

    def _dotted(self, node: ast.AST | None) -> str | None:
        """``shutil.rmtree`` for every way to write it; None when the text does not say what stands there."""
        found = self._raw_dotted(node)
        return None if found is None else _own_name(found)

    def _raw_dotted(self, node: ast.AST | None) -> str | None:
        if isinstance(node, ast.Name):
            return self._name(node.id)
        if isinstance(node, ast.Attribute):
            owner = self._dotted(node.value)
            if owner is None and isinstance(node.value, ast.Attribute) and node.value.attr.lstrip("_") in _POWERFUL_MODULES:
                owner = node.value.attr.lstrip("_")  # something.os.remove, whatever something is
            return None if owner is None else f"{owner}.{node.attr}"
        if isinstance(node, ast.Subscript):
            return self._looked_up(node.value, node.slice)
        if not isinstance(node, ast.Call):
            return None
        if isinstance(node.func, ast.Attribute) and node.func.attr in ("get", "pop", "__getitem__") and node.args:
            found = self._looked_up(node.func.value, node.args[0])
            if found is not None:
                return found
        name = self._dotted(node.func)
        if name == "builtins.getattr" and len(node.args) > 1:
            owner, attribute = self._dotted(node.args[0]), self._text(node.args[1])
            return None if owner is None or attribute is None else f"{owner}.{attribute}"
        if name in _IMPORTING and node.args:
            module = self._text(node.args[0])
            if module is None:
                return None
            return module.partition(".")[0] if name == "builtins.__import__" else module
        return None

    def _looked_up(self, holder: ast.expr, place: ast.expr) -> str | None:
        """``os.__dict__["remove"]``, ``vars(os)["remove"]``, ``sys.modules["os"]``, ``globals()["os"]``."""
        key = self._text(place)
        if key is None:
            return None
        if isinstance(holder, ast.Call):
            called = self._dotted(holder.func)
            if called == "builtins.vars" and holder.args:
                owner = self._dotted(holder.args[0])
                return None if owner is None else f"{owner}.{key}"
            return self._name(key) if called in ("builtins.globals", "builtins.locals", "builtins.vars") else None
        if isinstance(holder, ast.Attribute) and holder.attr == "__dict__":
            owner = self._dotted(holder.value)
            return None if owner is None else f"{owner}.{key}"
        name = self._dotted(holder)
        return key if name == "sys.modules" else f"builtins.{key}" if name == "builtins" else None

    def _name(self, name: str) -> str | None:
        if name in self._aliases:
            return self._aliases[name]
        value = self._values.get(name)
        if value is not None and name not in self._folding:
            self._folding.add(name)
            try:
                found = self._dotted(value)
            finally:
                self._folding.discard(name)
            if found is not None:
                return found
        if name in self._values:
            return None
        if name == "__builtins__":
            return "builtins"
        if name in _POWERFUL_MODULES and self._stars:
            return name  # it can only have come with a star import
        for source in self._stars:
            if f"{source}.{name}" in _DELETING | _MOVING | _STARTING | _HIDING:
                return f"{source}.{name}"
        return f"builtins.{name}" if name in _BUILTINS else None

    def _word(self, node: ast.expr) -> str | None:
        return "python3" if self._dotted(node) == "sys.executable" else self._text(node)

    def _text(self, node: ast.AST | None) -> str | None:
        """A string or a path the text spells out, put together from parts or not."""
        if isinstance(node, ast.Constant):
            return node.value if isinstance(node.value, str) else None
        if isinstance(node, ast.Name):
            return self._named_text(node.id)
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Div)):
            left, right = self._text(node.left), self._text(node.right)
            if left is None or right is None:
                return None
            if len(left) + len(right) > _MAX_TEXT:
                return None
            return left + right if isinstance(node.op, ast.Add) else os.path.join(left, right)
        if isinstance(node, ast.JoinedStr):
            parts = [
                self._text(part.value if isinstance(part, ast.FormattedValue) and part.format_spec is None else part)
                for part in node.values
            ]
            return None if None in parts else "".join(part for part in parts if part is not None)
        if isinstance(node, ast.Attribute) and node.attr == "parent":
            owner = self._text(node.value)
            return None if owner is None else os.path.dirname(owner) or "."
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) and node.value.attr == "parents":
            owner, step = self._text(node.value.value), node.slice
            if owner is None or not isinstance(step, ast.Constant) or not isinstance(step.value, int) or not 0 <= step.value < 50:
                return None
            for _ in range(step.value + 1):
                owner = os.path.dirname(owner)
            return owner or "."
        return self._called_text(node) if isinstance(node, ast.Call) else None

    def _named_text(self, name: str) -> str | None:
        if name == "__file__":
            return self._path or None
        value = self._values.get(name)
        if name in self._known_texts:
            return self._known_texts[name]
        if value is None or name in self._folding:
            return None
        self._folding.add(name)
        try:
            text = self._text(value)
        finally:
            self._folding.discard(name)
        self._known_texts[name] = text if text is None or len(text) <= _MAX_TEXT else None
        return self._known_texts[name]

    def _called_text(self, node: ast.Call) -> str | None:
        if isinstance(node.func, ast.Attribute) and node.func.attr in ("resolve", "absolute", "as_posix", "expanduser"):
            return self._text(node.func.value) if not node.args else None
        if isinstance(node.func, ast.Attribute) and node.func.attr in ("join", "joinpath"):
            owner = self._text(node.func.value)
            items = node.args
            if node.func.attr == "join" and len(items) == 1 and isinstance(items[0], (ast.List, ast.Tuple)):
                items = items[0].elts
                joined = owner.join if owner is not None else None
            else:
                joined = (lambda parts: os.path.join(owner, *parts)) if owner is not None and node.func.attr == "joinpath" else None
            if joined is not None:
                parts = [self._text(item) for item in items]
                return None if None in parts else joined([part for part in parts if part is not None])
        name = self._dotted(node.func)
        texts = [self._text(item) for item in node.args]
        if node.keywords or None in texts:
            return None
        known = [text for text in texts if text is not None]
        if name in ("os.getcwd", "pathlib.Path.cwd"):
            return "."
        if name in ("pathlib.Path", "pathlib.PurePath", "pathlib.PosixPath", "os.path.join"):
            return os.path.join(*known) if known else "."
        if len(known) != 1:
            return None
        if name == "os.path.dirname":
            return os.path.dirname(known[0]) or "."
        return known[0] if name in ("builtins.str", "os.path.abspath", "os.path.realpath", "os.fspath") else None


def _is_dunder(name: str) -> bool:
    return name.startswith("__") and name.endswith("__")


def _is_main_guard(test: ast.expr) -> bool:
    if not (isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq)):
        return False
    sides = (test.left, test.comparators[0])
    return any(isinstance(side, ast.Name) and side.id == "__name__" for side in sides) and any(
        isinstance(side, ast.Constant) and side.value == "__main__" for side in sides
    )


def _last_name(node: ast.expr) -> str:
    if isinstance(node, ast.Call):
        return _last_name(node.func)
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""


def _chain(node: ast.AST) -> str | None:
    """``a.b.c`` as it is written, when it is nothing but names."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    return ".".join([node.id, *reversed(parts)]) if isinstance(node, ast.Name) else None


def _spreads(node: ast.Call) -> bool:
    """Arguments given as ``*args`` or ``**options``: which ones is known only at run time."""
    return any(isinstance(item, ast.Starred) for item in node.args) or any(item.arg is None for item in node.keywords)


def _keyword(node: ast.Call, name: str) -> ast.expr | None:
    return next((item.value for item in node.keywords if item.arg == name), None)


def _quoted(word: str) -> str:
    return word if word == COMPUTED or re.fullmatch(r"[\w./:=@%+,-]+", word) else "'" + word.replace("'", "'\\''") + "'"

