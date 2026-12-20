# Contributing

[Русская версия](CONTRIBUTING.ru.md)

## Development environment

You need Python 3.11 or newer.

```bash
git clone https://github.com/davud-d/Kvist
cd Kvist
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m kernel --workspace "<path>"   # run the agent
```

On Windows use `py -m venv .venv` and `.venv\Scripts\python.exe`. The frontends
need Node.js (and Bun for the OpenCode one); each has its own README with build
steps. The layout of the repository is in [`CLAUDE.md`](CLAUDE.md).

## Checks

Run these before you open a pull request:

```bash
.venv/bin/python -m pytest              # all Python suites
.venv/bin/python -m pytest -m offline_smoke   # fast, no credentials
.venv/bin/python -m pytest -m slow      # slow PTY and real-process tests
.venv/bin/python -m ruff check .
```

Tests must not touch the network or start the real tray daemon; use the fakes in
`kernel/tests/conftest.py`. If you change a frontend, run its own tests too, for
example `cd frontends/tui/ink && npm install && npm test`.

## Branches

Every change goes to the `experimental` branch first, never straight to `main`.
Open your pull request into the `experimental` branch (base: `experimental`).
A pull request into `main` is accepted too; the maintainer will move it over
to `experimental`. `main` is moved only by a
fast-forward merge from `experimental`, after the maintainer has checked the
change.

## Conventions

- Every Python module starts with `# -*- coding: utf-8 -*-` and
  `from __future__ import annotations`.
- User-facing strings are bilingual, English and Russian.
- A change to a document needs the same change in its Russian twin (`*.ru.md`).
- Comment the why, not the what. No silent `except`; catch specific exceptions.
- A frontend draws tool calls only from the `tool` object of an event and never shows a name of its own
  ([`docs/TOOL_VIEW.md`](docs/TOOL_VIEW.md)).
- Commit messages follow `type(scope): summary`, for example
  `fix(agent): ...`, `feat(ui): ...`. One change, one commit.

## Skills

A skill proposed to Kvist must give every tool a `view` whose names a person who is not a programmer
understands at once. Name a tool for what it really does, not by translating its internal name. The Russian
name is a natural noun phrase (Открытие страницы, Заполнение формы), not a word-for-word translation and not
jargon. The target shows what the call touches and never typed text. A pull request whose tools are named
with internal or unclear names is not accepted. See [`docs/TOOL_VIEW.md`](docs/TOOL_VIEW.md) and
[`docs/SKILLS.md`](docs/SKILLS.md).

## Security

Do not report vulnerabilities in issues or pull requests; see
[`SECURITY.md`](SECURITY.md).
