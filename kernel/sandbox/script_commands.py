# -*- coding: utf-8 -*-
"""What a shell script the model wrote would start, for every check that judges commands by name.

A script is an argv of three words, ``[shell, "-c", text]``. ``plan_of`` lists each command in it as if it
had been written alone, so a rule about a command holds for it anywhere in a script. A script is a way to join
commands, never a way around a denial: what would make that list a lie is refused (a command name computed at run
time, ``eval``, a changed ``PATH``), and the text says what to write instead.

The boundary is still the sandbox: a program a script starts may start others that nothing here sees.
"""
from __future__ import annotations

import functools
import glob
import itertools
import math
import os
import re
import shlex
from dataclasses import dataclass, replace
from pathlib import Path

from kernel.sandbox.script_reader import (
    COMPUTED,
    NUMBER,
    Script,
    ScriptCommand,
    ScriptError,
    Variable,
    Word,
    read_script,
    refuse_stored_code,
)
from kernel.sandbox.terminal_rules import (
    _FORBIDDEN_OPERATORS,
    CHAIN_OPERATORS,
    POWERSHELLS,
    SCRIPT_SHELLS,
    git_message_values,
    is_script,
    split_chain,
)

MAX_NESTED_SCRIPTS = 4
# How many readings of one command are checked; a script with more of them is refused, not half checked.
MAX_READINGS = 400
# Values kept for one variable. A list a loop adds to ("$all $f") has no end to them.
_MAX_VALUES = 60
_VALUE_ROUNDS = 6
# Programs that delete files or run text by an option: a word that may turn out to be one has to stand in the script.
_JUDGED_BY_OPTION = frozenset({"find", "sed", "make", "gsed", "gfind"})
# Variables the system sets to a full path, so what they begin is never an option.
_PATHS_OF_THE_SYSTEM = frozenset({"PWD", "HOME", "TMPDIR", "KVIST_SCRATCH"})
_UNKNOWN = Word("", computed=True, parts=(None,))

_PYTHON = re.compile(r"(?:.*/)?(?:python(?:\d+(?:\.\d+)*)?|py)")
_LEADING_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

_DECLARING = frozenset({"export", "declare", "typeset", "local", "readonly", "integer", "float"})
_NAMING = _DECLARING | {"read", "mapfile", "readarray", "getopts", "unset", "let"}
# Commands of the shell itself that start no program and run no text as code.
_ALSO_PROGRAMS = frozenset({":", "[", "test", "true", "false", "echo", "printf", "pwd", "kill"})
SHELL_BUILTINS = _NAMING | _ALSO_PROGRAMS | {
    "print", "cd", "pushd", "popd", "dirs", "shift", "set", "setopt", "unsetopt", "shopt", "return", "exit", "break",
    "continue", "wait", "jobs", "umask", "ulimit", "times", "type", "whence", "disown", "bg", "fg",
}
_WRAPPING = frozenset({"command", "builtin", "exec", "trap", "source", "."})
_RUNS_TEXT = "it runs text as code; write the commands out"
_RENAMES = "it changes what a command name means"
_ONE_SHELL = "it exists in one shell only and hides the command after it"
_REFUSED: dict[str, str] = {
    **dict.fromkeys(("eval", "sched", "fc", "emulate", "zle", "bind", "bindkey", "complete", "compgen", "compopt",
                     "compdef", "history"), _RUNS_TEXT),
    **dict.fromkeys(("alias", "unalias", "hash", "rehash", "unhash", "enable", "disable", "autoload", "zmodload",
                     "zcompile", "functions", "zstyle"), _RENAMES),
    # Every other command that zsh or bash has inside itself: taken for a program, it would be checked as one.
    **dict.fromkeys((
        "repeat", "foreach", "end", "always", "noglob", "nocorrect", "coproc", "-", "vared", "suspend", "logout", "bye",
        "caller", "chdir", "compadd", "comparguments", "compcall", "compctl", "compdescribe", "compfiles", "compgroups",
        "compquote", "compset", "comptags", "comptry", "compvalues", "echotc", "echoti", "getln", "help", "limit", "log",
        "private", "pushln", "r", "ttyctl", "unfunction", "unlimit", "zformat", "zparseopts", "zregexparse",
    ), _ONE_SHELL),
}
# Of these, names scripts like to give to functions of their own; the builtin behind each only prints or leaves.
_HARMLESS_NAMES = frozenset({"log", "help", "limit", "bye", "caller", "r", "history", "end"})
_PLAIN_NAME = re.compile(rf"[A-Za-z_][A-Za-z0-9_]*(?:\[(?:[@*]|[A-Za-z0-9_]+)\])?")
_PRINT_OPTIONS = re.compile(r"-(?:[nlrNaoO]+|u\d|-)?")
# Variables that decide which program a name starts or make a program run something else.
_REFUSED_VARIABLES = frozenset({
    "PATH", "path", "ENV", "CDPATH", "cdpath", "SHELLOPTS", "BASHOPTS", "PS4", "PROMPT4", "PROMPT_COMMAND",
    "EXECIGNORE", "PYTHONSTARTUP", "PYTHONHOME", "PYTHONINSPECT", "PYTHONUSERBASE", "PYTHONPYCACHEPREFIX",
    "PYTHONEXECUTABLE", "PYTHONPLATLIBDIR", "PYTHONWARNINGS", "PYTHONBREAKPOINT", "NODE_OPTIONS", "RUBYOPT", "PERL5OPT",
    "MAKEFLAGS", "GNUMAKEFLAGS", "MAKEFILES", "RIPGREP_CONFIG_PATH",
    "NULLCMD", "READNULLCMD", "FPATH", "fpath", "MODULE_PATH", "module_path", "ZDOTDIR", "commands", "functions",
    "aliases", "galiases", "saliases", "builtins", "options", "precmd_functions", "preexec_functions",
    "chpwd_functions", "periodic_functions", "zshexit_functions", "zshaddhistory_functions",
})
_REFUSED_VARIABLE_PREFIXES = ("LD_", "DYLD_", "GIT_", "BASH_", "dis_")
# Options that leave the way the rest of the script is read alone.
_SET_LETTERS = frozenset("euxvCn")
_SET_NAMES = frozenset({"errexit", "nounset", "xtrace", "verbose", "pipefail", "noclobber"})
_GLOB_OPTIONS = frozenset({
    "nullglob", "dotglob", "globdots", "globstar", "failglob", "nocaseglob", "nocasematch", "nomatch", "nonomatch",
    "shwordsplit", "lastpipe",
})


@dataclass(frozen=True, slots=True)
class Invocation:
    """One command a script starts; ``COMPUTED`` stands for a word known only at run time."""

    argv: tuple[str, ...]
    # Files its redirects open.
    targets: tuple[str, ...] = ()
    # One of its words begins with "~", which the shell replaces with HOME.
    home_path: bool = False
    # Every ``cd`` it stands under, in order, as if each succeeded; COMPUTED for one known only at run time.
    folder: tuple[str, ...] = ()
    # The same command with the values the script itself gives its variables: "find . -delete" for x=-del; find . ${x}ete.
    readings: tuple[tuple[str, ...], ...] = ()
    # Each file it writes, whether it is appended to, and the text that goes in when the script says it.
    writes: tuple[tuple[str, bool, str | None], ...] = ()
    # The readings are all there can be: no word of it is left to the run.
    complete: bool = True
    # Its input comes from another command, a file or a heredoc.
    reads_input: bool = False
    # Variables are set for it alone (x=1 command), so it runs in an environment of its own.
    own_environment: bool = False
    # Its words the shell may replace with file names, as patterns.
    globs: tuple[str, ...] = ()

    def forms(self) -> tuple[tuple[str, ...], ...]:
        """Every way the command may read; a word only the run knows stays COMPUTED."""
        return self.readings if self.complete and self.readings else (self.argv, *self.readings)


@dataclass(frozen=True, slots=True)
class ScriptPlan:
    invocations: tuple[Invocation, ...]
    functions: frozenset[str]
    # The commands among them that belong to the shell itself: no program answers to these names.
    built_in: frozenset[str]
    # Each variable the script sets, with every value its text says; None when the run may give it another.
    variables: tuple[tuple[str, tuple[str, ...] | None], ...] = ()


def plan_of(script: list[str]) -> ScriptPlan:
    """What a script (``is_script``) starts; ScriptError when it cannot be told or may not be."""
    return _plan_powershell(script[2]) if script[0] in POWERSHELLS else plan_script(script[2], script[0])


@functools.lru_cache(maxsize=256)
def _plan_powershell(text: str) -> ScriptPlan:
    # Imported here: only Windows needs them, and both build on this module.
    from kernel.sandbox.powershell_reader import plan_powershell
    from kernel.sandbox.script_shells import script_shell

    shell = script_shell()
    if shell is None or shell.name not in POWERSHELLS:
        raise ScriptError("PowerShell is not the shell scripts run in on this computer")
    return plan_powershell(text, shell)


def plan_of_line(command: list[str]) -> ScriptPlan:
    """The whole line as one plan, plain commands joined with | && || ; and scripts alike."""
    invocations: list[Invocation] = []
    functions: frozenset[str] = frozenset()
    built_in: frozenset[str] = frozenset()
    variables: tuple[tuple[str, tuple[str, ...] | None], ...] = ()
    for segment in split_chain(command)[0]:
        if not is_script(segment):
            invocations.append(Invocation(tuple(segment)))
            continue
        plan = plan_of(segment)
        invocations += plan.invocations
        functions |= plan.functions
        built_in |= plan.built_in
        variables += plan.variables
    return ScriptPlan(tuple(invocations), functions, built_in, variables)


def commands_of(command: list[str]) -> list[list[str]]:
    """The commands of a line, those of a script in it included, each as if written alone.

    A script that cannot be read stays one command: the terminal refuses it, whatever is asked about it here.
    """
    found: list[list[str]] = []
    for segment in split_chain(command)[0]:
        if not is_script(segment):
            found.append(segment)
            continue
        try:
            found.extend(list(item.argv) for item in plan_of(segment).invocations if item.argv)
        except ScriptError:
            found.append(segment)
    return found


@functools.lru_cache(maxsize=256)
def plan_script(text: str, shell: str = "bash") -> ScriptPlan:
    """Every command a zsh, bash or sh script starts, nested scripts included; ScriptError as for ``plan_of``."""
    return _plan(text, shell, 1)


def _plan(text: str, shell: str, depth: int) -> ScriptPlan:
    if depth > MAX_NESTED_SCRIPTS:
        raise ScriptError("scripts are nested too deeply")
    script = read_script(text, shell)
    for name in sorted(script.assigned):
        _check_variable(name)
    _check_stored_code(script)
    values = _Values(script)
    invocations: list[Invocation] = []
    functions = set(script.functions)
    variables = values.said()
    for command in script.commands:
        targets = tuple(dict.fromkeys(found for word in command.targets for found in values.of(word) or [COMPUTED]))
        folder = tuple(values.only(step) for step in command.folder)
        words = _unwrapped(command.words)
        code = _nested_code(words, command)
        fed = command.piped or command.has_input or command.stdin is not None
        sets = command.sets_variables and bool(words)
        if code is not None:
            # trap runs its text in this shell, sh -c in another one.
            inner = _plan(code, words[0].text if words[0].text in SCRIPT_SHELLS else shell, depth + 1)
            if targets:
                writes = tuple((name, append, None) for name, append in values.written(command))
                invocations.append(Invocation((), targets, _names_home(command), folder, writes=writes))
            invocations += [
                replace(
                    item, folder=(*folder, *item.folder), reads_input=item.reads_input or fed,
                    own_environment=item.own_environment or sets,
                ) for item in inner.invocations
            ]
            functions |= inner.functions
            variables += inner.variables
            continue
        _check_command(words, script.functions)
        argv = _with_visible_code(words, command)
        values.check_options(words)
        said = _output(words, command)
        invocations.append(Invocation(
            argv, targets, _names_home(command), folder, values.readings(words, argv),
            tuple((name, append, said) for name, append in values.written(command)),
            complete=all(values.complete(word) for word in words),
            reads_input=fed, own_environment=sets, globs=values.globs(words),
        ))
    built_in = SHELL_BUILTINS.intersection(item.argv[0] for item in invocations if item.argv)
    return ScriptPlan(tuple(invocations), frozenset(functions), built_in, variables)


class _Values:
    """What the variables of a script may hold, as far as its own text says it.

    A variable given two values counts as holding either: which one stands at a command depends on the run. A value the
    text does not say (a program's output, a file, a parameter nobody passes) leaves the variable open, never empty.
    """

    def __init__(self, script: Script) -> None:
        self._given: dict[str, list[tuple[Word, bool]]] = {}
        self._script_names = frozenset(script.assigned)
        for name, word, added in script.given:
            self._given.setdefault(name, []).append((word, added))
        self._shifted = False
        for command in script.commands:
            self._add_arguments(script, command)
        # Another separator splits a value into words this class does not see.
        self._own_separator = "IFS" in self._given or "IFS" in script.assigned
        self._known: dict[str, list[str]] = {}
        self._open: set[str] = {name for name in self._given if name.isdigit() or name in "@*"} if self._shifted else set()
        # A value may stand on others, an argument of one function on that of another: repeat until nothing is new.
        for _round in range(_VALUE_ROUNDS):
            before = self._known
            self._known = {name: self._held(name) for name in self._given}
            if self._known == before:
                break
        else:
            self._open |= {name for name in self._known if self._known[name] != self._held(name)}

    def _add_arguments(self, script: Script, command: ScriptCommand) -> None:
        """Values that arrive by a command: ``local x=1``, ``read x <<< a``, the arguments of a function."""
        name = command.words[0].text if command.words and not command.words[0].computed else ""
        args = command.words[1:]
        if name in _DECLARING:
            for word in args:
                target, sign, _value = word.text.partition("=")
                if sign and word.parts and isinstance(word.parts[0], str) and _LEADING_NAME.fullmatch(target.rstrip("+")):
                    self._given.setdefault(target.rstrip("+"), []).append((_after(word, len(target) + 1), target.endswith("+")))
        elif name in ("read", "mapfile", "readarray", "getopts", "printf"):
            said = name in ("read", "mapfile", "readarray") and command.stdin is not None and not command.stdin.computed
            for word in args if name != "printf" or args and args[0].text.startswith("-v") else ():
                target = word.text.removeprefix("-v") if name == "printf" else word.text
                self._given.setdefault(target, []).append((_trimmed(command.stdin) if said else _UNKNOWN, False))
        elif name == "shift":
            self._shifted = True
        elif name in script.functions or name == "set":
            args = [word for word in args if name != "set" or word.shown != "--"]
            for place, word in enumerate(args, start=1):
                for parameter in (str(place), "@", "*"):
                    self._given.setdefault(parameter, []).append((word, False))

    def said(self) -> tuple[tuple[str, tuple[str, ...] | None], ...]:
        """Every variable the script sets; positional parameters are no variables."""
        names = [name for name in self._given.keys() | self._script_names if not name.isdigit() and name not in "@*"]
        return tuple((name, tuple(self._known.get(name, ())) if self._is_known(name, frozenset()) else None) for name in sorted(names))

    def of(self, word: Word) -> list[str]:
        """Every text the script itself says the word may turn into."""
        if not word.computed:
            return [word.text]
        found = [""]
        for part in word.parts:
            options = [part] if isinstance(part, str) else [] if part is None else self._variable(part)
            found = [text + option for text in found for option in options][:MAX_READINGS]
        return list(dict.fromkeys(found)) if word.parts else []

    def _variable(self, variable: Variable) -> list[str]:
        if variable == NUMBER:
            return ["1"]
        return self._known.get(variable.name, []) + ([variable.default] if variable.default is not None else [])

    def _held(self, name: str) -> list[str]:
        held: list[str] = []
        for word, added in self._given[name]:
            fresh = self.of(word)
            held += [old + new for old in held for new in fresh] if added and held else fresh
            held = list(dict.fromkeys(held))
            if len(held) > _MAX_VALUES:
                self._open.add(name)
                held = held[:_MAX_VALUES]
        return held

    def complete(self, word: Word, seen: frozenset[str] = frozenset()) -> bool:
        """Whether ``of`` names every text the word may turn into."""
        if not word.computed:
            return True
        if not word.parts or self._own_separator and not word.quoted:
            return False
        return all(
            isinstance(part, str) or part is not None and self._is_known(part.name, seen) for part in word.parts
        )

    def _is_known(self, name: str, seen: frozenset[str]) -> bool:
        if name == NUMBER.name or name in seen:
            return True
        if name in self._open or name not in self._given:
            return False
        return all(self.complete(word, seen | {name}) for word, _added in self._given[name])

    def _counts(self, word: Word, seen: frozenset[str] = frozenset()) -> bool:
        """Whether a computed number stands in it: its files are out1, out2 and so on, not the one name."""
        variables = [part for part in word.parts if isinstance(part, Variable)]
        return any(
            part == NUMBER or part.name not in seen and any(
                self._counts(given, seen | {part.name}) for given, _added in self._given.get(part.name, [])
            )
            for part in variables
        )

    def globs(self, words: list[Word]) -> tuple[str, ...]:
        """Patterns among the words, those a variable brings included: for f in *; do sort "$f"; done."""
        found = [text for word in words if word.glob or word.computed for text in self.of(word)]
        return tuple(dict.fromkeys(text for text in found if any(char in text for char in "*?[")))

    def only(self, word: Word) -> str:
        """The one text a word can be, else COMPUTED."""
        found = self.of(word)
        return found[0] if len(found) == 1 and self.complete(word) else COMPUTED

    def written(self, command: ScriptCommand) -> list[tuple[str, bool]]:
        found: list[tuple[str, bool]] = []
        for word, append in command.writes:
            found += [(name, append) for name in self.of(word)]
            if not self.complete(word) or word.computed and self._counts(word):
                found.append((COMPUTED, append))
        return found

    def check_options(self, words: list[Word]) -> None:
        """``find . $x`` is ``find . -delete`` for the right x: then the text has to say that x is none of that."""
        name = words[0].text.rpartition("/")[2] if words else ""
        if name not in _JUDGED_BY_OPTION:
            return
        for index, word in enumerate(words[1:], start=1):
            if self.complete(word) or name not in ("find", "gfind") and any(before.shown == "--" for before in words[1:index]):
                continue
            first = word.parts[0] if word.parts else None
            by_path = isinstance(first, Variable) and first.name in _PATHS_OF_THE_SYSTEM - self._given.keys()
            if not by_path and (not word.head or word.head.startswith(("-", "~"))):
                raise ScriptError(
                    f"'{name}' is given a word known only at run time, which may be an option that deletes or runs "
                    "something; begin it with text of your own (./$x), or write the values into the script"
                )

    def readings(self, words: list[Word], argv: tuple[str, ...]) -> tuple[tuple[str, ...], ...]:
        if COMPUTED not in argv or len(argv) != len(words):
            return ()
        choices: list[list[tuple[str, ...]]] = []
        for word in words:
            options: list[tuple[str, ...]] = [(text,) for text in self.of(word)]
            if word.computed:
                # bash and sh split a value without quotes into several words.
                options += [tuple(text.split()) for (text,) in options if len(text.split()) != 1]
                if not self.complete(word):
                    options.append((COMPUTED,))
            choices.append(options)
        if math.prod(map(len, choices)) <= MAX_READINGS:
            found = itertools.product(*choices)
        elif words[0].text in _JUDGED_BY_OPTION:
            raise ScriptError("its variables can be put together in too many ways to check each; write the words out")
        else:
            # Each word in turn with all its values, the others left open.
            found = (
                [(shown,) for shown in argv[:place]] + [option] + [(shown,) for shown in argv[place + 1:]]
                for place, options in enumerate(choices) for option in options
            )
        readings = (tuple(itertools.chain.from_iterable(reading)) for reading in found)
        return tuple(reading for reading in dict.fromkeys(readings) if reading != argv)


def _after(word: Word, length: int) -> Word:
    """``word`` without its first ``length`` literal characters."""
    parts = list(word.parts)
    while length and parts and isinstance(parts[0], str):
        cut = parts.pop(0)
        if len(cut) > length:
            parts.insert(0, cut[length:])
        length = max(0, length - len(cut))
    text = "".join(part for part in parts if isinstance(part, str))
    return Word(text, computed=word.computed, parts=tuple(parts))


def _trimmed(word: Word) -> Word:
    return Word(word.text.strip(), computed=word.computed, parts=() if word.computed else (word.text.strip(),))


def _output(words: list[Word], command: ScriptCommand) -> str | None:
    """What a command prints when the script itself says it: ``cat`` of a heredoc, ``echo`` of plain text."""
    if not words or any(word.computed or word.glob for word in words):
        return None
    name, args = words[0].text, [word.text for word in words[1:]]
    if name == "cat" and args in ([], ["-"]) and command.stdin is not None and not command.stdin.computed:
        return command.stdin.text
    # echo and printf turn a \ into something else, each shell in its own way.
    if any("\\" in item for item in args):
        return None
    if name == "echo" and not any(item.startswith("-") for item in args[:1]):
        return " ".join(args) + "\n"
    if name == "printf" and len(args) == 1 and "%" not in args[0]:
        return args[0]
    return None


def _stored(script: Script) -> list[str]:
    """Literal text that reaches a variable: assignments, loops, arguments of functions, input of ``read``."""
    found = list(script.values)
    for command in script.commands:
        name = command.words[0].text if command.words else ""
        if name in script.functions or name in ("set", "let"):
            found += [word.text for word in command.words[1:]]
        if name in ("read", "mapfile", "readarray") and command.stdin is not None:
            found.append(command.stdin.text)
    return found


def _check_stored_code(script: Script) -> None:
    computes = script.computes
    if any(command.words and command.words[0].text == "let" for command in script.commands):
        computes = "'let'"
    refuse_stored_code(_stored(script), computes)


def _names_home(command: ScriptCommand) -> bool:
    return any(word.computed and word.head.startswith("~") for word in (*command.words, *command.targets))


def _unwrapped(words: list[Word]) -> list[Word]:
    """Without ``command``, ``builtin`` and ``exec`` in front, which only start what follows them."""
    while words and not words[0].computed and words[0].text in ("command", "builtin", "exec"):
        wrapper, rest = words[0].text, words[1:]
        if wrapper == "command" and rest and rest[0].text in ("-v", "-V"):
            return [Word("type"), *rest[1:]]
        if rest and (rest[0].computed or rest[0].text.startswith("-")):
            raise ScriptError(f"'{wrapper}' takes no options here")
        words = rest
    return words


def _nested_code(words: list[Word], command: ScriptCommand) -> str | None:
    """The script another shell or ``trap`` is given in this very text."""
    if not words or words[0].computed:
        return None
    name, args = words[0].text, words[1:]
    if name == "trap":
        if args and args[0].shown == "--":
            args = args[1:]
        # trap - INT and trap '' INT only reset or ignore a signal.
        if not args or not args[0].computed and args[0].text in ("-", "", "-l", "-p"):
            return None
        return _literal_code(args[0], "trap")
    if name not in SCRIPT_SHELLS:
        return None
    if len(args) == 2 and not args[0].computed and args[0].text == "-c":
        return _literal_code(args[1], name)
    if not args or len(args) == 1 and args[0].shown == "-s":
        if command.stdin is None:
            raise ScriptError(f"'{name}' would run code that is not shown here; write its commands out")
        return _literal_code(command.stdin, name)
    if len(args) != 1 or not args[0].computed and args[0].text.startswith("-"):
        raise ScriptError(f"'{name}' takes one script file here, or -c and its text in ' ' quotes")
    return None


def _literal_code(code: Word, runner: str) -> str:
    if code.computed:
        raise ScriptError(
            f"the code given to '{runner}' is known only at run time; quote it with ' ', or quote a heredoc's end word: <<'EOF'"
        )
    return code.text


def _with_visible_code(words: list[Word], command: ScriptCommand) -> tuple[str, ...]:
    """The argv, with a program a heredoc feeds to Python as the ``-c`` it amounts to."""
    argv = tuple(word.shown for word in words)
    if command.stdin is None or not argv or not _PYTHON.fullmatch(argv[0]):
        return argv
    flags = [item for item in argv[1:] if item != "-"]
    if any(not item.startswith("-") for item in flags) or "-c" in flags or "-m" in flags:
        return argv
    return (argv[0], *flags, "-c", _literal_code(command.stdin, argv[0]))


def _check_command(words: list[Word], functions: set[str]) -> None:
    if not words:
        return
    first = words[0]
    if first.computed or first.glob:
        raise ScriptError("the name of a command is known only at run time; write the name itself")
    name = first.text
    if not name:
        raise ScriptError("the name of a command is empty")
    if name in _REFUSED and not (name in functions and name in _HARMLESS_NAMES):
        raise ScriptError(f"'{name}' is not allowed in a script: {_REFUSED[name]}")
    if name in ("set", "setopt", "unsetopt", "shopt"):
        _check_options(name, [word.shown for word in words[1:]])
    if name in ("mapfile", "readarray") and any(word.computed or word.text.startswith("-C") for word in words[1:]):
        raise ScriptError(f"'{name} -C' runs text as code")
    if name in _NAMING:
        _check_named(name, words[1:])
    _check_built_in(name, words[1:])


def _check_built_in(name: str, args: list[Word]) -> None:
    """The few options of harmless commands that set a variable by name or start something."""
    written = [word.head if word.computed else word.text for word in args]
    if name == "jobs" and any(item not in ("-l", "-p", "-r", "-s") for item in written):
        raise ScriptError("'jobs' takes only -l, -p, -r or -s here: with -x it runs a command")
    if name == "wait" and any(item.startswith("-") and item != "-n" for item in written):
        raise ScriptError("'wait' takes only -n and process numbers here")
    if name == "print" and written and written[0].startswith("-") and not _PRINT_OPTIONS.fullmatch(written[0]):
        raise ScriptError(f"'print {written[0]}' is not a plain print; use printf")
    if name == "printf" and written and written[0].startswith("-v"):
        target = written[0][2:] or (written[1] if len(args) > 1 and not args[1].computed else "")
        if not _LEADING_NAME.fullmatch(target):
            raise ScriptError("'printf -v' takes the plain name of a variable")
        _check_variable(target)
    if name in ("test", "[") and "-v" in written and any("[" in item for item in written if item != "["):
        raise ScriptError(f"'{name} -v' takes the plain name of a variable")


def _check_named(command: str, words: list[Word]) -> None:
    """The variables a command such as ``export`` or ``read`` sets."""
    for word in words:
        written = word.head if word.computed else word.text
        target = written.partition("=")[0].rstrip("+")
        if command != "let" and "[" in target and not _PLAIN_NAME.fullmatch(target):
            raise ScriptError(f"'{command} {target}': an array's index can run text as code; write a plain one")
        if command in _DECLARING:
            if written.startswith(("-", "+")):
                if set(written) & set("nTfFE"):
                    raise ScriptError(f"'{command} {written}' is not allowed in a script: {_RENAMES}")
                continue
            if word.computed and "=" not in written:
                raise ScriptError(f"'{command}' names a variable known only at run time; write its name")
        match = _LEADING_NAME.match(written)
        if match is not None:
            _check_variable(match.group())


def _check_variable(name: str) -> None:
    if name in _REFUSED_VARIABLES or name.startswith(_REFUSED_VARIABLE_PREFIXES):
        raise ScriptError(
            f"the variable '{name}' may not be set: it decides which programs run; "
            "name yours differently, or call the program by its path"
        )


def _check_options(command: str, args: list[str]) -> None:
    if command == "set":
        _check_set(args)
        return
    for item in args:
        name = item.casefold().replace("_", "")
        if not item.startswith("-") and name not in _GLOB_OPTIONS | _SET_NAMES or item.startswith("-") and item not in ("-s", "-u", "-q"):
            raise ScriptError(f"'{command} {item}' can change how the rest of the script is read")


def _check_set(args: list[str]) -> None:
    index = 0
    while index < len(args):
        item = args[index]
        if item == "--":
            return
        named = item[1:].endswith("o")
        letters = item[1:-1] if named else item[1:]
        if item[:1] not in "-+" or not item[1:] or set(letters) - _SET_LETTERS:
            raise ScriptError(f"'set {item}' can change how the script is read; for arguments write: set -- ...")
        if named:
            index += 1
            if index >= len(args) or args[index] not in _SET_NAMES:
                raise ScriptError("'set -o' takes one of: " + ", ".join(sorted(_SET_NAMES)))
        index += 1


# -- telling a script from a plain line -------------------------------------------------------------------


def needs_shell(line: str) -> bool:
    """Whether ``line`` holds shell syntax beyond commands joined with | && || ;

    A line that cannot be read counts: the refusal then says what is wrong with it. One whose quotes do not even
    close does not, splitting it into words says that; nor one with no sign in it that only a shell acts on
    (``grep } a.txt``).
    """
    try:
        script = read_script(line)
    except ScriptError:
        return "\0" not in line and _splits_into_words(line) and re.search(r"[$`<>&()\n]", line) is not None
    segments = _plain_segments(script)
    return segments is None or any(word.glob for segment in segments for word in segment)


def _splits_into_words(line: str) -> bool:
    try:
        shlex.split(line)
    except ValueError:
        return False
    return True


def _plain_segments(script: Script) -> list[list[Word]] | None:
    """The commands of a line that says all by its words, or None: then only a shell can tell what it means."""
    if script.line is None:
        return None
    segments: list[list[Word]] = [[]]
    for item in script.line:
        if isinstance(item, Word):
            segments[-1].append(item)
        elif item in CHAIN_OPERATORS:
            segments.append([])
    if any(_needs_shell(segment) for segment in segments if segment):
        return None
    return segments


_INSIDE_ONLY = (SHELL_BUILTINS | _WRAPPING | _REFUSED.keys()) - _ALSO_PROGRAMS


def _needs_shell(words: list[Word]) -> bool:
    if words[0].text in _INSIDE_ONLY:
        return True
    # A ` or $x in a commit message is a name the message mentions; it has always been stored as written.
    prose = git_message_values([word.text for word in words[1:]]) if words[0].text == "git" else frozenset()
    for index, word in enumerate(words):
        if word.computed and index - 1 not in prose:
            return True
        # An operator in quotes: only a shell keeps it apart from a real one.
        if word.text in CHAIN_OPERATORS | _FORBIDDEN_OPERATORS:
            return True
    return False


def expand_globs(line: str, folder: Path, roots: tuple[Path, ...], limit: int) -> list[str] | None:
    """The argv of a line that needs a shell only for its ``*.py``, with the names filled in.

    Each name then meets the checks of a name written out, and a line of reading commands stays one that runs
    without a question. None when the line is a real script or a name lies outside ``roots``, the folders a command
    sees without a question.
    """
    try:
        script = read_script(line)
    except ScriptError:
        return None
    if script.line is None or _plain_segments(script) is None or any(
        isinstance(item, Word) and item.computed for item in script.line
    ):
        return None
    argv: list[str] = []
    segment: list[str] = []
    for item in script.line:
        if isinstance(item, str):
            argv.append(item)
            segment = [] if item in CHAIN_OPERATORS else segment
            continue
        own = _reads_patterns_itself(segment)
        segment.append(item.text)
        if not item.glob or own:
            argv.append(item.text)
            continue
        if item.quoted or ".." in Path(item.text).parts or not _inside(folder / _plain_start(item.text), roots):
            return None
        try:
            names = sorted(glob.glob(item.text, root_dir=folder)) or [item.text]
        except ValueError:  # a character no file name can hold
            return None
        if any(name in CHAIN_OPERATORS | _FORBIDDEN_OPERATORS or not _inside(folder / name, roots) for name in names):
            return None
        argv += names
        if len(argv) > limit:
            return None
    return argv


def _reads_patterns_itself(before: list[str]) -> bool:
    """``find . -name *.py`` and ``git ls-files *.py`` mean the program's own pattern, which looks into subfolders too."""
    return before[:1] == ["git"] or before[:1] == ["find"] and any(word.startswith("-") for word in before)


def _plain_start(pattern: str) -> str:
    """The folders of a pattern before its first wildcard: nothing outside is even listed."""
    parts = Path(pattern).parts
    return os.path.join("", *itertools.takewhile(lambda part: not any(char in part for char in "*?["), parts))


def _inside(path: Path, roots: tuple[Path, ...]) -> bool:
    try:
        real = path.resolve(strict=False)
    except (OSError, RuntimeError):
        return False
    return any(real.is_relative_to(root) for root in roots)


__all__ = [
    "COMPUTED", "Invocation", "SCRIPT_SHELLS", "ScriptError", "ScriptPlan", "commands_of", "expand_globs",
    "needs_shell", "plan_of", "plan_of_line", "plan_script",
]
