# -*- coding: utf-8 -*-
"""Which shell runs scripts, and how PowerShell's are read: zsh, bash, sh; on Windows MSYS2, then PowerShell."""
from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from kernel.context.system_context import current_sandbox_context
from kernel.sandbox import script_shells
from kernel.sandbox.command_policy import RiskLevel
from kernel.sandbox.powershell_reader import needs_powershell, plan_powershell
from kernel.sandbox.script_commands import COMPUTED, ScriptError
from kernel.sandbox.script_shells import ScriptShell, script_shell, windows_shell
from kernel.sandbox.terminal import HardDenyError, TerminalExecutor
from kernel.sandbox.terminal_env import system_exec_path
from kernel.tests.conftest import requires_posix
from kernel.tests.test_permission_policy import write_policy


def install(folder: Path, *names: str) -> str:
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        program = folder / (f"{name}.exe" if os.name == "nt" else name)
        program.write_text("", encoding="utf-8")
        program.chmod(0o755)
    return str(folder)


def msys2(root: Path, *names: str) -> Path:
    install(root / "usr" / "bin", *names)
    (root / "msys2_shell.cmd").write_text("", encoding="utf-8")
    (root / "usr" / "bin" / "msys-2.0.dll").write_text("", encoding="utf-8")
    return root


@requires_posix
@pytest.mark.parametrize(("installed", "chosen"), [
    (("sh", "bash", "zsh"), "zsh"), (("sh", "bash"), "bash"), (("sh",), "sh"), ((), None),
])
def test_zsh_then_bash_then_sh(tmp_path, monkeypatch, installed, chosen):
    path = install(tmp_path, *installed)
    monkeypatch.setattr(script_shells, "system_exec_path", lambda: path)

    found = script_shell.__wrapped__()

    assert (found and found.name) == chosen


def test_msys2_comes_before_powershell_on_windows(tmp_path):
    system = install(tmp_path / "system", "pwsh", "powershell")
    root = msys2(tmp_path / "msys64", "bash", "sh")

    found = windows_shell([tmp_path / "absent", root], system)

    assert (found.name, found.msys2) == ("bash", root)


def test_a_folder_that_only_looks_like_msys2_is_passed_over(tmp_path):
    system = install(tmp_path / "system", "powershell")
    install(tmp_path / "Git" / "usr" / "bin", "bash", "sh")

    assert windows_shell([tmp_path / "Git"], system).name == "powershell"


def test_the_new_powershell_comes_before_the_old_one(tmp_path):
    assert windows_shell([], install(tmp_path, "powershell", "pwsh")).name == "pwsh"
    assert windows_shell([], str(tmp_path / "nothing")) is None


def test_the_model_is_told_which_shell_reads_its_scripts(monkeypatch):
    monkeypatch.setattr("kernel.context.system_context.script_shell", lambda: ScriptShell("zsh", Path("/usr/bin")))
    assert current_sandbox_context("bubblewrap", False) == "bubblewrap, net denied; run_shell runs scripts in zsh"

    monkeypatch.setattr("kernel.context.system_context.script_shell", lambda: None)
    assert current_sandbox_context("bubblewrap", False) == "bubblewrap, net denied"


# -- PowerShell: read by its own parser, so these need one -------------------------------------------------


@pytest.fixture(scope="module")
def powershell() -> ScriptShell:
    path = os.pathsep.join([system_exec_path(), os.environ.get("PATH", "")])
    for name in ("pwsh", "powershell"):
        found = shutil.which(name, path=path)
        if found:
            return ScriptShell(name, Path(found).parent)
    pytest.skip("PowerShell is not installed")


def test_every_command_of_a_powershell_script_is_listed(powershell):
    text = (
        "function Show($p) { Get-Content $p }\n"
        "foreach ($f in Get-ChildItem *.txt) { if ($f.Length -gt 1) { git log -1 \"$f\" | Select-Object -First 1 } }\n"
        "$x = $(npm test); Show a.txt > out.txt; & python -m pytest -q"
    )

    plan = plan_powershell(text, powershell)

    argvs = [item.argv for item in plan.invocations]
    for expected in (("Get-Content", COMPUTED), ("Get-ChildItem", "*.txt"), ("git", "log", "-1", COMPUTED),
                     ("Select-Object", "-First", "1"), ("npm", "test"), ("Show", "a.txt"), ("python", "-m", "pytest", "-q")):
        assert expected in argvs
    assert [item.writes for item in plan.invocations if item.writes] == [(("out.txt", False, None),)]
    assert "Show" in plan.functions
    assert plan.built_in == {"Get-Content", "Get-ChildItem", "Select-Object"}


@pytest.mark.parametrize(("text", "why"), [
    ("Remove-Item a", "delete_file"), ("if (1) { rm -r a }", "delete_file"), ("iex 'ls'", "code"),
    ("Invoke-Expression $x", "code"), ("& $cmd", "run time"), ("& ('r' + 'm') a", "run time"), ("Set-Alias ls rm", "means"),
    ("Start-Process cmd", "program by its name"), ("powershell -enc AAAA", "program by its name"),
    ("$env:PATH = 'evil'; ls", "decides what runs"), ("${function:ls} = { 1 }", "decides what runs"),
    ("$ExecutionContext.InvokeCommand.InvokeScript('ls')", "decides what runs"),
    ("[IO.File]::Delete('a')", "PowerShell's commands"), ("[scriptblock]::Create('ls')", "PowerShell's commands"),
    ("(Get-Item a).Delete()", "Delete"), ("{ ls }.Invoke()", "Invoke"), ("$x.$name()", "run time"),
    ("Set-ItemProperty HKCU:\\Software a b", "registry"), ("git --% log", "--%"), ("using module ./evil.psm1", "using"),
    ("if (", ""), ("Restart-Computer", "computer"), ("gci a | % Delete", "every item"),
    ("New-Item -Path Alias:zap -Value Remove-Item; zap a", "Alias:"), ("Set-Item Function:ls { 1 }", "Function:"),
    ("Set-Item Env:PATH evil", "Env:"), ("$p='Alias:zap'; New-Item $p -Value a; zap b", "Alias:"), ("(New-Object -ComObject WScript.Shell).Run('a')", "Run"),
    ("New-Object Net.WebClient", "program by its name"), ("Invoke-CimMethod Win32_Process Create", "program by its name"),
    ("Invoke-Command -FilePath a.ps1", "another file"), ("(Get-Process a).Kill()", "Kill"),
])
def test_what_hides_a_command_from_the_list_is_refused(powershell, text, why):
    with pytest.raises(ScriptError) as error:
        plan_powershell(text, powershell)

    assert why.casefold() in str(error.value).casefold()


def test_reading_a_powershell_script_runs_nothing_of_it(powershell, tmp_path):
    marker = tmp_path / "ran"

    plan_powershell(f"Set-Content '{marker}' x; $a = $(Set-Content '{marker}' y)", powershell)

    assert not marker.exists()


def test_the_rules_of_a_lone_command_hold_in_a_powershell_script(powershell, tmp_path, monkeypatch):
    for module in ("script_shells", "terminal_script", "terminal_bindings"):
        monkeypatch.setattr(f"kernel.sandbox.{module}.script_shell", lambda: powershell)
    write_policy(tmp_path, deny=["npm publish"])
    executor = TerminalExecutor(tmp_path)

    def script(text: str) -> list[str]:
        return powershell.argv(text)

    for text, why in (("cat .env > a", "secret"), ("$x = $(git add .)", "command of its own"), ("node -e 1; ls", "Node"),
                      ("shutdown /s; ls", "forbidden")):
        with pytest.raises(HardDenyError, match=why):
            executor._hard_validate(script(text), tmp_path)
    assert executor._policy_decision(script("if (1) { npm publish }")) == "deny"
    assert executor._assess_risk(script("git push; ls"), "coder").risk is RiskLevel.DANGEROUS


@pytest.mark.parametrize(("line", "script"), [
    ("git status", False), ("python -m pytest -q", False), ("dir", False), ("type a.txt", False), ("echo 'a | b'", False),
    ("git commit -m \"a (b)\"", False), ("Get-ChildItem", True), ("git log | Select-Object -First 1", True),
    ("npm test; npm run lint", True), ("echo $env:USERNAME", True), ("echo \"$x\"", True), ("ls > a", True),
])
def test_one_program_with_its_arguments_needs_no_powershell(line, script):
    assert needs_powershell(line) is script
