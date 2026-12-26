# Changelog

[Русская версия](CHANGELOG.ru.md)

Everything since the tag `v0.1.0b1` (25 September 2026), summarised from
`git log v0.1.0b1..HEAD`: more than 1,600 commits.

## 1.0.0 — 26 December 2026

The first stable release. Stable means the core and the terminal interfaces. The editor extensions, the desktop, phone
and web apps, Zed, voice, Dive, Kvist Cloud and the food and shopping skills are experimental.

### Added

- **Working together.** Several terminal windows share one owner of sessions, with a live list of them; `/worktree`
  gives a session its own copy of the project; parallel sessions leave each other short notes; `/btw` asks how the work
  goes without touching it.
- **Steering a run.** Esc stops at once, words typed during a turn reach it, the model and the effort change on the
  fly, `/restart` and an update that installs itself.
- **Long work.** `/compact` and compaction near the context limit, a task list beside the conversation, earlier
  conversations brought back when they matter.
- **Space and Codex CLI.** Two more terminal interfaces.
- **More models and packages.** Claude Agent through a local Claude Code, local Ollama, lite mode for small local
  models, audio and video in `read_file`; npm, Debian, RPM and Arch packages.
- **Errands.** `/food` orders from Yandex Eda, and a marketplace skill shops on Ozon and Wildberries.

- **Agent loop.** Batches of actions with several shell commands side by side,
  background shell commands (`job_output`, `job_stop`), waiting and scheduling
  that wake the agent by time, model-offered plan mode, ten helpers, best-of and
  council runs in their own worktrees, a live context meter and `/context`.
- **Memory and notes.** Session recaps and background reading so Kvist remembers
  past sessions; `KVIST.md` as Kvist's own project notebook; skill storage on
  SQLite.
- **Providers.** The Responses API wherever an OpenAI-compatible provider takes it,
  with Chat Completions as the fallback; sign in with a ChatGPT Plus/Pro plan, waiting out a spent plan
  window, native tool calling through the Anthropic adapter, Kimi Code, Inception,
  NVIDIA NIM, extra HTTP headers for custom providers (`/headers`), a bundled per-model price
  table.
- **Sandbox and approvals.** Container mode for benchmark tasks, auto mode that
  remembers allows and pre-approves skills, and a net broker for skill network access.
- **Skills.** A skills platform in every frontend, bundled browser, design,
  video, visualize, desktop, documents, Gmail, Telegram and `kvist_docs` skills,
  `app_screen` for graphical programs on the agent's own hidden screen, and the
  `/website` command.
- **Interfaces.** OpenCode's terminal interface (`--frontend opencode`), Glass
  (a Rust terminal interface over a photo), a voice frontend, Kvist Desktop,
  a tablet layout for the phone page, an Android companion app, a first-run setup
  screen and an installer screen for `curl | bash`, a web client, a Zed
  integration, inline completion (a fill-in-the-middle code model where the
  provider's API has one: Inception, DeepSeek) and commit message generation in
  the IDE plugins.
- **Remote and platforms.** A core on a server that outlives its frontends over
  ssh (PuTTY's `plink` on Windows), an experimental FreeBSD, OpenBSD and NetBSD
  run, a Termux build.
- **Feedback.** `/feedback` drafts a GitHub issue, shows it as a letter and sends
  it only after you agree.
- **Kvist Cloud.** A hosted service with plans, a trial, server-side ChatGPT
  sign-in, per-machine provisioning and an admin panel (AGPL, under `cloud/`).

### Fixed

- **Providers.** Reasoning-effort and `tool_choice` rejections from custom gateways
  and DeepSeek no longer break a run; the model is reselected after a provider
  switch; a stream that loses a call's arguments is asked again without streaming.
- **Sandbox.** Memory limits for child processes, root-owned system binaries are
  trusted when running as root, `sandbox=host` commands get your real `HOME`,
  `plink` never reaches a host you have not confirmed, shell works from the home
  directory.
- **Security.** Secret and closed files (`KVIST-IGNORE.md`) stay closed to file tools, commands, patches and helpers;
  approval dialogs show all of what is approved; host programs are not taken from the workspace.
- **Windows.** Child processes no longer inherit the core's stdin (a stall in
  best-of), paths in imported Cursor and Continue sessions, uninstalling skills.
- **Sessions.** A typed follow-up stays in the journal of an unfinished task.
- **Interfaces.** Plan dialog shows the proposed plan, scrollbars for dark IDE
  themes, the update notice is a toast and not a reply, and many smaller screen
  and input fixes in the terminal, Glass, web and IDE frontends.
- **Installers and CI.** VS Code extension install retries without `--force`,
  Termux build dependencies and timeouts, platform-dependent tests.
