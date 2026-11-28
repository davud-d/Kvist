# -*- coding: utf-8 -*-
"""one_secret_walk(): back-to-back validations share one walk, and nothing outside that scope does."""
from __future__ import annotations

import threading

import pytest

from kernel.sandbox import terminal as terminal_module
from kernel.sandbox.sandbox import SandboxMode
from kernel.sandbox.terminal import TerminalExecutor


@pytest.fixture
def walks(monkeypatch) -> list[int]:
    counted: list[int] = []

    def enumerate_secret_targets(workspace):
        counted.append(1)
        return [workspace / f".env{len(counted)}"], []

    monkeypatch.setattr(terminal_module, "enumerate_secret_targets", enumerate_secret_targets)
    return counted


def test_validations_inside_the_scope_share_one_walk(tmp_path, walks):
    terminal = TerminalExecutor(tmp_path)
    with terminal.one_secret_walk():
        first = terminal._validation_secret_targets(SandboxMode.BUBBLEWRAP)
        second = terminal._validation_secret_targets(SandboxMode.BUBBLEWRAP)

    assert first is second
    assert len(walks) == 1


def test_every_validation_walks_outside_the_scope(tmp_path, walks):
    terminal = TerminalExecutor(tmp_path)
    with terminal.one_secret_walk():
        terminal._validation_secret_targets(SandboxMode.BUBBLEWRAP)
    terminal._validation_secret_targets(SandboxMode.BUBBLEWRAP)
    terminal._validation_secret_targets(SandboxMode.BUBBLEWRAP)

    assert len(walks) == 3


def test_a_host_runs_empty_mask_never_stands_in_for_a_sandboxed_one(tmp_path, walks):
    terminal = TerminalExecutor(tmp_path)
    with terminal.one_secret_walk():
        assert terminal._validation_secret_targets(SandboxMode.HOST) == ([], [])
        files, _dirs = terminal._validation_secret_targets(SandboxMode.BUBBLEWRAP)

    assert files == [tmp_path / ".env1"]


def test_another_thread_does_not_borrow_the_walk(tmp_path, walks):
    terminal = TerminalExecutor(tmp_path)
    seen: list = []
    with terminal.one_secret_walk():
        terminal._validation_secret_targets(SandboxMode.BUBBLEWRAP)
        other = threading.Thread(
            target=lambda: seen.append(terminal._validation_secret_targets(SandboxMode.BUBBLEWRAP))
        )
        other.start()
        other.join()

    assert len(walks) == 2
    assert seen[0][0] == [tmp_path / ".env2"]


def test_the_spawn_after_an_approval_walks_again_even_inside_the_scope(tmp_path, walks):
    terminal = TerminalExecutor(tmp_path)
    with terminal.one_secret_walk():
        terminal._validation_secret_targets(SandboxMode.BUBBLEWRAP)
        terminal._secret_targets(SandboxMode.BUBBLEWRAP)

    assert len(walks) == 2
