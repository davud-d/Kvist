# -*- coding: utf-8 -*-
from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(sys.platform != "linux", reason="Linux repository builder")
def test_main_package_gate(tmp_path):
    script = Path(__file__).parents[1] / "release/packages/repositories.sh"
    shutil.copy(script, tmp_path)

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-b", "main")
    git("-c", "user.name=test", "-c", "user.email=test@example.org",
        "commit", "--allow-empty", "-m", "stable")
    commit = git("rev-parse", "HEAD")
    packages = tmp_path / "packages"
    packages.mkdir()
    names = ["test_amd64.deb", "test.rpm", "test.pkg.tar.zst", "test.tgz",
             "kvist-bin-aur.tar.gz", "kvist-linux-x64", "kvist-linux-arm64"]
    for name in names:
        (packages / name).touch()
    sums = subprocess.check_output(["sha256sum", *names], cwd=packages)
    (packages / "SHA256SUMS").write_bytes(sums)
    digest = hashlib.sha256(sums).hexdigest()

    def check(ref):
        (packages / "SOURCE").write_text(f"refs/heads/{ref} {commit} {digest}\n")
        # An empty deb stops the positive case at the first packaging tool.
        result = subprocess.run(["bash", "repositories.sh", "packages", "packages", "out", "A"*40],
                                cwd=tmp_path, capture_output=True, text=True)
        assert result.returncode and not (tmp_path / "out").exists()
        return result.stderr

    assert "Expected verified main" in check("experimental")
    assert "dpkg-deb" in check("main")
    (packages / "extra.rpm").touch()
    assert "dpkg-deb" not in check("main")
