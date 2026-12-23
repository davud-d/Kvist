# -*- coding: utf-8 -*-
"""Static command rules: forbidden executables and operators, secret-token patterns, per-profile allowlists."""
from __future__ import annotations

import re
import shlex


# ---------------------------------------------------------------------------
# Operators that join whole commands into one line. Every command between them
# is validated, bound, risk-graded and approved exactly as if it ran alone, and
# the line reaches sh with every other token quoted: these four are the only
# part of sh's syntax it ever sees from a model.
# ---------------------------------------------------------------------------
CHAIN_OPERATORS: frozenset[str] = frozenset({"|", "&&", "||", ";"})


def is_chain(command: list[str]) -> bool:
    return any(token in CHAIN_OPERATORS for token in command)


# In the order they are looked for; the person's own "!" commands use the same order (agent/shell_mode.py).
SCRIPT_SHELLS = ("zsh", "bash", "sh")
# On Windows without MSYS2 (sandbox/script_shells.py).
POWERSHELLS = ("pwsh", "powershell")


def is_script(command: list[str] | tuple[str, ...]) -> bool:
    """An argv that hands a shell the text of a script: ``[shell, "-c", text]``, PowerShell's with ``-Command``."""
    return len(command) == 3 and (
        command[0] in SCRIPT_SHELLS and command[1] == "-c" or command[0] in POWERSHELLS and command[1] == "-Command"
    )


def split_chain(command: list[str]) -> tuple[list[list[str]], list[str]]:
    """The commands of a line and the operators between them; one command and none when it is no chain.

    A trailing ; only ends the line, as in sh. Read as an operator it would leave
    an empty command, and `find ... -exec rm {} ;` would be refused for that
    instead of for its -exec.
    """
    segments: list[list[str]] = [[]]
    operators: list[str] = []
    for token in command[:-1] if command[-1:] == [";"] else command:
        if token in CHAIN_OPERATORS:
            operators.append(token)
            segments.append([])
        else:
            segments[-1].append(token)
    return segments, operators


# The two stderr redirections models write out of habit ("pytest 2>&1 | tail", "ls x 2>/dev/null").
# The result reports stderr on its own anyway, so 2>&1 changes nothing the model reads, and
# 2>/dev/null only asks for that stderr to be left out. Refusing them cost runs whole retries;
# every other redirection still writes or reads a file behind the path checks, and stays refused.
_STDERR_MERGE = (("2>&1",), ("2", ">&", "1"))
_STDERR_DROP = (("2>/dev/null",), ("2>", "/dev/null"), ("2", ">", "/dev/null"))


def strip_stderr_redirects(command: list[str]) -> tuple[list[str], bool]:
    """The command without 2>&1 and 2>/dev/null, and whether stderr is to be left out."""
    kept: list[str] = []
    drop_stderr = False
    index = 0
    while index < len(command):
        merge = _redirect_at(command, index, _STDERR_MERGE)
        drop = _redirect_at(command, index, _STDERR_DROP)
        # The first token is the executable, never a redirection.
        if index and (merge or drop):
            drop_stderr = drop_stderr or bool(drop)
            index += merge or drop
            continue
        kept.append(command[index])
        index += 1
    return kept, drop_stderr


def _redirect_at(command: list[str], index: int, forms: tuple[tuple[str, ...], ...]) -> int:
    for form in forms:
        if tuple(command[index:index + len(form)]) == form:
            return len(form)
    return 0


# ``-m`` alone or after argument-less ``git commit`` letters (``-am``): the message is the next argument.
_GIT_MESSAGE_FLAG_RE = re.compile(r"-[aeqsvn]*m")


def git_message_values(args: list[str]) -> frozenset[int]:
    """Indexes of ``git commit`` arguments that are the message: prose git stores, never a path or shell text."""
    if args[:1] != ["commit"]:
        return frozenset()
    found: set[int] = set()
    index = 1
    while index < len(args) and args[index] != "--":
        token = args[index]
        if token == "--message" or _GIT_MESSAGE_FLAG_RE.fullmatch(token):
            found.add(index + 1)
            index += 2
            continue
        if token.startswith(("--message=", "-m")):
            found.add(index)
        index += 1
    return frozenset(found)


def chain_line(command: list[str]) -> str:
    """The line as sh runs it, and as the person and the classifier are shown it: operators bare, the rest quoted."""
    return " ".join(token if token in CHAIN_OPERATORS else shlex.quote(token) for token in command)


_SCRIPT_MARK = "│ "


def approval_line(command: list[str], folder: str) -> str:
    """What one approval is for: the line, and the folder it runs in when that is not the workspace's root.

    No argument can imitate the suffix: ``chain_line`` quotes a ``#``.
    A script is shown as it is written, not as one quoted argument nobody can read. Every line of it carries a mark
    only Kvist puts there, so no line of the script can pass for what Kvist says before or after it.
    """
    if is_script(command):
        where = f" in folder / в папке {shlex.quote(folder)}" if folder else ""
        text = "".join(f"\n{_SCRIPT_MARK}{line}" for line in re.split(r"\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]", command[2]))
        return f"{command[0]} script{where}, its lines are marked │ / скрипт {command[0]}, его строки отмечены │:{text}"
    line = chain_line(command)
    return f"{line}  # in folder / в папке: {shlex.quote(folder)}" if folder else line


# ---------------------------------------------------------------------------
# Executables that are unconditionally forbidden
# ---------------------------------------------------------------------------
_FORBIDDEN_EXECUTABLES: frozenset[str] = frozenset({
    # Deletion
    "rm", "rmdir", "del",
    # Privilege escalation
    "sudo", "su", "runas",
    # Destructive system commands
    "mkfs", "format", "dd",
    "shutdown", "reboot", "poweroff",
    # Plaintext remote access. ssh, scp and sftp are not here: they are DANGEROUS in
    # command_policy, so every run waits for the person, who reaches their own servers with them.
    "telnet", "ftp",
    # Windows registry
    "reg", "regedit",
    # Generic execution wrappers can otherwise hide a forbidden executable.
    "env", "xargs", "parallel", "nohup", "nice", "timeout", "setsid",
    "chroot", "unshare", "nsenter", "busybox", "toybox",
})

_RESTRICTED_EXTRA_FORBIDDEN: frozenset[str] = frozenset({
    "python", "python3", "py",
    "pytest", "pip", "pip3", "uv",
    "node", "npm", "npx", "pnpm", "yarn",
    "cmake", "ctest", "make",
    "cargo", "go", "java", "javac", "dotnet",
    "powershell", "pwsh", "cmd", "cmd.exe",
    "bash", "sh", "zsh", "fish",
    "ruby", "perl", "php",
})

# ---------------------------------------------------------------------------
# Shell operators forbidden as standalone arguments
# ---------------------------------------------------------------------------
# (; && || | are CHAIN_OPERATORS: allowed between commands, never inside one.)
_FORBIDDEN_OPERATORS: frozenset[str] = frozenset({
    ">", ">>", "<", "<<", "<<<", "2>", "2>>", "|&",
    # A one-string command splits "2>&1" into "2", ">&", "1".
    ">&", "&>", "&>>", ">|",
    "&",
})

# ---------------------------------------------------------------------------
# Regex for detecting command substitution and dangerous constructs
# inside arguments ($(…), `…`, ${…})
# ---------------------------------------------------------------------------
_SUBST_RE = re.compile(r"\$\(|`|\$\{")

# ---------------------------------------------------------------------------
# Secret material paths: forbidden as an argument of ANY command,
# including read-only ones (cat, grep, find, ...), relative or absolute.
# ---------------------------------------------------------------------------
_TOKEN_PATH_PREFIX = r"(?:(?<![A-Za-z0-9_.-])|(?<=-[A-Za-z]))"
_TOKEN_PATH_SUFFIX = r"(?=$|[\\/]|[^A-Za-z0-9_.-])"
_SECRET_TOKEN_RE = re.compile(
    rf"{_TOKEN_PATH_PREFIX}(?:\.env(?:\.[\w.-]*)?|\.ssh|\.aws|\.gnupg)"
    rf"{_TOKEN_PATH_SUFFIX}"
    rf"|{_TOKEN_PATH_PREFIX}(?:id_rsa|id_ed25519|id_ecdsa|credentials)"
    rf"{_TOKEN_PATH_SUFFIX}"
    r"|\.(?:pem|key|p12|pfx|crt)(?=$|[^A-Za-z0-9_.-])"
    rf"|{_TOKEN_PATH_PREFIX}(?:\.netrc|\.npmrc|\.pypirc|\.git-credentials)"
    rf"{_TOKEN_PATH_SUFFIX}"
    rf"|{_TOKEN_PATH_PREFIX}(?:\.kube|\.azure){_TOKEN_PATH_SUFFIX}"
    rf"|{_TOKEN_PATH_PREFIX}proc[\\/](?:self|\d+)[\\/]"
    rf"(?:environ|cmdline|mem|fd|root){_TOKEN_PATH_SUFFIX}",
    re.IGNORECASE,
)

_INTERNAL_TOKEN_RE = re.compile(
    rf"{_TOKEN_PATH_PREFIX}\.kvist{_TOKEN_PATH_SUFFIX}", re.IGNORECASE
)

# ---------------------------------------------------------------------------
# Allowed commands: common and platform-specific
# Value is a set of permitted subcommands; None = any arguments.
# ---------------------------------------------------------------------------
_COMMON_ALLOWED: dict[str, set[str] | None] = {
    "git": {
        "status", "diff", "diff-index", "rev-parse", "branch", "log",
        "show", "tag", "remote", "stash", "ls-files",
        "rev-list", "shortlog", "ls-tree", "merge-base", "show-ref",
    },
}

_DEV_COMMON_ALLOWED: dict[str, set[str] | None] = {
    "python": None,
    "python3": None,
    "py": None,
    "pytest": None,
    "pip": {
        "install", "list", "show", "freeze", "check", "search", "uninstall",
    },
    "pip3": {
        "install", "list", "show", "freeze", "check", "search", "uninstall",
    },
    "uv": None,
    "node": None,
    "npm": None,
    "npx": None,
    "pnpm": None,
    "yarn": None,
    "cmake": None,
    "ctest": None,
    "make": None,
    "cargo": None,
    "go": None,
    "java": None,
    "javac": None,
    "dotnet": None,
    "docker": None,
    "rg": None,
    "ffmpeg": None,
    "ffprobe": None,
    "systemctl": {
        "status",
        "is-active",
        "is-enabled",
        "list-units",
        "list-unit-files",
        "show",
    },
}

_UNIX_ALLOWED: dict[str, set[str] | None] = {
    "ls": None,
    "pwd": None,
    "cat": None,
    "head": None,
    "tail": None,
    "find": None,
    "grep": None,
    "wc": None,
    "echo": None,
    "which": None,
    "file": None,
    "uname": None,
    "diff": None,
    "sort": None,
    "uniq": None,
    "sed": None,
    "awk": None,
    "test": None,
}

_WINDOWS_ALLOWED: dict[str, set[str] | None] = {
    "dir": None,
    "cd": None,
    "type": None,
    "where": None,
    "echo": None,
    "findstr": None,
    "tree": None,
    "ver": None,
    "hostname": None,
    "whoami": None,
}

# Absolute paths that name no file content: `curl -o /dev/null` is an idiom,
# not an escape, and the sandbox provides its own /dev.
_HARMLESS_DEVICE_PATHS: frozenset[str] = frozenset({
    "/dev/null", "/dev/stdin", "/dev/stdout", "/dev/stderr",
})

_DEV_UNIX_ALLOWED: dict[str, set[str] | None] = {
    "bash": None,
    "sh": None,
    "hostnamectl": None,
    "lscpu": None,
    "free": None,
    "df": None,
    "lsblk": None,
    "lsusb": None,
    "lspci": None,
    "sysctl": None,
    "lshw": None,
    "mkdir": None,
    "fc-list": None,
}

_DEV_WINDOWS_ALLOWED: dict[str, set[str] | None] = {
    "cmd": None,
    "cmd.exe": None,
    "powershell": None,
    "pwsh": None,
    "where": None,
    "type": None,
    "dir": None,
    "tree": None,
    "hostname": None,
    "whoami": None,
}

# CMD built-in commands (no separate .exe, need cmd /c wrapper)
# "set" intentionally excluded: environment variable leakage is prohibited by prompt (section 22)
_WINDOWS_CMD_BUILTINS: frozenset[str] = frozenset({
    "dir", "cd", "type", "echo", "ver",
})

_WINDOWS_CMD_BUILTIN_RE: re.Pattern[str] = re.compile(r"^[A-Za-z0-9_.:\\\/\- ]+$")
_CMD_DANGEROUS_INLINE_RE: re.Pattern[str] = re.compile(r"(?:&&|\|\||>>|[&|<>;])")
_POWERSHELL_FILE_FLAGS: frozenset[str] = frozenset({"-file", "-f"})
_POWERSHELL_COMMAND_FLAGS: frozenset[str] = frozenset({"-command", "-c"})
_POWERSHELL_SAFE_FLAGS: frozenset[str] = frozenset({"-nologo", "-noninteractive", "-noprofile"})
_POWERSHELL_SAFE_FLAGS_WITH_VALUE: frozenset[str] = frozenset({"-executionpolicy"})
_SCRIPT_EXTENSIONS: dict[str, tuple[str, ...]] = {
    "bash": (".sh",),
    "sh": (".sh",),
    "powershell": (".ps1",),
    "pwsh": (".ps1",),
    "cmd": (".bat", ".cmd"),
    "cmd.exe": (".bat", ".cmd"),
}
_TERMINAL_PROFILES: frozenset[str] = frozenset({"restricted", "dev"})

_FALLBACK_READ_ONLY_EXECUTABLES: frozenset[str] = frozenset({
    "ls", "dir", "pwd", "cat", "head", "tail", "echo", "whoami", "which",
    "where", "file", "uname", "hostname", "wc", "grep", "sort", "uniq",
    "diff", "test", "tree", "ver", "findstr", "type", "find",
})
