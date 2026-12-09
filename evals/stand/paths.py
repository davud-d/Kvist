# -*- coding: utf-8 -*-
"""Where the stand keeps its cases, fixtures, runs and the agent's isolated config.

Everything is relative to this checkout, so the stand runs on any machine:

- ``evals/cases/<batch>.json``         the catalog (one JSON list per batch)
- ``evals/cases/expected/<name>.json`` hidden truth for the judge, never shown to the agent
- ``evals/cases/fixtures.tar.gz``      the workspaces, unpacked once into ``RUNS/_fixtures``
- ``RUNS/<round>/``                    one round: ``_out`` transcripts, ``_judge`` dossiers, workspaces

Settings come from the environment:

- ``KVIST_STAND_CONFIG``  (required for runs) a Kvist config folder holding only a provider and
  its key: never your own ``~/.kvist``, whose memory, name and styles leak into the agent's answers.
- ``KVIST_STAND_WORK``    where cases run, under ordinary project names (default ``<tmp>/code``):
  a folder named after the case told the model it was being tested.
- ``KVIST_STAND_RUNS``    where rounds are written (default ``evals/.runs``, git-ignored).
"""
from __future__ import annotations

import os
import shutil
import tarfile
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EVALS = ROOT / "evals"
CASES = EVALS / "cases"
EXPECTED = CASES / "expected"
RUNS = Path(os.environ.get("KVIST_STAND_RUNS") or EVALS / ".runs")
FIXTURES = RUNS / "_fixtures"
WORK_ROOT = Path(os.environ.get("KVIST_STAND_WORK") or Path(tempfile.gettempdir()) / "code")


def config_dir() -> Path:
    raw = os.environ.get("KVIST_STAND_CONFIG")
    if not raw or not (Path(raw) / "config.json").is_file():
        raise SystemExit(
            "KVIST_STAND_CONFIG must name a folder with a config.json that holds only the provider "
            "and its key (see evals/README.md). Never point it at your own ~/.kvist."
        )
    return Path(raw)


_unpack_lock = threading.Lock()


def fixtures() -> Path:
    """The unpacked workspaces; unpacked on first use.

    Parallel cases ask at once: a folder that existed before it was filled let them
    copy it empty (round v45 ran four cases in empty folders). So one thread unpacks,
    into a side folder renamed into place only when complete.
    """
    with _unpack_lock:
        if not FIXTURES.is_dir():
            partial = FIXTURES.with_name(FIXTURES.name + ".partial")
            if partial.exists():
                shutil.rmtree(partial)
            partial.mkdir(parents=True)
            with tarfile.open(CASES / "fixtures.tar.gz") as archive:
                archive.extractall(partial, filter="data")
            partial.rename(FIXTURES)
    return FIXTURES


def round_dir(name: str) -> Path:
    return RUNS / name
