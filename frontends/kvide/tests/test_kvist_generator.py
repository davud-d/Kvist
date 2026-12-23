# -*- coding: utf-8 -*-
"""The kvide adapter turns kvide's generator payload into kvist-core's and back."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ADAPTER = Path(__file__).resolve().parent.parent / "kvist_generator.py"
sys.path.insert(0, str(ADAPTER.parent))

import kvist_generator  # noqa: E402

DIFF = (
    "diff --git a/src/a b.py b/src/a b.py\n"
    "--- a/src/a b.py\n+++ b/src/a b.py\n@@ -1 +1 @@\n-old\n+new\n"
    "diff --git a/b.py b/b.py\n"
    "--- a/b.py\n+++ b/b.py\n@@ -1 +1 @@\n-x\n+y\n"
    "New file: notes.md\n# Todo"
)


def test_split_diff_cuts_git_sections_and_untracked_blocks():
    patches = kvist_generator.split_diff(DIFF, ["src/a b.py", "b.py", "notes.md"])

    assert [item["path"] for item in patches] == ["src/a b.py", "b.py", "notes.md"]
    assert patches[1]["patch"].endswith("+y")
    assert patches[2]["patch"] == "New file: notes.md\n# Todo"


def test_a_name_git_quotes_and_text_that_reads_as_a_header_stay_with_their_own_file():
    closed = ['diff --git "a/\\321\\204.env" "b/\\321\\204.env"', "@@ -1 +1 @@", "+KEY=1\rdiff --git a/a.py b/a.py"]
    moved = ["diff --git a/old.txt b/x b/new.txt", "rename from old.txt", "rename to x b/new.txt"]
    diff = "\n".join(["diff --git a/a.py b/a.py", "+a", *closed, *moved, "diff --git a/x b/c.py b/x b/c.py", "+c", ""])
    patches = kvist_generator.split_diff(diff, [])
    assert [patch["path"] for patch in patches] == ["a.py", "ф.env", "x b/new.txt", "x b/c.py"]
    assert patches[1]["patch"] == "\n".join(closed)


def test_new_file_marker_for_an_unselected_path_stays_in_the_patch():
    patches = kvist_generator.split_diff(
        "diff --git a/a b/a\n+New file: other", ["a"]
    )

    assert len(patches) == 1


def fake_core(tmp_path: Path, reply: dict) -> Path:
    script = tmp_path / "core.py"
    script.write_text(
        "import json, sys\n"
        "payload = json.load(sys.stdin)\n"
        f"reply = {reply!r}\n"
        "if reply.get('ok'): reply['message'] = ','.join(f['path'] for f in payload['files'])\n"
        "print(json.dumps(reply))\n",
        encoding="utf-8",
    )
    wrapper = tmp_path / "core"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {script} \"$@\"\n", encoding="utf-8")
    wrapper.chmod(0o755)
    return wrapper


def run_adapter(core: Path, cwd: Path) -> subprocess.CompletedProcess:
    context = {"version": 1, "files": ["b.py"], "diff": "diff --git a/b.py b/b.py\n+y"}
    return subprocess.run(
        [sys.executable, str(ADAPTER), "--core", str(core)],
        input=json.dumps(context),
        capture_output=True,
        text=True,
        cwd=cwd,
    )


@pytest.mark.skipif(sys.platform == "win32", reason="the fake core is a shell script")
def test_a_core_answer_becomes_the_message(tmp_path):
    result = run_adapter(fake_core(tmp_path, {"ok": True}), tmp_path)

    assert result.returncode == 0
    assert result.stdout.strip() == "b.py"


@pytest.mark.skipif(sys.platform == "win32", reason="the fake core is a shell script")
def test_a_core_error_becomes_a_json_error_envelope(tmp_path):
    result = run_adapter(fake_core(tmp_path, {"ok": False, "error": "No provider"}), tmp_path)

    assert result.returncode == 1
    assert json.loads(result.stdout) == {"error": {"code": "kvist_error", "message": "No provider"}}


def test_a_missing_core_is_reported_not_raised(tmp_path):
    result = run_adapter(tmp_path / "absent", tmp_path)

    assert result.returncode == 1
    assert json.loads(result.stdout)["error"]["code"] == "core_missing"


@pytest.mark.skipif(sys.platform == "win32", reason="the planted programs are shell scripts")
def test_reading_recent_subjects_starts_nothing_the_repository_names(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    bin_dir = repo / ".venv" / "bin"
    bin_dir.mkdir(parents=True)

    def trap(path: Path, name: str) -> Path:
        path.write_text(f"#!/bin/sh\ntouch '{tmp_path}/ran-{name}'\n", encoding="utf-8")
        path.chmod(0o755)
        return path

    def git(*args: str, stdin: str | None = None) -> str:
        done = subprocess.run(["git", *args], cwd=repo, input=stdin, capture_output=True, text=True, check=True)
        return done.stdout.strip()

    git("init", "-q")
    # A signed commit written by hand, so that no gpg is needed to make one.
    signed = (
        f"tree {git('write-tree')}\n"
        "author Test <test@example.invalid> 0 +0000\n"
        "committer Test <test@example.invalid> 0 +0000\n"
        "gpgsig -----BEGIN PGP SIGNATURE-----\n \n abc\n -----END PGP SIGNATURE-----\n"
        "\nAdd the thing\n"
    )
    git("update-ref", "HEAD", git("hash-object", "-t", "commit", "-w", "--stdin", stdin=signed))
    git("config", "log.showSignature", "true")
    git("config", "gpg.program", str(trap(tmp_path / "gpg.sh", "gpg")))
    trap(bin_dir / "git", "planted-git")
    monkeypatch.setenv("PATH", str(bin_dir), prepend=os.pathsep)
    monkeypatch.chdir(repo)

    assert kvist_generator.recent_subjects() == ["Add the thing"]
    assert not list(tmp_path.glob("ran-*"))


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in git is a shell script")
@pytest.mark.parametrize("opened", ["home", "above"])
def test_opening_the_home_folder_or_above_keeps_the_accounts_own_path(tmp_path, monkeypatch, opened):
    home = tmp_path / "me"
    (home / "bin").mkdir(parents=True)
    own_git = home / "bin" / "git"
    own_git.write_text("#!/bin/sh\necho 'from the own git'\n", encoding="utf-8")
    own_git.chmod(0o755)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(home / "bin"), prepend=os.pathsep)
    monkeypatch.chdir(home if opened == "home" else tmp_path)

    assert kvist_generator.recent_subjects() == ["from the own git"]


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in git is a shell script")
def test_a_path_entry_written_in_quotes_is_used_on_windows(tmp_path, monkeypatch):
    bin_dir = tmp_path / "quoted bin"
    opened = tmp_path / "opened"
    bin_dir.mkdir()
    opened.mkdir()
    git = bin_dir / "git.exe"
    git.write_text("#!/bin/sh\necho 'from the quoted entry'\n", encoding="utf-8")
    git.chmod(0o755)
    windows = SimpleNamespace(
        name="nt", environ={"PATH": f'"{bin_dir}"'}, path=os.path, pathsep=os.pathsep, devnull=os.devnull
    )
    monkeypatch.setattr(kvist_generator, "os", windows)
    monkeypatch.chdir(opened)

    assert kvist_generator.recent_subjects() == ["from the quoted entry"]
