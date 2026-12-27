# Kvist repository instructions

Shared reference for coding agents. For details, read the code, the module docstrings, `docs/` and each
frontend's README. The earlier architecture notes are in git history (`git log -p -- CLAUDE.md`).

## What this is

Kvist is a local terminal coding agent working on one workspace directory. An LLM emits one JSON response per
step with a batch of actions (read/write files, shell, web, ...); a sandboxed executor runs them, feeds the result
back, and repeats until done. Several frontends drive the same Python core.

## Layout

- `kernel/` — the core, Python package (`python -m kernel`). Subpackages: `agent/` (loop, router, native tools),
  `protocol/` (action protocol, parser, frontend events), `sandbox/` (executor, terminal, policies, approvals),
  `session/`, `context/`, `llm/`, `plan/`, `memory/`, `plugins/` (skills), `browser_mcp/` (MCP server for the person's own browser), `food/` (food orders: `docs/food.md`; the order page is `page_files/`, plain JS without a build), `market/` (Ozon and Wildberries: `docs/marketplace.md`; `pages/*.js` read the shops' pages, `pages/webview.py` is the hidden browser, run by the system's Python), `ssh/` (remote core), `config/`,
  `prompts/` (data), `tests/`.
- `kernel/session-rs/` — Rust crate `kvist-session`: `--session-op`, `--config-op` and `--config-info` without starting Python, and `--open-space` (a plain `kvist` opens Space
  with no Python first: `src/launch.rs`, Unix only; the installed wrapper runs it, exit code 3 = Python goes on)
  (Linux/macOS/BSD/Windows, optional; `kernel/session/native.py` and `kernel/config/native.py` hand requests to it, Python
  serves them when it is missing).
  Its `src/hub/` (`--hub`, Unix) owns the cores of all terminal windows that ask for it with `--agents`: several windows on one
  session, work that outlives its window, the live list of sessions (`docs/UI_API.md` §8j; `test_hub_native.py`). Used by Codex CLI and Space.
  It also answers `/btw` (`src/btw/`, docs/UI_API.md §7) beside the core, in the gateway or as `kvist-session --btw`; there is
  no Python twin, the core only writes `<session>.btw.json` (`kernel/agent/btw_card.py`). Never read an address or a key from it.
  `src/translate/` turns skills and MCP servers of Claude Code, Codex and OpenCode into Kvist's, watches them for changes and
  bridges remote MCP servers to stdio (`docs/TRANSLATE.md`); no Python twin, `kernel/plugins/translated.py` installs the results.
- `kernel/recorder-rs/` — Rust crate `kvist-rec` (Linux): records the `app_screen` skill's virtual screen to MP4 with
  its own small H.264 encoder, about 10 MiB of memory; run by `kernel/plugins/recorder.py`.
- `kernel/llm/catalog.json` — the provider, model, role, effort and API-setting tables, as data: Python loads it
  (`kernel/llm/catalog.py`), the Rust crate builds it in. Change the tables there, not in code.
- `frontends/` — `tui/{classic,ink,opencode,glass,codex,space}` (`space`: "Space", a chat over drifting stars with a side panel of cost/context/sources/files and the Claude-skin squirrel, plain text cells for any terminal and the Linux console; reuses Classic's `core.rs` by `#[path]`; `codex`: "Codex CLI" in the interface choosers, Codex CLI's Rust TUI code, Apache-2.0, on the stdio-multi protocol; one binary, frontends `codex` inline and `codex-full`; its squirrel pet is read at build time from the Ink skin's generated mascot-*-images.ts), `gui/{electron,tauri}`, `ide/{vscode,jetbrains}`, `android` and `ios` (iPhone/iPad; phone windows onto a computer's `kvist-web --lan`, one `/m/` page that turns into a three-pane tablet layout), `zed`,
  `voice`, `kvide`, `tray`, `cloud-android` and `cloud-ios` (the Kvist Cloud phone app: a WebView on `cloud/mobile`, served at the cloud's `/m`,
  plus the OS's own Google Pay / Apple Pay sheets; the cloud's side of paying is `cloud/backend/kvist_cloud/wallet.py`).
  Ink's TS modules are also imported by VS Code and OpenCode: check both sides.
- `scripts/` (installers, e2e smokes), `docs/` (`UI_API.md` = frontend protocol, `SKILLS.md`, `PLUGINS.md` = one-file plugins, `remote.md`),
  `branding/`, `site/`.
- Imports are `kernel.<subpackage>.<module>`; the classic terminal and Zed frontend are imported by bare name
  (`kernel/__init__.py` and `pytest.ini` add them to `sys.path`).
- `LocalAgent` (`kernel/agent/agent.py`) is assembled from functions bound as methods (`_run_loop = run_loop`).
  The logic lives in `agent_runtime.py`, `agent_model.py`, `plan_mode.py`, ...; edit those, not `agent.py`.

## Git (MANDATORY)

- Two long-lived branches: `experimental` and `main`. Every change is committed on `experimental` first, never
  on `main`. It reaches `main` only after the user checked it and explicitly confirmed, via
  `git merge --ff-only experimental` (first `git merge-base --is-ancestor main experimental`).
- Never create other branches or worktrees unless the user asks. Ask first if isolation seems necessary.
- Push only when the user explicitly asks, and only to the backup remote: `git push relay <branch>`.
  NEVER push to `origin` / GitHub; publishing is a manual, human-only action.

## Commands

```bash
python3 -m venv .venv && .venv/bin/python -m pip install -r requirements-dev.txt

.venv/bin/python -m kernel --workspace "<path>"          # run the agent
.venv/bin/python scripts/run_task.py "<prompt>"          # headless single task

.venv/bin/python -m pytest                               # all Python suites
.venv/bin/python -m pytest kernel/tests/test_x.py::name  # one test
.venv/bin/python -m pytest -m offline_smoke              # fast, no credentials
.venv/bin/python -m pytest -m ""                         # also slow PTY/real-process tests
.venv/bin/python -m ruff check .
.venv/bin/python scripts/e2e_tools_smoke.py              # tools vs a fake provider (~3 s)
.venv/bin/python -m compileall -x '\.agent-workspace/|/workspace/' -q .

cd kernel/session-rs && cargo test && cargo build --release   # then test_session_native.py compares it with Python
kernel/session-rs/rattle-tests/run.sh   # tests of /btw in Rattle (x86-64 Linux; says how to get the compiler)
cd kernel/recorder-rs && cargo test && cargo clippy --all-targets && cargo build --release   # tests decode with ffmpeg
cd frontends/tui/ink && npm install && npm run build && npm test && npm run typecheck
cd frontends/ide/vscode && npm test && npm run typecheck
cd frontends/gui/electron && npm test
cd frontends/android && ./gradlew :app:testDebugUnitTest :app:assembleDebug   # JDK 21, ANDROID_HOME
cd frontends/ios && swift test && scripts/live-check.sh   # KvistCore (Linux ok); the app itself builds only on macOS: xcodegen generate
node frontends/web-local/tests/browser/tablet.mjs   # the /m/ page's tablet layout (Playwright)
cd cloud/mobile && npm ci && npm test && node tests/browser/run.mjs   # the Kvist Cloud phone page; see cloud/mobile/README.md (workflow cloud-mobile.yml)
cd frontends/cloud-android && ./gradlew :app:testDebugUnitTest :app:assembleDebug   # JDK 21, ANDROID_HOME
cd frontends/cloud-ios && swift test   # the core (Linux ok); the app itself builds only on macOS: xcodegen generate
cd frontends/gui/electron-legacy && npm test
cd frontends/gui/tauri && node --test "tests/*.test.mjs" && (cd src-tauri && cargo test)
cd frontends/tui/codex && cargo test && cargo clippy --all-targets && cargo build --release
cd frontends/tui/space && cargo test && cargo clippy --all-targets && cargo build --release
```

## Things that bite

- Searching: use `git grep` / `git ls-files` (tracked files only). Never `grep -r` / `find` over the repo: it walks
  `node_modules`, `.venv`, build output and is very slow.

- Config: `~/.kvist/config.json`. Use `KVIST_CONFIG_DIR=<dir>` to try a first run; never fake `HOME` for it.
  Never print config secrets: read exact non-secret keys only.
- Per-project state lives in `<workspace>/.kvist/` (sessions, change journal, logs). Frontends use
  `main.py --session-op ...`, never the files.
- `--session-op` has two implementations: `session_store.py` (+ the storage half of `agent_logging.py`,
  `durable_json.py`, `sandbox/redaction.py`) and `kernel/session-rs`. A change to one is a change to both;
  `test_session_native.py` fails until they agree again, and is skipped when the crate is not built.
- `--config-op`/`--config-info` likewise: `main.py` + `kernel/config/` and `kernel/session-rs/src/config_ops.rs`;
  `test_config_native.py` holds them together. A new op is added to both and to `config/native.NATIVE_CONFIG_OPS`.
- Several cores run in one folder: never rely on the folder's *active* session inside a running core (another window moves
  that marker); use the agent's `current_session`. Raise `REVISION` in `session-rs/src/hub/link.rs` when the hub's wire form changes.
- A session may work in its own copy (`/worktree`, `kernel/session/session_worktree.py`): `agent.executor.workspace` is where the files
  are, `session_root(agent)` is the project. What outlives the copy (memory, rules, schedules, sessions) goes to the latter.
- `--open-space` (`session-rs/src/launch.rs`) decides like `kernel/launcher.py::open_space_directly`; `test_launch_native.py`
  holds them together. A change to what makes a launch "plain" is a change to both.
- The secret mask walk has two implementations: `sandbox/secret_paths.py` and `session-rs/src/secret_walk.rs`
  (it answers only what it classifies exactly); `test_secret_walk_native.py` holds them together.
- Adding an action type: update `protocol/protocol.py`, the parser schema, the executor dispatch and the role
  prompts in `kernel/prompts/system/` (`test_prompt_protocol_sync.py` enforces it).
- Editing a bundled skill means raising its version and updating `kernel/tests/bundled_skill_digests.json`.
- Keys in `agent_context.SECTION_PRIORITIES` must match rendered section headers exactly.
- New message in `frontends/ide/vscode/src/messages.ts` needs handlers in both VS Code and JetBrains hosts.
- Raise `kernel/ssh/wire.REVISION` whenever the remote proxy/daemon wire contract changes.
- Tests must never start the real tray daemon or touch the network; use the fakes in `kernel/tests/conftest.py`.
- Doc changes need their Russian twin (`*.ru.md`).

## Conventions

- Every module starts with `# -*- coding: utf-8 -*-` and `from __future__ import annotations`.
- Dataclasses use `slots=True`; run state mutates through `RunState`.
- User-facing strings are bilingual EN/RU.

## Code generation rules

1. Code, comments and internal reasoning in English; the final reply to the user in Russian (informal «ты»).
2. No premature abstraction or speculative generality; no parameters/flags for hypothetical futures.
3. A function does one thing. Early return over nesting; max depth 3.
4. No silent exception swallowing; catch specific exceptions, never bare `except`.
5. Comment only the "why". Prefer the simple solution when it meets the requirement.
