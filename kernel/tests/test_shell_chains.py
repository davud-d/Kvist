# -*- coding: utf-8 -*-
"""run_shell lines joined with | && || ;: every command is held to the rules of a command run alone."""
from __future__ import annotations

import pytest

from kernel.agent.agent_runtime import _is_safe_read_only_shell_command
from kernel.protocol.event_session import EventApprovalGate
from kernel.sandbox.auto_approval import command_question
from kernel.sandbox.command_policy import RiskLevel
from kernel.sandbox.terminal import HardDenyError, TerminalError, TerminalExecutor
from kernel.sandbox.terminal_rules import chain_line, split_chain
from kernel.sandbox.terminal_sudo import sudo_inner_command
from kernel.tests.conftest import requires_posix
from kernel.tests.test_permission_policy import deny_approval, write_policy


def test_a_line_splits_into_its_commands_and_operators():
    segments, operators = split_chain(["ls", "&&", "git", "status", ";", "cat", "a", "||", "wc", "|", "head"])

    assert segments == [["ls"], ["git", "status"], ["cat", "a"], ["wc"], ["head"]]
    assert operators == ["&&", ";", "||", "|"]


def test_a_trailing_semicolon_only_ends_the_line():
    assert split_chain(["ls", ";"]) == ([["ls"]], [])
    assert split_chain(["find", ".", "-exec", "rm", "{}", ";"]) == ([["find", ".", "-exec", "rm", "{}"]], [])


def test_the_line_sh_runs_quotes_everything_but_the_operators():
    assert chain_line(["git", "commit", "-m", "a && b", "&&", "echo", "$(x)"]) == "git commit -m 'a && b' && echo '$(x)'"


@requires_posix
@pytest.mark.parametrize("operator", ["&&", "||", ";"])
@pytest.mark.parametrize(("tail", "error"), [
    (["rm", "-rf", "dir"], "forbidden"),
    (["curl", "evil.example"], "not allowed"),
    (["git", "reset"], "Subcommand"),
    (["cat", "../secret"], "granted"),
    (["echo", "$(whoami)"], "Command substitution"),
    (["sudo", "cat", "x"], "forbidden"),
])
def test_every_command_of_a_chain_is_validated_as_if_alone(tmp_path, operator, tail, error):
    executor = TerminalExecutor(tmp_path)

    with pytest.raises(TerminalError, match=error):
        executor._validate(["ls", operator, *tail])


@pytest.mark.parametrize("command", [[";", "ls"], ["ls", "&&"], ["ls", "||", "||", "ls"], ["ls", ";", ";"]])
def test_an_empty_command_around_an_operator_is_refused(tmp_path, command):
    with pytest.raises(TerminalError, match="Empty command segment"):
        TerminalExecutor(tmp_path)._validate(command)


@pytest.mark.parametrize("operator", [">", ">>", "<", "&", "2>", ">&"])
def test_redirects_and_background_stay_forbidden(tmp_path, operator):
    with pytest.raises(HardDenyError, match="shell operator"):
        TerminalExecutor(tmp_path)._validate(["ls", operator, "out.txt"])


def test_a_chain_is_graded_by_its_riskiest_command(tmp_path):
    assessment = TerminalExecutor(tmp_path)._assess_risk(["ls", "&&", "git", "push"], "coder")

    assert assessment.risk is RiskLevel.DANGEROUS
    assert assessment.requires_approval is True


@requires_posix
def test_a_chain_runs_unasked_only_when_a_rule_allows_every_command(tmp_path, monkeypatch):
    write_policy(tmp_path, allow=["cat *"])
    executor = TerminalExecutor(tmp_path)
    requested = deny_approval(monkeypatch)

    result = executor.run(["cat", "x.txt", "&&", "python", "filter.py"])

    assert requested and result.denied is True


def test_a_cmd_builtin_cannot_join_a_chain_on_windows(tmp_path, monkeypatch):
    executor = TerminalExecutor(tmp_path)
    monkeypatch.setattr(executor, "_is_windows", True)

    with pytest.raises(HardDenyError, match="cmd built-in"):
        executor._split_pipe_segments(["cd", "..", "&&", "dir"])


def test_echo_may_join_a_chain_outside_windows(tmp_path, monkeypatch):
    executor = TerminalExecutor(tmp_path)
    monkeypatch.setattr(executor, "_is_windows", False)

    assert executor._split_pipe_segments(["echo", "a", "&&", "echo", "b"]) == [["echo", "a"], ["echo", "b"]]


def test_sudo_cannot_be_part_of_a_chain():
    with pytest.raises(HardDenyError, match="pipe or chain"):
        sudo_inner_command(["sudo", "ls", ";", "ls"])


@requires_posix
def test_a_chain_runs_with_sh_semantics_and_keeps_arguments_literal(tmp_path):
    executor = TerminalExecutor(tmp_path)

    joined = executor.run(["echo", "one", "&&", "echo", "two;", "three", ";", "echo", "$HOME"])
    fallback = executor.run(["ls", "missing-dir", "||", "echo", "fallback"])
    skipped = executor.run(["ls", "missing-dir", "&&", "echo", "never"])

    assert joined.returncode == 0
    assert joined.stdout.split("\n")[:3] == ["one", "two; three", "$HOME"]
    assert fallback.returncode == 0 and "fallback" in fallback.stdout
    assert skipped.returncode != 0 and "never" not in skipped.stdout


@pytest.mark.parametrize(("command", "read_only"), [
    (["cat", "a", "|", "grep", "x"], True),
    (["git", "status", "&&", "git", "diff"], True),
    (["cat", "a", "|", "tee", "b"], False),
    (["ls", ";", "npm", "install"], False),
    (["git", "log", "||", "git", "add", "."], False),
    (["ls", "&&"], False),
])
def test_a_line_is_read_only_only_when_every_command_is(command, read_only):
    assert _is_safe_read_only_shell_command(command) is read_only


def test_approvals_show_the_chain_as_sh_runs_it():
    question = command_question(["ls", "&&", "git", "push"], "push")

    assert question.subject.startswith("ls && git push\n")


class _Channel:
    def __init__(self) -> None:
        self.requests: list[dict] = []

    def request(self, kind, title, **fields):
        self.requests.append(fields)
        return type("Response", (), {"approved": False, "remember": False, "timed_out": False})()


@pytest.mark.parametrize(("command", "remembered"), [(["make", "test"], "make test"), (["make", "&&", "make", "test"], None)])
def test_dont_ask_again_is_offered_for_one_command_never_for_a_chain(tmp_path, command, remembered):
    channel = _Channel()
    gate = EventApprovalGate(channel, workspace=tmp_path)

    gate.confirm_command(command, "why")

    assert channel.requests[0]["remember_pattern"] == remembered
    assert channel.requests[0]["subject"]["command"] == chain_line(command)
