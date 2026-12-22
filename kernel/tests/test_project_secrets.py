# -*- coding: utf-8 -*-
"""Keys and credentials inside the project are closed to the agent's file tools."""
from __future__ import annotations

import os

import pytest

from kernel.sandbox.executor import ExecutorError, SafeExecutor

NAMES = ["id_rsa", "certs/server.pem", "certs/SERVER.KEY", "tls.crt", ".npmrc", ".aws/credentials", ".ssh/config"]


@pytest.fixture
def project(tmp_path):
    for name in [*NAMES, "node_modules/lib/cacert.pem", "src/keys.py"]:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("MARKER\n", encoding="utf-8")
    return SafeExecutor(tmp_path)


@pytest.mark.parametrize("name", NAMES)
def test_file_tools_neither_read_nor_change_a_key(project, name):
    for act in (
        lambda: project._read_file(name),
        lambda: project._read_file(str(project.workspace / name)),
        lambda: project._write_file(name, "x"),
        lambda: project._append_file(name, "x"),
        lambda: project._delete_file(name),
    ):
        with pytest.raises(ExecutorError, match="closed to you"):
            act()
    assert (project.workspace / name).read_text(encoding="utf-8") == "MARKER\n"


def test_search_leaves_keys_out_and_keeps_code(project):
    found = str(project._search_code("MARKER").data)

    assert "keys.py" in found
    assert not any(name in found for name in NAMES)


def test_other_names_of_a_key_are_closed_too(project):
    (project.workspace / "link.txt").symlink_to("id_rsa")
    os.link(project.workspace / "certs/server.pem", project.workspace / "copy.txt")

    for name in ("link.txt", "copy.txt"):
        with pytest.raises(ExecutorError):
            project._read_file(name)


def test_dependencies_and_ordinary_names_stay_open(project):
    assert project._read_file("node_modules/lib/cacert.pem").ok
    assert project._read_file("src/keys.py").ok


def test_a_project_below_a_secret_named_folder_works(tmp_path):
    workspace = tmp_path / ".aws" / "project"
    workspace.mkdir(parents=True)
    (workspace / "a.py").write_text("x = 1\n", encoding="utf-8")

    assert SafeExecutor(workspace)._read_file("a.py").ok
