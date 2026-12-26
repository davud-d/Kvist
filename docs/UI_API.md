# Kvist UI API — building frontends

*(Русская версия: [UI_API.ru.md](UI_API.ru.md))*

This document is the **complete contract** for putting any frontend on top of the
Kvist agent core — a terminal, a web app, an Electron/JS GUI, a Telegram bot, or
an IDE plugin. It is written to be sufficient on its own: a person or an AI can
implement a frontend from this file alone, **without reading the Python core**.

---

## 1. The idea

The agent core is frontend-agnostic. It never touches the terminal directly. It
only:

- **emits** what it produces — live status, plan/step reasoning, streaming text,
  the final answer, errors; and
- **asks** for what it needs — a menu choice, a line of text, a secret, or a
  yes/no confirmation of a dangerous command — and **blocks** until answered.

The terminal is just the default frontend. Everything else is a thin adapter over
the same contract. There are two ways to consume it.

---

## 2. Two integration modes

### Mode A — implement the protocols in-process (same Python process)

Write a class with the `AgentUI` methods (§5) and, if you handle dangerous
commands, an `ApprovalGate` (§6), then inject them:

```python
agent    = LocalAgent(client, executor, config, ui=my_ui)   # agent.py
executor = SafeExecutor(workspace, approvals=my_gate)        # executor.py
```

`main.build_agent(..., ui=my_ui)` also accepts an injected UI and reuses
provider/model/credential resolution. This mode is **synchronous**: the agent
calls your methods on its own thread, so input methods must block until the user
answers. Good for a Python GUI that already runs the agent on a worker thread.

### Mode B — the event stream (recommended for GUI / web / Telegram / IDE / other languages)

Turn the boundary into **data**: the core emits JSON-serializable events and reads
JSON responses. This is what separate-process and non-Python frontends want. The
pieces (all stdlib, no extra dependencies):

- `frontend_protocol.py` — the typed events (each has `to_dict()`) + `PROTOCOL_VERSION`
  + a thread-safe `FrontendChannel`.
- `event_stream_ui.EventStreamUI(channel)` — an `AgentUI` that emits events;
  input methods block on `channel.request(...)`.
- `event_session.EventSession(channel, agent)` — runs `agent.run(...)` on a worker
  thread and exposes the events; `EventApprovalGate(channel)` turns confirmations
  into events too.
- `event_stdio.py` — a ready-made newline-delimited-JSON transport.
- `frontends.py` — the universal `--frontend NAME` dispatcher (§9).

**A non-Python frontend does not import any of this.** It just launches the core
as a subprocess and speaks JSON (§8).

---

## 3. Launching a frontend

```bash
kvist --workspace /path/to/project --frontend stdio      # event stream over stdio
kvist --workspace /path/to/project                       # default terminal REPL
```

Optional per-run stdio overrides:

```bash
kvist --workspace /path/to/project --frontend stdio \
  --provider omniroute \
  --fast-model ds-web/deepseek-v4-flash \
  --smart-model ds-web/deepseek-v4-pro \
  --role devops \
  --approval-mode ask
```

Model overrides are atomic: supply both model flags or neither. `--role` is
one of `auto`, `coder`, `devops`, or `chat`. `--approval-mode` is `ask` or
`deny`; there is deliberately no unsafe `allow-all` mode.

- `--frontend terminal` (default) → the interactive terminal REPL.
- `--frontend stdio` → newline-delimited JSON on stdout/stdin (§8).
- `--frontend <name>` → an external frontend `kvist_frontends/<name>.py` (§9).
- `--frontend stdio --resume` → resume the active session's checkpoint instead
  of submitting a goal (no stdin goal line is read; §8a).
- `--session-op …` → one headless session lifecycle operation, JSON out (§8a).
- `--doctor` → a plain-text health report (modules, frontends, provider, keys, settings), exit 1 when a check failed; `--yes` agrees to the model test request
- `--commit-message` → a commit message for a change payload on stdin, JSON
  out (§8b).
- `--acp` → the Agent Client Protocol on stdin/stdout, for hosts such as Zed
  (§8c). The workspace arrives with `session/new`, so `--workspace` is not used.
  `--login` is valid only with it: configure provider credentials in that
  terminal and exit. This mode is not an NDJSON event stream and does not use
  `PROTOCOL_VERSION`; it is a JSON-RPC peer, and what it can and cannot do for
  a given host is recorded in [`frontends/zed/README.md`](../frontends/zed/README.md).

(During development, without the built binary, use
`.venv/bin/python -m kernel --workspace … --frontend stdio`.)

---

## 4. Protocol version & compatibility rules (READ THIS)

- The **first event on every stream is `hello`**, carrying `protocol_version`
  (currently `1`). Check it; refuse or adapt on mismatch.
- **`protocol_version` bumps only on a breaking change** to existing event/response
  shapes.
- **Adding a new event `type` is NOT breaking.** A frontend **MUST ignore event
  types it does not recognise** (forward-compatibility). Switch on `type` and let
  unknown types fall through.
- Fields may be *added* to an existing event without a version bump; do not assume
  an exact key set — read the keys you need.

---

## 5. `AgentUI` — the output + input surface (`ui.py`)

A structural `typing.Protocol` (no subclassing needed). Methods, grouped:

**Live status / reasoning (fire-and-forget):**
`start_live()`, `stop_live()`,
`update_live(user_message, status, step, progress=0, plan_step="working", is_error=False)`
(`progress` is derived by the runtime from the phase of the response's calls; the model never reports one),
`print_plan(markdown)` (the plan the model proposes, before the person is asked to accept it), `print_step_header(step, command)`, `debug_print(message)`.

**Responses:**
`print_final(final_message, user_messages=None)`, `print_user_markdown(message)`,
`print_result(message)`, `print_notice(message, level="info")` (outside the conversation: a toast, not a reply; the update notice uses it), `print_error(message)`, `print_sandbox_notice(note)`,
`render_user_markdown(message, fallback_style="") -> str`,
and streaming via `live_markdown()` — a context manager yielding an
`update(message)` callback (each call replaces the whole rendered response with
the new cumulative text). The callback may also carry `update.reasoning(message)`,
a second channel that streams the model's cumulative thinking text; callers probe it
with `getattr(update, "reasoning", None)` so UIs without a reasoning channel still work.

**Input (blocking, return the answer):**
`choose_option(title, options, current_value="", help_text="") -> str | None`,
`prompt_text(title, current_value="", help_text="") -> str | None`,
`prompt_secret(title, current_value="", help_text="") -> str | None`.

**Attribute:** `verbose: bool`.

Defaults: `terminal_banner.TerminalBannerUI` (Rich; degrades to a plain log stream
without a TTY).

---

## 6. `ApprovalGate` — human-in-the-loop confirmations (`approvals.py`)

Structural `Protocol` with two methods:

- `confirm_command(command: list[str], reason: str, timeout: float | None = None,
  folder: str = "") -> bool` — a **dangerous shell command** (argv + reason). `folder` is
  the subfolder of the workspace the command runs in and is passed only when it is not the
  root; a gate without the parameter gets it as a line at the end of `reason`. `timeout`
  (seconds) is passed by auto mode alone, which asks the person when its classifier cannot
  decide; a gate that gets one raises `ApprovalTimedOut` when nobody answered in time.
- `confirm(title: str, body: str, question: str) -> bool` — a **file overwrite** or
  policy prompt.

Default `TerminalApprovalGate` renders a prompt and reads y/N; it is **fail-closed
off a TTY** (raises rather than silently allowing). Inject a different gate via
`SafeExecutor(workspace, approvals=...)`. In the event stream, `EventApprovalGate`
turns each call into an `input_request` of `kind == "confirm"` and returns
`bool(approved)` — so a disconnected/closed frontend **denies** (stays fail-closed).

---

## 7. The event catalog

Every event is a JSON object with a `"type"` field. Outbound (core → frontend):

| `type` | Fields | Meaning |
|---|---|---|
| `hello` | `protocol_version:int`; optional `provider:str, models:object, model_names:object, role:str, approval_mode:str, session:str, has_checkpoint:bool, effort:str, commands:string[], auto_approval:bool, edit_mode:str, person:object` | handshake and effective run configuration; always first. `person` is what `name` saved, `{"name": str, "form"?: "masculine"|"feminine"}`, for a frontend that greets the person by name; absent when no name is set. `auto_approval` (auto mode is on) and `edit_mode` (`manual` or `accept_edits`, as `mode` sets it) say where the two approval switches stand when the connection opens, so a footer that shows the permission mode starts from the truth; `approval_mode` is only the launch argument. `effort` (the reasoning-effort level) and `commands` (the names `command` accepts, `resume`, `council` and `best-of` included) are sent by `--frontend stdio-multi`. `state_pending:true` (only then present) marks the early hello of a start in a folder whose `.kvist` was not made by Kvist on this computer: `session` is `""`, `has_checkpoint` `false`, there is no agent yet, and the first thing that follows is an `input_request` with `purpose: "foreign_state"` (below); the real session arrives as a `session` event, never as a second `hello`. |
| `manifest` | `roles:object[], effort_levels:object[], providers:object[], model_roles:string[], default_models:object, mentions:string[], slash_commands:object[], plugin_commands:object[], plugin_problems:string[], api_settings:object[], styles:object[], themes:object` | UI-facing metadata catalog built by `core_manifest.build_manifest`; sent once after `hello` (by `--frontend stdio` and `--frontend stdio-multi`) so frontends can populate pickers dynamically without hardcoding. `styles` lists the picks (`{value, description}`); each pick also sets the chat voice, which the core derives and the manifest does not carry. `slash_commands` is the list a frontend should offer after `/`: `via: "core"` marks a command this core carries out (send a `command` message and draw its dialogs), `via: "goal"` one the core expands itself (`/website`: send the typed line as an ordinary request), and an entry without `via` exists only in the Classic Legacy terminal and is not to be offered. `plugin_commands` (`{name, description, path}`) are the plain plugins of the global and the project `plugins` folders ([PLUGINS.md](PLUGINS.md)): offer each after `/` next to the built-in commands and send the typed line as an ordinary `goal`, which the core expands; `plugin_problems` are the plugin files that declare no usable command, one readable line each, worth showing as a warning. When the message starts with `@`, show `mentions` filtered by the typed prefix. Insert the selected string and a space, leaving the message open for editing. |
| `live_start` / `live_stop` | — | live status begins / ends |
| `status` | `user_message:str, status:str, step:int, progress:int, plan_step:str, is_error:bool` | per-step progress; during a call `user_message` is the call's label built by the core ("reads src/x.py") |
| `step` | `step:int, plan_step:str, thought:str, user_message:str, tool:object, reasoning_seconds:number, call_id:str, batch_id:str` | one tool call of a model response. `tool` says what the call is in the person's words and carries what a card needs ([TOOL_VIEW.md](TOOL_VIEW.md)): `kind` picks the card, `name` is `{en, ru}`, `target` what it touches, `input` its data (a command, a path, the text of an edit); a frontend draws only from it and never sees the core's action names. A `step` **without** `tool` is the model's words only (`user_message`): show them, draw no card (the model's own closing calls are never shown as calls). `reasoning_seconds` is how long the model spent thinking before it (0 when it did not think). `batch_id` names the model response the call came from: the calls of one response share it and may be shown as one group. `call_id` names the call; its `action_result` carries the same one. `thought` is always `""` (the model no longer writes one). `user_message` is the response's own text for the person on the first `step` of its batch and `""` on the others, so a frontend that shows it per step shows it once. |
| `action_result` | `step:int, tool:{kind, name}, ok:bool, summary:str, output:str, exit_code:int\|null, path:str\|null, first_line:int\|null, lines_added:int\|null, lines_removed:int\|null, file_delta?:object, patch:str\|null, call_id:str, batch_id:str` | the outcome of one executed call (match it to its `step` by `call_id`, or by `step`; the step's `tool` has the rest). Read-only calls of one response run in parallel, so several `step` events can arrive before their results; the results still arrive in call order. A writing call skipped because an earlier write of the same response failed gets `ok:false` and the summary "Skipped: an earlier write failed". `summary` is one short line ("Wrote 3 lines", "Command exited with code 0", "2 matches"). `output` is the redacted output of a `terminal`, `git` or `handoff` call or the error text of a failed call; it is capped at 4000 characters, keeping the head and the tail with an `[... N characters omitted ...]` marker between them. `exit_code` is set for a command of kind `terminal` only (`null` when denied or timed out). `path` and `first_line` are set for kinds `write`, `edit` and `delete` (a deletion's `patch` goes to `+++ /dev/null`; a folder deleted has no `patch`, and its `summary` says how many files went): `first_line` is the 1-based line of the resulting file where the written text starts (`1` for a new file, the first line of the appended text or of the first replaced occurrence for an edit) so a diff can be numbered; it is `null` for a failed write. `lines_added`/`lines_removed` are the write's line diff, counted by the executor that saw the text it replaced (`null` for anything but a successful write), for a frontend that shows per-call counts. Successful journaled workspace writes also carry `file_delta:{added:int, removed:int, created:bool, changed:bool}` relative to the file before this request first touched it. Replace the displayed file totals with these counts; `changed:false` removes the entry. Older events lack this field. `patch` is the same write as a unified diff (`--- a/PATH` / `+++ b/PATH` or `/dev/null`, then `@@ -a,b +c,d @@` hunks with three lines of context, secrets redacted), for a frontend that shows what changed in a file; hunk numbers are the file's own lines, so no `first_line` arithmetic is needed. It is `null` for anything but a successful write and for a write that changed nothing; past 200 000 characters it is cut at a line and ends with `\ patch truncated`. The model never sees it. Not sent for the model's own closing calls, nor for calls a runtime guard rejected before they ran (read-only or plan-authorization blocks); a web-search/URL budget refusal is sent as `ok:false`. |
| `action_output` | `step:int, output:str, call_id:str` | live output of a running command (kind `terminal`), sent while it runs and before its `action_result`. `output` is a **snapshot** of the most recent output (at most 4000 characters, redacted as a whole), not a delta, so replace what you show. Events come at most about every 120 ms, and the last one is never dropped. It is a preview only: the complete, capped output still arrives with the `action_result`, which ends the live output for that `step`. A command that prints nothing sends none. |
| `call_begin` | `call_id:str, tool:object` | a native tool call the model has **finished writing while it still writes the next ones**. A response may hold dozens of calls, and each call's `step` comes only when the runtime reaches it, after the last was written; this lets a frontend show the calls one by one. `tool` is shaped like a `step`'s ([TOOL_VIEW.md](TOOL_VIEW.md)), with `input` holding at most the call's `path`. Sent for every call the person sees, once the next call has begun (the last call of a response gets none: its `step` follows at once). The `step` with the same `call_id` fills the card in, so a frontend that draws `call_begin` must reuse the card. Live only; the JSON text protocol sends none. |
| `call_stream` | `call_id:str, tool:{kind, name}, path:str, field:str, line:int, text:str, done:bool` | text of a native tool call **while the model is still writing it**: a `write` call sends `content`, an `edit` sends `new_text` (and `old_text` when it replaces text), named like the step's `input` keys. `text` is a **delta** of whole words starting at line `line` (0-based within the field; a delta may begin in the middle of that line), so append it; the word still being written is held back until a space or newline ends it, so a secret is redacted as one piece. `done: true` closes the field and its `text` may end without a newline. Every delta of the first line has `line` 0, so append those; a `line` of 0 restarts the field (a retried request) only once the text you hold has passed line 0 (contains a newline). At most about every 50 ms, before the call's `action_result`. Live only; the JSON text protocol and other tools send none. |
| `job_started` | `job_id:str, command:string[], purpose:str, call_id:str` | a Background command (a `step` of kind `terminal` with `input.background: true`) started a background job; the call itself answered at once with the job id and the process keeps running. `command` is the argv, `purpose` the model's own label, `call_id` the `step` call that started it, so a frontend may attach the job to that call's card. Recorded in the session journal. |
| `job_output` | `job_id:str, output:str` | live output of a running background job: a **snapshot** of its tail (redacted, capped), not a delta, so replace what you show. At most about every 120 ms, the last one is never dropped. Live-only, never recorded; the capped tail arrives again with `job_finished`. |
| `job_finished` | `job_id:str, status:str, exit_code:int\|null, output:str` | a background job ended. `status` is `exited` (`exit_code` set), `timed_out` or `stopped` (`job_stop`, or the core killed it when the turn ended; `exit_code` may be `null`). `output` is the redacted, capped tail. Without `--wake` a job still running when the agent answers is killed by the core, so every `job_started` gets its `job_finished` before `turn_end`. With `--wake` the job keeps running after the answer and its `job_finished` arrives between turns, followed by a `wake` turn. Recorded in the session journal when it arrives during a turn. |
| `job_notice` | `text:str, job_ids:string[]` | what the runtime told the **model** about background jobs (new output, completions) before its next request, exactly as the model saw it (redacted, capped). A frontend may show it as a muted note; it is not an instruction to the person. Recorded in the session journal. |
| `neighbors` | `count:int, overlap:int` | how many other Kvist runs work in this workspace (the same folder, a parent or a nested one), and how many of them recently changed a file this run changed too. Sent before a model request and only when a number changed, so a person working alone never gets it; the turn ends with `0, 0` if anything else was sent. Show it beside the running turn's status and hide it at `turn_end`: nothing refreshes it between turns (`/neighbors` lists them at any time). Live-only, never recorded. |
| `neighbor_note` | `title:str, run:str, text:str, late:bool` | a short note (up to 300 characters) that another session's model left for this run with `sessions notify`. The model got it at the end of its next request, marked as another session's words. `late`: it came after the last request, so only the person sees it. Untrusted plain text: never render it as markup. Recorded in the session journal. |
| `remembered` | `line_id:str, state:str, text:str, quote:str, everywhere:bool, message:str, replaces:str` | a line Kvist put on the person's page "how this person works" because they just said it (`state`: `kept`, or `changed` when it replaced an earlier line, whose id is in `replaces`), or whose change was taken back (`undone`). `message` is the whole line to show, in the person's language ("запомнила: называй полный путь к файлу"); `quote` is their own words it rests on; `everywhere`: it holds in every project. It comes beside the turn, sometimes after it has ended: a `--frontend stdio` core may stay up to 15 seconds after `turn_end` for it. To start something else meanwhile, close its stdin: it leaves at once, and the next core reads the message it had no time for. Offer to take the line back with `undo_remembered` (below); the core then answers with `state: "undone"` for the same `line_id`: put its `message` in the place of the line, it may say that the earlier line is back. `line_id` is empty when a whole list was taken back: show the message as a line of its own. Untrusted plain text: never render it as markup. Recorded in the session journal. |
| `steer` | `id:str, state:str, text:str` | what became of a `steer` message (§8f). `taken`: the model gets it now, so show `text` here as the person's message (also in a replayed journal; it does not begin a turn). `returned`: it is the frontend's again |
| `unsent` | `text:str` | the last message was taken back (§8f, `interrupt`): remove it and everything after it, and put `text` into the input. Never in the journal, which no longer has the turn |
| `task_state` | `state:str, reason:str` | the task's life cycle (§8f): `running`, `pause_requested`, `paused`, `resuming`, `cancelling`, `cancelled`, `completed`, `failed`, `awaiting_input`, `idle`. Show "pausing…" for `pause_requested` and "paused" only when `paused` arrives. `awaiting_input` means the turn is blocked on the person: it is sent when the first `input_request` of the turn opens (approvals, plan questions, the step-budget question, `ask_user`, a skill's permission) and `running` follows when the last open one is answered, times out (`input_closed`) or is cancelled. Mark the session as "needs you" (tab, tray, notification), and let the dialog itself come from the `input_request`. Dialogs of a command between turns do not change the state (it is `idle`). Live-only, never recorded. |
| `screen` | `screen_id:str, skill:str, title:str, state:str, url:str, stream_url:str, frame_url:str, control:str, input_url:str, done_url:str` | the agent's own virtual screen (a skill with the `display` capability, e.g. `browser`). `state`: `starting`, `running`, `paused`, `unavailable`, `closed` (URLs empty once closed). `stream_url` is an MJPEG stream for a small preview, `frame_url` one JPEG, `url` a page for a browser tab. All three are `http://127.0.0.1:<port>/…` addresses that carry their own access token and are view-only; open nothing but loopback addresses from them. `frame_url` also takes `&w=<px>&q=<quality>` for a smaller picture, and `stream_url` the same plus `&fps=<1..60>` (a relay over a thin link, as Kvist Cloud does: it never forwards these addresses, see `cloud/docs/ARCHITECTURE.md`). `control` is `agent`, or `person` while the skill has handed the screen to the person (the browser's `hand_over`, to sign in to their own account); then `input_url` and `done_url` take their input and their "done" (see Previews), otherwise they are empty. A window Kvist opens for the person alone (in Kvist Cloud, to sign in to a delivery site or a shop or to pay: `skill` is `window`) also has `purpose` (`sign_in`, `pay`), `service` (`eda`, `wb`), `address` (the host of the page on it) and `fields` (`[{x, y, w, h, kind}]`: where the page takes words, as fractions of the picture, and which keyboard fits: `text`, `tel`, `email`, `number`, `password`, `search`, `code`); it is `starting` until its page is there. Its "done" closes it. Live-only. |
| `order_page` | `page_id:str, state:str, url:str` | only in Kvist Cloud: the page of a finished food order (`state`: `open`, `closed`), served on `http://127.0.0.1:<port>/<secret>/` like the one that opens in a browser elsewhere. The cloud shows its own copy of the page beside the chat and relays only its data. Live-only. |
| `skill` | `skill:str, version:str, name:str, state:str` | a skill was attached to or detached from the task (`state`: `attached`, `detached`). Recorded in the journal. |
| `helper` | `agent_id:str, event:str, state:str, session:str, task:str, summary:str`; optional `stopped_by:str` | a short notice about a helper agent (`event`: `started`, `update_applied`, or the state a helper reached: `done`, `failed`, `stopped`, `paused`; `state`: `starting`, `running`, `paused`, `done`, `failed`, `stopped`; `stopped_by`: `person` when the person stopped it, `agent` or a core reason otherwise). Its full activity is the service session named in `session`, readable with `--session-op history`. Recorded in the journal, also when it happens between turns (a helper that outlived the answer). Nothing of a helper is sent to or recorded in another session than the one that started it. |
| `helper_activity` | `agent_id:str, phase:str, call_id:str, tool:object, ok:bool\|null, summary:str, output:str` | one call of a helper as it happens: `phase` is `step` when it starts and `result` when it ends (`ok`, `summary`, and `output`: its last three non-empty lines, redacted). `tool` is shaped like a `step`'s ([TOOL_VIEW.md](TOOL_VIEW.md)). Match the two by `call_id`. Live only: the helper's service session journals its full activity, the main journal keeps the `helper` notices. |
| `helper_reasoning` | `agent_id:str, text:str, append:bool, done:bool` | a helper's thinking as it arrives, redacted: `append` as in `reasoning_chunk`; `done: true` (with an empty `text`) ends the thought, which is then in the helper's service session journal. Live only. |
| `bestof_started` | `run_id:str, task:str, count:int, base:str, executors:[{executor_id, style, branch, session}]` | a best-of run begins: `count` executors work on the same `task` from the same base commit (`base`, a short hash), each in its own branch and child session (`session`, readable with `--session-op history`). Recorded in the journal. |
| `bestof_status` | `run_id:str, executor_id:str, style:str, branch:str, state:str, step:int, tests:{state, summary}, diff:{files, added, removed}, usage:{input_tokens, output_tokens, cost_approx}` plus `usage.cache_read_tokens` and `usage.cost_usd` when known | one executor's current state; a snapshot, each replaces the previous one of the same `executor_id`. `state`: `waiting`, `running`, `finished`, `failed`, `stopped`, `eliminated`, `lost`. `tests.state`: `unknown`, `running`, `passed`, `failed`. `usage` sums the executor's model calls; `cache_read_tokens` and `cost_usd` are left out when unknown (a missing price is not zero). Live only. |
| `executor_activity` | `run_id:str, executor_id:str, phase:str, call_id:str, tool:object, summary:str, output:str`; optional `ok:bool` | one call of an executor as it happens, shaped like `helper_activity` (`tool` included): `phase` is `step` when it starts and `result` when it ends (`ok`, `summary` and `output`, redacted, come with `result`; `ok` is left out before it). Match the two by `call_id`. Live only: the executor's child session journals its full activity. |
| `bestof_eliminated` | `run_id:str, executor_id:str, reason:str` | an executor dropped out of the comparison, with the reason. Recorded in the journal. |
| `bestof_verdict` | `run_id:str, rows:[{executor_id, style, outcome, tests, diff, note}], winner:str, reason:str` | the result of the check, one row per executor (`outcome`: `winner`, `finalist`, `eliminated`, `failed`; `tests` and `diff` shaped as in `bestof_status`) and the `winner`'s `executor_id` (empty when there is none) with the `reason`. Recorded in the journal. |
| `bestof_diff` | `run_id:str, executor_id:str, patch:str, files:string[]` | an executor's patch against the base, for reading before a decision. `patch` is redacted and cut at 20 000 characters with `[... N characters omitted ...]` where it was cut. Live only. |
| `bestof_finished` | `run_id:str, outcome:str, message:str`; optional `executor_id:str, commit:str` | how the run ended: `accepted`, `discarded`, `cancelled`, `failed`, or `pending` (waiting for the person's decision, which arrives as an `input_request` with `purpose` and `run_id`). `executor_id` names the executor whose result was taken, `commit` the resulting commit; both are left out when there is none. Recorded in the journal. |
| `council_started` | `council_id:str, question:str, members:[{executor_id, angle, session}]` | a council begins (`/council`, §8c): each member looks at the `question` from its own angle, in its own child session. The four members and their `executor_id`/`angle` are `simplicity`, `security`, `speed` (speed of development) and `maintenance` (cost of keeping it); `angle` is always the same id as `executor_id`, never a caption: the frontend writes the human label. Recorded in the journal. |
| `council_card` | `council_id:str, executor_id:str, angle:str, decision:str, argument:str` | one member's decision and the argument for it, sent when the member hands its card in. A member whose card is unusable (after one more request) sends none and is out of the council. Recorded in the journal. |
| `council_objection` | `council_id:str, executor_id:str, angle:str, risks:[{target, risk}]` | one member's objections to the other members' cards: for each `target` (an `executor_id`) the `risk` it sees, one risk per target. Only the other members' cards (decision and argument) were shown to it, never their reasoning; there is one round of objections. Recorded in the journal. |
| `council_verdict` | `council_id:str, chosen:str, decision:str, reason:str, dissent:[{executor_id, angle, why}]` | the council's choice: `chosen` is the `executor_id` whose decision was taken, `decision` its text, copied by the core from that member's card, `reason` why; `dissent` lists the other members whose objections still stand and why. Exactly one decision is chosen; there is no merged one. Recorded in the journal. |
| `image_job` | `image_id:str, state:str, name:str, prompt:str, error:str` | a picture from `generate_image` is being drawn in the background (`state: "generating"`) or could not be made (`failed`, with `error`). The finished picture arrives as an `artifact` event with `skill: "image"`. The agent is not blocked meanwhile and is woken when the picture is ready. Live-only. |
| `artifact` | `name:str, mime:str, path:str, caption:str, skill:str`; optional `preview:str` | a file or image a skill produced for the person; `path` is the absolute path of the saved copy under the workspace's `.kvist/artifacts/` (a frontend may show it as a link or read it; it never leaves the workspace), `preview` a small JPEG data URL (live only).  The built-in `generate_image` tool (sessions with image models, see configuration.md) emits it with `skill: "image"`, `caption` the prompt, `path` the picture saved in the workspace and a `preview` (an animated GIF stays an animated GIF, anything else is a JPEG); Glass shows it in the browser's card and plays an animated GIF. Recorded in the journal without `preview`. |
| `route` | `role:str, source:str` | the role the turn actually runs under, sent once per turn before the plan or reply. `role` is `coder`, `reader`, `devops` or `chat`. `source` is `explicit` (the caller passed the role), `direct` / `llm` / `keyword_fallback` / `default` (how the router decided), `timeout` (the router named no role within 3 s, so the turn runs as `universal`) or `resume` (a bare "continue" after a stopped run inherited that run's role). |
| `tool_mode` | `mode:str, reason:str` | how the model's calls travel in this run. `mode` is `native` (tool calls through the provider's tool channel) or `text` (the JSON text protocol). `reason` says why: `probe_ok` (the provider answered the start-up probe with a real tool call), `probe_no_tool_call` (it answered without one), `probe_failed` (the probe got no answer, a timeout, the network or an outage: the step runs on text and the run asks again on the next one, up to three times, then stays on text), `provider_rejected` (the provider refused tools, at the probe or in the middle of the run) or `forced_by_env` (`AGENT_NATIVE_TOOLS=0`). Sent once when the run picks its mode and again whenever the mode or the reason changes, so a run that starts on text after a lost probe and moves to native on its second step sends two. Recorded in the session journal; `protocol_version` stays 1 and a frontend that does not know the event ignores it. |
| `plan` | `markdown:str` | the plan the model proposes for the person's decision (plan mode); short Markdown |
| `sandbox_notice` | `note:str` | one-time sandbox honesty notice |
| `stream_start` | `stream_id:str` | a streaming response begins |
| `stream_chunk` | `stream_id:str, text:str, append:bool` | the answer **as the model writes it**, in chat and in the action loop alike. `append: true` (what the core sends): `text` is the next piece to add to what has arrived; `append: false`: the text rewound and `text` is the whole answer (it may be empty). Older cores sent no `append` and a cumulative snapshot. Show the text as it arrives: the core streams it for real, a frontend adds no reveal of its own |
| `stream_commit` | `stream_id:str, text:str` | final streamed answer text (once), the whole of it. Empty: the answer was taken back, so remove what the stream showed |
| `reasoning_start` | `stream_id:str` | the model started thinking; same `stream_id` as the answer it precedes |
| `reasoning_status` | `stream_id:str, phase:str, text:str` | Space only, experimental (off by default; enable with `KVIST_EXPERIMENTAL_REASONING_STATUS=1`), live between reasoning_start and reasoning_commit. For long open reasoning, active names the current stage and completed closes it before the next stage or commit. These replace live reasoning chunks. The journal keeps the original. |
| `reasoning_chunk` | `stream_id:str, text:str, append:bool` | the model's **thinking**, a separate channel from the answer. `append: true` (what the core sends): `text` is the next piece to add to what has arrived; `append: false`: the text rewound and `text` is the whole thought. Older cores sent no `append` and a cumulative snapshot |
| `reasoning_commit` | `stream_id:str, duration_seconds:number` | thinking ended (the answer is about to stream); carries how long it took |
| `message` | `markdown:str`; optional `source:str` | a non-streamed Markdown message. `source` says what it is: `reply` (the assistant speaking to the person: a chat reply, a report), `notice` (a note of the runtime: a warning, a clean-up line) or `skill` (a skill's message). A missing `source` means `reply`. A frontend that reads answers aloud reads only replies. |
| `final` | `message:str, user_messages:string[], outcome:str`; optional `closed:true`, `paused:true`, `shown:true` | the run's final answer (terminal event). `outcome` is `"done"` when the model finished the run without declaring it incomplete, `"incomplete"` otherwise (an honest "not done", a stop, the step budget, a refusal). `closed: true` marks end_session's closing words and a closed session's reply (§8a, "Closed sessions"): show `message` as an ordinary Kvist message, with no status or "not done" frame. `outcome` is then `"incomplete"`, for frontends that do not know the field. `paused: true` marks a turn the person paused (§8f): the task is kept and the next message continues it; `outcome` is `"incomplete"` and the turn is not a failure. `shown: true` means `message` is exactly the text the turn's last `stream_commit` already showed: do not draw it again, just end the turn (notes, a `debug` line or a cleanup `message` may arrive between the two). Without it, show `message`. |
| `usage` | `input_tokens:int, output_tokens:int, context_tokens:int, context_limit:int, model:str, kind:str, step:int`; `model_name:str` when `model` is set | token usage of one completed model call. `model_name` is `model` as a person reads it (§8h). `input_tokens`/`output_tokens` are **spend**: sum them over the run. `context_tokens` is the **size of that one prompt** — the conversation itself — so *replace* the previous value instead of summing. Both `context_*` values are the core's current answer from `context_meter.context_usage`, present on every `usage` event (including `report`), so a frontend assigns them as they are and keeps no merge logic. Because every step resends the context, the summed spend runs far ahead of `context_tokens` — showing the sum as "tokens" reads as a huge conversation that does not exist. `context_limit` is the budget the core trims a prompt to for the active model. Optional, additive fields (`protocol_version` stays 1; a frontend that does not know them ignores them): `cache_read_tokens:int` and `cache_write_tokens:int` are the parts of `input_tokens` served from / written to the provider's prompt cache, so `input_tokens >= cache_read_tokens + cache_write_tokens`; they are **left out** when the provider does not report them (a reported `0` is present). `usage_source: "provider"|"estimated"` says whether the counts come from the provider's usage block or at least one of `input_tokens`/`output_tokens` was counted locally; it is always present. `cost_usd:float` and `cost_approx:bool` are the USD cost of this one call, priced per call from the bundled price table; both are **left out** when the model has no price (unknown model, subscription or gateway provider), so a missing `cost_usd` means "unknown", never `0`. `cost_approx` is `true` when `usage_source` is `"estimated"` or when a cache price was missing and the input price was used instead (an upper bound). Sum `cost_usd` over calls and treat the total as approximate if any call had `cost_approx` or no `cost_usd`. `plan:str` names the subscription the call was spent from (`"chatgpt"`): such a call has no bill and so no `cost_usd`. `api_equivalent_usd:float` and `api_equivalent_approx:bool` are what the same call would have cost at that vendor's API list price (OpenAI's for `chatgpt`), for a frontend that shows what the plan covered; never a bill, and left out when the API does not price the model. The plan's own allowance (the percent of its limits used) cannot be read with a Sign in with ChatGPT token, so no event carries it. `agent_id:str` (optional) marks a call a **helper** made: its tokens and money are spend of this conversation and are summed like any other, `kind` is `helper`, `step` is `0`, `context_tokens`/`context_limit` are still the **main** agent's (so assigning them stays right) and `model` is empty (do not replace the shown model). A frontend that times or measures the main agent's calls skips these. `side:bool` (optional, present only when `true`) marks any call that is not the conversation itself: the permission classifier, memory, the line said aside, narration, the session title, the role router, skills, vision, compaction, best-of, council and helpers (`kind` says which). Its tokens and money are spend and are summed like any other; `model` is empty, and a frontend that times the answer or shows the last call's cache figures skips it. A frontend that adds up the `usage` of `bestof_status` itself leaves out `kind: "bestof"`, which is the same money. |
| `context` | `context_tokens:int, context_limit:int, prompt:int, generated:int, pending:int` | live size of the context window, from `context_meter`. `context_tokens` is everything in the window now: `prompt` (system prompt, tool schemas, history, the request, earlier tool results as last sent) + `generated` (reasoning, text and tool-call arguments of the call in flight or just finished) + `pending` (a new message or tool results not sent yet). Assign it as it is. Sent at once when a request goes out, a call ends, a message or tool result is added, and at most every 2 s (`context_meter.REFRESH_SECONDS`) while a call streams. Live-only: not journaled; `usage` carries the same values at the end of each call. |
| `btw` | `btw_id:str, question:str, state:str, text:str` | the answer to a `/btw` question, asked beside the work (below). `state`: `started` (show the question at once), `delta` (`text` is the next piece to append), `done` (`text` is the whole answer, replace what is shown), `failed` (`text` says why), `stopped`. Markdown, in the agent's first person. Live-only: never journaled, never part of the conversation. |
| `aside` | `aside_id:str, text:str, done:bool, from_model:false` | one short line a fast model says in the agent's own voice (lowercase, first person) when the agent has worked silently for 4 calls of one turn, however many responses carried them, since the action loop lets a response carry calls and no words. It never speaks about `end_session` or in a closed session. It is shown the turn's steps whole (up to `aside_context_tokens`, 15000 by default): the action model's thinking, fenced and quoted as a record written before the results, its words, and every call with its result. It runs beside the strong model's next call and never holds it up. If the strong model's own words reach the person before the line has begun to show, the line is not sent at all; a line that has begun is finished. It streams: while `done` is `false`, `text` is the next piece to append to the line `aside_id` names; the closing event has `done: true` and `text` is the whole line, which a frontend takes in place of what it added up. `from_model` is always `false`: these words are not the action model's, and a frontend may style them apart from its answers. The fast model may choose silence, and then no event is sent at all. Not in voice mode (the narrator speaks there), not in helpers or headless runs, and off when `KVIST_ASIDE` is `0`, `false`, `no` or `off`. Live-only: not journaled, and it never enters a model request. The classic terminal, the Ink and OpenCode terminals and the VS Code / JetBrains chat show the line in the normal text colour with a grey `· summary` after it; the classic terminal, which cannot grow a printed line, prints it whole when `done` arrives. The other frontends ignore it for now. |
| `compaction` | `id:str, state:str, reason:str, message:str`, then by `state` (below) | one step in the life of a compaction of the conversation: a cheap model cuts what is no longer needed from the conversation the agent works from (originals go to `.kvist/compact/<session>/<id>/`), when a request reaches 90% of the context limit (`reason: "limit"`) or when the person asks (`/compact`, `reason: "command"`). One compaction has one `id` (`c1`, `c2`, ... per session) through its whole life (an attempt that ends without cutting leaves no folder, and its id is not given again), and `message` is the one plain line for the person in their language, which a frontend that does not draw the event may show instead. `state`: `queued` (asked for during a turn: it happens before the turn's next model request), `started` (`tokens_before`, `limit`), `progress` (`part`, `parts`, `tokens`, `cuts`: part k of n, what the conversation comes to now, items cut so far; at most about once a second; a compaction takes from half a minute to several minutes, mostly waiting for the model's first answer, and no percentage is invented), `finished` (`tokens_before`, `tokens_after`, `changed`, `cost_usd` or `null`, `seconds`, and `items`), `failed` (`error`: one plain reason; the run goes on as it was) and `cancelled` (stopped by the person; the conversation is as it was). `items` lists EVERY item of the conversation in order: `number`, `kind` (`person`, `agent`, `call`, `output`, `runtime`), `label`, `state` (`kept`, `trimmed`, `dropped`), `tokens_before`, `tokens_after`, `note` (the surgeon's words, empty for kept items), `archive` (path of the original relative to the folder, empty for kept items); never the items' texts. A `/compact` that finds nothing to cut ends with `finished` with `changed: 0` and a `message` saying why, not with `failed`. Labels and notes are redacted. Only `finished`, `failed` and `cancelled` are journaled, so a reopened session shows what was cut; `queued`, `started` and `progress` are live-only. The classic terminal shows one line per step and `/compact list`; Space draws one block per id, updated in place, with the list of items unfolded and the text the context holds now; the other frontends ignore the event for now. |
| `narration` | `text:str` | one short spoken line from the narrator: with `AGENT_VOICE_MODE=1`, while the strong model works on a step (never while the fast model does), a fast model voices what the work shows, in the person's language, at most once per `narrator_interval_seconds` and only after `narrator_delay_seconds` of the call. A voice frontend speaks it at once and drops it when the step's own output arrives. Live-only: not journaled, and it never enters a model request. |
| `debug` | `message:str` | verbose diagnostics |
| `error` | `message:str` | an error line (also emitted if the run raises) |
| `notice` | `text:str, level?:"info"\|"warn"\|"error"` | a short word for the person that is **not part of the conversation** (the proxy's "Connecting to …"): show it where notifications go (a toast, a status line), never as a message of the agent. A frontend that does not know it ignores it. |
| `turn_end` | — | the turn ended (after `final`, `error`, or a chat reply that has no `final`), so the person may go on. With `--frontend stdio-multi` the process stays up for the next goal; with `--frontend stdio` it exits, sometimes a few seconds later (see `remembered`) |
| `wake` | — | `--frontend stdio-multi --wake` only: the core starts a turn nobody typed, because helpers or background jobs an answered turn left running ended on their own (see "Wake-ups" below). The turn's events follow, then `turn_end`. It has no request text: its `job_notice` and `helper` events say what ended. |
| `session` | `session:str, has_checkpoint:bool`; optional `closed:true, closed_notice:str, title:str` | `--frontend stdio-multi` only: the first event of a `resume` turn — the session the interrupted run continues in, which may differ from the one in `hello` — and the session a `session`/`new` command switched to (§8c), and the real session after a `state_pending` hello. `closed` and `closed_notice` are present only for a session `end_session` closed (§8a, "Closed sessions"): show `closed_notice` in place of the input box. `title` is what the session list calls it (the stored title, else one from its first message); absent for a session with nothing in it. |
| `session_ended` | `session_id:str, warned_msg_id:int, closed_msg_id:int, reason:str, closed_notice:str` | the model closed the conversation for good with `end_session` (§8a, "Closed sessions"). Sent during the turn, before its `final`, which carries the closing words for the person. `session_id` is the session name; `warned_msg_id`/`closed_msg_id` are the numbers of the person's messages that got the warning and that closed it; `reason` is the model's one-line reason, for logs rather than for the person; `closed_notice` is the core's text for the place of the input box, in the session's language. Recorded in the session's journal. |
| `session_title` | `session:str, title:str` | Replace the displayed title for this session on every update, including background revisions (§8a) and manual `rename` (§8c). Additive, out-of-band — it can arrive well after the turn's `turn_end`, and `session` may name a different session than the one currently active if the user switched sessions while generation was still running. |
| `command_result` | `name:str, ok:bool, message:str, effects:object` | `--frontend stdio-multi` only: the outcome of an inbound `command` message (§8c). It is the last event of that command; **no `turn_end` follows it**. |

**Message mentions.** Send an ordinary `goal` with the original text. The core adds the contents of `@file:src/app.py`, direct file and folder counts for `@file:src/`, or a `skills` call hint for `@skill:docs` and `@mcp-skill:browser` (ID `mcp:browser`) to the model request. Attachment still uses normal permissions. Multiple mentions can appear anywhere in a message. Paths are workspace-relative or absolute within allowed read boundaries. Quote spaces as in `@file:"my notes.txt"`. The menu lists all available skills and configured servers plus a bounded snapshot of paths. Before core startup local clients can query `--skill-op mentions`. ACP carries the list in `_meta["kvist/mentions"]` on session creation and load. Display depends on the editor.

**Naming a path opens it.** A `@file:` mention of an existing file or folder outside the workspace (`../`, `~/`, absolute) lets Kvist read, change and run it for the rest of the session, helpers included; `/revert` covers her file-tool changes there. Only the person's own message does this. Refused: the filesystem root, the whole home folder or a folder above it, Kvist's own settings, secret files and `.kvist`; secret files inside a named folder stay hidden.

**Browsing paths.** When the manifest has `path_mentions: true`, send `{"type": "paths", "query": "../"}` (the folder part typed after `@file:`, empty for the workspace) and get `{"type": "paths", "query": "../", "items": [...]}`: the folder itself (unless the query is empty) and its direct entries, folders ending in `/`. Only names are listed. Filter by the typed name, hide dot names until a dot is typed, and keep a chosen folder open without a trailing space. `--frontend stdio-multi` only.

**Asking on the side (`/btw <question>`).** The person comes back to a running task and asks how it goes; the agent answers in the first person from its whole conversation, thinking and tool output included, and the work does not notice. Send `{"type": "command", "name": "btw", "args": ["<question>"]}` **at any moment**: during a turn, between turns, while another command or an earlier `btw` runs. It never makes the core busy: goals and commands go on as if it were not there, so a frontend must not lock its input for it. The answer comes as `btw` events; the last event is a `command_result` named `btw` with the whole answer in `message` (or the reason of a failure) and `effects.btw_id`. A frontend that draws `btw` events ignores that result; one that does not can show its `message` and needs nothing else. `{"type": "btw_stop", "btw_id": "..."}` stops an answer that is no longer wanted: send it when the person closes the panel before `done`. The answer can only speak: no tool runs. An earlier `/btw` of the same session is known to the next one. What it cost arrives as a `usage` event of kind `btw` with `side: true`. The manifest lists the command with `via: "core"` and `live: true`; without the `kvist-session` program the result says that it is needed.

Draw it as a panel over the lower part of the screen, not as a message of the conversation: a rule, `/btw <question>` with the question muted, the answer as Markdown, and the keys: `c` copies, Esc closes. The feed above goes on.

The answer is made by the native program (`kernel/session-rs/src/btw`), in the gateway or started by the core for one question (`kvist-session --btw`). The core only keeps `<session>.btw.json` beside the conversation: the provider and model by name, the protocol, the tools and settings, so that the request begins like the agent's own and is read from the provider's prompt cache. The address and the key are never taken from the workspace. `btw_spent` and `btw_access` are the program's lines to the core (what to count, a ChatGPT token to renew); a frontend never sends them.

**Compacting the conversation.** The command `compact` (a `command` message; the manifest's `slash_commands` lists it with `via: "core"`) cuts the conversation down so every later step costs less. Between turns it runs at once on the conversation the next turn will replay: the events above stream, then `command_result` carries the same one-line `message` (`ok` is `true` also when there was nothing to cut). During a turn it is not refused like other commands: `command_result` comes with `effects: {"queued": true}` and a `compaction` event with `state: "queued"`, and the compaction happens before the turn's next model request, or, if the turn ends first, right after it, before `turn_end`. `cancel` stops a compaction that runs; the conversation stays as it was (`cancelled`). A message sent while it runs waits like any message sent during a turn. A compaction keeps `context.txt` beside the originals: the conversation as the model now holds it (who said what, kept text, the notes), without the system prompt, redacted. When the manifest has `compaction_context: true`, send `{"type": "compaction_context", "id": "c3", "offset": 0}` (`offset` optional, in characters) and get `{"type": "compaction_context", "id": "c3", "ok": true, "text": "...", "offset": 0, "next_offset": 40000|null, "total": 91234}` (ask again with `next_offset` while it is not `null`), or `{"type": "compaction_context", "id": "c3", "ok": false, "error": "..."}` for an id that is not a compaction of the active session (ids are `c` and a number; nothing else is served) or a bad offset. It works during a turn, too. `--frontend stdio-multi` only. The compaction model is the `compact_model` setting (the fast model when empty). A chat reply (the `chat` role, no tools) is compacted the same way, at 90% of the limit before its answer and by `compact` when the last turn was a chat reply: the same events, the person's messages kept, and the chat model told that the originals are archived but it cannot open them; when the surgeon fails or is stopped by `cancel`, the turn ends as usual (a stop ends the turn like any other).

**Background shell commands.** The model may run a command in the background. The call then returns at once with a job id instead of the command's output, the process keeps running, and its life shows as `job_started` / `job_output` / `job_finished` events. The background command's `step` is named Background command; two further calls of kind `terminal` appear in `step` and `action_result`: Background command output (read the job's new output, or wait for it to end) and Stop background command, whose `target` is the job's command and whose `input.job_id` names it. The model's reads of a job are separate calls and do not change the job's events. A turn that ends any way but a final answer (stop all, an error, a limit) kills every job still running; so does a final answer when the frontend did not pass `--wake`.

**Best-of and council events.** The events of the executors and council members themselves (their steps, answers, thoughts) never enter the main stream: they go to each one's child session, and the main stream carries only the events above, of which `bestof_status` and `executor_activity` are live-only summaries. Every event in a child session's journal carries an `executor_id` (an event's own `executor_id`, where it has one, is kept), so a frontend reading such a journal with `--session-op history` can tell whose events it holds. The ordinary events of the main session have no `executor_id`. The core asks the person for a decision with an `input_request` of `kind: "choice"` that carries `body` (what is being decided), `purpose` and `run_id`.

**Commands turned off (`--commands-off`).** A host that manages some commands itself passes `--commands-off NAME,NAME` with `--frontend stdio-multi` (Kvist Cloud does: the model key, sessions and the machine are its own). The core then neither carries those out nor marks them `via: "core"` in the manifest (`hello.commands` leaves them out too), so a frontend that offers what the core serves does not offer them; a `command` for one ends with `command_result` `ok: false`, "Unknown command". `resume`, `council` and `best-of` are not in the table it filters.

**Wake-ups (`--wake`).** A frontend that can show a turn it did not start passes `--wake` with `--frontend stdio-multi` (the Ink app and the VS Code panel do). Then a final answer leaves running helpers and background jobs alive, and when one ends on its own (not stopped by `job_stop`, the person or stop all) the core runs a turn about it: `wake`, the turn's events (`job_notice`/`helper` first, then the model's answer), `turn_end`. The model keeps the role and language of the turn that left the work running; the turn is not one of the person's messages. A wake-up never starts while another turn or a command runs: the core checks again when that one ends, so a goal sent at the same moment as a `wake` runs right after the wake-up turn. Between turns the core writes events as they occur (a `job_finished`, a writing helper's approval request), instead of holding them for the next turn. `/new` and switching sessions stop what the old session left running. In the journal, a woken turn's `user` event has an empty `text` and `"woken": true`.

### Thinking / reasoning models

Some models "think" before answering, sometimes for minutes. Kvist surfaces that
thinking on a **separate channel** so it never contaminates the answer:

- **Detection is dynamic, not a static flag.** A frontend learns the model is
  thinking the moment a `reasoning_start` arrives — not from the model name. If the
  answer streams with no `reasoning_*` events, the model simply did not think; render
  it as usual.
- **The reasoning `stream_id` equals the answer's `stream_id`.** Attach the thinking
  UI to the reply it precedes.
- **Ordering** for a thinking reply: `stream_start` → `reasoning_start` →
  `reasoning_chunk`* → `reasoning_commit` → `stream_chunk`* → `stream_commit`.
  `reasoning_commit` is always emitted before the first `stream_chunk`, so thinking
  text and answer text never interleave. A typical GUI shows a live grey block while
  thinking, then collapses it into a "Thought for Ns" label (from `duration_seconds`)
  once the answer begins.
- **Capture is passive and provider-agnostic**, and only happens when streaming is on.
  Kvist reads whatever reasoning tokens the provider already emits (`reasoning` /
  `reasoning_content`); it does not request extra thinking. Note that OpenAI's own
  reasoning models (o-series) do **not** stream the thinking text over
  `chat.completions` — you will get `reasoning_commit` (the elapsed time) but the grey
  block stays empty, which is honest.
- In the structured coder/devops loop the model's thinking for each step is streamed
  the same way, but as a stream of its own: `reasoning_start` → `reasoning_chunk`* →
  `reasoning_commit`, all with one `stream_id` that has **no** `stream_start` and no
  answer. The commit comes when the model starts writing the action, and the `step`
  event that follows carries `reasoning_seconds: 0` because the time was already
  reported. A step whose model did not think keeps its `reasoning_seconds` on the `step`
  event as before.

Inbound request / response:

| `input_request` field | Notes |
|---|---|
| `request_id:str` | correlate your reply with this |
| `kind:str` | one of `choice`, `text`, `secret`, `confirm` |
| `title:str` | short prompt |
| `body:str` | longer text (e.g. a diff, or argv+reason for `confirm`) |
| `options:object[]\|null` | for `choice`: `[{"value","label"[,"description"][,"key"]}, …]`; pressing `key` (one letter, also on a Cyrillic layout) takes that option at once |
| `current_value:str` | current/default value (empty for `secret`) |
| `help_text:str` | optional hint |
| `timeout_seconds:number` | optional (auto mode): unanswered after this long counts as "no" |
| `purpose:str` | optional, sent only when non-empty: what the answer decides. `"question"` is the model's own question (`ask_user`): the options are its answers with their `description`s, then `__kvist_other__` (an answer in the person's own words) and `__kvist_skip__`; a frontend may take the words in the same dialog and reply with them as `value`, since any value that is not one of the options is that answer. `"bestof_decision"` is the person's choice of the result of a best-of run (`run_id` names the run); its answers are `accept`, `diff`, `other`, `discard`, `diff:<executor_id>` and `pick:<executor_id>` (§8c, `best-of`), and a closed dialog postpones the run. A frontend may give such a dialog its own view; one that does not know the value shows it as the ordinary `choice` it is |
| `run_id:str` | optional, sent only when non-empty: the best-of run the dialog belongs to (`bestof_started.run_id`) |

**`purpose: "open_link"`.** Something waits in the browser (a sign-in). `body` is the link, one option copies it and has `"key": "c"`; the core copies and asks again, and takes the question back itself (`input_closed`) when the wait is over.

**`purpose: "dive"`** is local to the Dive overlay. The skill sends an `input_request` of `kind: "text"` with JSON fields `tool` and `params` in `body`. Only after review does the overlay return a JSON string in `value` containing `window` and base64 `jpeg` for `observe` or `sent` for `interact`. A refusal returns `null`. Frames stay out of session history.

**`purpose: "foreign_state"` (a foreign `.kvist`).** `<workspace>/.kvist/` (sessions, memory, undo journal) can arrive with a cloned or unzipped project, so Kvist marks its own folder with an `owner` file that only this computer's key can write. A start in a folder whose `.kvist` has no valid mark asks one question before anything reads it. Only `--frontend stdio-multi` asks: its first event is the `hello` with `state_pending: true` (above), then an `input_request` of `kind: "confirm"` with `purpose: "foreign_state"` (English, then Russian: this history was not created by Kvist here; YES keeps and trusts it, NO sets it aside inside `.kvist/foreign-…` and starts clean, nothing is deleted). Reply with the usual `{"request_id": …, "approved": true|false}`; any lines you send before that (a goal, `cancel`) are kept and handled afterwards. There is no timeout, and no dialog `input_closed` for it. After the answer the core builds the agent and sends `manifest`, then `{"type": "session", "session": …, "has_checkpoint": …}` with the real session (§8c, `resume`). If stdin ends before an answer the core exits with a non-zero code and changes nothing. A folder without `.kvist`, or with Kvist's own, starts exactly as before: no `state_pending`, no question.

**`--state-op status|trust|set-aside` (a frontend that asks itself).** A frontend that runs ordinary goals with `--frontend stdio` (it cannot be asked, see below) asks the person itself before it first starts a core for a folder: `--workspace <folder> --state-op status` prints `{"state": "owned"|"absent"|"foreign"}`; for `foreign` it shows the question of `purpose: "foreign_state"` above in its own dialog, then runs `--state-op trust` (YES: keeps the history and marks it as this computer's; prints `{"state": "owned"}`) or `--state-op set-aside` (NO: moves it into `.kvist/foreign-…`, nothing is deleted; prints `{"state": "owned", "moved_to": "<path>"}`). The operation never asks anything. `trust` and `set-aside` change a folder only while it is foreign, so a late or repeated answer touches nothing. A failure is exit code 2 with a bilingual message on stderr. Closing the dialog is not an answer: run neither, and the folder stays as it was.

Where nobody can be asked (`--frontend stdio` with one goal, ACP, the one-shot operations `--journal-op`, `--memory-op`, `--skill-op`, `scripts/run_task.py`, and the ssh daemon) a foreign `.kvist` is refused: the process exits with code 2 and a bilingual message (open the folder once in Kvist and answer, or move `.kvist` aside), and nothing is read or changed. `--journal-op revert` refuses always. With `KVIST_FOREIGN_STATE=quarantine` in the environment (the cloud runner and `run_task.py --container` set it) the folder is set aside without asking instead. `--session-op` never refuses: it only shows what is in the folder, and creates an owned `.kvist` when there is none.

When the core gives up waiting it emits `{"type": "input_closed", "request_id", "reason": "timeout"}`:
drop that dialog. A reply that arrives later is ignored. `reason` is `"timeout"` when no answer came in time, and
`"cancelled"` when the person stopped (`cancel`) or paused the turn while a best-of decision dialog
(`purpose: "bestof_decision"`) was open: the run waits as `pending` and the question must leave the screen. No other
dialog is closed by a stop. A frontend treats any `reason` the same way: drop the dialog.

**Your reply is one JSON object:**

- `choice` / `text` / `secret` → `{"request_id": "...", "value": "<answer>"}`
  (or `"value": null` to cancel).
- `confirm` → `{"request_id": "...", "approved": true|false}`.

**Redaction & secrets:** outbound text fields are secret-redacted before they enter
the stream. A `secret` value is **never emitted outbound** — it travels only inbound
as your `value`. Do not log secret responses.

**Plan mode.** The model may offer a plan before it changes anything, and it does
so through the dialogs above, never through a dedicated request:

1. `input_request` `choice` — the offer. `title` is the model's reason plus one
   line saying a plan first is safer and starting right away is faster but riskier;
   the two `options` have the values `plan` and `go`. Cancelling counts as `go`.
2. `plan` event `{"markdown": str}` — the proposed plan (short Markdown). Show it
   as a card *before* the next request; it is also recorded in the session journal.
3. `input_request` `choice` titled "Accept this plan?" — values `accept` and
   `revise`. On `revise` the core sends a `text` request ("What should change in
   the plan?"); the answer goes to the model, which proposes a new plan (another
   `plan` event and another `choice`). Cancelling either dialog, or an empty
   text, ends the turn on the plan: the `final` message is the plan plus "not
   accepted" and nothing was changed.

The core asks only through interactive frontends: a frontend without `ask_choice`
(headless, `run_task.py`) never receives the offer, and the model is not told plan
mode exists. Over ACP the two-option `choice` dialogs are permission buttons; an
ACP client without form elicitation refuses the `text` question, so a refused
plan there ends the turn on the plan. Frontend
authors need nothing beyond rendering the `plan` card and the ordinary `choice`
and `text` dialogs; a long `title` must wrap instead of being cut.

---

## 8. The stdio-JSON transport (`--frontend stdio`)

The cross-process, cross-language boundary. Rules:

- **Framing:** one JSON object per line (newline-delimited JSON / NDJSON), UTF-8.
- **Direction:** events → **stdout**; your responses → **stdin** (one JSON object
  per line).
- **The goal** is the **first line you write to stdin** (the parent drives the run),
  unless passed on the command line.
- **stdout is pure JSON.** The core redirects everything else (logs, stray prints,
  warnings) to **stderr**, so you can parse stdout line-by-line safely.
- **Ordering:** stdout is strictly ordered. The first line is always `hello`; a run
  ends with a `final` (or `error`) event and `turn_end`, a chat reply with `turn_end`
  alone. What the core did beside the turn can follow before the stream closes:
  `remembered`, `session_title` and the `usage` of their requests. By then the person
  may have sent the next task, so none of it ends or belongs to that one.
- **Blocking model:** the agent runs on a worker thread and blocks on each
  `input_request` until it sees a matching `input_response`. If you never answer, it
  waits; if the process/stream closes, pending confirmations **deny** (fail-closed).

### Sample transcript (real capture; `>>>` = stdout, `<<<` = your stdin)

```
<<< do the thing
>>> {"type": "hello", "protocol_version": 1, "provider": "omniroute", "models": {"fast": "ds-web/deepseek-v4-flash", "smart": "ds-web/deepseek-v4-pro"}, "role": "devops", "approval_mode": "ask", "session": "default", "has_checkpoint": false}
>>> {"type": "status", "user_message": "Choosing provider", "status": "working", "step": 1, "progress": 10, "plan_step": "inspect", "is_error": false}
>>> {"type": "input_request", "request_id": "b7dca6b0…", "kind": "choice", "title": "Pick provider", "body": "", "options": [{"value": "openai", "label": "OpenAI"}, {"value": "freeflow", "label": "FreeFlow"}], "current_value": "", "help_text": ""}
<<< {"request_id": "b7dca6b0…", "value": "freeflow"}
>>> {"type": "final", "message": "picked freeflow …", "user_messages": []}
>>> {"type": "turn_end"}
```

---

## 8a. Named sessions for frontends

Every run executes in the workspace's **active named session** (conversation
history, chat history, and the resumable `/resume` checkpoint live per
session). The `hello` event reports it via two additive v1 fields:
`session` (active session name) and `has_checkpoint` (whether a resumable
checkpoint exists in it).

**Never read or write `.kvist/` files directly.** Session lifecycle management
is a separate, LLM-free one-shot mode of the same binary:

```bash
kvist --workspace WS --session-op status
kvist --workspace WS --session-op list
kvist --workspace WS --session-op history --session-name feature [--history-limit N] [--history-before SEQ]
kvist --workspace WS --session-op launch
kvist --workspace WS --session-op new
kvist --workspace WS --session-op create --session-name feature
kvist --workspace WS --session-op switch --session-name feature
kvist --workspace WS --session-op delete --session-name old-work
kvist --workspace WS --session-op reset
kvist --workspace WS --session-op input-history                    # last 100 inputs of the workspace: {"ok":true,"entries":[oldest, …, newest]}
echo "text" | kvist --workspace WS --session-op input-history-add  # UTF-8 on stdin
```

Each invocation prints **one JSON object** on stdout and exits `0` on success
or `1` on failure:

```json
{"ok": true, "active_session": "feature", "sessions": ["default", "feature"],
 "checkpoint": {"goal": "…", "step": 6, "progress": 40},
 "resumable_session": "feature", "warnings": []}
```

`checkpoint` describes the **active** session only; `resumable_session` names
whichever session holds the newest resumable checkpoint (`null` if none), which
after a `launch` is normally not the active one.

**The native session program.** `kvist-session` (`kernel/session-rs`, Rust; Linux,
macOS, the BSDs and Windows) answers the same requests with the same arguments, the same JSON and
the same files and locks, without starting Python: about 2 ms for an operation
instead of about 120. It is optional. The core looks for it in
`KVIST_SESSION_BIN`, then as `kvist-session` on `PATH`, then in a checkout's
build (`cargo build --release` in `kernel/session-rs`; the installer builds it
when Rust is there), and hands every `--session-op` to it; when it is missing,
the Python implementation serves the request, so a frontend that calls
`kvist --session-op …` needs no change. Setting `KVIST_SESSION_BIN` to a file
that does not exist switches the program off.

How each frontend gets it: the Electron app, the VS Code extension and the JetBrains
plugin build it beside the bundled core (`npm run build:session`, `build-plugin.*`), when
Rust is there, and ask it directly for session operations; the VS Code extension does so
only for a local core, never with `--remote`/`--machine`. A Tauri app and the tray find it
beside the installed `kvist-core` (the CLI installer puts it there and removes a stale copy)
or, from a checkout, in the crate's build; the tray is told by the core that starts it. The
Rust interfaces and Ink/OpenCode take `KVIST_SESSION_CMD` from the launcher.

A frontend the launcher starts is also given `KVIST_SESSION_CMD`: a JSON array
like `KVIST_CORE_CMD`, the command to append `--workspace WS --session-op …` to
instead of the core's. It is set only for a core on this machine and removed
otherwise: with `--remote` the sessions belong to the server, and these
operations must go through the core command, which is the ssh proxy. A frontend
that starts its own core keeps calling the core.

**The native gateway.** For every interface the launcher starts that speaks `stdio-multi`
on a core of this machine (Space, Ink with the Claude skins, OpenCode, Glass, Codex, Voice) it
puts `kvist-session` in front of the core, when that program is found: `KVIST_CORE_CMD` is `[<kvist-session>, "--gateway", "--core-cmd", "<JSON argv of
the core>"]`, and the frontend runs it like a core. The gateway starts the core at once
and passes every line through unchanged, both ways, except that it shows tool calls in the
person's words on their way to the frontend, as the core itself does without it
([TOOL_VIEW.md](TOOL_VIEW.md)). While the core is still importing
(about half a second), it answers a plain local `--frontend stdio-multi` start with the
`hello` and `manifest` this folder's core sent last time, with `session` and
`has_checkpoint` read now. They are kept in `<config dir>/cache/gateway/`, under a key
that covers the arguments, the core's program, the `AGENT_*`/`KVIST_*`/locale environment,
`config.json`, `machines.json`, the folder's `permissions.json`, `KVIST.md`, the owner mark
and the installed plugins. When the core's own `hello` and `manifest` arrive, the gateway
drops an identical one and passes on one that differs. **So behind the gateway a
second `hello` or `manifest` can come: a frontend must apply it again** (and not repeat
what the first one already did: a banner, a resumed turn, a plugin problem it reported).
Those six do. A frontend that starts its own core (VS Code, JetBrains, the Electron and Tauri
apps, Kvist web) does not get the gateway from the launcher, and one that runs the agent in its
own process (Classic Legacy) has no core to put it in front of.
A `--resume`, a remote core or a folder whose `.kvist` this computer did not make is never
answered early.

**The core's fork server (zygote).** The core spends about 0.15 s on the interpreter and 0.26 s on imports
(the model client and its HTTP stack among them) before it does any work of its own. On Linux the gateway
takes both off the start: `kvist-core --zygote <socket>` is a Python process that has imported all of it and
waits on a Unix socket, `$XDG_RUNTIME_DIR/kvist/zygote-<build>.sock` (without `XDG_RUNTIME_DIR`,
`<tmp>/kvist-<uid>/`), in a folder of mode 0700 with the socket at 0600. `<build>` hashes the program's real
path, size and time of change (and, for a checkout, the script), so a new build never meets an old zygote. The
gateway connects, sends one JSON line `{"argv": [...], "env": {...}, "cwd": "...", "umask": N}` with the
core's stdin, stdout and stderr attached as `SCM_RIGHTS` descriptors, and the zygote forks: the copy gets
those descriptors, its own session, the sender's environment, folder, umask and command line, and runs
`kernel.main.main()`. The zygote answers `{"pid": N}` at once and `{"exit": N}` when the copy ends. A
core started this way is ready in about 0.1 s, not 0.5 s. It is the same core: what the imports read from the
environment (the rich consoles, the OpenAI SDK's module defaults, the temporary folder, the random generator,
the time zone, the standard streams) is read again in the copy.

The zygote never has a second thread (a fork would copy locks nobody owns): it waits for its cores on
`SIGCHLD` and keeps its timers as poll timeouts, and it refuses to fork, answering `{"error": ...}`, if a
thread is running. It also refuses a client of another user (`SO_PEERCRED`) and any start that is not a
`stdio-multi` core. **Every refusal, a missing or busy socket and a silent zygote (200 ms to connect, 1 s to
answer) leave the start to the gateway, which runs the core as before**; with no socket it also starts the
zygote, detached and with none of this person's environment, for the next start. The zygote leaves after 30
minutes without a start, and when a newer build is installed (`<lib>/unpacked` no longer points to its
folder; checked every minute), in both cases only once its cores have ended. It is on by default for an unpacked
release build; `KVIST_ZYGOTE=1` asks for it from a checkout (the zygote keeps running the code it imported)
and `KVIST_ZYGOTE=0` turns it off. A core's `SIGINT` and `SIGHUP` from a terminal no longer reach it
(it has its own session): it ends, as before, when the gateway closes its stdin.

**Session titles.** The `title` in each `status`/`list` item above is derived
fresh on every call: the stored title, or `Greeting` while the session has none
(`session` events carry the same). Separately, the core also generates and *stores* a short title
in the session document itself. It first names the session in the background, as soon as the first
batch of actions has run (the model sees the user's message alone) or, when the
turn ends before that, from the first completed turn (the goal plus the first
20 lines of the reply). A model that does not answer in
time falls back to the user's own first message, cut to 40 characters at a
word boundary.

After every ten messages (five completed user requests and five final replies),
the background title model (`title_model` or the provider's fast model) reviews
the current title and excerpts from every exchange in order. Tool output,
runtime wake-ups and interrupted turns do not count. The model is asked to keep
the title unless the topic has changed substantially. Failed reviews leave it
unchanged. `rename` (§8c) sets one by
hand and blocks the background generation for that session from then on. The
stored title (or `Greeting` for a session that predates this or has none stored
yet) is what the interactive `session`
command's picker shows, and what a `session_title` event (§7) announces the
moment it becomes known — which can be well after the turn that triggered it
has already ended.

```json
{"ok": false, "error": "Unknown session: 'ghost'"}
```

Semantics (identical to the terminal `/session` and `/new` commands):

- `status` — active session, session list, checkpoint summary (`null` if none).
  Each `session_items` entry carries `name`, `title`, `updated_at`,
  `has_checkpoint`, `journal_bytes` (size of the session's event journal, `0`
  if none), `closed: true` and `closed_notice` for a closed session (absent
  otherwise), and the model-facing `session_history` / `chat_history`. Those two
  are the whole history of every session, so `status` grows with the
  workspace (~570 KB for 36 sessions).
- `list` — the cheap `status`: the same payload without `session_history` and
  `chat_history` in the items. Use it for a session picker; the rest of
  `status` is unchanged and still what the Electron GUI reads.
- `history` — the event journal of one session (below); a closed session's
  payload also carries `closed: true` and `closed_notice`.
- `launch` — **run this once when your app starts.** A launch always opens its
  own fresh session instead of reopening the previous one. An interrupted run is
  not lost: `status` names the session that still holds it in
  `resumable_session`, and `--frontend stdio --resume` switches into that
  session on its own.
- `new` — create **and activate** a fresh session under a name Kvist allocates
  (the terminal `/new`). The outgoing session is kept and stays switchable.
- `create` — the same, under a name you choose; fails if it exists.
- `switch` — activate an **existing** session; a missing or corrupt target
  fails without changing the active session. Switching never creates sessions
  and never touches workspace files.
- `delete` — remove an inactive session (file + recovery copy). Deleting the
  active session is refused.
- `reset` — empty the active session in place (history, chat, checkpoint); the
  name is kept, other sessions are untouched. Unlike `new`, this **destroys**
  the conversation it is called on. A closed session is refused
  (`{"ok": false}`): emptying it would reopen it.

**The history sidecar.** The two lists `status` returns as `session_history` and
`chat_history` are the bulk of a session and do not change while a run goes, so
the session document `.kvist/sessions/<name>.json`, which every checkpoint
rewrites, does not hold them: it names `"history_file"`, and the lists live in
`.kvist/sessions/<name>.history.<digest>.json`, a file that never changes after
it is written (its name is a digest of its content). A new one is written
first, the document that names it second, and the older ones are removed once
neither the document nor its recovery copy names them. A session written before
this layout keeps its lists inside the document until its next write. It is the
core's own file like the one above: a frontend never reads it, and the answers
of `--session-op` are unchanged. `delete` and `reset` remove it with its
session, `create` removes one left under the same name, and a document whose
sidecar is missing or damaged is a damaged session like any other.

**The native conversation file.** Beside the journal, a run that talks to the
model through its tool channel keeps its conversation in
`.kvist/sessions/<name>.native.jsonl`: one JSON line per message, appended as
the run goes, so `/resume` of the same run on the same provider and model
continues it, including the signed thinking blocks of Anthropic models. It is
the core's own file: a frontend never reads it, and it is not part of any event
or `--session-op` answer (`protocol_version` stays 1, nothing is added to the
payloads). It goes with its session: `delete` and `reset` remove it, and
`create` removes one left under the same name, exactly as for the journal. It
is redacted like the rest of the session and capped at 8 MiB, the oldest whole
exchanges being cut out after the first two messages. When the run compacts its
conversation (a cheap model cuts what is no longer needed, the originals go to
`.kvist/compact/<name>/`), the file is written again whole from the compacted
conversation. That folder is part of the session too: `delete` and `reset`
remove it with everything in it (links inside are removed as links, never
followed), and `create` removes one left under the same name. A folder that
cannot be removed is an error and the session stays listed, so the call can be
repeated. A user message the runtime itself wrote (an extra instruction, a
job's news, a compaction note) carries the private key `kvist_runtime`; it is
never sent to a provider, and a message without it is the person's.

**Child sessions (`service`).** A session that another agent opened for its own
work carries a `service` object in its `status`/`list` item. It always has
`kind` and `parent_session` (the session that started it) and, by kind:

- `helper` — `agent_id`, `parent_run`;
- `executor` (one executor of a best-of run) — `run_id`, `executor_id`, `style`, `branch`;
- `council_member` (one member of a council) — `council_id`, `executor_id`, `angle`.

Such a session is never the `active_session`, never the `resumable_session`,
and `/resume` does not offer it: a frontend shows it under its `parent_session`
instead of among the person's own conversations. Treat any item with a
`service` object this way, whatever its `kind`. A child session is stored in the
same `.kvist/sessions` folder as its parent, even when its agent works in
another directory (an executor works in its own git worktree), so one `list`
shows the whole family. The events in the journal of a child that has an
`executor_id` carry that `executor_id` too.

**Usage totals (`usage`, `usage_total`).** Additive fields of a `status`/`list`
item (`protocol_version` stays 1):

- `usage` — everything the session itself has spent over its whole life, summed
  over every model call (steps, router, report, ...). Present only when the
  session has recorded any. Fields: `input_tokens`, `output_tokens`, `calls`,
  `cost_approx`, and, when known, `cache_read_tokens`, `cache_write_tokens`,
  `cost_usd` (the cache counts and the cost are **left out** while no call
  reported them or had a price; a missing field means "unknown", never `0`).
- `usage_total` — the same totals for the session plus every session below it
  through `service.parent_session`, at any depth (a loop in the links is
  counted once). Present when there is anything to sum, so for a session with
  no children it equals `usage`.

Cost follows the `usage` event (§7): `cost_usd` is the sum of the known per-call
costs, and `cost_approx` is `true` when any call was approximate or had no
price, i.e. the cost is then a lower bound. A cache count adds up only the
calls that reported it. `reset` clears the totals; a new session starts at zero.

### Closed sessions

In an interactive frontend (the classic terminal, `--frontend stdio-multi`,
`--acp`) the model has one more tool, `end_session`, for a person who insults
it or people after a warning, or who asks to end the conversation (a notice that closing is final,
then a confirming message and a review; never when the person may harm themselves or others). The core decides everything but that one
judgement: the warning (a `message` event with fixed text), whether it is still
fresh, and the closing. A closed session:

- is **read-only for good**. The core refuses every goal and every `resume` in
  it before routing or any model call: the answer is one `final` event
  (`closed: true`, `outcome: "incomplete"`) with a fixed reply, followed by
  `turn_end` in stdio-multi, and nothing is written to the session or its
  journal;
- **stays readable**: `history`, `list`, `status` and switching to it work as
  usual, and `list`/`status` items, the `history` payload and the `session`
  event carry `closed: true` and `closed_notice` — the core's text for the place
  of the input box, in the session's language, so a frontend never writes its own;
- is skipped by `resumable_session`, cannot be `reset`, and leaves the files and
  git alone. A new session (`new`, `launch`) starts without it;
- **can be deleted like any other**: `delete` (the session-op and the `session
  delete` command) removes it and its journal when it is not the active one. It
  is the person's history: the lock forbids continuing the conversation, not
  keeping it.

In a chat turn the model uses it by replying with a tag and nothing else. Such a
reply is never shown: its stream ends with an empty `stream_commit`, and the
turn's answer arrives as the warning `message` or the closing `final`. An empty
`stream_commit` draws nothing.

In the action loop the words of a response stream before its calls, so a
response that ends in an `end_session` call has already shown them. Its stream
then rewinds to empty (`stream_chunk` with `append: false` and empty `text`) and
ends with an empty `stream_commit`: remove the words. ACP (Zed) is append-only
and cannot take them back.

The warning (`message`) and the closing words (`final` with `closed: true`) are
Kvist speaking: draw them as ordinary Kvist messages, never with a status frame,
a "not done" mark or an error colour. A warning is not an unfinished answer, and
a close is not a failed task.

What a frontend shows in a closed session, the same on every surface: a bar in
place of the input box, as tall as the box, with `closed_notice` in muted text —
no red, no alarm icon, no animation. It appears on a live `session_ended` and
when a session with `closed: true` is opened. Enter opens a new session through
the frontend's usual new-session path; every other key does nothing, and there
is no way to type into the session (no focus, no paste). The history stays
scrollable, selectable and copyable. Switching to another session brings the
input box back.

### Restoring a session's feed: `--session-op history`

The session document keeps only what the model needs (goal, role, a 200-char
result). Separately, the core keeps a **journal of what the user saw**: the
same events the §8 stream carries, recorded as they were sent, so a frontend
redraws an old session by replaying them through the reducer it already has.
It covers every turn, including ones run from the terminal or by another
frontend.

```bash
kvist --workspace WS --session-op history --session-name feature --history-limit 500
```

```json
{"ok": true, "session": "feature", "has_more": true, "total_events": 1240,
 "skipped_lines": 0, "journal_bytes": 913442,
 "events": [
   {"seq": 812, "turn": 9, "ts": 1758560000.1, "event": {"type": "user", "text": "fix the tests"}},
   {"seq": 813, "turn": 9, "ts": 1758560000.9, "event": {"type": "route", "role": "coder", "source": "llm"}},
   {"seq": 820, "turn": 9, "ts": 1758560014.2, "event": {"type": "action_result", "step": 3, "tool": {"kind": "terminal", "name": {"en": "Terminal", "ru": "Терминал"}}, "ok": true, "summary": "Command exited with code 0", "output": "12 passed\n", "exit_code": 0, "path": null, "first_line": null}}
 ]}
```

- `events` are in order, oldest first; `event` is exactly a §8 event object as a frontend gets it
  live: tool calls in the person's words ([TOOL_VIEW.md](TOOL_VIEW.md)), and the model's own closing
  calls left out, so a page may hold fewer records than its limit while `seq` stays the journal's.
  `seq` is unique and increasing within the session, `turn` numbers the user
  requests (1-based), `ts` is the wall-clock time it was recorded.
- **Recorded** (already redacted): `route`, `tool_mode`, `plan`, `sandbox_notice`, `step`
  (with its full `tool.input`, so a command's step has its command and a
  write its content or an edit its `old_text`/`new_text`), `action_result`
  (output, exit code, path, `first_line`), thoughts as
  `reasoning_start` / `reasoning_chunk` / `reasoning_commit` (**one**
  `reasoning_chunk`, holding the final text), the answer as `stream_commit`,
  `message` or `final` (in full), `error`, the background-job events
  `job_started` / `job_finished` / `job_notice`, the best-of and council events marked
  "recorded" in §7, and per turn one `usage` event
  (`kind: "turn"`, summed tokens, the turn's helpers' calls included). What a
  helper does after the turn closed is added to that last turn as it happens:
  its `helper` events, and one `usage` (`kind: "turn"`, with `agent_id`) for
  each of its model calls.
- **Not recorded** (live-only): `status`, `live_start`/`live_stop`,
  `stream_chunk`, `action_output`, `call_begin`, `call_stream`, `job_output`, `debug`, per-step `usage`, `hello`,
  `input_request`, `command_result`, `bestof_status`, `executor_activity`, `bestof_diff`.
- **Added by the journal**: `user` — `{"type": "user", "text": …}`, the
  request that opened the turn (`"resumed": true` on a `/resume`; empty `text`
  and `"woken": true` on a wake-up turn), which the
  stream never carries; `turn_end` (with `"stopped_by_user": true` when the
  user stopped the turn) closes every turn; `journal_notice` says something was
  left out: `{"omitted_events": N}` inside a turn, `{"omitted_turns": N}` as the
  first event of the journal once old turns were dropped.
- Paging: the newest `--history-limit` events (default 500, max 5000) come
  back; `has_more` says older ones exist, and `--history-before SEQ` returns the
  page that ends just before `seq` `SEQ`. A page may start mid-turn.
- Limits (a truncated string keeps both ends and says
  `[... N characters omitted ...]`): 20 000 characters per field (written
  content, arguments, thoughts), 100 000 per answer, 200 items per list, 2 000
  events and 2 MiB per turn (answers, errors and `turn_end` have a small
  reserve above that), 8 MiB and 500 turns per session — beyond which the
  **oldest whole turns** are dropped.
- `skipped_lines` counts journal lines that could not be parsed (a crash can
  tear the last one); they cost only themselves. A missing journal is an empty
  history, so sessions from before the journal existed read as `events: []`.
  An unknown session is `{"ok": false}`.
- The journal is display-only: it never reaches a model prompt. It lives and
  dies with its session — `delete` and `reset` remove it, `new`/`create`/`switch`
  leave it alone. If it cannot be written, the turn still runs and a `debug`
  event says so.

To **resume** the active session's checkpoint, run the event frontend with
`--resume` instead of writing a goal line:

```bash
kvist --workspace WS --frontend stdio --resume
```

The stream is the ordinary §8 stream; if there is no checkpoint **in any
session**, the core emits an `error` event ("No saved checkpoint to resume.")
and ends the run. Otherwise the core activates the session that holds it, so
the `hello` event's `session` may differ from the one you launched in. Keep stdin
open here too: an ended input means that nobody is there, so questions are answered
"no", and a pause or a stop has no way in.

---

## 8b. Commit messages for IDE frontends

One call, no event stream: write the changes to stdin as **UTF-8** JSON, close
stdin, read one JSON line from stdout.

```bash
kvist --commit-message < payload.json
```

```json
{
  "files": [{"path": "src/app.py", "patch": "--- a/src/app.py\n+++ b/src/app.py\n..."}],
  "recent_subjects": ["Fix retry backoff", "Add AnyModel stub"]
}
```

- `files` — one entry per changed file; `path` is relative to its VCS root,
  `patch` is its unified diff. Send what the user selected for this commit.
- `recent_subjects` — optional, the latest commit subjects (at most 15 are
  used). The message follows their convention: Conventional Commits if the
  project uses them, plain imperative sentences otherwise.

Reply (ASCII-escaped, so the console code page does not matter):

```json
{"ok": true, "message": "Retry provider calls on 429\n\nThe gateway ..."}
{"ok": false, "error": "Nothing to describe: no changed files with a diff."}
```

Exit code is 0 on success and 1 on failure. Guarantees a frontend can rely on:

- The message is always English, and its subject is at most 72 characters.
- The saved provider and its **fast** model are used. A missing key is an
  error, never a prompt, so the call cannot hang waiting for input.
- Nothing is written to the workspace — no `.kvist/` session, no `KVIST.md`.
- Secret files (`.env`, keys, certificates, `.ssh/`, ...) and `.kvist/` are
  dropped before the model sees anything; no need to filter them yourself.
- A large diff is cut to fit the model; the call never fails for size.
- Anything else the core prints goes to stderr; log it, do not parse it.

---

## 8c. In-process commands (`--frontend stdio-multi`)

The terminal's slash-commands and setup wizards run inside the same long-lived
process too. A frontend does not re-implement them: it sends one message, draws
every dialog the command opens with a generic `input_request` view, and reads
the outcome from `command_result`.

```json
<<< {"type": "command", "name": "role", "args": []}
>>> {"type": "input_request", "request_id": "b7dc…", "kind": "choice", "title": "Select Agent Role", "body": "", "options": [{"value": "auto", "label": "Auto (automatic role detection)", "description": "…"}, {"value": "coder", "label": "Coder", "description": "…"}], "current_value": "auto", "help_text": "…"}
<<< {"request_id": "b7dc…", "value": "coder"}
>>> {"type": "command_result", "name": "role", "ok": true, "message": "Role set to: coder / Роль: coder", "effects": {"role": "coder"}}
```

**Multi-line goal.** A goal is a plain stdin line; text with line breaks goes as
`{"type": "goal", "text": str}` (`stdio-multi`), and `text` is queued as the goal.
A stdin line that is a JSON **object** but none of the messages above (`goal` with a `text` string, `command`,
`cancel`, `pause`, `helper_stop`, an input response with `request_id`) is never a goal: a typo such as
`{"type":"cancle"}` or a `goal` without `text` is answered with a `command_result` (`name: ""`, `ok: false`) and
runs nothing. Any other line, including JSON that is not an object (`42`, `"hello"`), is a plain-text goal; so a
goal that is itself a JSON object must be sent as `{"type": "goal", "text": ...}`.

**Shell mode (`!`).** A goal that starts with `!` is a command the person runs
themselves, as in Claude Code: the core runs the rest of the line in a clean
shell (`zsh -f -c`, else `bash --norc --noprofile -c`, else `sh -c`; `COMSPEC /c`
on Windows), so no startup file adds a greeting, with the core's own environment
and rights, in the workspace, outside the sandbox and without an approval. It
streams as a call of kind `terminal`: a `step` (step 0, `call_id` `shell-…`, no
`purpose`, so show `tool.target`, the command), `action_output`, then
`action_result`. When it ends, the command and its output (cut to the
terminal's output cap) go to the model wrapped in a `[Shell mode: …]` note, and
the model answers in the same turn. A stop (`cancel`) ends the command; the run
is kept in the session and the model is not woken. The journal keeps the line as
typed (`!npm test`). A frontend only marks the mode: `!` typed into an empty
input switches it (the `!` is not part of the text; Backspace, Esc or Ctrl+U on
the empty input leave), and the text is sent with the `!` put back. Kvist's own terminals draw the
`shell-…` call as Claude Code does: no card, the output hanging from a `⎿` under
the person's `! command` line.

**Inbound message:** `{"type": "command", "name": str, "args": string[]}`.
`name` is the slash-command name without the slash (case-insensitive); `args`
is optional and answers the command's first question up front, so
`{"type":"command","name":"role","args":["coder"]}` opens no dialog at all.
Dialogs use the ordinary `input_request` / response pair of §7; a `secret`
answer travels only inbound and is never echoed: not in an event, a `message`,
an `effects` value or a log. Destructive steps (`revert`, `del-provider`,
`full-reset`) ask with `kind: "confirm"` and a `body`; only `approved: true`
counts as yes, anything else (`false`, no answer, EOF) does nothing.

**Rules**

- A command runs **between turns**. While a turn (or another command) is
  running the core answers at once with `ok:false` and does not run it, except for
  the **live** commands below. A command sent on the last event of that work (`turn_end`, `command_result`) is
  not refused: it runs next.
- **Live commands** run during a turn too: `effort`, `models`, `mode`, `catalog`,
  `changes`, `context` (and `compact`, which is queued). The manifest marks them
  with `live: true` in `slash_commands`; an older core marks none. They are served
  one at a time in the order sent, beside the turn: their dialogs and
  `command_result` come among the turn's events, and a dialog still open at
  `turn_end` holds the next goal until it is answered. A new effort or model never
  interrupts the request in flight: the run's **next model request** goes with it,
  and the conversation continues. `effects` name the new values at once, so a
  `usage` event of the old model may still follow. Running helpers keep the model
  they started with.
- Every accepted command ends with exactly one `command_result`; unlike a turn
  there is **no `turn_end`** (except for the commands that are turns, below).
  An unknown name, a missing name or malformed `args` also get a
  `command_result` with `ok:false`.
- `ok:false` means the command failed (`message` says why). A dialog the user
  cancelled is `ok:true` with `effects` `{"cancelled": true}` and nothing
  changed. stdin EOF cancels an open dialog the same way.
- `message` is human text, always `English / Русский`, secret-redacted.
- `effects` says what changed, so the frontend can refresh its own state. Keys
  are present only for what the command touched.

**Commands and their `effects`**

| `name` | `args` | `effects` |
|---|---|---|
| `role` | `[auto\|coder\|reader\|devops\|chat]` | `{"role": str}` — also the role every following goal is submitted with; saved as the global preference |
| `effort` | `[false\|low\|medium\|high\|xhigh\|max\|persistent]` | `{"effort": str, "advisory": str}` — `advisory` is how the level maps onto the active provider (may be empty) |
| `mode` | `[manual\|accept_edits]` | `{"mode": str}` — `manual` asks before overwriting an existing file (with a diff), `accept_edits` lets file changes through unasked; commands still ask in both. Saved for the next sessions; `AGENT_WRITE_APPROVAL` overrides it |
| `permissions` | `[auto on\|off\|…]`; none = the menu | `{"auto_approval": bool}` — where auto mode stands after the line (also when it was refused or the menu changed nothing). `auto on` first asks its own "Auto mode is not safe" `confirm`. Saved for the next sessions. `trust` shows the `.kvist/permissions.json` and `.kvist/schedules.json` that Kvist did not write (they arrived with the folder, or predate the check; until then they are ignored) and asks one `confirm` per file with its content as the body; the answer records the file's hash |
| `verbose` | `[true\|false]` (none = toggle) | `{"verbose": bool}` — this process only |
| `style` | `[NAME]` | `{"style": {"name": str, "applied_to_session": bool}}` — one pick sets the agent style and the chat style that goes with it; `false` means the running session keeps its styles until the next session |
| `name` | `[NAME]`, or `clear` (also `-`, `off`, `убрать`) | `{"person": {"name": str, "form"?: "masculine"\|"feminine"} \| null}` — the name or nickname Kvist calls the person by; without arguments asks for it (an empty answer removes it), then optionally asks which grammatical form to address them with. Saved in the user config; the model gets it in the system prompt. `person` is the state after the command, the same object `hello` carries |
| `session` | `[switch NAME]`, `[new [NAME]]`, `[delete NAME]`; none = the picker | `{"session": str, "sessions": string[], "has_checkpoint": bool, "changed": bool}` |
| `new` | `[NAME]` | as `session` |
| `export` | none = the pickers; `list`; `<agent> [all]`; `all`; add `everywhere` to include sessions from other folders. `<agent>` is `claude-code`, `codex`, `opencode`, `cursor`, `qwen-code`, `continue` or `aider` | Imports another agent's sessions as new Kvist sessions (named `cc-…`, `cx-…`, `oc-…`, `cu-…`, `qw-…`, `ct-…`, `ai-…`; the active session is not switched). Without arguments two `choice` dialogs: the agent (with counts), then the session (with "All from this folder" and "Other folders…"). `{"imported": [{"session","source","title","turns","turns_in_context"}], "already_imported": int, "empty": int, "failed": string[]}`; `list` has no `effects` and the counts are the `message`. A session imported before is skipped, never overwritten. A cancelled dialog is `{"cancelled": true}` |
| `rename` | `NAME` (required; multiple args are joined with spaces) | `{"session": str, "title": str}` — sets the active session's title by hand; blocks background title generation for it from now on (§8a) |
| `models` | `[FAST SMART]` or `[PROVIDER FAST SMART]`; none = the picker for the active provider | `{"provider": str, "models": {"fast","smart"}, "model_names": object, "warnings": string[]}` — the agent was rebuilt with these models and they are saved; with `PROVIDER` the provider switches in the same rebuild and is saved too |
| `catalog` | — | `{"providers": [{"provider": str, "label": str, "current": bool, "chosen": {"fast","smart"}, "models": string[], "model_names": object}]}` — no dialog, nothing changed: every connected provider (its key or sign-in is saved), the current one first, with the models it uses and the ones it offers (its live `/v1/models` list when it answers, else the curated one), for a picker across providers that applies a choice with `models PROVIDER FAST SMART` |
| `changes` | — | `{}`; the report is the `message` |
| `provider` | `[PROVIDER_ID]`; none = the picker (with "+ Create custom provider…") | `{"provider": str, "models": {…}, "warnings": string[], "changed": bool}`; `changed:false` (same provider) carries only `provider` and `changed`. The agent was rebuilt and the choice saved. Building may open more dialogs: `text` (base URL), `secret` (API key), `choice`/`text` (models). |
| `change-api` | — | `{"provider", "models", "warnings", "key_saved": true}`. One `secret` dialog per key the active provider needs (an empty answer keeps that key; all empty = `{"cancelled": true}`). If the rebuild then fails: `ok:false`, `{"key_saved": true, "restart_required": true}` |
| `del-provider` | — | custom provider only. `confirm` first, then the replacement is picked with the provider picker: `{"deleted": str, "provider", "models", "warnings"}`. No replacement chosen: `ok:false`, `{"deleted": str, "restart_required": true}` (the running agent still uses the deleted provider until restart) |
| `full-reset` | — | two `confirm` dialogs, the second titled "Final confirmation"; then `~/.kvist/config.json` is wiped, the role route returns to auto, and a provider is picked again: `{"reset": true, "provider", "models", "warnings"}`. Nothing chosen: `ok:false`, `{"reset": true, "restart_required": true}` |
| `settings-api` | — | a menu loop of `choice` (one row per setting, "Reset all", "Done"), then `choice` on/off or `text` for a number (asked again until valid). `{"changed_keys": string[], "values": {key: value}, "restart_required": bool}`; `restart_required` is true when `dynamic_models` changed (it applies at the next launch) |
| `strime` | `[true\|false]` (none = toggle) | custom provider only (else `ok:false`): `{"stream": bool}` |
| `headers` | `[set <Name> <value> \| remove <Name> \| clear]` (none = list) | extra HTTP headers of the active provider, saved in `provider_headers` of the config. `{}`; the message lists names, never values. `{session}` in a value is the id of the conversation making the request. Kvist also adds a header itself when a gateway's refusal names a missing `x-…session` header, and says so |
| `revert` | — | `confirm` whose `body` lists the files to restore. `{"reverted": [{"path", "action": "restored\|deleted\|skipped", "reason"}]}`; nothing tracked: `{"reverted": []}` and no dialog |
| `feedback` | — | Shows the letter Kvist drafted with its `feedback` tool (a `markdown` event: to, subject, text), then a `choice` dialog `send` / `keep` / `discard`. No draft: `ok:false`. `send` creates a GitHub issue with `gh issue create` when the GitHub CLI is signed in (the draft is removed), else opens the prefilled issue form in the browser (the draft stays until discarded). `{}`; the message says what happened and carries the issue link. Nothing is ever sent without `send`. |

**`resume`** is not a wizard but a turn of the agent: `{"type":"command","name":"resume"}`
continues the newest interrupted run, in whichever session holds its checkpoint.
With no checkpoint in any session the answer is at once
`command_result {"name":"resume","ok":false,…}` and nothing else. Otherwise the
stream is exactly what a goal produces, with one extra event first:

```
>>> {"type": "session", "session": "chat-2026…", "has_checkpoint": true}
>>> … turn events (route/plan/step/action_result/… final or error) …
>>> {"type": "turn_end"}
```

There is **no `command_result`** for a resumed turn; `turn_end` ends it, and
`session` tells the frontend which conversation is now active. Like any turn it
takes no `command` while it runs. In a closed session (§8a) `resume` is a turn
without the `session` event: the core's closed-session reply as `final`, then
`turn_end`.

**Commands that are turns: `council`.** `{"type":"command","name":"council","args":[…words]}`
(the words are joined with spaces) or a goal line that starts with `/council `
(a plain line, or the text of a `{"type":"goal"}` message) asks the council of §7
a question: four read-only members look at it from four angles (`simplicity`,
`security`, `speed`, `maintenance`), hand in a card each, name the main risk they see in each other's
decision (one round), and one decision is chosen. The stream is a turn's, with the
`command_result` of a command after it:

```
>>> {"type": "council_started", "council_id": "c1…", "question": "…", "members": [{"executor_id": "simplicity", "angle": "simplicity", "session": "council-…"}, …]}
>>> {"type": "council_card", …}  ×4   {"type": "council_objection", …}  ×4   {"type": "council_verdict", …}
>>> {"type": "final", "message": "## council …", "outcome": "done", …}
>>> {"type": "turn_end"}
>>> {"type": "command_result", "name": "council", "ok": true, "message": "council: decision chosen: … / council: выбрано решение: …", "effects": {"council_id": "c1…", "chosen": "security", "decision": "…"}}
```

- `final.message` is the whole answer as Markdown in the language of the question: the question, the cards, the
  objections, the chosen decision with its reason, and who stays against. A frontend without a council screen shows
  this text and nothing else.
- The turn is journaled like any turn: `user` with the typed text (`/council …`), the council events, `final`,
  `turn_end`. The members' own work is in their child sessions (`service.kind: "council_member"`, §8a).
- `cancel` during the turn stops every member; the turn ends without `council_verdict`, `final.outcome` is
  `incomplete` and `command_result` is `ok:false` with `effects.stopped: true`. A pause stops it the same way.
- Without a question (`args` empty or blank, or the bare line `/council`) the answer is `command_result`
  `ok:false` and no turn: no events, no `turn_end`.
- `ok:false` also when fewer than two members handed in a usable card, when no valid choice came out after two tries, or when the model
  did not answer; `final` then says so and shows the cards and objections that exist.
- As for any command, a `command` sent while a turn runs is refused at once; a goal line is queued as a goal is.

**Commands that are turns: `best-of`.** `{"type":"command","name":"best-of","args":[…words]}` (the words are joined
with spaces) or a goal line that starts with `/best-of ` (a plain line, or the text of a `{"type":"goal"}`
message) runs the best-of mode of §7: `/best-of [N] <task>`. `N` is an optional first word, a number from 2 to 6
(default 4): that many executors work on the task, each in its own git worktree with its own working style
(`senior-dev`, `minimalist`, `paranoid`, `fast-and-dirty`, `perfectionist`, `architect`; a run takes the first
`N`), the main agent reviews what they leave (internally in a reviewer role that no event or text names), and the
person decides what to do with the result. The stream is a turn's, with the `command_result` of a command after it:

```
>>> {"type": "bestof_started", "run_id": "3fa9c1d2", "task": "…", "count": 2, "base": "9be41f07aa", "executors": [{"executor_id": "e1", "style": "senior-dev", "branch": "kvist/bestof/3fa9c1d2/e1", "session": "bo-3fa9c1d2-e1"}, …]}
>>> {"type": "bestof_status", …}  /  {"type": "executor_activity", …}   (live only, many)
>>> {"type": "bestof_eliminated", "run_id": "3fa9c1d2", "executor_id": "e2", "reason": "…"}      (when the review drops one)
>>> {"type": "bestof_verdict", "run_id": "3fa9c1d2", "rows": […], "winner": "e1", "reason": "…"}
>>> {"type": "input_request", "request_id": "…", "kind": "choice", "purpose": "bestof_decision", "run_id": "3fa9c1d2", "title": "…", "body": "<verdict table>", "options": [{"value": "accept", …}, {"value": "diff", …}, {"value": "other", …}, {"value": "discard", …}]}
<<< {"request_id": "…", "value": "accept"}
>>> {"type": "bestof_finished", "run_id": "3fa9c1d2", "outcome": "accepted", "message": "…", "executor_id": "e1", "commit": "…"}
>>> {"type": "final", "message": "## best-of …", "outcome": "done", …}
>>> {"type": "turn_end"}
>>> {"type": "command_result", "name": "best-of", "ok": true, "message": "best-of: accepted e1, commit 7c1d… / best-of: принят e1, коммит 7c1d…", "effects": {"run_id": "3fa9c1d2", "outcome": "accepted", "executor_id": "e1", "commit": "…"}}
```

- **The review.** The steps of the review (`step`, `action_result`) stream like any turn's; the review never sends
  its own `final`, and no `route` event: the only `final` is the turn's, after the decision. The core checks the
  verdict against what the executors really left, so `style`, `tests` and `diff` of every `bestof_verdict` row are
  the core's facts, and only `outcome` and `note` are the reviewer's words. The winner is an executor that
  finished and changed something, or there is none: when no executor solved the task the check says so, the
  `bestof_verdict` has `winner: ""` and no row with `outcome` `winner`. A winner whose `tests.state` is `failed` is
  named only when every executor left in the comparison fails too. The order of the review is fixed: cheating first (deleted or skipped tests,
  weakened asserts, stubs, edits unrelated to the task), then the project's tests, then quality of the
  finalists' full diffs.
- **The decision dialog** is an `input_request` of `kind: "choice"` with `purpose: "bestof_decision"` and the run's
  `run_id`. The `body` of the first one is the verdict as Markdown (a table of style, outcome, tests, diff and note
  per executor, the winner and the reason); the labels are in the language of the request. The values of the
  answer and what each does:

  | `value` | what the core does |
  |---|---|
  | `accept` | takes the winner: the winner's change becomes **one** commit on the person's current branch (the commit message is the first line of the task, then the winner's style and the reason); the person's other uncommitted changes stay uncommitted; the executors' worktrees and branches are removed; `bestof_finished` `accepted` with `executor_id` and `commit` |
  | `diff`, `diff:<executor_id>` | sends `bestof_diff` (the winner's patch, or the named executor's) and asks the **same question again**, whose `body` is now the patch (cut at 20 000 characters); a plain `diff` means the winner |
  | `other` | a second dialog, again `bestof_decision`, over the other finalists (`pick:<executor_id>` per finalist, and `back`); a pick is taken as `accept` is; `back` (or no other finalist) returns to the first question |
  | `pick:<executor_id>` | takes that finalist at once (a frontend that lists the finalists itself may answer this to the first dialog); an id that is not a finalist returns to the question with a note |
  | `discard` | removes the executors' worktrees, branches and the run's folder; the person's files and branch are not touched; `bestof_finished` `discarded` |
  | `null` (the dialog was closed, or there is nobody to ask) | the run is **postponed**: `bestof_finished` `pending`, and the `final` says how to decide later |

  The choices depend on the verdict, and the **first one is the safe default** (a frontend opens on it): with a winner
  whose tests passed or never ran it is `accept`; with a winner whose `tests.state` is `failed` it is `diff`, and `accept` is
  still offered, labelled as accepting despite failing tests; with **no winner** the choices are `discard`, `diff` and `other`
  only (in that order), and `accept` is not offered: an `accept` answered anyway takes nothing and asks the same question
  again with a note. With no winner `diff` without an id shows the first result that changed something, and `other` / `pick:<id>` choose by hand among every
  result that changed something (not only among finalists). The `body` then says "none" for the winner, and for a
  failing winner it carries a "Warning" line. A result chosen by hand with no winner is committed without the reviewer's reason.

  A frontend that does not know the dialog shows it as the ordinary `choice` it is (§7). A UI of the core that
  has no `ask_decision` is asked with `ask_choice` over the same options.
- **A conflict** stops the accept: the winner changed a path the person changed after the run started, or its patch
  does not lay on the person's current commit. Nothing is changed; `bestof_finished` is `pending`, and `final` names
  the paths and quotes git's own text, and says what to do (commit or stash the changes in those places, then
  `/best-of accept <id>`). `command_result` is `ok:false`.
- **`message` of `bestof_finished` and the whole `final`** are in the language of the request (not `English / Русский`):
  the `final` always carries the verdict table and the outcome, so a frontend without a best-of screen shows that
  text and nothing else. `command_result.message` is `English / Русский` like every command's.
- **A run left waiting** (`pending`, `cancelled`, or `interrupted` when the process that owned it died) is
  managed by the same command word; each of these is a turn too, with its events journaled: `/best-of status`
  (the state, the task, what each executor left, the verdict: no events), `/best-of diff [id]` (a `bestof_diff` event
  and the patch in `final`; no id means the winner), `/best-of accept [id]` (as `accept` above; no id means the
  winner, and without a chosen winner the answer is `ok:false` asking for an id), `/best-of discard`. They act on the
  newest such run of the workspace's repository; with none, `command_result` is `ok:false` and says so. An id that
  the run does not have is an `ok:false` answer that changes nothing. A run's task and verdict are kept in
  `.kvist/bestof/<run_id>/decision.json` for this.
- **Refusals.** Without a task, or with only `N`, or with `N` outside 2 to 6, the answer is `command_result`
  `ok:false` (the usage or the range, in both languages) and **no turn**: no events, no `turn_end`. Where best-of
  cannot start (not a git repository, no commit yet, a detached HEAD, a merge or rebase in progress, git missing)
  the turn ends at once with that reason as `final`, `command_result` `ok:false`, and nothing is created.
- **Management words versus a task.** A request that is exactly `status` or `discard`, or `diff` or `accept` with
  at most one more word (an id), is read as the management command above, not as a task. A task that really begins
  with one of these words is therefore written another way: put the executor count first (`/best-of 4 diff the two
  parsers`), or begin with another word (`/best-of compare the two parsers by diff`).
- **A stop while the decision dialog is open** (or just before an accept) closes the question and leaves the run
  `pending` like a closed dialog: `bestof_finished` `pending`, `final.outcome` `incomplete`, `command_result`
  `ok:false` with `effects.stopped: true` and `effects.outcome: "pending"`; nothing is committed. The open dialog is
  closed with `input_closed` (`reason: "cancelled"`, same `request_id`), for the second dialog too, and a late answer
  to it is ignored. A stop that comes
  after the commit does not undo it.
- **`cancel` or a pause** during the run stops every executor (`bestof_status` `stopped`), marks the run
  `cancelled`, sends `bestof_finished` `cancelled`, and the turn ends with `final.outcome` `incomplete` and
  `command_result` `ok:false` with `effects.stopped: true`. What the executors did stays: `/best-of diff e1`
  shows it and `/best-of discard` removes it. A review that ends without a verdict (the reviewer stopped with plain text; "nobody qualifies" is a verdict with no winner)
  leaves the run `pending` with `bestof_finished` `pending`, `ok:false`, and the executors' results in the `final`.
- The turn is journaled like any turn: `user` with the typed text (`/best-of …`), `bestof_started`, the review's
  steps, `bestof_eliminated`, `bestof_verdict`, `bestof_finished`, `final`, `turn_end`; `bestof_status`,
  `executor_activity` and `bestof_diff` are live only. The executors' own work is in their child sessions
  (`service.kind: "executor"`, §8a). The review is not a message of the session: it leaves no entry in the
  session's history and no checkpoint, only the turn does.
- As for any command, a `command` sent while a turn runs is refused at once; a goal line is queued as a goal is.

**The model offers best-of (`offer_best_of`).** Typing `/best-of` is one way in; the other is the main agent
itself. When a task has clearly different solutions and a wrong one would be expensive (a core design, a public
interface, a migration of stored data), the model asks the person before its first change, once per run. Nothing
starts without a yes. It is offered only where the loop starts the turn that follows: `--frontend stdio-multi` and
the classic terminal (ACP and the single-turn stdio do not offer it), in the roles that change files, in a git repository
where best-of can start, in an interactive run, and not in an executor, in the review, or for a turn that is not the
person's own message (a wake-up, a resume).

```
>>> {"type": "input_request", "request_id": "…", "kind": "choice", "title": "<reason>\nBest-of mode: run 4 independent attempts at the task in parallel, each in its own copy of the project, and keep the best one after a check. Your files do not change until you accept a result.\nRoughly 5 times the cost of an ordinary run: 4 attempts and a check. That is ≈ $1.50 by the average of this session's past turns.", "options": [{"value": "best_of", "label": "Start best-of (4)"}, {"value": "go", "label": "Ordinary run"}], …}
<<< {"request_id": "…", "value": "best_of"}
>>> {"type": "final", "message": "Starting best-of: 4 attempts at your task. The result will wait for your decision.", "outcome": "done", …}
>>> {"type": "turn_end"}
>>> …the events of a `best-of` turn, as above…
>>> {"type": "turn_end"}
>>> {"type": "command_result", "name": "best-of", "ok": true, …}
```

- **The dialog** is an ordinary `input_request` of `kind: "choice"` (no new `purpose`, no new event): the model's
  reason first, then what will happen, then the cost, in the language of the request. The cost is "about N + 1
  times an ordinary run" (N attempts and the check). The sentence with `≈` is added only when the session has
  measured turns (from its usage totals, §7): the average cost of a turn of this session (money when every priced
  call had a price, tokens otherwise) times N + 1. Before the second message of a session there is only the multiple.
  N is the model's `count` (2 to 6, default 4). The answers are `best_of` and `go`; a closed or unanswered dialog
  counts as `go`.
- **A yes** ends the turn that offered it with a short `final` and `turn_end`, with no file touched. The core then
  starts the next turn by itself, as if `/best-of N <task>` had been typed: the task is the person's own message of
  the offering turn, not the model's summary of it, and the turn is journaled with that typed text. Its events,
  `turn_end` and `command_result` are those of the `best-of` command above. A message the person queued meanwhile
  runs after it.
- **A no** is a note to the model: it does the task itself, and does not offer again in that run. No `command_result`
  follows, since no command ran.
- Nothing changes for a frontend: it needs no new message or event, and a run without an offer is as before.

A `session` or `new` command that changed the active session also emits a
`session` event before its `command_result`, with `closed`/`closed_notice` when
the target is closed.

## 8d. The Agent Client Protocol (`--acp`)

`kvist --acp` is a second transport for the same core: a JSON-RPC 2.0 peer
speaking the [Agent Client Protocol](https://agentclientprotocol.com/) on
stdin/stdout, for hosts that already implement ACP — Zed is the one this is
built and documented against.

**None of the NDJSON contract above applies to this mode.** There is no `hello`,
no `PROTOCOL_VERSION`, and no `TurnEvent`: the wire types come from the ACP
schema (`session/new`, `session/prompt`, `session/update`, …). `--workspace` is
not used either — the working directory arrives with `session/new`, and a
session id is a stable function of that directory plus the session name, so an
id survives a restart. `--login` is accepted only with `--acp`: it configures
provider credentials in the launching terminal and exits. **Secrets never
travel over the ACP connection** — ACP forbids eliciting sensitive data in form
mode, so a missing key is reported with the command to run, never prompted for
on the wire.

What the mode implements is the same `LocalAgent` / `SafeExecutor` / session
store as every other frontend. Its own source files are `acp_frontend.py` (the
peer) and `acp_events.py` (Kvist events → ACP updates); the mapping from Kvist's
cumulative snapshots to ACP's append-only deltas lives in the latter.

Capabilities are declared only where the path works end to end — no NES, no MCP
servers, no image or audio prompts. What a given host can and cannot expose is
recorded per capability in [`frontends/zed/README.md`](../frontends/zed/README.md)
([RU](../frontends/zed/README.ru.md)).

## 8e. The tray link

`frontends/tray` is a resident icon for every core that lives in a terminal. A core connects to it with `kernel/tray/tray_link.py`; nothing travels back to the core. This is not the §8 event stream.

- **Discovery.** The daemon writes `~/.kvist/tray.json` (`{"port", "token", "pid"}`, mode 0600) and listens on `127.0.0.1:<port>`. A core with no reachable daemon starts it once per process (`KVIST_TRAY_CMD`, a JSON argv, or the source checkout's `frontends/tray/node_modules/electron`) with `KVIST_CORE_CMD` set to its own command line.
- **Wire.** NDJSON. The first line is `{"type": "hello", "token": "..."}`; a wrong token closes the connection. Then one `{"type": "state", "pid", "workspace", "session", "state"}` per change, where `state` is `running` (a turn began) or `done` (it ended). Each message is a complete snapshot, so a sender may drop all but the newest.
- **Who sends.** Only terminal hosts: `main()` sets `KVIST_TRAY_HOST=1` before the terminal frontends start, and the Ink app's core inherits it. Cores started by a GUI, ACP or `run_task.py` never send.
- **Switch.** `tray_enabled` in `~/.kvist/config.json` (absent means on) is read before every send; `kvist --tray-op enable|disable|status` prints `{"ok", "enabled"}` and exits.
- **Bar clients.** A hello with `"role": "bar"` subscribes to `{"type": "summary", "state": "idle|running|done", "count", "tooltip"}` lines (sent at once and on every change) and may send `{"type": "toggle"}` to open or close the panel. `kernel/tray/tray_bar.py` adds a module to the user's Waybar or Polybar config that runs `--tray-op bar-stream` and `--tray-op toggle`; the edit is idempotent and keeps `<file>.kvist-backup`.
- **Reading.** The daemon never reads session files; the mini chat calls `--session-op history`.

## 8f. Skills, the agent's screen, pause and helpers

Skills (installable packages, see [SKILLS.md](SKILLS.md)) reach a frontend through
the additive events `skill`, `screen`, `helper`, `artifact` and `task_state` (§7). A
frontend that ignores them keeps working.

**Inbound control messages** (`--frontend stdio`, `stdio-multi`; one JSON object per line). A `cancel` or `pause`
sent right after the goal, before the core has begun it, is for that turn:

| Message | Effect |
|---|---|
| `{"type": "cancel"}` | **Stop all.** Cancels the turn, the helpers and every resource of the task (processes, runners, virtual screens, ports); a shell command that is running ends at once. The checkpoint is kept, so `resume` continues. |
| `{"type": "pause"}` | **Pause.** The main agent and every helper stop at their next safe point; a command that runs on its own finishes first. `task_state` goes `pause_requested` → `paused`; the turn ends with `final` carrying `paused: true`, then `turn_end`. The task keeps its dev server, virtual screen and helpers; the person's next message continues the same task. |
| `{"type": "interrupt", "unsend"?: bool}` | **Esc.** Stops now: the model's stream and the running command end, an open dialog closes unanswered. Everything else is a pause: the words already streamed stay in the conversation, background jobs run on, the turn ends with `final` carrying `paused: true`, and the next message goes on. With `unsend: true`, a turn in which Kvist has said and done nothing yet is taken back whole: `unsent`, then `turn_end`. The manifest's `interrupt: true` says the core takes it. |
| `{"type": "steer", "id": str, "text": str}` | Words for the turn that runs: the next model request carries them. Every one is answered by exactly one `steer` event with the same `id`: `taken`, or `returned` when they did not reach the model (the turn ended first, nothing runs, or the text is a `!` line, a `/command` or a picture goal, which need a turn of their own); send a returned one as a goal, and not before that answer, or it may be said twice. The manifest's `steer: true` says the core takes it. |
| `{"type": "unsteer", "id": str}` | Takes a `steer` back; answered `returned`, or `taken` when it was too late. |
| `{"type": "helper_stop", "agent_id": str}` | Stops one helper. The main agent is told and does not restart it by itself; a helper stopped by the person stays stopped until the person writes again. An unknown id is reported as an `error` event. |
| `{"type": "undo_remembered", "line_id": str}` | Takes back a line from a `remembered` event, during a turn too. The core answers with `remembered` whose `state` is `undone`, also when the line was gone already; an `error` event means that the page could not be written. `/memory undo [id]` does the same as a command, and its `command_result` has an empty `message`: the event has said it. |

Frontends bind Escape to `interrupt` (or `pause`) and Ctrl+C (or a separate "Stop all" button) to cancel.
A pause request while nothing runs does nothing.

**When the frontend goes.** With `stdio-multi` the end of the core's input stops the turn that runs, as `cancel`
does, and the process exits. With `stdio` a run goes on without its input, every question answered "no": send
`cancel` first when nobody is left to watch it. Either way give the core a few seconds before killing it: killed in
the middle of a command, it cannot know what the command did, and `resume` only says so.

**Previews.** A `screen` event's URLs point to the core's loopback viewer. Rules for
frontends: show `stream_url` in an `<img>` (or the frame URL periodically), let the person
open `url` in the system browser, never load the URLs in a page that can run other
content, and add `img-src http://127.0.0.1:*` (and the same for `frame-src` if you embed
`url`) to a content security policy. Hide the preview when `state` is `closed`.

**Handing the screen to the person.** While a `screen` event says `control: "person"`, Kvist is waiting
for the person to use its browser (typically to sign in to their own account). Bring the preview to
the front, make it large enough to work in, and send what the person does on the picture to
`input_url` as `POST` with `Content-Type: application/json` and a body `{"events": [...]}`, in order:
`{"t":"move","x","y"}`, `{"t":"down"|"up","button":1|2|3,"x","y"}`, `{"t":"wheel","dx","dy","x","y"}`
(steps, ±20 at most), `{"t":"key","key":<KeyboardEvent.key>,"down":bool}` and `{"t":"text","text"}`
(a paste). `x` and `y` are fractions (0..1) of the picture, so the size you show it at does not
matter. Offer a "Done" control that posts `{}` to `done_url`. Both answer `409` whenever the agent
holds the screen, which is the case again as soon as a `screen` event says `control: "agent"`:
stop sending then. The viewer page at `url` does all of this by itself, so a frontend without its
own controls can simply offer to open it.

**Management operations (headless, then exit; JSON on stdout when it is not a terminal, or with
`--json`; on a terminal `--skill-op` prints a formatted view instead):**
`--skill-op list|show|install|approve|revoke|install-deps|rollback|uninstall|remove-version|reset-data|check`
(with `--skill`, `--skill-path`, `--skill-version`, `--yes`),
`--memory-op status|list|search|get|explain|remember|update|forget|link|pause|resume` (payload in
`--memory-payload` or on stdin; a refusal carries `code`: `privacy`, `permission`, `conflict`, …),
`--mcp-op list|add|remove` and `--connection-op list|add|remove` (secrets on stdin, never
in argv). Details and semantics are in [SKILLS.md](SKILLS.md).

---

## 8g. A core on a server (`--remote`)

A core can run on another machine as a daemon that outlives its frontends (see [remote.md](remote.md)).
To a frontend nothing changes: it starts `kvist-core --remote HOST --remote-workspace PATH` instead of the
local core and speaks the same `--frontend stdio-multi` protocol with it. That program is a proxy that keeps
one ssh connection to the daemon, replays the daemon's event log to a frontend that starts from nothing, and
continues from where it was after a break. Two additive events come from it; a frontend that ignores them
still works, but cannot show who may write.

| Event | Meaning |
|---|---|
| `{"type": "control", "role": "driver"\|"observer", "notice": str, "holder_idle_seconds"?: float}` | Who may write to this session. Exactly one connected frontend is the **driver**; any other is an **observer**: it sees everything and the core drops what it sends (goals, commands, dialog answers, `cancel`, `pause`, `helper_stop`). `notice` is the text for the banner an observer shows **in place of the input** (it ends with "· Enter — take over"); a frontend has no words of its own for it. Sent after `hello` and `manifest`, again whenever the role changes. |
| `{"type": "remote_state", "state": "connecting"\|"connected"\|"reconnecting"\|"gave_up", "host": str, "reason"?: str, "attempt"?: int, "retry_in"?: float}` | The link to the server, from the proxy. While it is `reconnecting` nothing can be sent (a line written then is answered: a command with a failed `command_result`, a request with a `notice` and a `turn_end`); show `reason` and the countdown in place of the input. `gave_up` is final: the proxy exits (code 75) with the reason, which is already in the person's language. Before the first `hello` the proxy has no events to send and writes the same words to stderr. |

| Inbound message | Effect |
|---|---|
| `{"type": "takeover"}` | Ask to be the driver. The previous driver becomes an observer at once and is told by `control`. Dialogs (`input_request`) that were still open are sent again to the new driver, with the same `request_id`; a frontend must treat a repeat as the same dialog. |

`hello` carries `workspace` (the core's folder, absolute, on the machine it runs on); for a core on a server the proxy adds `location`,
`<machine name>:<that path>`. A frontend that shows where it works shows `location` when it is there, never its own stand-in folder; the
terminal interfaces that show a folder (Ink's Claude-style skin, OpenCode, Classic) do, and the ones that never showed one are unchanged.

An observer must not answer or draw dialogs: they are the driver's. A driver that goes silent (no ping from its
proxy for 20 s, as when the computer loses power) loses the role; the next frontend takes it by asking.

**`/machines` and `/remote` are commands like any other.** The core asks what it needs to know with ordinary `input_request`s
(`choice`, `text`, `secret`, `confirm`), so each frontend draws the dialog with its own widgets and nothing is asked on a
terminal behind its back. They are about this computer's saved machines and ssh, so for a frontend on a server the proxy answers
them itself (the server's core never sees them). When the person has decided, the `command_result` carries
`effects.relaunch = {switch, label, machine, host, folder, session}`: **the frontend ends so that the launcher starts it again where
the person chose.** A frontend that runs under the launcher (Ink, OpenCode, Glass, Voice) writes `KVIST_SWITCH_FILE` as
`<its own id>\n\n<switch>` and exits with code 64; the VS Code panel saves `machine`/`host`/`folder` in its settings and restarts its core;
a frontend that cannot (JetBrains, the pixel app, Electron, ACP) shows the command's message, which says how to start Kvist there.
`switch` is `@local`, `@machine<TAB>name<TAB>folder<TAB>session`, or `host<TAB>folder`, and a frontend passes it on untouched.

**`/restart`** (start Kvist again in the same session, on the version installed by now) is answered the same way, with
`effects.restart = {switch}` where `switch` is `@restart<TAB>session`. A frontend under the launcher treats it exactly as a relaunch:
`<its own id>\n\n<switch>` into `KVIST_SWITCH_FILE`, exit code 64, and no goodbye on the way out. The launcher then replaces itself
with the installed program and starts the frontend with `--session NAME`: the frontend runs `--session-op switch` for that session
instead of `launch` (a fresh launch if it is gone), draws its history and waits; no turn is started. The key is not `relaunch` so
that a frontend which is its own launcher does not read it as a move to another machine. The core refuses the command when nothing
can start the interface again (no `KVIST_SWITCH_FILE`), with a message that says to close and reopen it; for a core on a server the
proxy answers it, since the Kvist to start again is this computer's.

**Saved machines.** `--machine NAME` stands for a machine saved with `--machines` (address, key, folder); a frontend that
starts a core passes the launcher's flags on, so nothing else changes. `--open-session NAME` asks the proxy to switch the
daemon to that session once it is the driver and the log has been read; if it cannot, the frontend gets an `error` event.
The proxy also learns which session is on screen (`hello`, `session`, `session_title`, `turn_end`) and keeps the sessions that
had a turn in the saved machines file.

**Operations on the server** (`--remote-op probe|status|start|stop|install-service|uninstall-service|mkdir`, JSON
on one line, with `--remote HOST --remote-workspace PATH` over ssh). `--session-op` and `--memory-op` given
with `--remote` run on the server too, and so do `--config-op`, `--config-info`, `--skill-op`, `--mcp-op` and
`--connection-op`: session lists, history and settings are the server's. Whatever the server's login shell prints before the JSON is dropped.

---

## 9. Universal frontend dispatch (`frontends.py`)

All non-terminal frontends share the same wiring (`FrontendChannel` →
`EventStreamUI` → `SafeExecutor(approvals=EventApprovalGate)` → `build_agent(ui=…)` →
`EventSession`), so `frontends.py` builds the session once and hands it to a
**launcher** — any `launch(session)` callable.

- Built-in: `stdio`.
- **Add a frontend = one file, no core edit.** Create `kvist_frontends/<name>.py`
  exposing `def launch(session): …`, then run `kvist --frontend <name>`. The module
  is imported **lazily** (a heavy toolkit like Qt/aiohttp loads only when selected).

A launcher receives a ready `EventSession` and drives it:

```python
def launch(session):
    session.submit(goal)                 # start the run (worker thread)
    for event in session.events():       # blocks/polls until the run ends
        data = event.to_dict()
        if data["type"] == "input_request":
            session.respond(data["request_id"], value=...)      # or approved=True/False
        else:
            render(data)
    session.close()
```

`EventSession` API: `submit(user_goal, routed_role=None)`, `submit_resume()`
(continue the active session's checkpoint), `events()` (iterator; ends when the
worker finishes and the queue drains), `respond(request_id, *, value=None,
approved=None)`, `close(timeout=5.0)`, `is_running()`.

---

## 10. Another language (Electron / JS / anything)

The JSON boundary means the "beauty" can be in any language while the Python core
runs as a **child process** — the standard "engine behind stdio-RPC" pattern (like
LSP/DAP/git). Your app never imports Python; it only speaks the JSON in §7–§8.

```javascript
const { spawn } = require("child_process");
const readline = require("readline");

const proc = spawn("kvist", ["--workspace", ws, "--frontend", "stdio"]);
proc.stdin.write("do the thing\n");                 // the goal = first stdin line
readline.createInterface({ input: proc.stdout }).on("line", (line) => {
  const ev = JSON.parse(line);
  switch (ev.type) {
    case "hello":            checkVersion(ev.protocol_version);        break;
    case "stream_chunk":     appendStreaming(ev.stream_id, ev.text);   break;  // live typing effect
    case "reasoning_start":  showThinking(ev.stream_id);               break;  // model is thinking
    case "reasoning_chunk":  updateThinking(ev.stream_id, ev.text);    break;  // grey live thoughts
    case "reasoning_commit": collapseThinking(ev.stream_id, ev.duration_seconds); break; // "Thought for Ns"
    case "status":           showStatus(ev);                           break;
    case "final":        showFinal(ev.message);             break;
    case "error":        showError(ev.message);             break;
    case "input_request":
      askUser(ev).then((answer) => {
        const reply = ev.kind === "confirm"
          ? { request_id: ev.request_id, approved: answer }
          : { request_id: ev.request_id, value: answer };
        proc.stdin.write(JSON.stringify(reply) + "\n");
      });
      break;
    // default: ignore unknown event types (forward-compat)
  }
});
```

**Packaging:** build the core into a frozen binary (`kvist.spec` / PyInstaller) and
ship it inside your app — end users then need no Python at all. Electron just spawns
the `kvist` binary.

**Browser (not Electron):** stdio does not apply; write a socket/websocket launcher
(`kvist_frontends/websocket.py`) that pumps the same `FrontendChannel` over a socket.
The core does not change — only the transport.

---

## 11. Notes, limits, and guarantees (v1)

- **Credentials.** `build_agent` resolves provider credentials up front (from
  `~/.kvist/config.json`); a headless frontend needs them **pre-configured**.
  Credential entry over events is not wired yet — configure the provider once via the
  terminal, or ship a config. If a provider/model is missing and there is no TTY, the
  core exits with a non-zero status and a message on stderr (fail-closed).
- **Approvals are fail-closed.** With no injected gate you get terminal prompts; over
  events, a closed/silent frontend denies dangerous commands. `--approval-mode deny`
  rejects every approval request without showing a prompt.
- **The agent loop is unchanged.** Frontends never call agent internals — they only
  render events and answer requests.
- **The terminal is a special default.** Its REPL adds slash-commands and config
  wizards beyond the event surface. Session lifecycle management, however, is
  fully available to headless frontends via `--session-op` and `--resume` (§8a) —
  with the same semantics as the terminal commands. Under `stdio-multi` the
  common slash-commands also run in-process (§8c).
- **One process = one run** in v1. A run executes in the workspace's active named
  session; switch sessions between runs with `--session-op switch`. For multiple
  concurrent clients, run one process per workspace or write a multiplexing
  socket transport. Session storage itself is safe under concurrent writers
  (per-path locks + atomic replace), but two agents working in one workspace at
  once is not a supported workflow.

---

## 12. Files

Core seam: `ui.py`, `approvals.py`, `terminal_banner.py`.
Event protocol: `frontend_protocol.py`, `event_stream_ui.py`, `event_session.py`,
`event_stdio.py`, `frontends.py`.
Headless sessions: `session_store.py` (behind `--session-op`), its native twin
`kernel/session-rs` and `kernel/session/native.py`, which hands requests to it;
`kernel/tests/test_session_native.py` holds the two implementations together.
ACP peer (§8d): `acp_frontend.py`, `acp_events.py`.
Tests: `kernel/tests/test_frontend_protocol.py`, `kernel/tests/test_event_stream_ui.py`,
`kernel/tests/test_event_session.py`, `kernel/tests/test_frontends.py`,
`kernel/tests/test_session_store.py`, `frontends/zed/tests/test_acp_frontend.py`,
`frontends/zed/tests/test_acp_events.py`.


## 8h. The provider list: `--config-info`

`kvist --workspace WS --config-info` prints one JSON object with every provider (`providers`, then
`custom_providers`): `id`, `label`, `auth_type`, `has_credentials`, `defaults`, `saved_models` and `options`
(the models it offers, each `{value, label, description, icon}`). For a frontend that draws logos, `icon` names the
brand as a short slug (`anthropic`, `openai`, ...; empty for a custom provider) and `model_icons` maps each
model id the provider mentions to the brand of its maker, so a gateway's `cc/claude-opus-5` shows Anthropic's
mark. The slugs come from `kernel/llm/catalog.json`; a frontend with no artwork for a slug draws a monogram.
`model_names` maps the same ids to readable names (`claude-opus-5-5` → `Claude Opus 5.5`). `hello`, `catalog`,
`list-models` and the commands that change the models carry the same map. Show the name, falling back to the id when
it is missing (an older core), and always send the id back: two ids can share one name, so a picker shows both.
The rules are in `kernel/llm/model_names.py`; names refreshed from models.dev come before them, so a name belongs
to a provider: do not carry it over to the same id elsewhere.
Before the lists come the saved choices: `saved_provider`, `saved_role` (`auto` when none) and `saved_effort`.

## 8i. Changing the saved configuration: `--config-op`

`kvist --config-op OP` runs one change or query and prints one JSON object (`ok`, and `error` when it is
false, exit code 1). The payload is a JSON object on stdin, or in `--config-payload` when it carries no secret:

| Operation | Payload | Answer |
|---|---|---|
| `get-config` | none | the object of `--config-info` |
| `set-provider` | `{provider, api_key, model?}` | saves the provider as the main one and its key (an OpenAI key is checked first); `model` is required for a provider without default models; `{provider, models, warnings, info}` |
| `list-models` | `{provider, api_key}` | the provider's live `/models` with a key not saved yet: `{provider, models, model_names, error}`, `error` null on success |
| `set-models` | `{provider, models: {fast, smart}}` | the model per role; an empty role goes back to the default; `{provider, models, info}` |
| `set-effort` | `{level}` | one of `effort_levels`; `{effort}` |
| `set-role` | `{role}` | `auto` or a role; `{role}` |
| `add-custom-provider` | `{name, base_url, api_key, models, protocol?, label?, headers?, streaming?}` | `{provider_id, info}` |
| `delete-custom-provider` | `{name}` | `{provider_id, info}` |
| `get-api-settings`, `update-api-settings` | none, `{key: value}` | the `/settings-api` knobs |
| `full-reset` | none | empties the config |

The provider, model, role, effort and API-setting tables are data, in `kernel/llm/catalog.json`: the core
loads it and the native program below builds it in.

**The native program serves these too.** `kvist-session` (section 8a) answers `--config-info` and every
operation of the table with the same JSON on the same `config.json`, under the same lock, in a few
milliseconds instead of the half second to several seconds the core takes to start; it makes the
`/models` request and the OpenAI key check itself. The core hands such a request to it before importing
anything, so `kvist --config-op …` needs no change. For `chatgpt` and `claude-agent`, the Python core handles
`set-provider` and `list-models`. The native program exits with code 3 and prints nothing.
The same applies to `claude-agent-login`, `claude-agent-logout`, `chatgpt-login`, `chatgpt-logout`,
`chatgpt-accounts`, `list-imports` and `import-sessions`. Both Claude Agent operations accept `{}`
and return `{"ok": true}` on success. Login uses local Claude Code. Logout disconnects Kvist only.

**A frontend that has the program asks it directly**, as it does for sessions: Electron, VS Code,
JetBrains and the first-run screen (`KVIST_SESSION_CMD`) do, because through a frozen core the request
still pays about 1.5 s of unpacking. The rule: run the program with the same arguments and stdin; run the
core instead when the program exits with code 3, cannot be started, or answers
`unrecognized arguments: --config-…` (a build older than these operations). Never with a remote core:
the configuration in question is the server's. `kernel/tests/test_config_native.py` runs both on the same
configs.

## 8j. Several windows and the list of sessions: the hub

By default a frontend owns its core: two windows know nothing of each other, and closing one stops its work. With
the hub, one small native program (`kvist-session --hub`, Unix only) owns the cores of all windows of this person.
It starts with the first window that needs it and leaves half a minute after the last session ended.

**Joining it.** A frontend behind the native gateway (`KVIST_CORE_CMD` is `[<kvist-session>, "--gateway", …]`) adds
`--agents` to the core's arguments, and `--open-session NAME` for an existing session; without a name it gets a new
one. It does not run `--session-op launch` or `switch` first: the hub makes or opens the session, so two windows
that start at once never share one by accident. Where the hub cannot run (Windows, a remote core, no private
runtime folder) the gateway runs the core itself and nothing else changes. `KVIST_HUB=0` turns it off in the interfaces
that use it (Codex and Space).

**What a frontend has to know then**

- **The conversation comes as an event.** `{"type": "history", "events": [...], "has_more": bool}` holds what
  `--session-op history` would give, only the events. Draw it as you draw a history; do not ask for it yourself.
- **A turn can begin in another window.** `{"type": "user", "text": str, "live": true}` is a message sent from
  another window or from the list, or the turn that was running when this window came. Show the text (when there is
  any) as the person's message and mark the turn as running. A window never gets its own message back.
- **Any window may write and answer.** A dialog of the turn is shown in every window; when one answers, the others get
  `input_closed` with `reason: "answered"`. The dialogs and the `command_result` of a command go only to the window
  that sent it; what it changed (model, effort, title…) reaches the others as another `hello`, so apply every `hello`.
- **Another session is another core.** `new`, `session` and a `resume` with nothing to resume here are answered with
  `effects.open = {"session": name or null}` (go there: start a core with that name, or without one) or
  `effects.agents = true` (show the list).
- **Closing the window does not stop the work.** The core goes on; a finished session nobody looks at gives its memory
  back after ten minutes. To stop the work send `cancel`.

**The list.** `kvist-session --agents --core-cmd <JSON> <the core's arguments>` prints one line whenever something
changes, at most about twelve a second:

```json
{"type": "agents", "more": ["/work/shop"], "agents": [
  {"workspace": "/work/shop", "session": "chat-20261225-034012", "title": "Fix the payments", "state": "working",
   "doing": {"kind": "terminal", "name": {"en": "Terminal", "ru": "Терминал"}, "target": "npm test", "purpose": "Check the tests"},
   "question": null, "model": "Claude Opus 5.6", "effort": "high", "updated_at": 1798160412.5,
   "unseen": false, "pinned": false, "windows": 2, "used": true}]}
```

| Field | Meaning |
| --- | --- |
| `state` | `needs_you` (a question is open), `working` (a turn, a background job or a helper), `ready` (has a core, does nothing), `inactive` (on the disk) |
| `title` | its title; until it has one, the first line of its first message, `""` when nothing was said |
| `doing` | what it does now: a `tool` object without `input` ([TOOL_VIEW.md](TOOL_VIEW.md)), `{"kind": "thinking"}`, `{"kind": "answer"}`, `{"kind": "skill", "target": name}` or `null` |
| `question` | the title of the open question |
| `unseen` | it finished with no window on it, and none has been opened since |
| `windows` | how many windows show it |
| `worktree` | it works in its own copy of the project (below) |
| `more` | the folders that have older sessions than the ones listed |

It takes one JSON object a line:

| Message | Effect |
| --- | --- |
| `{"op": "watch", "workspace", "session"}` | follow one session: `{"type": "watching", …}`, then every event as `{"type": "watched", "workspace", "session", "event": {…}}`. One at a time; `{"op": "unwatch"}` ends it |
| `{"op": "send", "workspace", "session", "message": {…}}` | a line for that session as its own window would send it (a goal, a dialog's answer, `cancel`). A goal opens a session that has no core |
| `{"op": "pin", "workspace", "session", "on": bool}` | keeps it on top of every list |
| `{"op": "more"}` | list older sessions too |

A request that fails is answered with `{"type": "agents_error", "message"}`. Sessions of interfaces that do not use
the hub are listed from their files, so their `state` is always `inactive`.

**A session's own model.** The core keeps the provider, the models and the effort a session works with in its document
(`model_choice`) and opens the session with them. The config stays the choice a new session starts with.

**A session in a copy of its own (`/worktree`).** The command `worktree` (`stdio-multi`, with or without the hub) gives the
session a git worktree and works there from then on; nobody but the person asks for one. `args`: none (makes it, or a
`choice` of what to do with the one there is), `on`, `diff`, `take`, `drop`. `take` shows the files in a `confirm` and
commits the changes to the person's current branch as one commit under the session's title; when a file changed in both
places nothing is changed and `message` names it. `drop` asks too unless the copy has no changes.

- `effects.worktree` is `{"path", "branch"}`, or `null` once the session works in the project again; `hello.worktree` is
  the same and absent without a copy. `workspace` stays the project's folder: show that the session is in a copy, not
  the copy's path. A successful `take` also carries `effects.commit`.
- The copy is `<repository>/.kvist/worktrees/<session>/copy`, starts from the project as it stands, uncommitted files
  included, and lacks what git ignores. Kvist's own knowledge (the session, memory, command rules, schedules) stays in the project.
- A session with a copy cannot be deleted or reset (`--session-op` too) before `take` or `drop`. An interface that
  opens its sessions in another way than `stdio-multi` refuses to run it rather than work on the project's files.
