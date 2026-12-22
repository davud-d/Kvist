# -*- coding: utf-8 -*-
"""tts_setup.sh accepts only the pinned Silero model: loading it runs code from the file."""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "frontends" / "voice" / "tts_setup.sh"
pytestmark = pytest.mark.skipif(os.name == "nt", reason="a bash script")


def _setup(tmp_path: Path, script: Path) -> tuple[subprocess.CompletedProcess[str], Path]:
    home, programs = tmp_path / "voice", tmp_path / "bin"
    (home / "venv-tts" / "bin").mkdir(parents=True)
    (home / "venv-tts" / "bin" / "python").symlink_to(sys.executable)
    programs.mkdir()
    # curl's stand-in writes a small file where the script asked for the model.
    for name, body in {"uv": "exit 0", "curl": 'while [ "$1" != -o ]; do shift; done; printf model > "$2"'}.items():
        (programs / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (programs / name).chmod(0o755)
    env = {**os.environ, "KVIST_VOICE_HOME": str(home), "PATH": f"{programs}{os.pathsep}{os.environ['PATH']}"}
    done = subprocess.run(["bash", str(script), "silero"], env=env, capture_output=True, text=True, check=False)
    return done, home / "silero"


def test_another_file_is_not_installed(tmp_path):
    done, folder = _setup(tmp_path, SCRIPT)

    assert done.returncode != 0 and "not the expected file" in done.stderr
    assert list(folder.iterdir()) == []


def test_the_expected_file_is_installed(tmp_path):
    text = SCRIPT.read_text(encoding="utf-8")
    pinned = text.split("SILERO_SHA256=", 1)[1].split("\n", 1)[0]
    script = tmp_path / "setup.sh"
    script.write_text(text.replace(pinned, hashlib.sha256(b"model").hexdigest()), encoding="utf-8")

    done, folder = _setup(tmp_path, script)

    assert done.returncode == 0, done.stderr
    assert (folder / "v5_6_ru.pt").read_bytes() == b"model"
