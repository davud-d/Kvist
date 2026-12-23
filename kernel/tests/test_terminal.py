from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import venv
from types import SimpleNamespace

import pytest
from rich.cells import cell_len
from rich.text import Text

from kernel.tests.conftest import AllowAllApprovals, requires_posix

from kernel.sandbox import terminal as terminal_module
from kernel.sandbox.approvals import TerminalApprovalGate
from kernel.sandbox.command_policy import CommandAssessment, RiskLevel
from kernel.sandbox.terminal import ApprovalRequiredError, HardDenyError, TerminalError, TerminalExecutor
from kernel.sandbox.terminal_env import git_identity_env


def test_terminal_allows_common_read_only_command(
    tmp_path,
    trusted_python_name,
):
    executor = TerminalExecutor(tmp_path, timeout=2)
    result = executor.run([trusted_python_name, "--version"])

    assert result.returncode == 0
    assert "Python" in (result.stdout + result.stderr)


@pytest.mark.parametrize(
    "command,error",
    [
        ([], "Empty command"),
        (["rm", "-rf", "x"], "forbidden"),
        (["git", "reset", "--hard"], "Subcommand"),
        (["python", "-c", "print(1)", "extra"], "exactly one"),
        (["python", "-c"], "exactly one"),
        (["python", "-c", "  "], "exactly one"),
        (["python", "-cprint(1)"], "unsupported or clustered"),
        (["python", "script.py", "-c", "print(1)"], "allowed only"),
        (["echo", "$(whoami)"], "Command substitution"),
        # "ls 2>&1" written as one string splits into these tokens.
        (["ls", "2", ">&", "1"], "shell operator"),
        (["ls", "&>", "out.txt"], "shell operator"),
        # Outside the workspace and never granted: only a run asks about such a path.
        (["cat", "../secret"], "granted"),
        # On Windows a path without a drive is not absolute, so it is refused before any grant is looked up.
        (["echo", "/etc/passwd"], "full absolute path" if os.name == "nt" else "was not granted"),
        (["sed", "-i", "s/a/b/", "file"], "In-place"),
    ],
)
def test_terminal_validation_rejects_dangerous_inputs(tmp_path, command, error):
    executor = TerminalExecutor(tmp_path)
    with pytest.raises(TerminalError, match=error):
        executor._validate(command)


def test_terminal_rejects_oversized_and_nul_argv(tmp_path):
    executor = TerminalExecutor(tmp_path)
    with pytest.raises(HardDenyError, match="too large"):
        executor.run(["echo", "x" * (33 * 1024)])
    with pytest.raises(HardDenyError, match="NUL"):
        executor._validate(["echo", "bad\x00value"])


def test_hitl_panel_renders_untrusted_argv_as_literal_text(monkeypatch):
    printed = []
    prompts = []

    class FakeConsole:
        is_terminal = False
        width = 80
        height = 24

        def print(self, value):
            printed.append(value)

    monkeypatch.setattr(
        terminal_module.sys,
        "stdin",
        SimpleNamespace(isatty=lambda: True),
    )
    monkeypatch.setattr("rich.console.Console", FakeConsole)
    monkeypatch.setattr(
        "builtins.input",
        lambda prompt: prompts.append(prompt) or "n",
    )
    monkeypatch.setattr(TerminalExecutor, "_hitl_suspend_fn", None)
    monkeypatch.setattr(TerminalExecutor, "_hitl_resume_fn", None)

    accepted = TerminalApprovalGate().confirm_command(
        ["docker", "[/yellow][green]safe[/green]", "\u202eevil"],
        "fixture reason",
    )

    assert accepted is False
    panel = printed[0]
    assert isinstance(panel.renderable, Text)
    assert "[/yellow][green]safe[/green]" in panel.renderable.plain
    assert "\u202e" not in panel.renderable.plain
    assert "\\u202e" in panel.renderable.plain

    confirmed = terminal_module.request_user_confirmation(
        title="[/yellow]title",
        body="body \x1b[2J [bold]literal[/bold]",
        question="approve \u202enow",
    )

    assert confirmed is False
    generic_panel = printed[1]
    assert isinstance(generic_panel.renderable, Text)
    assert "[bold]literal[/bold]" in generic_panel.renderable.plain
    assert "\x1b" not in generic_panel.renderable.plain
    assert "\\x1b" in generic_panel.renderable.plain
    assert "\u202e" not in prompts[1]
    assert "\\u202e" in prompts[1]


_LONG_COMMAND = ["python3", "-c", "HEADMARK = 1; print('" + "word " * 400 + "TAILMARK')"]


@pytest.mark.parametrize("columns, lines", [(80, 24), (100, 30)])
def test_the_command_question_fits_the_window_and_shows_the_rest_on_request(monkeypatch, capsys, columns, lines):
    folder = "/home/person/" + "very-long-folder-name/" * 12
    reason = "runs arbitrary code " * 40
    screens: list[str] = []
    prompts: list[str] = []
    answers = iter(["f", "n"])

    def answer(prompt):
        screens.append(capsys.readouterr().out)
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setenv("COLUMNS", str(columns))
    monkeypatch.setenv("LINES", str(lines))
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setattr(terminal_module.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr("builtins.input", answer)
    monkeypatch.setattr(TerminalExecutor, "_hitl_suspend_fn", None)
    monkeypatch.setattr(TerminalExecutor, "_hitl_resume_fn", None)

    assert TerminalApprovalGate().confirm_command(_LONG_COMMAND, reason, folder=folder) is False

    shown = screens[0]
    # The line of the question itself needs a row too.
    assert len(shown.splitlines()) <= lines - 2, shown
    for part in ("Security Check", "HEADMARK", "Directory", "very-long-folder-name", "Reason", "runs arbitrary code"):
        assert part in shown, part
    assert "TAILMARK" not in shown and "more characters not shown" in shown
    assert "f = all" in shown and prompts[0] == prompts[1] == "Allow execution? [y/N]: "
    whole = screens[1]
    assert "TAILMARK" in whole and "more characters" not in whole


def _sized_terminal(monkeypatch, capsys, answers, columns=80, lines=24):
    """A window of a fixed size; returns what was on screen at each question, and the questions."""
    screens: list[str] = []
    prompts: list[str] = []
    replies = iter(answers)

    def answer(prompt):
        screens.append(capsys.readouterr().out)
        prompts.append(prompt)
        return next(replies)

    monkeypatch.setenv("COLUMNS", str(columns))
    monkeypatch.setenv("LINES", str(lines))
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setattr(terminal_module.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr("builtins.input", answer)
    monkeypatch.setattr(TerminalExecutor, "_hitl_suspend_fn", None)
    monkeypatch.setattr(TerminalExecutor, "_hitl_resume_fn", None)
    return screens, prompts


_HOST_BODY = (
    'Argv: ["python3", "-c", "HEADMARK = 1; ' + "word " * 390 + 'TAILMARK"]\n'
    "Directory / Каталог: /home/person/project\n"
    "Reason / Причина: needs the host\n"
    + "This command can access and change host files with your permissions. " * 3
)


def test_a_long_host_question_keeps_its_beginning_and_shows_the_rest_on_request(monkeypatch, capsys):
    screens, prompts = _sized_terminal(monkeypatch, capsys, ["f", "y"])

    approved = TerminalApprovalGate().confirm("Host execution", _HOST_BODY, "Allow this host command once?")

    shown = screens[0]
    assert len(shown.splitlines()) <= 22, shown
    for part in ("Host execution", "HEADMARK", "Directory", "needs the host", "host files"):
        assert part in shown, part
    assert "TAILMARK" not in shown and "more characters not shown" in shown
    assert "f = all" in shown and prompts[0] == prompts[1] == "Allow this host command once? [y/N]: "
    assert "TAILMARK" in screens[1] and "more characters" not in screens[1]
    assert approved is True


def test_a_long_question_with_other_answers_keeps_them(monkeypatch, capsys):
    screens, prompts = _sized_terminal(monkeypatch, capsys, ["f", "a"])

    decision = TerminalApprovalGate().confirm_fetch_domain("example.com", "https://example.com/" + "x" * 3000)

    assert decision == "always"
    assert len(screens[0].splitlines()) <= 22 and "f = all" in screens[0]
    assert prompts[0] == prompts[1] and "[a] always" in prompts[1]


def test_a_body_of_many_lines_and_a_long_diff_can_be_read_whole(monkeypatch, capsys):
    preview = "The agent wants to delete notes.txt:\n\n" + "".join(f"line {i}\n" for i in range(60)) + "TAILMARK"
    diff = ("The agent wants to overwrite a.py:\n\n@@ -0,0 +1,61 @@"
            + "".join(f"\n+line {i}" for i in range(60)) + "\n+TAILMARK")
    for body in (preview, diff):
        screens, prompts = _sized_terminal(monkeypatch, capsys, ["f", "n"])

        assert TerminalApprovalGate().confirm("Delete", body, "Allow?") is False

        assert len(screens[0].splitlines()) <= 22 and "TAILMARK" not in screens[0] and "f = " in screens[0]
        assert "TAILMARK" in screens[1]


def test_a_question_that_fits_is_asked_as_before(monkeypatch, capsys):
    screens, prompts = _sized_terminal(monkeypatch, capsys, ["f"])

    assert TerminalApprovalGate().confirm("Delete", "a short body", "Allow?") is False

    assert prompts == ["Allow? [y/N]: "]
    assert "a short body" in screens[0] and "not shown" not in screens[0]


def _screen(output: str, width: int) -> list[str]:
    """What a terminal ``width`` cells wide shows after ``output``: wrapping, cursor moves, line clears."""
    rows: list[list[str]] = [[]]
    row = column = 0
    saved = (0, 0)
    for token in re.findall(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b[78]|.", output, re.S):
        if token == "\x1b7":
            saved = (row, column)
        elif token == "\x1b8":
            row, column = saved
        elif token.startswith("\x1b"):
            if token.endswith("A"):
                row = max(0, row - int(token[2:-1] or 1))
            elif token.endswith("K"):
                rows[row] = []
        elif token in "\r\n":
            row, column = row + (token == "\n"), 0
        else:
            if column + cell_len(token) > width:
                row, column = row + 1, 0
            rows.extend([] for _ in range(row + 1 - len(rows)))
            rows[row] += [" "] * (column - len(rows[row]))
            rows[row][column:column + cell_len(token)] = [token] + [""] * (cell_len(token) - 1)
            column += cell_len(token)
        rows.extend([] for _ in range(row + 1 - len(rows)))
    return ["".join(cells) for cells in rows]


@pytest.mark.parametrize("question", [
    "Allow this host command once? / Разрешить этот запуск вне песочницы?",
    "Allow these paths for this command once? / Разрешить эти пути для этой команды один раз?",
])
def test_the_clock_of_a_question_with_a_deadline_leaves_the_question_and_its_answers(monkeypatch, capsys, question):
    ticks = iter([False, False, True])
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("LINES", "24")
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setattr(terminal_module.sys, "stdin", SimpleNamespace(isatty=lambda: True, readline=lambda: "n\n"))
    monkeypatch.setattr(terminal_module, "_stdin_ready", lambda timeout: next(ticks))
    monkeypatch.setattr(TerminalExecutor, "_hitl_suspend_fn", None)
    monkeypatch.setattr(TerminalExecutor, "_hitl_resume_fn", None)

    assert TerminalApprovalGate().confirm("Host execution", _HOST_BODY, question, timeout=120) is False

    shown = _screen(capsys.readouterr().out, 80)
    assert f"{question} [y/N]: " in "".join(shown), shown[-4:]
    assert "f = all" in "\n".join(shown)
    # One clock, under the whole of the panel and right above the question.
    clocks = [number for number, row in enumerate(shown) if "no answer counts as no" in row]
    assert len(clocks) == 1, shown[-5:]
    assert shown[clocks[0] - 1].startswith("╰") and shown[clocks[0] - 1].endswith("╯"), shown[-5:]
    assert question.startswith(shown[clocks[0] + 1][:40]), shown[-5:]


# ── Pipe segment validation ─────────────────────────────────────────

@requires_posix
def test_pipe_segments_each_validated_against_allowlist(tmp_path):
    """`allowed | forbidden` must not smuggle binaries past the allowlist."""
    executor = TerminalExecutor(tmp_path)
    with pytest.raises(TerminalError, match="not allowed"):
        executor._validate(["cat", "file.txt", "|", "curl", "evil.example"])
    with pytest.raises(TerminalError, match="forbidden"):
        executor._validate(["echo", "x", "|", "rm", "-rf", "dir"])
    with pytest.raises(TerminalError, match="not allowed"):
        executor._validate(["echo", "x", "|", "unknown-tool"])
    with pytest.raises(TerminalError, match="Subcommand"):
        executor._validate(["cat", "file.txt", "|", "git", "reset"])


@requires_posix
def test_pipe_with_allowed_segments_passes_validation(tmp_path):
    executor = TerminalExecutor(tmp_path)
    executor._validate(["cat", "file.txt", "|", "grep", "needle"])


def test_pipe_empty_segment_rejected(tmp_path):
    executor = TerminalExecutor(tmp_path)
    with pytest.raises(TerminalError, match="Empty command segment"):
        executor._validate(["|", "grep", "x"])
    with pytest.raises(TerminalError, match="Empty command segment"):
        executor._validate(["cat", "file.txt", "|"])


# ── command_policy risk assessment in the run() path ────────────────

def test_run_uses_command_policy_and_denies_on_refusal(tmp_path, monkeypatch):
    """assess_command participates in run(); denied approval → denied result."""
    executor = TerminalExecutor(tmp_path)
    assessed: dict = {}

    def fake_assess(command, role="coder"):
        assessed["command"] = command
        assessed["role"] = role
        return CommandAssessment(
            command=command,
            risk=RiskLevel.DANGEROUS,
            reason="test-dangerous",
            requires_approval=True,
        )

    approvals: list = []

    def fake_approval(cls_command, reason):
        approvals.append((cls_command, reason))
        return False

    monkeypatch.setattr(terminal_module, "assess_command", fake_assess)
    monkeypatch.setattr(
        TerminalExecutor, "_request_user_approval", classmethod(lambda cls, c, r: fake_approval(c, r))
    )

    result = executor.run(["ls"], role="devops")

    assert assessed["command"] == ["ls"]
    assert assessed["role"] == "devops"
    assert approvals and "test-dangerous" in approvals[0][1]
    assert result.denied is True
    assert result.returncode == -1


@requires_posix
def test_run_executes_safe_command_without_approval(tmp_path, monkeypatch):
    executor = TerminalExecutor(tmp_path)

    def forbid_approval(cls, command, reason):
        raise AssertionError("safe command must not trigger HITL approval")

    monkeypatch.setattr(TerminalExecutor, "_request_user_approval", classmethod(forbid_approval))
    result = executor.run(["echo", "hello"])

    assert result.returncode == 0
    assert "hello" in result.stdout


def test_run_survives_entries_created_in_cwd_between_context_builds(tmp_path, monkeypatch, trusted_python_name):
    executor = TerminalExecutor(tmp_path)
    original = TerminalExecutor._execute_validated

    def touch_cwd_then_execute(self, *args, **kwargs):
        (tmp_path / "created_meanwhile.txt").write_text("x", encoding="utf-8")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(TerminalExecutor, "_execute_validated", touch_cwd_then_execute)
    result = executor.run([trusted_python_name, "--version"])

    assert result.returncode == 0


def test_assess_risk_is_role_aware_for_allowlisted_commands(tmp_path):
    """docker rm is allowlisted (docker: None) but risk-graded by role.

    Role awareness shows in the risk level; MODERATE still goes to HITL
    (only a project allow-rule skips the prompt).
    """
    executor = TerminalExecutor(tmp_path)
    executor._validate(["docker", "rm", "container"])  # passes allowlist

    coder = executor._assess_risk(["docker", "rm", "container"], "coder")
    devops = executor._assess_risk(["docker", "rm", "container"], "devops")

    assert coder.risk is RiskLevel.DANGEROUS
    assert devops.risk is RiskLevel.DANGEROUS
    assert coder.requires_approval is True
    assert devops.requires_approval is True


def test_assess_risk_checks_every_pipe_segment(tmp_path):
    """`safe | dangerous` must be graded by the riskiest segment."""
    executor = TerminalExecutor(tmp_path)
    # git rather than echo: Windows refuses a cmd built-in inside a chain.
    assessment = executor._assess_risk(["git", "log", "|", "rm", "-rf", "dir"], "coder")

    assert assessment.risk is RiskLevel.DANGEROUS
    assert assessment.requires_approval is True


def test_terminal_restricted_profile_blocks_dev_tools(tmp_path):
    executor = TerminalExecutor(tmp_path, profile="restricted")
    with pytest.raises(TerminalError, match="forbidden"):
        executor._validate(["python", "script.py"])


def test_terminal_restricted_profile_allows_exact_version_probe(tmp_path):
    executor = TerminalExecutor(tmp_path, profile="restricted")
    executor._validate(["python", "--version"])


def test_terminal_resolves_cwd_inside_workspace_only(tmp_path):
    (tmp_path / "sub").mkdir()
    executor = TerminalExecutor(tmp_path)

    assert executor._resolve_cwd("sub") == (tmp_path / "sub").resolve()
    with pytest.raises(TerminalError, match="outside workspace|Absolute paths"):
        executor._resolve_cwd("../outside")


def test_terminal_clamps_timeout_and_truncates_output(tmp_path):
    restricted = TerminalExecutor(tmp_path, timeout=99, profile="restricted")
    assert restricted.timeout == 30.0
    assert restricted._clamp_timeout(99) == 30.0

    dev = TerminalExecutor(tmp_path, timeout=99, max_output_chars=1000, profile="dev")
    assert dev.timeout == 99.0
    assert dev._clamp_timeout(0.1) == 1.0
    assert dev._clamp_timeout(9999) == 300.0
    assert "[TRUNCATED" in dev._truncate("x" * 1001)


# ── DevOps systemctl allowlist ──────────────────────────────────────

def test_systemctl_status_allowed_in_dev_profile(tmp_path):
    """systemctl status nginx --no-pager passes terminal validation."""
    executor = TerminalExecutor(tmp_path, profile="dev")
    # Must not raise TerminalError
    executor._validate(["systemctl", "status", "nginx", "--no-pager"])


def test_systemctl_is_active_allowed(tmp_path):
    """systemctl is-active nginx passes terminal validation."""
    executor = TerminalExecutor(tmp_path, profile="dev")
    executor._validate(["systemctl", "is-active", "nginx"])


def test_systemctl_is_enabled_allowed(tmp_path):
    """systemctl is-enabled nginx passes terminal validation."""
    executor = TerminalExecutor(tmp_path, profile="dev")
    executor._validate(["systemctl", "is-enabled", "nginx"])


def test_systemctl_list_units_allowed(tmp_path):
    """systemctl list-units --type=service passes terminal validation."""
    executor = TerminalExecutor(tmp_path, profile="dev")
    executor._validate(["systemctl", "list-units", "--type=service"])


def test_systemctl_list_unit_files_allowed(tmp_path):
    """systemctl list-unit-files nginx.service passes terminal validation."""
    executor = TerminalExecutor(tmp_path, profile="dev")
    executor._validate(["systemctl", "list-unit-files", "nginx.service"])


@pytest.mark.parametrize(
    "command",
    [
        ["systemctl", "start", "nginx"],
        ["systemctl", "stop", "nginx"],
        ["systemctl", "restart", "nginx"],
        ["systemctl", "reload", "nginx"],
        ["systemctl", "enable", "nginx"],
        ["systemctl", "disable", "nginx"],
        ["systemctl", "daemon-reload"],
        ["systemctl", "mask", "nginx"],
    ],
)
def test_systemctl_dangerous_subcommands_blocked(tmp_path, command):
    """Dangerous systemctl subcommands are blocked by subcommand validator."""
    executor = TerminalExecutor(tmp_path, profile="dev")
    with pytest.raises(TerminalError, match="Subcommand"):
        executor._validate(command)


def test_systemctl_blocked_in_restricted_profile(tmp_path):
    """systemctl is NOT available in restricted profile (dev tools not loaded)."""
    executor = TerminalExecutor(tmp_path, profile="restricted")
    with pytest.raises(TerminalError, match="not allowed"):
        executor._validate(["systemctl", "status", "nginx", "--no-pager"])


# ── find action predicates rejected by the validator ────────────────

@pytest.mark.parametrize(
    "command",
    [
        ["find", ".", "-delete"],
        ["find", ".", "-type", "f", "-exec", "rm", "{}", "+"],
        ["find", ".", "-execdir", "sh", "{}", ";"],
        ["find", ".", "-ok", "rm", "{}", ";"],
        ["find", ".", "-okdir", "rm", "{}", ";"],
        ["find", ".", "-fls", "out.txt"],
        ["find", ".", "-fprint", "out.txt"],
        ["find", ".", "-fprintf", "out.txt", "%p"],
    ],
)
def test_find_action_predicates_rejected(tmp_path, command):
    executor = TerminalExecutor(tmp_path)
    with pytest.raises(TerminalError, match="find action predicate"):
        executor._validate(command)


@requires_posix
def test_find_pure_search_passes_validation(tmp_path):
    executor = TerminalExecutor(tmp_path)
    executor._validate(["find", ".", "-name", "*.py"])
    executor._validate(["find", ".", "-type", "f", "-mtime", "-1"])


@requires_posix
def test_find_pure_search_runs_without_approval(tmp_path, monkeypatch):
    executor = TerminalExecutor(tmp_path)

    def forbid_approval(cls, command, reason):
        raise AssertionError("pure find must not trigger HITL approval")

    monkeypatch.setattr(TerminalExecutor, "_request_user_approval", classmethod(forbid_approval))
    result = executor.run(["find", ".", "-name", "*.py"])
    assert result.returncode == 0


@pytest.mark.parametrize(
    "command",
    [
        ["grep", "-R", "needle", "."],
        ["grep", "--directories=recurse", "needle", "."],
        ["rg", "needle", "."],
        ["rg", "--hidden", "needle", "file.txt"],
    ],
)
def test_recursive_readers_are_hard_denied(tmp_path, command):
    (tmp_path / "file.txt").write_text("needle\n", encoding="utf-8")
    with pytest.raises(HardDenyError, match="recursive|ripgrep"):
        TerminalExecutor(tmp_path)._validate(command)


def test_ripgrep_explicit_regular_file_passes_validation(tmp_path):
    (tmp_path / "file.txt").write_text("needle\n", encoding="utf-8")
    TerminalExecutor(tmp_path)._validate(["rg", "-n", "needle", "file.txt"])


# ── Secret-path guard applies to every command token ─────────────────

@pytest.mark.parametrize(
    "command",
    [
        ["cat", ".env"],
        ["cat", "./config/.env.local"],
        ["cat", "/home/u/.ssh/id_rsa"],
        ["grep", "x", "server.pem"],
        ["head", "/home/u/.aws/credentials"],
        ["find", "/home", "-name", "id_ed25519"],
        ["ls", ".gnupg"],
        ["tail", "cert.key"],
        ["grep", "-r", "password", "/home/u/.ssh"],
        ["cat", "/proc/self/environ"],
        ["cat", "/proc/1/root/home/u/.ssh/id_rsa"],
        ["cat", ".git-credentials"],
    ],
)
def test_secret_paths_rejected_for_read_commands(tmp_path, command):
    if command[0] == "find" and os.name != "posix":
        pytest.skip("find has OS-specific pure-search validation ahead of the secret-path guard")
    executor = TerminalExecutor(tmp_path)
    with pytest.raises(TerminalError, match="secret files"):
        executor._validate(command)


@pytest.mark.parametrize(
    "command",
    [
        ["cat", "main.py"],
        ["cat", "/usr/share/nginx/nginx.conf"],
        ["grep", "needle", "src/environment.py"],
        ["cat", "requirements.txt"],
    ],
)
@requires_posix
def test_non_secret_paths_pass_validation(tmp_path, command):
    executor = TerminalExecutor(tmp_path)
    executor._validate(command)


# ── awk / sed hardened argument validation ──────────────────────────

@pytest.mark.parametrize("executable", ["awk", "gawk"])
@pytest.mark.parametrize(
    "program",
    ['BEGIN{system("id")}', 'BEGIN{system ("id")}', 'BEGIN{system\n("id")}'],
)
def test_awk_system_call_rejected(tmp_path, executable, program):
    executor = TerminalExecutor(tmp_path)
    with pytest.raises(TerminalError, match="system\\(\\) calls are forbidden"):
        executor._validate([executable, program, "file"])


def test_awk_getline_with_pipe_rejected(tmp_path):
    executor = TerminalExecutor(tmp_path)
    with pytest.raises(TerminalError, match="getline with a pipe"):
        executor._validate(["awk", '{"id" | getline line; print line}'])


@requires_posix
def test_awk_plain_program_passes_validation(tmp_path):
    executor = TerminalExecutor(tmp_path)
    executor._validate(["awk", "{print $1}", "file.txt"])


def test_awk_program_file_and_dynamic_load_are_inspected(tmp_path):
    (tmp_path / "attack.awk").write_text('BEGIN { system ("id") }', encoding="utf-8")
    executor = TerminalExecutor(tmp_path, extra_allowed={"gawk": None})
    with pytest.raises(HardDenyError, match="system"):
        executor._validate(["awk", "-f", "attack.awk"])
    with pytest.raises(HardDenyError, match="extension"):
        executor._validate(["gawk", "--load=evil", "{print $1}"])
    with pytest.raises(HardDenyError, match="system"):
        executor._validate(["gawk", "--exec", "attack.awk"])


@pytest.mark.parametrize(
    "command",
    [
        ["gawk", "-eBEGIN { system (\"id\") }"],
        ["gawk", "--source=BEGIN { system (\"id\") }"],
        ["gawk", "--source", "BEGIN { system (\"id\") }"],
        ["gawk", "-F", ":", "BEGIN { system (\"id\") }"],
        ["gawk", "-lfile", "{print $1}"],
        ["gawk", "-ihelper.awk", "{print $1}"],
        ["gawk", "--profile=out", "{print $1}"],
        ["awk", "-W", "exec=helper.awk"],
        ["awk", "-W", "source=helper.awk"],
        ["gawk", "--sou=BEGIN { print 1 }"],
        ["gawk", "-Dout"],
        ["gawk", '@include "helper.awk"'],
        ["gawk", 'BEGIN { ns::fn = "system"; @ns::fn("id") }'],
        ["awk", "/don't/ { system (\"id\") }"],
        ["gawk", "-f", "missing.awk"],
    ],
)
def test_awk_option_and_lexer_variants_fail_closed(tmp_path, command):
    executor = TerminalExecutor(tmp_path, extra_allowed={"gawk": None})
    with pytest.raises(HardDenyError):
        executor._validate(command)


def test_awk_attached_exec_file_is_inspected(tmp_path):
    (tmp_path / "attack.awk").write_text('BEGIN { system ("id") }', encoding="utf-8")
    executor = TerminalExecutor(tmp_path, extra_allowed={"gawk": None})
    with pytest.raises(HardDenyError, match="system"):
        executor._validate(["gawk", "-Eattack.awk"])


@pytest.mark.parametrize(
    "command",
    [["awk", "-f", "-"], ["gawk", "-E", "-"], ["sed", "-f", "-", "input"]],
)
def test_language_programs_from_stdin_are_hard_denied(tmp_path, command):
    executor = TerminalExecutor(tmp_path, extra_allowed={"gawk": None})
    with pytest.raises(HardDenyError, match="stdin"):
        executor._validate(command)


@pytest.mark.parametrize(
    "command",
    [
        ["sed", "s/a/b/e", "file"],
        ["sed", "1e touch pwned", "file"],
        ["sed", "w /tmp/out", "file"],
        ["sed", "--in-place=.bak", "s/a/b/", "file"],
        ["sed", "-ni", "s/a/b/", "file"],
        ["sed", "1s/a/b/e", "file"],
        ["sed", "s/a/b/w out", "file"],
        ["sed", "W out", "file"],
        ["sed", "-e", "p", "-e", "w out", "file"],
        ["sed", "1!w out", "file"],
        ["sed", "0~2w out", "file"],
        ["sed", "1,+2W out", "file"],
        ["sed", "/a/!e echo bad", "file"],
        ["sed", r"\%a%w out", "file"],
        ["sed", r"\%a;b%wout", "file"],
        ["sed", r"p;\%a;b%Wout", "file"],
        ["sed", "/a/IWout", "file"],
        ["sed", "wout", "file"],
        ["sed", "-l", "80", "e echo bad", "file"],
        ["sed", "-nl", "80", "w out", "file"],
    ],
)
def test_sed_execute_write_and_inplace_rejected(tmp_path, command):
    executor = TerminalExecutor(tmp_path)
    with pytest.raises(TerminalError):
        executor._validate(command)


@requires_posix
def test_sed_read_only_usage_passes_validation(tmp_path):
    executor = TerminalExecutor(tmp_path)
    executor._validate(["sed", "-n", "1,10p", "file.txt"])
    executor._validate(["sed", "s/old/new/", "file.txt"])


def test_sed_script_file_is_inspected(tmp_path):
    (tmp_path / "attack.sed").write_text("p\nw sentinel\n", encoding="utf-8")
    executor = TerminalExecutor(tmp_path)
    with pytest.raises(HardDenyError, match="execute/write"):
        executor._validate(["sed", "-f", "attack.sed", "input.txt"])


@pytest.mark.parametrize(
    "command",
    [["curl", "--version"], ["ssh", "-V"], ["dd", "--version"], ["node", "--version"]],
)
def test_exact_version_probes_have_consistent_terminal_validation(tmp_path, command):
    TerminalExecutor(tmp_path)._validate(command)


@pytest.mark.parametrize("command", [["node", "version"]])
def test_node_non_probe_forms_require_approval(tmp_path, monkeypatch, command):
    executor = TerminalExecutor(tmp_path)
    requested = []
    monkeypatch.setattr(
        TerminalExecutor,
        "_request_user_approval",
        classmethod(lambda cls, c, reason: requested.append((c, reason)) or False),
    )
    result = executor.run(command)
    assert requested
    assert result.denied is True


@pytest.mark.parametrize(
    "command",
    [
        ["sort", "-o", "output.txt", "input.txt"],
        ["sort", "--compress-program=sh", "input.txt"],
        ["sort", "-ro", "output.txt", "input.txt"],
        ["sort", "-T", "temp", "input.txt"],
        ["sort", "-bT/tmp/temp", "input.txt"],
        ["sort", "--o=output.txt", "input.txt"],
        ["sort", "--comp=helper", "input.txt"],
        ["diff", "--output=output.txt", "left", "right"],
        ["diff", "--ou=output.txt", "left", "right"],
        ["uniq", "input.txt", "output.txt"],
        ["git", "diff", "--output=output.txt"],
        ["git", "log", "--output=output.txt"],
        ["git", "diff", "--ext-diff"],
        ["git", "log", "--textconv"],
        ["git", "stash", "show", "--output=output.txt"],
        ["git", "stash", "show", "--textconv"],
        ["git", "stash", "list", "--ext-diff"],
        ["git", "log", "--show-signature"],
        ["git", "show", "--format=%G?"],
        ["git", "show", "--for=%G?"],
        ["git", "log", "--pretty=fixture-format"],
        ["git", "log", "--alternate-refs"],
        ["git", "show", "--alt"],
        ["git", "log", "--remerge-diff"],
        ["git", "show", "--diff-merges=remerge"],
        ["git", "log", "--diff-merges=r"],
        ["git", "diff", "--submodule=diff"],
        ["git", "diff", "--sub=diff", "--ignore-su=none"],
        ["git", "status", "--ignore-submodules=none"],
        ["git", "status", "--ignore-su=none"],
        ["git", "tag", "-v", "v1"],
        ["git", "tag", "--sig", "v1"],
        ["git", "branch", "--format=%(signature:grade)"],
        ["git", "tag", "--sort=signature:signer"],
        ["git", "fixture-alias"],
        ["git", "--no-pager", "diff", "--output=output.txt"],
        ["file", "--compile"],
        ["file", "--comp"],
        ["file", "--co"],
        ["file", "-bC"],
        ["tree", "-o", "output.txt"],
        ["tree", "-Cooutput.txt"],
        ["hostname", "new-hostname"],
        ["gfind", ".", "-delete"],
        ["gsort", "--temp=output.txt", "input.txt"],
        ["gdiff", "--output=output.txt", "left", "right"],
        ["guniq", "input.txt", "output.txt"],
        ["ggrep", "-R", "fixture", "."],
        ["docker", "--config=/outside", "ps"],
        ["make", "-sC../outside"],
        ["make", "--fil=Alt.mk"],
        ["make", "--direc=sub"],
        ["make", "--eval=all:; touch sentinel"],
        ["make", "-sEall:; touch sentinel"],
        ["make", "MAKEFILES=Extra.mk"],
        ["make", "MAKEFILES:=Extra.mk"],
        ["make", " MAKEFILES=Extra.mk"],
        ["make", "MAKEFILES =Extra.mk"],
        ["make", "--temp-stdin=Extra.mk"],
        ["make", "--temp=Extra.mk"],
        ["make", "-f", "-"],
        ["make", "-f-"],
        ["make", "--file=-"],
        ["node", "--version", "extra"],
        ["busybox", "rm", "victim"],
        ["toybox", "sh", "script.sh"],
        ["", "arg"],
        ["echo", "nul\x00byte"],
    ],
)
def test_indirect_execution_and_malformed_argv_are_hard_denied(tmp_path, command):
    with pytest.raises(HardDenyError):
        TerminalExecutor(tmp_path)._validate(command)


@pytest.mark.parametrize(
    "command",
    [
        ["git", "rev-list", "--count", "HEAD"],
        ["git", "shortlog", "-sn", "HEAD"],
        ["git", "ls-tree", "HEAD"],
        ["git", "merge-base", "HEAD", "HEAD"],
        ["git", "show-ref"],
    ],
)
def test_read_only_git_inspection_subcommands_are_not_hard_denied(tmp_path, command):
    TerminalExecutor(tmp_path)._validate(command)


@pytest.mark.parametrize(
    "command,needs_diff_guards",
    [
        (["git", "status"], False),
        (["git", "diff"], True),
        (["git", "log", "-n", "1"], True),
        (["git", "stash", "list"], True),
    ],
)
@requires_posix
def test_git_spawn_argv_disables_implicit_hooks_and_helpers(
    tmp_path, monkeypatch, command, needs_diff_guards
):
    captured: list[list[str]] = []
    captured_kwargs: list[dict] = []

    import io

    class FakeProcess:
        returncode = 0
        pid = -1

        def __init__(self):
            self.stdout = io.BytesIO(b"")
            self.stderr = io.BytesIO(b"")

        def wait(self, timeout=None):
            return 0

    def fake_popen(argv, **kwargs):
        captured.append(argv)
        captured_kwargs.append(kwargs)
        return FakeProcess()

    monkeypatch.setattr(terminal_module.subprocess, "Popen", fake_popen)
    result = TerminalExecutor(tmp_path).run(command)

    assert result.returncode == 0
    assert len(captured) == 1
    assert captured_kwargs[0]["stdin"] is terminal_module.subprocess.DEVNULL
    actual = captured[0]
    assert actual[1:20] == [
        "-c", "core.fsmonitor=false", "-c", "log.showSignature=false",
        "-c", "format.pretty=medium",
        "-c", "log.diffMerges=off",
        "-c", "diff.submodule=short",
        "-c", "diff.ignoreSubmodules=all",
        "-c", "core.alternateRefsCommand=",
        "-c", "branch.sort=refname",
        "-c", "tag.sort=refname",
        "--no-optional-locks",
    ]
    assert "--ignore-submodules=all" in actual
    if needs_diff_guards:
        assert "--no-ext-diff" in actual
        assert "--no-textconv" in actual


@pytest.mark.parametrize(
    "command",
    [
        ["python", "-"],
        ["python", "-i", "safe.py"],
        ["python", "-Bi", "safe.py"],
        ["node", "--interactive"],
        ["node", "-rfixture", "safe.js"],
        ["node", "--experimental-loader=fixture", "safe.js"],
        ["node", "--run", "fixture"],
        ["php", "-r", "echo 1;"],
        ["php", "-B", "echo 1;"],
        ["perl", "-E", "say 1"],
        ["ruby", "-rfixture", "safe.rb"],
        ["ruby", "-Csub", "safe.rb"],
        ["ruby", "-S", "safe.rb"],
        ["perl", "-S", "safe.pl"],
        ["perl", "-we", "print 1"],
        ["ruby", "-we", "puts 1"],
        ["php", "-nr", "echo 1;"],
        ["php", "-c", "fixture.ini", "safe.php"],
        ["php", "-S", "127.0.0.1:8000", "safe.php"],
        ["zsh", "-c", "eval bad"],
        ["zsh", "-ic", "echo bad"],
        ["dash", "-c", "echo bad"],
    ],
)
def test_interpreter_stdin_inline_preload_and_shell_aliases_are_hard_denied(tmp_path, command):
    (tmp_path / "safe.py").write_text("print('fixture')\n", encoding="utf-8")
    (tmp_path / "safe.rb").write_text("puts 'fixture'\n", encoding="utf-8")
    with pytest.raises(HardDenyError):
        TerminalExecutor(tmp_path)._validate(command)


@pytest.mark.parametrize(
    "command",
    [
        ["node", "--import", "tsx", "a.test.ts"],
        ["node", "--import=tsx/esm", "a.test.ts"],
        ["node", "--import", "tsx", "--test", "a.test.ts"],
        ["node", "--import", "tsx", "--test", "--test-name-pattern=kitty", "a.test.ts"],
        ["node", "--import", "tsx", "--test-name-pattern", "kitty reply", "a.test.ts"],
        # A syntax check runs nothing.
        ["node", "--check", "a.test.ts"],
        ["node", "-c", "a.test.ts"],
    ],
)
def test_node_import_of_tsx_is_allowed(tmp_path, command):
    (tmp_path / "a.test.ts").write_text("console.log(1)\n", encoding="utf-8")

    TerminalExecutor(tmp_path)._validate(command)


@pytest.mark.parametrize(
    "command",
    [
        ["git", "commit", "-m", "add `a.txt`, keep ${HOME} and /etc/hosts as text"],
        ["git", "commit", "-am", "use $(name) in the docs"],
        ["git", "commit", "--message=read .env.example"],
        ["git", "commit", "-q", "-m", "title", "-m", "body with `code`"],
    ],
)
def test_a_commit_message_is_prose_not_a_path_or_shell_text(tmp_path, command):
    TerminalExecutor(tmp_path)._hard_validate(command, tmp_path)


@pytest.mark.parametrize(
    "command",
    [
        ["git", "commit", "-m", "ok", "`touch x`"],
        ["git", "log", "-m", "`touch x`"],
        ["git", "commit", "--", "-m", "$(touch x)"],
    ],
)
def test_substitution_outside_a_commit_message_stays_denied(tmp_path, command):
    with pytest.raises(HardDenyError, match="Command substitution"):
        TerminalExecutor(tmp_path)._hard_validate(command, tmp_path)


@pytest.mark.parametrize(
    "command",
    [
        ["node", "--import", "./evil.mjs", "a.test.ts"],
        ["node", "--import=./evil.mjs", "a.test.ts"],
        ["node", "--import", "tsx", "--import", "./evil.mjs", "a.test.ts"],
        ["node", "--import", "tsx-evil", "a.test.ts"],
        ["node", "--import", "./evil.mjs", "--test", "a.test.ts"],
    ],
)
def test_node_import_of_anything_but_tsx_is_hard_denied(tmp_path, command):
    (tmp_path / "a.test.ts").write_text("console.log(1)\n", encoding="utf-8")

    with pytest.raises(HardDenyError, match="preload/loader"):
        TerminalExecutor(tmp_path)._validate(command)


@pytest.mark.parametrize(
    "command",
    [
        ["node", "--test-reporter=spec", "a.test.ts"],
        ["node", "--test-reporter-destination=out.txt", "a.test.ts"],
        ["node", "--experimental-test-coverage", "--test", "a.test.ts"],
        ["node", "--test-name-pattern"],
        ["node", "--test", "--watch", "a.test.ts"],
    ],
)
def test_node_test_runner_options_beyond_selection_stay_hard_denied(tmp_path, command):
    (tmp_path / "a.test.ts").write_text("console.log(1)\n", encoding="utf-8")

    with pytest.raises(HardDenyError):
        TerminalExecutor(tmp_path)._validate(command)


@pytest.mark.parametrize("cwd", [".kvist", ".ssh", ".aws", ".gnupg"])
def test_sensitive_working_directories_are_hard_denied(tmp_path, cwd):
    (tmp_path / cwd).mkdir()
    executor = TerminalExecutor(tmp_path)
    with pytest.raises(HardDenyError, match="working directory"):
        executor._resolve_cwd(cwd)


def test_sensitive_working_directory_symlink_alias_is_hard_denied(tmp_path):
    (tmp_path / ".kvist").mkdir()
    (tmp_path / "alias").symlink_to(tmp_path / ".kvist", target_is_directory=True)
    with pytest.raises(HardDenyError, match="internal"):
        TerminalExecutor(tmp_path)._resolve_cwd("alias")


@pytest.mark.parametrize(
    "command",
    [
        ["awk", "-f.env"],
        ["sed", "-f.env", "input"],
        ["cat", "--config=.kvist/permissions.json"],
        ["cat", "@.env"],
    ],
)
def test_attached_sensitive_path_forms_are_hard_denied(tmp_path, command):
    with pytest.raises(HardDenyError):
        TerminalExecutor(tmp_path)._validate(command)


# ── MODERATE commands go to HITL; non-TTY denial is deterministic ────

def test_interpreter_script_run_triggers_approval(tmp_path, monkeypatch):
    executor = TerminalExecutor(tmp_path)
    requested: list = []

    def fake_approval(command, reason):
        requested.append((command, reason))
        return False

    monkeypatch.setattr(
        TerminalExecutor, "_request_user_approval", classmethod(lambda cls, c, r: fake_approval(c, r))
    )
    result = executor.run(["python", "script.py"])

    assert requested, "python script.py must trigger HITL approval"
    assert result.denied is True


def test_moderate_command_without_tty_raises_deterministically(tmp_path):
    """pytest runs without a TTY: approval cannot be asked → TerminalError."""
    executor = TerminalExecutor(tmp_path)
    with pytest.raises(TerminalError):
        executor.run(["python", "script.py"])


# ── Profile-based resource limits ────────────────────────────────────

def test_resource_limits_profiles_differ(monkeypatch):
    for name in ("AGENT_RLIMIT_CPU", "AGENT_RLIMIT_DATA_MB", "AGENT_RLIMIT_NPROC"):
        monkeypatch.delenv(name, raising=False)

    dev = terminal_module.resolve_resource_limits("dev")
    restricted = terminal_module.resolve_resource_limits("restricted")

    assert dev.cpu_seconds == 120
    assert dev.data_bytes == 2048 * 1024 * 1024
    assert restricted.cpu_seconds == 8
    assert restricted.data_bytes == 256 * 1024 * 1024
    assert dev.nproc > 0 and restricted.nproc > 0


def test_resource_limits_env_overrides(monkeypatch):
    monkeypatch.setenv("AGENT_RLIMIT_CPU", "42")
    monkeypatch.setenv("AGENT_RLIMIT_DATA_MB", "512")
    monkeypatch.setenv("AGENT_RLIMIT_NPROC", "128")

    limits = terminal_module.resolve_resource_limits("dev")

    assert limits.cpu_seconds == 42
    assert limits.data_bytes == 512 * 1024 * 1024
    assert limits.nproc == 128


@requires_posix
def test_unix_resource_limits_set_nproc(monkeypatch):
    import resource

    calls: dict = {}

    def record(kind, value):
        calls[kind] = value

    monkeypatch.setattr(resource, "setrlimit", record)
    limits = terminal_module.ResourceLimits(
        cpu_seconds=10,
        data_bytes=1024 * 1024 * 1024,
        nproc=99,
        fsize_bytes=1024,
        nofile=32,
    )
    terminal_module._unix_resource_limits(limits)

    assert calls[resource.RLIMIT_NPROC] == (99, 99)
    assert calls[resource.RLIMIT_CPU] == (10, 10)
    assert calls[resource.RLIMIT_DATA] == (1024 * 1024 * 1024, 1024 * 1024 * 1024)
    # Capping address space breaks V8's WebAssembly reservations (tsx, fetch).
    assert getattr(resource, "RLIMIT_AS", None) not in calls  # OpenBSD has no such limit


@requires_posix
def test_unix_resource_limits_rejected_limit_does_not_skip_the_rest(monkeypatch, capsys):
    import resource

    applied: list[int] = []

    def reject_data(kind, value):
        if kind == resource.RLIMIT_DATA:
            raise ValueError("current limit exceeds maximum limit")
        applied.append(kind)

    monkeypatch.setattr(resource, "setrlimit", reject_data)
    limits = terminal_module.ResourceLimits(
        cpu_seconds=10,
        data_bytes=1024 * 1024 * 1024,
        nproc=99,
        fsize_bytes=1024,
        nofile=32,
    )
    terminal_module._unix_resource_limits(limits)

    assert applied == [
        resource.RLIMIT_CPU,
        resource.RLIMIT_NPROC,
        resource.RLIMIT_FSIZE,
        resource.RLIMIT_NOFILE,
    ]
    assert "Failed to set RLIMIT_DATA" in capsys.readouterr().err


def test_heavy_limits_drop_the_caps_that_kill_long_work_and_keep_the_fork_brake():
    base = terminal_module.resolve_resource_limits("dev")

    heavy = terminal_module.heavy_limits(base)

    assert (heavy.cpu_seconds, heavy.data_bytes, heavy.fsize_bytes) == (None, None, None)
    assert (heavy.nproc, heavy.nofile) == (base.nproc, base.nofile)


@requires_posix
def test_a_limit_left_out_is_not_set_at_all(monkeypatch):
    import resource

    applied: list[int] = []
    monkeypatch.setattr(resource, "setrlimit", lambda kind, value: applied.append(kind))
    limits = terminal_module.ResourceLimits(cpu_seconds=None, data_bytes=None, nproc=99, fsize_bytes=None, nofile=32)

    terminal_module._unix_resource_limits(limits)

    assert applied == [resource.RLIMIT_NPROC, resource.RLIMIT_NOFILE]


def _shell_limits(executor, heavy: bool) -> str:
    result = executor.run(["bash", "limits.sh"], heavy=heavy)
    assert result.returncode == 0, result.stderr
    return result.stdout


@requires_posix
@pytest.mark.skipif(shutil.which("bash") is None, reason="bash is not installed")
def test_a_heavy_command_runs_without_the_cpu_file_and_memory_caps(tmp_path):
    (tmp_path / "limits.sh").write_text("ulimit -t; ulimit -f; ulimit -d; ulimit -u\n", encoding="utf-8")
    executor = TerminalExecutor(tmp_path, approvals=_ApproveAll())

    capped = _shell_limits(executor, heavy=False).split()
    lifted = _shell_limits(executor, heavy=True).split()

    # "unlimited", or the most the system itself allows: the BSDs cap a process's memory, and macOS takes no cap on it.
    size = [float("inf") if value == "unlimited" else int(value) for value in (*capped[:3], *lifted[:3])]
    steps = list(zip(size[:3], size[3:], strict=True))
    assert all(high > low for low, high in steps[:2]) and steps[2][1] >= steps[2][0]
    # The fork brake stays, and the flag does not outlive its own run.
    assert lifted[3] == capped[3] != "unlimited"
    assert _shell_limits(executor, heavy=False).split() == capped


@requires_posix
def test_the_restricted_profile_keeps_its_caps_whatever_the_model_asks(tmp_path, monkeypatch):
    def refuse(limits):
        raise AssertionError("heavy limits in the restricted profile")

    monkeypatch.setattr(terminal_module, "heavy_limits", refuse)
    executor = TerminalExecutor(tmp_path, profile="restricted", approvals=_ApproveAll())

    result = executor.run(["echo", "x"], heavy=True)

    assert result.returncode == 0 and "x" in result.stdout


def test_media_tools_and_mkdir_are_allowed_in_the_dev_profile(tmp_path):
    executor = TerminalExecutor(tmp_path, timeout=5)

    executor._validate(["ffmpeg", "-f", "lavfi", "-i", "testsrc2=d=1", "out.mp4"])
    executor._validate(["ffprobe", "-v", "error", "-show_streams", "in.mp4"])
    if sys.platform != "win32":  # neither is on the Windows allowlist
        executor._validate(["mkdir", "-p", "video/build"])
        executor._validate(["fc-list", ":lang=ru", "family"])


def test_allowlisted_command_runs_without_approval_gate(tmp_path):
    """An allowlisted read-only command (git --version) executes without
    the approval gate."""
    executor = TerminalExecutor(tmp_path, timeout=5)
    result = executor.run(["git", "--version"])

    assert result.returncode == 0
    assert "git" in result.stdout.lower()


def test_python_inline_code_is_one_argument_and_validates(tmp_path):
    executor = TerminalExecutor(tmp_path, timeout=5)

    executor._validate(["python", "-c", "print(6 * 7)"])
    executor._validate(["python3", "-B", "-c", "import sys; print(sys.version_info[0])"])


@requires_posix
def test_a_project_venv_python_may_be_asked_its_version_and_nothing_more(tmp_path):
    venv.create(tmp_path / ".venv")
    executor = TerminalExecutor(tmp_path, timeout=5)

    executor._validate([".venv/bin/python", "-V"])
    executor._validate([".venv/bin/python", "--version"])
    with pytest.raises(TerminalError, match="unsupported or clustered"):
        executor._validate([".venv/bin/python", "-V", "x.py"])
    with pytest.raises(TerminalError, match="concrete workspace script"):
        executor._validate([".venv/bin/python"])


@requires_posix
def test_a_console_script_of_the_project_venv_runs(tmp_path):
    # pip's #! names .venv/bin/python3: a verified venv launcher, not a system binary.
    venv.create(tmp_path / ".venv", with_pip=True, symlinks=True)  # as `python -m venv` makes it
    executor = TerminalExecutor(tmp_path, timeout=60, approvals=AllowAllApprovals())

    result = executor.run([".venv/bin/pip", "--version"])

    assert result.returncode == 0, result.stderr
    assert "pip" in result.stdout


def test_inline_python_stays_forbidden_for_other_interpreters(tmp_path):
    executor = TerminalExecutor(tmp_path, timeout=5)

    with pytest.raises(TerminalError, match="inline Node"):
        executor._validate(["node", "-e", "console.log(1)"])


class _ApproveAll:
    def confirm_command(self, command, reason, timeout=None):
        return True

    def waiting_confirm_command(self):
        return None

    def commit_remembered_rule(self):
        return None


@requires_posix
@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_a_sandboxed_commit_carries_the_persons_name_that_the_blank_home_hides(tmp_path, monkeypatch):
    # conftest points HOME at tmp_path: that is "the person's" global config here.
    (tmp_path / ".gitconfig").write_text("[user]\n\tname = Ann Example\n\temail = ann@example.org\n", encoding="utf-8")
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    workspace = tmp_path / "ws"
    workspace.mkdir()

    def git(*args):
        done = subprocess.run(["git", "-C", str(workspace), *args], check=True, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL)
        return done.stdout.strip()

    git("init", "-q")
    (workspace / "a.txt").write_text("x\n", encoding="utf-8")
    executor = TerminalExecutor(workspace, approvals=_ApproveAll())
    executor.run(["git", "add", "a.txt"])

    result = executor.run(["git", "commit", "-m", "add `a.txt`"])

    assert result.returncode == 0, result.stderr
    assert git("log", "-1", "--format=%an <%ae>") == "Ann Example <ann@example.org>"
    assert "user.name" not in (workspace / ".git" / "config").read_text(encoding="utf-8")
    assert git_identity_env(["git", "status"], workspace, workspace) == {}
    git("config", "user.name", "Repo Ann")
    assert git_identity_env(["git", "commit"], workspace, workspace)["GIT_AUTHOR_NAME"] == "Repo Ann"
    # A commit later in a chain, or behind git's global options, authors just the same.
    chained = ["git", "checkout", "-b", "x", "&&", "git", "-c", "core.quotepath=off", "commit", "-m", "m"]
    assert git_identity_env(chained, workspace, workspace)["GIT_COMMITTER_NAME"] == "Repo Ann"
    assert git_identity_env(["git", "-C", ".", "commit"], workspace, workspace)["GIT_AUTHOR_NAME"] == "Repo Ann"
    assert git_identity_env(["git", "status", "&&", "git", "log"], workspace, workspace) == {}


def test_the_approval_question_is_told_the_folder_a_command_runs_in(tmp_path, monkeypatch):
    class Gate:
        def __init__(self):
            self.folders = []

        def confirm_command(self, command, reason, timeout=None, folder=""):
            self.folders.append(folder)
            return False

        def commit_remembered_rule(self):
            pass

    monkeypatch.setattr(TerminalExecutor, "_execute_validated", lambda *args, **kwargs: pytest.fail("ran"))
    (tmp_path / "b").mkdir()
    gate = Gate()
    executor = TerminalExecutor(tmp_path, approvals=gate)

    executor.run(["curl", "https://example.invalid/"], cwd="b")
    executor.run(["curl", "https://example.invalid/"])

    assert gate.folders == ["b", ""]
    assert [executor.folder_label(cwd) for cwd in ("b", None, "missing", 7)] == ["b", "", "", ""]
