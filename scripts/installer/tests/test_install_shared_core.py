# -*- coding: utf-8 -*-
"""One `install.py` run freezes the core once and hands it to the IDE plugins."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import install  # noqa: E402


def _component(key: str) -> install.Component:
    return next(component for component in install.COMPONENTS if component.key == key)


@pytest.fixture
def cores(tmp_path, monkeypatch):
    source = tmp_path / "kvist.spec"
    source.write_text("spec")
    os.utime(source, (1000, 1000))
    outputs = {key: tmp_path / f"core-{key}" for key in ("cli", "jetbrains")}
    for core in outputs.values():
        core.write_text("core")
        os.utime(core, (2000, 2000))
    monkeypatch.setattr(install, "_CORE_OUTPUTS", outputs)
    monkeypatch.setattr(install, "_CORE_SOURCES", [source])
    monkeypatch.delenv(install.PREBUILT_CORE_ENV, raising=False)
    return outputs


def _handed_core(key: str, **states: str) -> str | None:
    progresses = {name: install.Progress(state=state) for name, state in states.items()}
    return install._child_environment(_component(key), progresses).get(install.PREBUILT_CORE_ENV)


def test_plugins_take_the_cli_core(cores):
    assert _handed_core("jetbrains", cli="done") == str(cores["cli"])
    assert _handed_core("vscode", cli="done", jetbrains="done") == str(cores["cli"])


def test_vscode_takes_the_jetbrains_core_without_the_cli(cores):
    assert _handed_core("vscode", jetbrains="done") == str(cores["jetbrains"])


def test_a_failed_or_absent_producer_hands_over_nothing(cores):
    assert _handed_core("jetbrains", cli="failed") is None
    assert _handed_core("jetbrains") is None


def test_a_core_older_than_its_sources_is_not_reused(cores):
    os.utime(cores["cli"], (500, 500))
    assert _handed_core("jetbrains", cli="done") is None


def test_cargo_output_inside_the_sources_does_not_make_the_core_stale(cores, tmp_path, monkeypatch):
    """The JetBrains build runs cargo under kernel/ after the core is frozen."""
    sources = tmp_path / "kernel"
    written = sources / "session-rs" / "target" / "release" / "kvist-session.d"
    written.parent.mkdir(parents=True)
    written.write_text("deps")
    os.utime(written, (3000, 3000))
    monkeypatch.setattr(install, "_CORE_SOURCES", [sources])

    assert _handed_core("vscode", cli="done", jetbrains="done") == str(cores["cli"])
