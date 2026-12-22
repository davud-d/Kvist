# Contributing

[Русская версия](CONTRIBUTING.ru.md)

Bug reports, fixes, documentation, translations and plugins are all welcome. You do not have to know the whole code.

## Where to start

- **Something is broken.** Open an [issue](https://github.com/davud-d/Kvist/issues): what you did, what you expected, what
  happened, and the output of `/doctor`. Check that it holds no keys or private paths.
- **A small fix.** Send a pull request right away.
- **A new feature or a change in behaviour.** Open an issue first, so that nobody's work is wasted.
- **Your own command or tool.** It may not need the core at all: see [plugins](docs/PLUGINS.md) and
  [skills](docs/SKILLS.md).

[How Kvist works](docs/architecture.md) explains the parts in ten minutes and says where to look.

## Your first pull request

1. Fork the repository and make a branch from `experimental`.
2. Set up the environment (below) and see the quick tests pass.
3. Write a test that fails, then the fix that makes it pass.
4. Run the tests of what you touched, for example `.venv/bin/python -m pytest kernel/tests/test_executor.py`, and ruff.
5. Open the pull request into `experimental` and say why the change is needed. CI runs the full set on Linux, Windows
   and macOS.

You may use AI tools; Kvist itself is written with one. You answer for the result: read it, test it, and be ready to
explain it.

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
steps. The layout of the repository, the
commands for every part and the known traps are in [`CLAUDE.md`](CLAUDE.md).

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
