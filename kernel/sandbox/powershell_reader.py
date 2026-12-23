# -*- coding: utf-8 -*-
"""Lists the commands of a PowerShell script without running it, for the checks ``script_commands`` serves.

PowerShell's own parser reads the text: nothing written here could follow its grammar as well. It runs in a separate
process that only parses. What the parser itself would load code for (``using``, ``configuration``) is refused before.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from kernel.sandbox.script_commands import COMPUTED, Invocation, ScriptError, ScriptPlan
from kernel.sandbox.terminal_rules import _WINDOWS_CMD_BUILTINS

if TYPE_CHECKING:
    from kernel.sandbox.script_shells import ScriptShell

_TIMEOUT_SECONDS = 30
_LOADS_WHILE_PARSED = re.compile(r"(?im)(?:^|[;{}(])\s*(?:using\s+(?:module|assembly|namespace)|configuration)\b")
_PARSE = r"""
$ErrorActionPreference = 'Stop'
$utf8 = [Text.UTF8Encoding]::new($false)
[Console]::InputEncoding = $utf8; [Console]::OutputEncoding = $utf8
$tokens = $null; $errors = $null
$ast = [Management.Automation.Language.Parser]::ParseInput([Console]::In.ReadToEnd(), [ref]$tokens, [ref]$errors)
function Word($node) {
  if ($node -is [Management.Automation.Language.StringConstantExpressionAst]) { return [string]$node.Value }
  if ($node -is [Management.Automation.Language.ConstantExpressionAst]) { return $node.Extent.Text }
  if ($node -is [Management.Automation.Language.CommandParameterAst]) {
    if ($null -eq $node.Argument) { return '-' + $node.ParameterName }
    $value = Word $node.Argument
    if ($null -eq $value) { return $null }
    return '-' + $node.ParameterName + ':' + $value
  }
  return $null
}
$commands = @(); $targets = @(); $texts = @(); $assigned = @(); $variables = @(); $functions = @(); $calls = @()
foreach ($node in $ast.FindAll({ $true }, $true)) {
  switch ($node.GetType().Name) {
    'CommandAst' { $commands += , @($node.CommandElements | ForEach-Object { , (Word $_) }) }
    'FileRedirectionAst' { $targets += , @((Word $node.Location), $node.Append) }
    'StringConstantExpressionAst' { $texts += [string]$node.Value }
    'ExpandableStringExpressionAst' { $texts += [string]$node.Value }
    'FunctionDefinitionAst' { $functions += $node.Name }
    'VariableExpressionAst' { $variables += $node.VariablePath.UserPath }
    'AssignmentStatementAst' { $assigned += $node.Left.Extent.Text }
    'InvokeMemberExpressionAst' {
      $type = if ($node.Static) { $node.Expression.Extent.Text } else { '' }
      $calls += , @($type, (Word $node.Member))
    }
  }
}
ConvertTo-Json -Compress -Depth 6 @{
  errors = @($errors | ForEach-Object { $_.Message }); commands = $commands; targets = $targets; texts = $texts
  assigned = $assigned; variables = $variables; functions = $functions; calls = $calls
}
"""

# Aliases and cmdlets by what they do; a name is compared in lower case.
_REFUSED: dict[str, str] = {
    **dict.fromkeys(("remove-item", "ri", "rm", "rmdir", "rd", "del", "erase"), "delete a file or folder with delete_file"),
    **dict.fromkeys(("invoke-expression", "iex", "add-type"), "it runs text as code; write the commands out"),
    **dict.fromkeys(("set-alias", "sal", "new-alias", "nal", "import-alias", "ipal", "import-module", "ipmo"),
                    "it changes what a command name means"),
    **dict.fromkeys(("start-process", "saps", "start", "invoke-item", "ii", "powershell", "pwsh", "wsl", "new-object",
                     "invoke-cimmethod", "icim", "invoke-wmimethod", "iwmi", "start-job", "sajb", "register-objectevent",
                     "register-engineevent", "register-wmievent", "register-cimindicationevent", "register-scheduledjob"),
                    "it hides what is started; call the program by its name"),
    **dict.fromkeys(("set-executionpolicy", "stop-computer", "restart-computer", "format-volume", "clear-disk",
                     "initialize-disk", "remove-partition"), "it changes the computer itself"),
}
_REFUSED_VARIABLES = re.compile(r"(?i)(?:env:(?:path|psmodulepath|pathext|comspec|git_.*)|function:.*|alias:.*|"
                                r"psdefaultparametervalues|executioncontext)")
_REGISTRY = re.compile(r"(?i)^(?:-\w+:)?(?:registry::|hk(?:lm|cu|cr|u|cc):|hkey_)")
# Drives whose "files" are names of commands and variables.
_NAME_DRIVES = re.compile(r"(?i)^(?:-\w+:)?(?:[\w.]+\\)?(?:alias|function|env|variable|wsman):")
_DRIVES = "the drives Alias:, Function: and Env: change what a name means; use $env:NAME to read a variable"
_FOR_EACH = frozenset({"%", "foreach", "foreach-object"})
_SAFE_TYPES = frozenset({
    "math", "string", "char", "int", "long", "double", "decimal", "bool", "datetime", "timespan", "guid", "convert",
    "regex", "version", "uri", "array", "text.encoding", "io.path", "console", "environment",
})
# Methods that only compute a value. An object of a file or a process has others that delete, start and stop.
_METHODS = frozenset({
    "tostring", "trim", "trimstart", "trimend", "split", "replace", "substring", "startswith", "endswith", "contains",
    "indexof", "lastindexof", "tolower", "toupper", "padleft", "padright", "insert", "join", "format", "compareto",
    "equals", "adddays", "addhours", "addminutes", "addseconds", "addmonths", "addyears", "containskey", "tochararray",
    "round", "floor", "ceiling", "abs", "min", "max", "pow", "sqrt", "parse", "tryparse", "match", "matches", "ismatch",
    "escape", "isnullorempty", "isnullorwhitespace", "newguid", "getfilename", "getextension", "getdirectoryname",
    "getfilenamewithoutextension", "combine", "getfullpath", "getbytes", "getstring", "tobase64string", "toint32",
    "getenvironmentvariable", "writeline", "write", "add", "count", "getenumerator",
})
_CMDLET = re.compile(r"[a-z]+-[a-z][a-z0-9]*")
_ALIASES = frozenset(
    "% ? ac cat cd chdir clc clear clhy cli clp cls clv cnsn compare copy cp cpi cpp cvpa dbp diff dir echo epal epcsv "
    "fc fhx fl foreach ft fw gal gbp gc gci gcm gcs gdr gi gin gjb gl gm gmo gp gps gpv group gu gv h help history icm "
    "ipcsv kill ls man md measure mi mkdir mount move mp mv ni ogv oh popd ps pushd pwd r rjb rni rnp rp rv rvpa select "
    "set shcm si sl sleep sls sort sp spjb spps sv tee type where write".split()
)


@dataclass(frozen=True, slots=True)
class _Parsed:
    errors: list[str]
    commands: list[list[str | None]]
    targets: list[tuple[str | None, bool]]
    texts: list[str]
    assigned: list[str]
    variables: list[str]
    functions: list[str]
    calls: list[list[str | None]]


def is_cmdlet(name: str) -> bool:
    """A command of PowerShell itself, not a program."""
    known = name.casefold()
    return known in _ALIASES or _CMDLET.fullmatch(known) is not None


def plan_powershell(text: str, shell: ScriptShell) -> ScriptPlan:
    """Every command of ``text``; ScriptError when it cannot be told or may not be."""
    if _LOADS_WHILE_PARSED.search(text):
        raise ScriptError("'using' and 'configuration' load code before the script runs; leave them out")
    parsed = _parse(text, shell)
    if parsed.errors:
        raise ScriptError(parsed.errors[0])
    for name in (*parsed.variables, *(item.lstrip("$").strip("{}") for item in parsed.assigned)):
        if _REFUSED_VARIABLES.fullmatch(name) and (name in parsed.variables and "executioncontext" in name.casefold()
                                                   or _is_assigned(name, parsed.assigned)):
            raise ScriptError(f"the variable '{name}' may not be set or used: it decides what runs")
    for type_name, method in parsed.calls:
        _check_call(type_name or "", method)
    invocations = [Invocation(_checked(words)) for words in parsed.commands]
    if any(_NAME_DRIVES.match(text) for text in parsed.texts):
        raise ScriptError(_DRIVES)
    names = {item.argv[0] for item in invocations}
    invocations += [
        Invocation((), (target or COMPUTED,), writes=((target or COMPUTED, append, None),)) for target, append in parsed.targets
    ]
    # PowerShell calls a function by its name in any case.
    defined = {name.casefold() for name in parsed.functions}
    functions = frozenset(parsed.functions) | {name for name in names if name.casefold() in defined}
    return ScriptPlan(tuple(invocations), functions, frozenset(name for name in names if is_cmdlet(name)))


def needs_powershell(line: str) -> bool:
    """Whether ``line`` is more than one program with its arguments (or one of cmd's few built-ins)."""
    outside_quotes = re.sub(r"'[^']*'|\"[^\"$`]*\"", "q", line)
    if re.search(r"[\n|&;<>(){}$`@*?\[\]]", outside_quotes):
        return True
    name = line.split(maxsplit=1)[0] if line.strip() else ""
    return name.casefold() not in _WINDOWS_CMD_BUILTINS and is_cmdlet(name) and shutil.which(name) is None


def _is_assigned(name: str, assigned: list[str]) -> bool:
    return any(re.search(rf"\$\{{?{re.escape(name)}\b", item, re.IGNORECASE) for item in assigned)


def _check_call(type_name: str, method: str | None) -> None:
    if method is None:
        raise ScriptError("a method is known only at run time; write its name")
    if type_name:
        plain = type_name.strip("[]").casefold().removeprefix("system.")
        if plain not in _SAFE_TYPES:
            raise ScriptError(f"'{type_name}::{method}' reaches past PowerShell's commands; use a command for it")
    if method.casefold() not in _METHODS:
        raise ScriptError(f"the method '{method}' can run or delete what the text does not show; use a command for it")


def _checked(words: list[str | None]) -> tuple[str, ...]:
    name = words[0] if words else None
    if not name:
        raise ScriptError("the name of a command is known only at run time; write the name itself")
    known = name.casefold().removesuffix(".exe")
    if known in _REFUSED:
        raise ScriptError(f"'{name}' is not allowed in a script: {_REFUSED[known]}")
    if any(word == "--%" for word in words):
        raise ScriptError("'--%' stops PowerShell from reading the rest of the line; quote the arguments instead")
    if any(word is not None and _REGISTRY.match(word) for word in words):
        raise ScriptError("a script may not touch the Windows registry")
    if any(word is not None and _NAME_DRIVES.match(word) for word in words):
        raise ScriptError(_DRIVES)
    if known in _FOR_EACH and any(word is not None for word in words[1:]):
        raise ScriptError(f"'{name}' with the name of a member runs it on every item; write a block: {{ $_ }}")
    if any(word is not None and re.match(r"(?i)-(?:filep|computern|comobj)", word) for word in words):
        raise ScriptError("code from another file or computer is not shown here")
    return tuple(COMPUTED if word is None else word for word in words)


def _parse(text: str, shell: ScriptShell) -> _Parsed:
    program = shell.folder / (shell.name + (".exe" if os.name == "nt" else ""))
    try:
        done = subprocess.run(
            [str(program), "-NoProfile", "-NonInteractive", "-Command", _PARSE], input=text.encode("utf-8"),
            capture_output=True, timeout=_TIMEOUT_SECONDS, check=False,
        )
        document: Any = json.loads(done.stdout.decode("utf-8").strip().removeprefix("\ufeff"))
    except (OSError, subprocess.TimeoutExpired, ValueError) as error:
        raise ScriptError(f"PowerShell could not read it ({type(error).__name__})") from error
    # ConvertTo-Json turns a list of one element into the element in PowerShell 5.1.
    return _Parsed(
        errors=_strings(document["errors"]),
        commands=[item if isinstance(item, list) else [item] for item in _items(document["commands"])],
        targets=[(item[0], bool(item[1])) if isinstance(item, list) else (item, False) for item in _items(document["targets"])],
        texts=_strings(document["texts"]),
        assigned=_strings(document["assigned"]),
        variables=_strings(document["variables"]),
        functions=_strings(document["functions"]),
        calls=[item if isinstance(item, list) else [item, None] for item in _items(document["calls"])],
    )


def _items(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [] if value is None else [value]


def _strings(value: Any) -> list[str]:
    return [item for item in _items(value) if isinstance(item, str)]
