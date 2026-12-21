# -*- coding: utf-8 -*-
"""What Git prints for a command of the agent's shell keeps the text of secret and closed files out."""
from __future__ import annotations

import os
import random
import re
import subprocess
import time

import pytest

from kernel.sandbox.executor import ExecutorError, SafeExecutor
from kernel.sandbox.git_output import PatchFilter, patch_hiding
from kernel.sandbox.sandbox import resolve_bubblewrap_path
from kernel.tests.conftest import AllowAllApprovals, requires_posix

pytestmark = requires_posix


def _git(root, *args) -> str:
    return subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True, capture_output=True,
    ).stdout.decode("utf-8", "replace")


def _write(root, name: str, text: str) -> None:
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_bytes(text.encode("utf-8"))


def _commit(root, files: dict[str, str], message: str = "change") -> None:
    for name, text in files.items():
        _write(root, name, text)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", message)


_PROTECTED = (".env", "prod.env", "certs/server.pem", "plans/q3.md", "private/a b [1].txt", "private/ключ*.txt")


@pytest.fixture(params=["workspace", "bubblewrap"])
def repository(tmp_path, monkeypatch, request):
    if request.param == "bubblewrap":
        if resolve_bubblewrap_path() is None:
            pytest.skip("bubblewrap is not installed")
        monkeypatch.setenv("AGENT_SANDBOX_MODE", "bubblewrap")
    root = tmp_path.resolve()
    _write(root, "KVIST-IGNORE.md", "plans/q3.md\nprivate\n")
    _git(root, "init", "-q")
    _commit(root, {name: "PLACEHOLDER-old\n" for name in _PROTECTED} | {"main.py": "print('old')\n"}, "first")
    _commit(root, {name: "PLACEHOLDER-new\n" for name in _PROTECTED} | {"main.py": "print('new')\n"}, "second")
    for name in _PROTECTED:
        _write(root, name, "PLACEHOLDER-unstaged\n")
    return root


def _shell(root, command, **kwargs) -> str:
    data = SafeExecutor(root, approvals=AllowAllApprovals())._run_shell(command, **kwargs).data
    return data["stdout"] + data["stderr"]


@pytest.mark.parametrize("command", [
    ["git", "diff", "|", "grep", "PLACEHOLDER"],
    ["git", "log", "-p", "|", "grep", "-n", "PLACEHOLDER"],
    ["git", "diff", "|", "sort"],
    ["git", "diff", "HEAD~1", "|", "tail", "-n", "8"],
    ["git", "grep", "PLACEHOLDER", "HEAD"],
    ["git", "diff", "--relative=plans", "HEAD~1"],
    ["git", "log", "-p", "--relative=plans"],
    ["git", "log", "-p", "--word-diff"],
    ["git", "log", "-p", "--line-prefix", "> "],
    ["git", "diff", "HEAD~1", "--src-prefix", "old", "--dst-prefix", "new"],
    ["git", "diff", "HEAD~1"],
])
def test_no_form_of_a_patch_shows_the_protected_text(repository, command):
    out = _shell(repository, command)

    assert "PLACEHOLDER" not in out, out


@pytest.mark.parametrize("spec", [
    "HEAD:plans/q3.md", ":plans/q3.md", "@:plans/q3.md", "HEAD:./plans/q3.md", ":0:plans/q3.md",
])
def test_a_closed_file_is_not_shown_by_revision_and_path(repository, spec):
    with pytest.raises(ExecutorError, match="closed to Kvist"):
        SafeExecutor(repository, approvals=AllowAllApprovals())._run_shell(["git", "show", spec])


def _filtered(root, command: list[str], text: bytes) -> str:
    hiding = patch_hiding(command, root, root, ([], []))
    patches = hiding.patch_filter()
    return (patches.feed(text) + patches.flush()).decode("utf-8", "replace")


@pytest.mark.parametrize("separator", ["\r", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"])
def test_only_a_newline_ends_a_line_of_a_patch(tmp_path, separator):
    text = f"diff --git a/.env b/.env\n@@ -1 +1 @@\n-a{separator}PLACEHOLDER\n+PLACEHOLDER\n".encode()

    assert "PLACEHOLDER" not in _filtered(tmp_path, ["git", "diff"], text)


def test_a_graph_does_not_end_a_section_at_a_missing_newline_or_a_quoted_header(tmp_path):
    text = (
        b"* commit 1234567\n| \n| diff --git a/.env b/.env\n| @@ -1 +1 @@\n| -PLACEHOLDER\n"
        b"| \\ No newline at end of file\n| +PLACEHOLDER\n|  diff --git a/main.py b/main.py\n|  PLACEHOLDER\n"
        b"| diff --git a/main.py b/main.py\n| +visible\n"
    )

    out = _filtered(tmp_path, ["git", "log", "-p", "--graph"], text)

    assert "PLACEHOLDER" not in out and "+visible" in out


def test_the_filter_gives_the_same_text_however_it_is_fed(tmp_path):
    text = ("diff --git a/.env b/.env\n+PLACEHOLDER\ncommit 1234567\n\n    message ✓\n" * 3).encode()
    hiding = patch_hiding(["git", "log", "-p"], tmp_path, tmp_path, ([], []))
    patches: PatchFilter = hiding.patch_filter()

    pieces = b"".join(patches.feed(text[i : i + 7]) for i in range(0, len(text), 7)) + patches.flush()

    assert pieces.decode() == _filtered(tmp_path, ["git", "log", "-p"], text)
    assert "PLACEHOLDER" not in pieces.decode() and "message ✓" in pieces.decode()


@pytest.mark.parametrize("command", [
    ["git", "status"], ["git", "status", "--short"], ["python3", "build.py", "&&", "git", "status"],
    ["git", "add", "-A"], ["git", "rev-parse", "HEAD"], ["grep", "-r", "show", "."], ["cat", "a.patch"],
    ["git", "stash"],
])
def test_a_command_that_prints_no_patch_is_left_alone(tmp_path, command):
    assert patch_hiding(command, tmp_path, tmp_path, ([], [])) is None


_LONG = (
    "import time\n"
    "for i in range(3000):\n"
    "    print('step', i, 'x' * 40, flush=True)\n"
    "print('ERROR: last line', flush=True)\n"
    "time.sleep(1.5)\n"
)


@pytest.mark.parametrize("git", [["git", "status", "--short"], ["git", "diff", "--stat"]])
def test_a_long_command_with_git_streams_and_keeps_its_last_line(tmp_path, git):
    root = tmp_path.resolve()
    _git(root, "init", "-q")
    _write(root, "build.py", _LONG)
    executor = SafeExecutor(root, approvals=AllowAllApprovals())

    started = executor._run_shell(["python3", "build.py", "&&", *git], background=True)
    job = executor.jobs.get(started.data["job_id"])
    time.sleep(1.0)
    early = job.tail
    assert job.done.wait(30)

    assert "step 0" in early or "ERROR: last line" in early, early[-200:]
    assert "ERROR: last line" in job.tail


def test_the_persons_own_attributes_file_is_kept_on_the_host(tmp_path, monkeypatch):
    home, root = tmp_path / "home", tmp_path / "work"
    home.mkdir()
    root.mkdir()
    (home / "attrs").write_text("*.bin -diff\n", encoding="utf-8")
    (home / ".gitconfig").write_text("[core]\n\tattributesFile = ~/attrs\n", encoding="utf-8")
    _git(root, "init", "-q")
    hiding = patch_hiding(["git", "diff"], root, root, ([], []))

    env = hiding.environment({"HOME": str(home), "PATH": os.environ["PATH"]}, tmp_path / "own", keep_own=True)

    written = (tmp_path / "own" / "kvist-git-attributes").read_text(encoding="utf-8")
    assert written.startswith("*.bin -diff\n") and "[Ee][Nn][Vv]" in written
    assert env["GIT_CONFIG_KEY_0"] == "core.attributesFile" and env["GIT_CONFIG_COUNT"] == "1"


# --- against git's own output ----------------------------------------------------------------------------

_NAMES = (
    ".env", "private/notes.txt", "private/deep dir/a b.txt", "plans/q3.md", "certs/server.key", "private/ключ.txt",
    'private/q"uote.txt', "private/tab\there.txt", "private/[x]*?.txt", "app/.env.local", "cfg/PROD.ENV",
    ".ssh/config",
)
_OPEN = ("main.py", "src/a b.txt", "src/код.py", "docs/diff --git.md", "src/private/ok.txt", "plans/q4.md")
_FORMS = (
    "log -p", "log -p --graph --all", "log -p --oneline", "log -p --word-diff", "log -p --no-prefix",
    "log -p -c --stat", "log -p -M -C", "show", "diff HEAD~1", "diff --cached", "diff", "stash show -p",
)


def _lines(rng: random.Random, tag: str) -> str:
    shapes = (
        "{t}", "  {t} indented", "-{t}", "+{t}", "@@ {t}", "commit {t}", "deadbeef12 {t}", "\\ {t}", "* {t}",
        "diff --git a/main.py b/main.py {t}", "a\r{t}", "a\u2028{t}",
    )
    body = "\n".join(rng.choice(shapes).format(t=f"{tag}{rng.randrange(10**6):06d}") for _ in range(rng.randint(1, 6)))
    return body + ("\n" if rng.random() < 0.7 else "")


def test_random_repositories_show_every_open_line_and_no_protected_one(tmp_path):
    rng = random.Random(20261222)
    for round_number in range(3):
        root = (tmp_path / str(round_number)).resolve()
        root.mkdir()
        _write(root, "KVIST-IGNORE.md", "private\nplans/q3.md\n")
        _git(root, "init", "-q")

        def edit() -> None:
            for name in rng.sample(_NAMES, 5) + rng.sample(_OPEN, 3):
                _write(root, name, _lines(rng, "PROT" if name in _NAMES else "OPEN"))

        for number in range(3):
            edit()
            _git(root, "add", "-A")
            _git(root, "commit", "-qm", f"MSG{number:06d}\n\ntext MSG{number + 10:06d}")
        edit()
        _git(root, "stash", "push", "-q")
        _git(root, "stash", "apply", "-q")
        edit()
        hidden = patch_hiding(["git", "log", "-p"], root, root, ([], []))
        env = {**os.environ, **hidden.environment(dict(os.environ), tmp_path / f"a{round_number}", keep_own=False)}
        for form in _FORMS:
            command = ["git", *form.split()]
            plain = _git(root, *form.split())
            covered = subprocess.run(
                command, cwd=root, env=env, check=True, capture_output=True,
            ).stdout
            patches = patch_hiding(command, root, root, ([], [])).patch_filter()
            out = (patches.feed(covered) + patches.flush()).decode("utf-8", "replace")

            assert not re.findall(r"PROT\d{6}", out), (form, out)
            want = set(re.findall(r"(?:OPEN|MSG)\d{6}", plain))
            assert want <= set(re.findall(r"(?:OPEN|MSG)\d{6}", out)), (form, out)


def test_a_header_quoted_in_a_commit_message_does_not_open_the_diff_after_it(tmp_path):
    text = (
        b"* commit 1234567\n| \n|     diff --git a/.env b/.env\n| \n| diff --git a/.env b/.env\n"
        b"| new file mode 100644\n| +PLACEHOLDER\n"
    )

    assert "PLACEHOLDER" not in _filtered(tmp_path, ["git", "log", "-p", "--graph"], text)
