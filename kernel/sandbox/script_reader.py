# -*- coding: utf-8 -*-
"""Reads a shell script without running it: which commands it holds and which files its redirects open.

The sandbox is what keeps a script in bounds. This reader keeps it legible: every command in it, however
deep in a loop, a function, ``$( )`` or a heredoc, is listed, so each one meets the checks it would meet
alone and the person's rules can name it.

The same text may be run by zsh, bash or sh, and they differ: in zsh ``repeat 3 rm x`` and
``{ a } always { rm x }`` run a command that bash would read as plain words. So only what all of them read
the same way is accepted. Anything else is a ``ScriptError``, never a guess: a command the reader missed
would be a command nobody checked. A form is accepted because it is known, not because nothing speaks against it.

It reads the text, not what the text computes: a shell runs ``$( )`` out of a variable's value in arithmetic and in
an array's index, so such a value written in the script is refused (``refuse_stored_code``), and one that comes from
a file is the sandbox's to hold.
"""
from __future__ import annotations

import functools
import re
from dataclasses import dataclass, field

# Stands for a word whose value is known only when the script runs.
COMPUTED = "<computed>"

MAX_DEPTH = 12

_BLANKS = " \t"
_WORD_END = " \t\n;&|()<>"
_SEPARATORS = frozenset({"if", "then", "elif", "else", "fi", "while", "until", "do", "done", "{", "}", "!", "time"})
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ASSIGNMENT = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)(?:\[[^\]\s\"'`(){}<>|;&\\]*\])?\+?=")
_ARRAY_HEAD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")
_REDIRECT = re.compile(r"(\d+|\{[A-Za-z_][A-Za-z0-9_]*\})?(&>>|&>|<<<|<<-|<<|<>|<&|>>|>\||>&|<(?!\()|>(?!\())")
_PARAMETER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[0-9@*#?$!-]")
_INDEX = r"\[(?:[@*]|[A-Za-z0-9_ +*%-]+|\$[A-Za-z_][A-Za-z0-9_]*)\]"
_SLICE_NUMBER = r"-?(?:\$?[A-Za-z0-9_]+|\$\{#?[A-Za-z_][A-Za-z0-9_]*\})"
# What may stand in ${ }: a name, an index, then one of the operators every reader of shell knows.
_BRACED_NAME = re.compile(rf"([#!]?)([A-Za-z_][A-Za-z0-9_]*|[0-9]+|[@*#?$!-])({_INDEX})?")
_BRACED_OPERATOR = re.compile(r":?[-=?+]|##?|%%?|//?[#%]?|\^\^?|,,?|@[A-OQ-Za-z](?=\})|[*@](?=\})")
_BRACED_SLICE = re.compile(rf":(?![-=?+])[ ]*({_SLICE_NUMBER})(?:[ ]*:[ ]*({_SLICE_NUMBER}))?\}}")
_HEREDOC_END = re.compile(r"'[\w.\- ]+'|\"[\w.\- ]+\"|\\?[\w.\-]+")
_DECLARING = frozenset({"declare", "typeset", "local", "readonly", "export", "integer", "float"})
# [[ a -eq b ]] computes both sides, and -v looks a name up, index included.
_COMPUTING_TESTS = frozenset({"-eq", "-ne", "-lt", "-le", "-gt", "-ge", "-v"})
# After any other character zsh may still expand a "$" that bash leaves alone ("$=x", "$~x").
_LONE_DOLLAR_ENDS = frozenset(" \t\n\"')/|;&<>,.:%]}\\")
_GLOB = re.compile(r"[*?]|\[.+\]")
_BRACES = re.compile(r"\{[^{}]*(?:,|\.\.)[^{}]*\}")


class ScriptError(ValueError):
    """The script holds something that cannot be read with certainty; the text says what."""


@dataclass(frozen=True, slots=True)
class Variable:
    """A plain ``$name`` inside a word; ``default`` is the text of ``${name:-text}``."""

    name: str
    default: str | None = None


# A number the run computes: $(( )), ${#x}, $?.
NUMBER = Variable("#")

# What a word is put together from: literal text, a variable, or None for what only the run can tell.
Part = str | Variable | None


@dataclass(frozen=True, slots=True)
class Word:
    text: str
    # Part of it is known only at run time; ``head`` is the literal text before that part.
    computed: bool = False
    head: str = ""
    # The shell replaces it with matching file names.
    glob: bool = False
    quoted: bool = False
    parts: tuple[Part, ...] = ()

    @property
    def shown(self) -> str:
        return COMPUTED if self.computed else self.text


@dataclass(slots=True)
class ScriptCommand:
    """One simple command as written; ``words`` is empty for a bare redirect or assignment."""

    words: list[Word] = field(default_factory=list)
    targets: list[Word] = field(default_factory=list)
    # The text a heredoc or <<< feeds it.
    stdin: Word | None = None
    # Its input comes from a redirect of any kind.
    has_input: bool = False
    # Its input is, or may be, what another command prints.
    piped: bool = False
    # Variables are set for it alone: x=1 command.
    sets_variables: bool = False
    # The targets it writes, and whether each is appended to.
    writes: list[tuple[Word, bool]] = field(default_factory=list)
    # The target of every ``cd`` before it that it still stands under, in order.
    folder: tuple[Word, ...] = ()


@dataclass(slots=True)
class Script:
    commands: list[ScriptCommand] = field(default_factory=list)
    functions: set[str] = field(default_factory=set)
    # Every variable name the script sets by syntax: x=, for x, ${x:=}.
    assigned: set[str] = field(default_factory=set)
    # Literal text it keeps in variables, and why the shell may run text out of one ("" when nothing here does).
    values: list[str] = field(default_factory=list)
    computes: str = ""
    # Each value given to a variable, in order; True when it is added to the one before (x+=).
    given: list[tuple[str, Word, bool]] = field(default_factory=list)
    # The words and operators of commands joined with | && || ; and no other syntax around them; else None.
    line: list[Word | str] | None = None


@dataclass(slots=True)
class _Heredoc:
    delimiter: str
    quoted: bool
    strip_tabs: bool
    command: ScriptCommand


@functools.lru_cache(maxsize=256)
def read_script(text: str, shell: str = "bash") -> Script:
    """The commands of ``text`` as ``shell`` runs it; ScriptError when any part cannot be read. The result is shared: read only."""
    if "\0" in text:
        raise ScriptError("it holds a NUL character")
    script = Script()
    reader = _Reader(text, script, depth=0, posix=shell == "sh")
    reader.read_list("")
    script.line = reader.line if reader.plain else None
    refuse_stored_code(script.values, script.computes)
    return script


def refuse_stored_code(values: list[str], computes: str) -> None:
    if computes and any("$(" in value or "`" in value or "${" in value for value in values):
        raise ScriptError(f"it keeps text with $( ) or ` in a variable, and {computes} can run such text")


_UNKNOWN = Word("", computed=True, parts=(None,))


class _Reader:
    def __init__(self, text: str, script: Script, depth: int, posix: bool) -> None:
        if depth > MAX_DEPTH:
            raise ScriptError("it is nested too deeply")
        self.posix = posix
        # The folder of the commands being read, and for each open "{" the one to return to: a function's cd is its own.
        self._folder: tuple[Word, ...] = ()
        self._groups: list[tuple[Word, ...] | None] = []
        self._defining = False
        self.text = text
        self.pos = 0
        self.script = script
        self.depth = depth
        self.plain = depth == 0
        self.line: list[Word | str] = []
        self._pending: list[_Heredoc] = []
        self._new_line = False
        # The next command stands after a "|"; from a "| while" or "| {" on, any command may read that pipe.
        self._after_pipe = False
        self._piped_group = False

    # -- lists and compound commands ------------------------------------------

    def read_list(self, closer: str) -> None:
        """Commands up to ``closer``: "" is the end of the text, ")" a subshell's, ";;" a case branch's."""
        while True:
            self._gap()
            if self.pos >= len(self.text):
                if closer or self._pending:
                    raise ScriptError(f"'{closer or self._pending[0].delimiter}' is missing at the end")
                return
            if closer == ";;" and (self._take(";;&") or self._take(";;") or self._take(";&") or self._at_word("esac")):
                return
            char = self.text[self.pos]
            if char == ")":
                if closer != ")":
                    raise ScriptError("there is a ')' with nothing to close")
                self.pos += 1
                return
            if char in ";&|" and not self.text.startswith("&>", self.pos):
                self._operator()
                continue
            self._command()

    def _operator(self) -> None:
        for operator in ("&&", "||", "|&", ";;", ";|", ";&", "|", ";", "&"):
            if self._take(operator):
                break
        if operator in (";;", ";|", ";&"):
            raise ScriptError(f"'{operator}' stands outside a case")
        if operator == "&" and self.text.startswith(("!", "|"), self.pos):
            raise ScriptError("'&!' and '&|' are one sign in zsh and two in other shells; write '&' and a new line")
        self._new_line = False
        self._after_pipe = operator in ("|", "|&")
        if operator == "|&":
            self._not_in_sh("|&")
        if operator in ("|&", "&"):
            self.plain = False
        self.line.append(operator)

    def _command(self) -> None:
        if self._new_line and self.line and self.line[-1] not in ("|", "&&", "||", ";"):
            self.plain = False
        self._new_line = False
        if self.text.startswith("((", self.pos):
            end = self._arithmetic_end(self.pos + 2)
            if end is not None:
                self._after_pipe = False
                self._not_in_sh("(( ))")
                self.plain = False
                self._arithmetic(self.pos + 2, end)
                return
        if self.text[self.pos] == "(":
            self._piped_group = self._piped_group or self._after_pipe
            self.plain = False
            self.pos += 1
            self._nested()
            return
        self._simple_command()

    def _nested(self) -> None:
        """The inside of ``( )`` and ``$( )``, up to its bracket."""
        if self.depth >= MAX_DEPTH:
            raise ScriptError("it is nested too deeply")
        # A heredoc opened outside ends outside: its text would be read as commands in here.
        self._refuse_pending()
        self.plain = False
        self.depth += 1
        start = self.pos
        folder, groups, self._groups, self._defining = self._folder, self._groups, [], False
        self.read_list(")")
        self._folder, self._groups = folder, groups
        if not self.text[start:self.pos - 1].strip():
            raise ScriptError("'()' is empty here; a function is written name() { ...; }")
        self._refuse_pending()
        self.depth -= 1

    def _simple_command(self) -> None:
        command = ScriptCommand()
        started = False
        while True:
            self._blanks()
            if self.pos >= len(self.text) or self.text[self.pos] in "\n;|)":
                break
            if self.text[self.pos] == "&" and not self.text.startswith("&>", self.pos):
                break
            if self.text[self.pos] == "#":
                self._comment()
                break
            if self._redirect(command):
                started = True
                continue
            if not command.words and self._assignment():
                started = command.sets_variables = True
                continue
            if self.text[self.pos] == "(":
                raise ScriptError(
                    "a '(' stands where a word does; quote it, and write no glob qualifiers or short loop forms"
                )
            word = self._word(arrays=bool(command.words) and command.words[0].text in _DECLARING)
            bare = not word.quoted and not word.computed
            if bare and not started and self._reserved(word.text):
                self._piped_group = self._piped_group or self._after_pipe
                return
            if bare and word.text in ("{", "}"):
                raise ScriptError(f"'{word.text}' has to stand where a command starts: put a ';' or a new line before it")
            if bare and not command.words and word.text[:1] in ("{", "}"):
                raise ScriptError("'{' and '}' need spaces around them")
            if bare and not started and self._defines(word.text):
                return
            started = True
            command.words.append(word)
            self.line.append(word)
        if command.words or command.targets or command.has_input:
            command.folder = self._folder
            command.piped = self._after_pipe or self._piped_group
            self._after_pipe = False
            self.script.commands.append(command)
            self._change_folder(command.words)

    def _change_folder(self, words: list[Word]) -> None:
        name = words[0].text if words and not words[0].computed else ""
        if name not in ("cd", "pushd", "popd"):
            return
        target = words[1] if len(words) == 2 and name != "popd" else _UNKNOWN
        # "cd -" and "cd +1" go back to a folder the text does not name.
        if not target.computed and target.text[:1] in ("-", "+", ""):
            target = _UNKNOWN
        self._folder = (*self._folder, target)

    def _reserved(self, word: str) -> bool:
        """Handles a word of the shell's own grammar; False when ``word`` is a command's name."""
        if word in _SEPARATORS:
            self.plain = False
            if word == "{":
                self._groups.append(self._folder if self._defining else None)
            elif word == "}" and self._groups:
                self._folder = self._groups.pop() or self._folder
            self._defining = False
            if word == "time":
                self._blanks()
                if self._at_word("-p"):
                    self.pos += 2
            return True
        if word in ("for", "select"):
            self._for()
        elif word == "case":
            self._case()
        elif word == "[[":
            self._not_in_sh("[[ ]]")
            self._test()
        elif word == "function":
            self._not_in_sh("'function'")
            self._blanks()
            self._function(self._literal("a function's name"))
            self._blanks()
            if self._take("("):
                self._blanks()
                if not self._take(")"):
                    raise ScriptError("a function's brackets are empty: name()")
        else:
            return False
        self.plain = False
        return True

    def _defines(self, name: str) -> bool:
        """``name() ...``: what follows is read as the next command."""
        if not self.text.startswith("(", self.pos) and not re.compile(r"[ \t]+\([ \t]*\)").match(self.text, self.pos):
            return False
        self._blanks()
        self.pos += 1
        self._blanks()
        if not self._take(")"):
            raise ScriptError(f"a '(' follows '{name}'; quote it")
        self._function(name)
        self.plain = False
        return True

    def _function(self, name: str) -> None:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", name):
            raise ScriptError(f"'{name}' is not a plain function name")
        self.script.functions.add(name)
        self._defining = True

    def _for(self) -> None:
        self._blanks()
        if self.text.startswith("((", self.pos):
            end = self._arithmetic_end(self.pos + 2)
            if end is None:
                raise ScriptError("the '((' of a for loop has no '))'")
            self._arithmetic(self.pos + 2, end)
            return
        name = self._literal("a loop's variable")
        if not _NAME.fullmatch(name):
            raise ScriptError(f"'{name}' is not a variable name")
        self.script.assigned.add(name)
        self._gap()
        if not self._at_word("in"):
            if self.text.startswith("(", self.pos):
                raise ScriptError("a for loop is written: for x in a b; do ...; done")
            return
        self.pos += 2
        while True:
            self._blanks()
            if self.pos >= len(self.text) or self.text[self.pos] in ";\n":
                return
            word = self._word()
            if not word.quoted and word.text in ("{", "}"):
                raise ScriptError("a for loop is written: for x in a b; do ...; done")
            self.script.values.append(word.text)
            self.script.given.append((name, word, False))

    def _case(self) -> None:
        self._blanks()
        self._word()
        self._gap()
        if not self._at_word("in"):
            raise ScriptError("a case is written: case x in a) ...;; esac")
        self.pos += 2
        while True:
            self._gap()
            if self._at_word("esac"):
                self.pos += 4
                return
            self._take("(")
            while True:
                self._blanks()
                self._word()
                self._blanks()
                if self._take(")"):
                    break
                if not self._take("|"):
                    raise ScriptError("a case pattern is not closed with ')'")
            self.read_list(";;")

    def _test(self) -> None:
        """``[[ ... ]]``: no command in it but the ones its words substitute."""
        words: list[Word] = []
        while True:
            self._gap(comments=False)
            if self.pos >= len(self.text):
                raise ScriptError("']]' is missing")
            if self._at_word("]]"):
                self.pos += 2
                if any(word.text in _COMPUTING_TESTS for word in words):
                    self.script.computes = "a number test"
                    self.script.values += [word.text for word in words]
                return
            char = self.text[self.pos]
            if char in "#;":
                raise ScriptError(f"'{char}' inside [[ ]] has to be quoted")
            if char in "()<>&|" and not self.text.startswith(("<(", ">("), self.pos):
                self.pos += 1
                continue
            words.append(self._word())

    # -- the parts of a simple command ----------------------------------------

    def _redirect(self, command: ScriptCommand) -> bool:
        match = _REDIRECT.match(self.text, self.pos)
        if match is None:
            return False
        start = self.pos
        descriptor, operator = match.group(1), match.group(2)
        self.pos = match.end()
        if operator in ("&>", "&>>", "<<<") or descriptor is not None and descriptor.startswith("{"):
            self._not_in_sh(operator)
        if self.text.startswith("!", self.pos):
            raise ScriptError(f"'{operator}!' is not the same in every shell; use '>|'")
        self._blanks()
        if self.pos >= len(self.text) or self.text[self.pos] in "\n;&|()" or self.text[self.pos] in "<>" and not (
            self.text.startswith(("<(", ">("), self.pos)
        ):
            raise ScriptError(f"nothing follows '{operator}'")
        if operator in ("<<", "<<-"):
            end = _HEREDOC_END.match(self.text, self.pos)
            if end is None or end.end() < len(self.text) and self.text[end.end()] not in _WORD_END:
                raise ScriptError("a heredoc's end word has to be a plain word, or one in quotes: <<'EOF'")
        word = self._word()
        feeds_input = operator.startswith("<") and descriptor in (None, "0")
        if feeds_input and (command.stdin is not None or command.has_input):
            raise ScriptError("one command is given two inputs; the last one wins and hides the other")
        command.has_input = command.has_input or feeds_input
        # Text given to another descriptor is not what the command reads as its input.
        fed = command if feeds_input else ScriptCommand()
        if operator in ("<<", "<<-"):
            self._pending.append(_Heredoc(word.text, word.quoted, operator == "<<-", fed))
        elif operator == "<<<":
            fed.stdin = word
        elif not (operator in (">&", "<&") and re.fullmatch(r"\d+-?|-", word.text) and not word.computed):
            command.targets.append(word)
            if ">" in operator:
                command.writes.append((word, operator in (">>", "&>>", "<>")))
        written = self.text[start:self.pos].replace(" ", "").replace("\t", "")
        if descriptor == "2" and written in ("2>&1", "2>/dev/null"):
            self.line.append(written)
        else:
            self.plain = False
        return True

    def _assignment(self) -> bool:
        match = _ASSIGNMENT.match(self.text, self.pos)
        if match is None:
            return False
        self.plain = False
        self.script.assigned.add(match.group(1))
        if "[" in match.group():
            self.script.computes = "an array's index"
        self.pos = match.end()
        if self.text.startswith("(", self.pos):
            for item in self._array():
                self.script.given.append((match.group(1), item, False))
        elif self.pos < len(self.text) and (
            self.text[self.pos] not in _WORD_END or self.text.startswith(("<(", ">("), self.pos)
        ):
            word = self._word()
            self.script.values.append(word.text)
            self.script.given.append((match.group(1), word, match.group().endswith("+=")))
        return True

    def _array(self) -> list[Word]:
        items: list[Word] = []
        self._not_in_sh("an array")
        self.pos += 1
        while True:
            self._gap()
            if self.pos >= len(self.text):
                raise ScriptError("an array's ')' is missing")
            if self._take(")"):
                return items
            if self.text[self.pos] in ";&|(" or self.text[self.pos] in "<>" and not (
                self.text.startswith(("<(", ">("), self.pos)
            ):
                raise ScriptError(f"'{self.text[self.pos]}' inside an array has to be quoted")
            word = self._word()
            if word.text.startswith("["):
                self.script.computes = "an array's index"
            self.script.values.append(word.text)
            items.append(word)

    def _literal(self, what: str) -> str:
        word = self._word()
        if word.computed or word.quoted or not word.text:
            raise ScriptError(f"{what} has to be plain text")
        return word.text

    # -- words ----------------------------------------------------------------

    def _word(self, arrays: bool = False) -> Word:
        out: list[str] = []
        # The same text with every quoted character blanked: only bare ones expand.
        bare: list[str] = []
        head: str | None = None
        quoted = False
        start = self.pos
        parts: list[Part] = []

        def computed(part: Part = None) -> None:
            nonlocal head
            if head is None:
                head = "".join(out)
            bare.append("\0")
            parts.append(part)

        def literal_text(piece: str, *, plain: bool = False) -> None:
            out.append(piece)
            bare.append(piece if plain else "\0")
            parts.append(piece)

        while self.pos < len(self.text):
            char = self.text[self.pos]
            if char in "<>" and self.text.startswith("(", self.pos + 1):
                self._not_in_sh(f"{char}( )")
                self.plain = False
                self.pos += 2
                self._nested()
                computed()
            elif char == "(" and arrays and _ARRAY_HEAD.fullmatch("".join(bare)):
                # declare -a x=(...)
                self.plain = False
                name = "".join(bare).rstrip("+=")
                for item in self._array():
                    self.script.given.append((name, item, False))
                computed()
            elif char in _WORD_END:
                break
            elif char == "\\":
                following = self.text[self.pos + 1:self.pos + 2]
                self.pos += 2
                if following == "\n":
                    raise ScriptError("put a space before the \\ that ends a line")
                quoted = True
                literal_text(following)
            elif char == "'":
                end = self.text.find("'", self.pos + 1)
                if end < 0:
                    raise ScriptError("a ' is not closed")
                quoted = True
                piece = self.text[self.pos + 1:end]
                self._quoted_lines(piece)
                literal_text(piece)
                self.pos = end + 1
            elif char == '"':
                quoted = True
                bare.append("\0")
                for part in self._double():
                    literal_text(part) if isinstance(part, str) else computed(part)
            elif char == "$":
                found = self._dollar(in_double=False)
                if isinstance(found, str):
                    quoted = quoted or found != "$"
                    literal_text(found)
                else:
                    computed(found)
            elif char == "`":
                self._backtick(in_double=False)
                computed()
            else:
                literal_text(char, plain=True)
                self.pos += 1
        if self.pos == start:
            raise ScriptError(f"'{self.text[start:start + 1]}' stands where a word is expected")
        plain = "".join(bare)
        if plain not in ("{", "}") and plain.count("{") != plain.count("}"):
            # zsh takes the "}" of "ls}" for the end of a group, and what follows it for a command.
            raise ScriptError("a '{' or '}' that is part of a word has to be quoted")
        if head is None and (plain.startswith("~") or _BRACES.search(plain)):
            head = plain[:1] if plain.startswith("~") else ""
            parts = [None]
        text = "".join(out)
        return Word(text, head is not None, head or "", bool(_GLOB.search(plain)), quoted, tuple(parts))

    def _double(self) -> list[Part]:
        """The parts of a "..." string."""
        self.pos += 1
        out: list[Part] = []
        while self.pos < len(self.text):
            char = self.text[self.pos]
            if char == '"':
                self.pos += 1
                self._quoted_lines("".join(part for part in out if isinstance(part, str)))
                return out
            if char == "\\":
                following = self.text[self.pos + 1:self.pos + 2]
                self.pos += 2
                if following != "\n":
                    out.append(following if following in '$`"\\' else "\\" + following)
            elif char == "$":
                out.append(self._dollar(in_double=True))
            elif char == "`":
                self._backtick(in_double=True)
                out.append(None)
            else:
                out.append(char)
                self.pos += 1
        raise ScriptError('a " is not closed')

    def _dollar(self, in_double: bool) -> Part:
        """Reads one ``$`` form: literal text, a variable, or None for any other expansion."""
        rest = self.text[self.pos + 1:self.pos + 2]
        if self.text.startswith("\\\n", self.pos + 1):
            raise ScriptError("a $ at the end of a continued line joins the next one")
        if self.text.startswith("$((", self.pos):
            end = self._arithmetic_end(self.pos + 3)
            if end is not None:
                self._arithmetic(self.pos + 3, end)
                return NUMBER
        if rest == "(":
            self.plain = False
            self.pos += 2
            self._nested()
            return None
        if rest == "{":
            self.pos += 2
            return self._braced_parameter(in_double)
        if rest == "[":
            raise ScriptError("write arithmetic as $(( )), not $[ ]")
        if rest in ("'", '"') and not in_double:
            self._not_in_sh(f"${rest} {rest}")
        if rest == "'" and not in_double:
            return self._ansi_string()
        if rest == '"' and not in_double:
            self.pos += 1
            self.plain = False
            parts = self._double()
            return "".join(parts) if all(isinstance(part, str) for part in parts) else None
        match = _PARAMETER.match(self.text, self.pos + 1)
        if match is not None:
            self.pos = match.end()
            return NUMBER if match.group() in ("#", "?", "$", "!") else Variable(match.group())
        self.pos += 1
        return "$" if not rest or rest in _LONE_DOLLAR_ENDS else None

    def _ansi_string(self) -> str | None:
        """``$'...'``: literal text unless an escape spells a character out."""
        end = self.pos + 2
        while end < len(self.text) and self.text[end] != "'":
            end += 2 if self.text[end] == "\\" else 1
        if end >= len(self.text):
            raise ScriptError("a $' is not closed")
        piece = self.text[self.pos + 2:end]
        self._quoted_lines(piece)
        self.pos = end + 1
        if "\\" in piece:
            return None
        self.plain = False
        return piece

    def _braced_parameter(self, in_double: bool) -> Variable | None:
        name = _BRACED_NAME.match(self.text, self.pos)
        if name is None:
            raise ScriptError("only a variable may stand in ${ }: no flags, no commands")
        self.pos = name.end()
        if name.group(1) == "!" or name.group(3) and not re.fullmatch(r"\[(?:[@*]|-?\d+)\]", name.group(3)):
            self.script.computes = "an array's index or a name out of a variable"
        if self._take("}"):
            if name.group(1) == "#" or name.group(2) in ("#", "?", "$", "!"):
                return NUMBER
            return Variable(name.group(2)) if not name.group(1) else None
        part = _BRACED_SLICE.match(self.text, self.pos)
        if part is not None:
            if any(value and not re.fullmatch(r"-?\d+", value) for value in part.groups()):
                self.script.computes = "a slice"
            self.pos = part.end()
            return None
        operator = _BRACED_OPERATOR.match(self.text, self.pos)
        if operator is None:
            raise ScriptError(f"'${{{name.group()}{self.text[self.pos:self.pos + 2]}' is not a form every shell reads the same way")
        if operator.group().endswith("="):
            self.script.assigned.add(name.group(2))
        self.pos = start = operator.end()
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise ScriptError("it is nested too deeply")
        self._braced_text(in_double)
        self.depth -= 1
        if operator.group()[-1] not in "-=+" or name.group(1):
            return None
        default = self.text[start:self.pos - 1].replace('"', "").replace("'", "")
        if re.search(r"[$`\\]", default):
            return None
        return Variable(name.group(2), default)

    def _braced_text(self, in_double: bool) -> None:
        """The text after an operator, up to the ``}``."""
        while self.pos < len(self.text):
            char = self.text[self.pos]
            if char == "}":
                self.pos += 1
                return
            if self.text.startswith(("<(", ">(", "=(", "\\\n"), self.pos):
                raise ScriptError("inside ${ } a shell may run what stands in brackets; compute it before")
            if char == "\\":
                self.pos += 2
            elif char == "$":
                self._dollar(in_double=True)
            elif char == "`":
                self._backtick(in_double)
            elif char == '"':
                self._double()
            elif char == "'":
                # Inside "${x:-'a'}" a ' is text in one shell and a quote in another: the same as long as it holds no sign.
                end = self.text.find("'", self.pos + 1)
                if end < 0 or in_double and re.search(r"[}$`\"\\]", self.text[self.pos + 1:end]):
                    raise ScriptError("a ' inside ${ } cannot be read with certainty")
                self.pos = end + 1
            else:
                self.pos += 1
        raise ScriptError("a ${ is not closed")

    def _backtick(self, in_double: bool) -> None:
        end = self.pos + 1
        while end < len(self.text) and self.text[end] != "`":
            end += 2 if self.text[end] == "\\" else 1
        if end >= len(self.text):
            raise ScriptError("a ` is not closed")
        inner = re.sub(r'\\([\\`$"])' if in_double else r"\\([\\`$])", r"\1", self.text[self.pos + 1:end])
        self._refuse_pending()
        reader = _Reader(inner, self.script, self.depth + 1, self.posix)
        reader._folder = self._folder
        reader.read_list("")
        self.pos = end + 1

    # -- arithmetic -----------------------------------------------------------

    def _arithmetic_end(self, start: int) -> int | None:
        """Where the ``))`` of ``((`` opened before ``start`` stands; None when this is no arithmetic."""
        depth = 1
        for index in range(start, len(self.text)):
            char = self.text[index]
            if char in "\"'\\#`":
                # A quoted bracket would end the arithmetic in one reading and not in the other.
                if char == "#" and index and self.text[index - 1] in "0123456789{$":
                    continue
                return self._no_quotes_in_arithmetic(start, index)
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    return index if self.text.startswith("))", index) else None
        return None

    def _no_quotes_in_arithmetic(self, start: int, index: int) -> None:
        if ";" in self.text[start:index] or "\n" in self.text[start:index]:
            return
        raise ScriptError("quotes inside (( )) cannot be read with certainty; compute the value before it")

    def _arithmetic(self, start: int, end: int) -> None:
        text = self.text[start:end]
        if re.search(r"[A-Za-z_$]", re.sub(r"\b0[xX][0-9A-Fa-f]+|\$\{?#", "", text)):
            self.script.computes = "arithmetic"
        self._expansions(text)
        self.pos = end + 2

    def _expansions(self, text: str) -> bool:
        """Reads the commands ``text`` substitutes, as inside a "..." string; whether it expands anything."""
        inner = _Reader(text, self.script, self.depth + 1, self.posix)
        inner._folder = self._folder
        found = False
        while inner.pos < len(text):
            char = text[inner.pos]
            if char == "\\":
                inner.pos += 2
            elif char == "$":
                found = not isinstance(inner._dollar(in_double=True), str) or found
            elif char == "`":
                inner._backtick(in_double=False)
                found = True
            else:
                inner.pos += 1
        return found

    # -- blanks, comments, heredocs -------------------------------------------

    def _blanks(self) -> None:
        while self.pos < len(self.text):
            if self.text[self.pos] in _BLANKS:
                self.pos += 1
            elif self.text.startswith("\\\n", self.pos):
                self.pos += 2
            else:
                return

    def _comment(self) -> None:
        end = self.text.find("\n", self.pos)
        self.pos = len(self.text) if end < 0 else end

    def _gap(self, comments: bool = True) -> None:
        """Blanks, comments and new lines, with the heredocs that begin after a new line."""
        while True:
            self._blanks()
            if self.pos >= len(self.text):
                return
            if self.text[self.pos] == "\n":
                self.pos += 1
                self._new_line = True
                self._heredocs()
            elif comments and self.text[self.pos] == "#":
                self._comment()
            else:
                return

    def _heredocs(self) -> None:
        pending, self._pending = self._pending, []
        for here in pending:
            body = self._heredoc_body(here)
            computed = not here.quoted and self._expansions(body)
            here.command.stdin = Word(body, computed=computed, quoted=here.quoted)

    def _heredoc_body(self, here: _Heredoc) -> str:
        lines: list[str] = []
        joined = False
        while self.pos < len(self.text):
            end = self.text.find("\n", self.pos)
            line = self.text[self.pos:] if end < 0 else self.text[self.pos:end]
            self.pos = len(self.text) if end < 0 else end + 1
            if here.strip_tabs:
                line = line.lstrip("\t")
            if line == here.delimiter:
                if joined:
                    raise ScriptError(f"a \\ at the end of a line hides the heredoc's '{here.delimiter}'")
                return "".join(f"{item}\n" for item in lines)
            lines.append(line)
            trailing = len(line) - len(line.rstrip("\\"))
            joined = not here.quoted and trailing % 2 == 1
        raise ScriptError(f"the heredoc's '{here.delimiter}' is missing")

    def _refuse_pending(self) -> None:
        if self._pending:
            raise ScriptError("a heredoc has to start on the next line, before any other bracket or quote opens")

    def _quoted_lines(self, piece: str) -> None:
        if "\n" in piece:
            self._refuse_pending()

    def _not_in_sh(self, form: str) -> None:
        """A plain sh reads some forms of bash and zsh as other commands: there ``[[ a || rm x ]]`` runs rm."""
        if self.posix:
            raise ScriptError(f"{form} is not a form of sh")

    # -- small steps ----------------------------------------------------------

    def _take(self, token: str) -> bool:
        if not self.text.startswith(token, self.pos):
            return False
        self.pos += len(token)
        return True

    def _at_word(self, word: str) -> bool:
        end = self.pos + len(word)
        return self.text.startswith(word, self.pos) and (end >= len(self.text) or self.text[end] in _WORD_END)
