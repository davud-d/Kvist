// Event shapes from UI_API.md §7. Only the fields the UI reads are typed;
// unknown event types are ignored by the reducer (forward compatibility).

export const PROTOCOL_VERSION = 1

export interface InputOption {
  value: string
  label: string
  description?: string
  // One letter that takes this option at once.
  key?: string
}

// What an approval is about; older cores omit it (UI_API.md §7, input_request).
export interface ApprovalSubject {
  kind: string
  command?: string
  reason?: string
  path?: string
  diff?: string
}

// How a background job ended; a running job has no status event.
export type JobStatus = "exited" | "timed_out" | "stopped"

export type InputKind = "choice" | "text" | "secret" | "confirm"

export interface InputRequest {
  request_id: string
  kind: InputKind
  title: string
  body: string
  options: InputOption[] | null
  current_value: string
  help_text: string
  subject?: ApprovalSubject | null
  remember_pattern?: string | null
  // Auto mode: unanswered after this many seconds counts as "no" (the core then sends input_closed).
  timeout_seconds?: number | null
  // What the answer decides (`bestof_decision`: the person's choice of a best-of result) and the run it
  // belongs to. A view that does not know the purpose shows the dialog as the ordinary choice it is.
  purpose?: string
  run_id?: string
}

// What a call is, in words a person reads (docs/TOOL_VIEW.md). A frontend draws a call from this alone.
export interface Words {
  en: string
  ru: string
}

export interface ToolView {
  kind: string
  name: Words
  // What the call touches (a path, a command, a query, a URL); language-neutral, may be "".
  target: string
  // Kind `skill` only: the skill's own name.
  skill?: Words
  // Kind `terminal` only: why the command runs, in the conversation's language.
  purpose?: string
  input?: Record<string, unknown>
}

export type CoreEvent =
  | { type: "manifest"; mentions?: string[]; slash_commands: { name: string }[]; plugin_commands?: { name: string; description: string }[]; plugin_problems?: string[] }
  | { type: "hello"; protocol_version: number; provider?: string; models?: Record<string, string>; model_names?: Record<string, string>; role?: string; approval_mode?: string; session?: string; has_checkpoint?: boolean; effort?: string; kvist_version?: string; workspace?: string; location?: string; auto_approval?: boolean; edit_mode?: string; state_pending?: boolean }
  | { type: "live_start" }
  | { type: "live_stop" }
  | { type: "status"; user_message: string; status: string; step: number; progress: number; plan_step: string; is_error: boolean }
  // call_id / batch_id are additive (v2 response contract): the calls of one model response
  // share a batch_id, and a call's result carries its call_id. An older core sends neither.
  // `thought` is always "" from a v2 core; `user_message` carries the response's text on the
  // first step of its batch only.
  // A step without `tool` is the model's words only: no card.
  | { type: "step"; step: number; plan_step: string; thought: string; user_message: string; tool?: ToolView; reasoning_seconds: number; call_id?: string; batch_id?: string }
  | { type: "action_result"; step: number; tool: Pick<ToolView, "kind" | "name">; ok: boolean; summary: string; output: string; exit_code: number | null; path: string | null; first_line: number | null; call_id?: string; batch_id?: string }
  // A call the model finished writing while it writes the next; the step with the same call_id follows later.
  | { type: "call_begin"; call_id: string; tool: ToolView }
  | { type: "action_output"; step: number; output: string; call_id?: string }
  | { type: "plan"; markdown: string }
  | { type: "route"; role: string; source?: string }
  | { type: "sandbox_notice"; note: string }
  | { type: "stream_start"; stream_id: string }
  | { type: "stream_chunk"; stream_id: string; text: string; append?: boolean }
  | { type: "stream_commit"; stream_id: string; text: string }
  | { type: "reasoning_start"; stream_id: string }
  | { type: "reasoning_chunk"; stream_id: string; text: string; append?: boolean }
  | { type: "reasoning_commit"; stream_id: string; duration_seconds: number }
  | { type: "message"; markdown: string }
  // `closed`: end_session's closing words or a closed session's reply, shown as an ordinary message.
  | { type: "final"; message: string; user_messages: string[]; outcome?: "done" | "incomplete"; closed?: boolean ; paused?: boolean; shown?: boolean }
  // The task's lifecycle; "pause_requested" until the loop reaches a safe point, then "paused".
  | { type: "task_state"; state: string; reason?: string }
  // The agent's own virtual screen: local viewer links (127.0.0.1, with a token); empty once closed.
  | { type: "screen"; screen_id: string; skill: string; title: string; state: string; url: string; stream_url: string; frame_url: string }
  | { type: "skill"; skill: string; version: string; name: string; state: string }
  | { type: "helper"; agent_id: string; event: string; state: string; session: string; task: string; summary: string; stopped_by?: string }
  | { type: "artifact"; name: string; mime: string; path: string; caption: string; skill: string; preview?: string }
  // `agent_id` marks a helper's call: spend of the conversation, with the main agent's context and no model.
  // `side` marks any call that is not the conversation itself (classifier, title, a helper): spend only.
  | { type: "usage"; input_tokens: number; output_tokens: number; context_tokens: number; context_limit: number; model: string; model_name?: string; kind: string; step: number; agent_id?: string; side?: boolean }
  | { type: "context"; context_tokens: number; context_limit: number; prompt: number; generated: number; pending: number }
  // A line a fast model says in the agent's own voice while the agent works (never the action model's
  // words: `from_model` is always false). While `done` is false `text` is the next piece to append to the
  // line `aside_id` names; when it is true `text` is the whole line. Live-only: a journal never holds it.
  | { type: "aside"; aside_id: string; text: string; done: boolean; from_model: false }
  // The answer to a `/btw` question, beside the work and never part of the conversation. `delta`: `text` is the
  // next piece; `done`: the whole answer; `failed`: why. Live-only: a journal never holds it.
  | { type: "btw"; btw_id: string; question: string; state: "started" | "delta" | "done" | "failed" | "stopped"; text: string }
  | { type: "debug"; message: string }
  | { type: "error"; message: string }
  | ({ type: "input_request" } & InputRequest)
  // The core stopped waiting for this request (its deadline passed); drop the dialog.
  | { type: "input_closed"; request_id: string; reason: string }
  | { type: "command_result"; name: string; ok: boolean; message: string; effects?: Record<string, unknown> }
  | { type: "turn_end" }
  // Best-of and council (UI_API.md §7): the screens of Glass and Pixel draw them; this interface has no view for
  // them and ignores them. What a run or a council produced reaches the person as `final` and, for a best-of
  // run, as the `input_request` with `purpose: "bestof_decision"`.
  | { type: "bestof_started" | "bestof_status" | "executor_activity" | "bestof_eliminated" | "bestof_verdict" | "bestof_diff" | "bestof_finished" | "council_started" | "council_card" | "council_objection" | "council_verdict" }
  // `--wake` only: the core starts a turn nobody typed, because helpers or jobs an answered turn
  // left running have ended. Its events and turn_end follow like any turn's.
  | { type: "wake" }
  // Additive, out-of-band: a session's title became known in the background,
  // well after that turn's own turn_end, and possibly for a session the user
  // has since switched away from (UI_API.md §7).
  | { type: "session_title"; session: string; title: string }
  // The session a resume continues in or a session/new command switched to; `closed` and
  // `closed_notice` only for a session end_session closed (UI_API.md, "Closed sessions").
  | { type: "session"; session: string; has_checkpoint: boolean; closed?: boolean; closed_notice?: string; title?: string }
  // Background shell jobs (run_shell with `background: true`). job_started, job_finished and
  // job_notice are recorded in the journal; job_output is a live-only snapshot of the job's tail
  // (replace, never append). A job stopped with its turn gets job_finished before turn_end; one an
  // answered turn left running (`--wake`) reports it later, between turns.
  | { type: "job_started"; job_id: string; command: string[]; purpose: string; call_id: string }
  | { type: "job_output"; job_id: string; output: string }
  | { type: "job_finished"; job_id: string; status: JobStatus; exit_code: number | null; output: string }
  // What the runtime told the model about jobs before its next request.
  | { type: "job_notice"; text: string; job_ids: string[] }
  // Other Kvist runs in this workspace, sent during a turn when the number changes; 0 at its end.
  // `overlap` of them recently changed a file this run changed too.
  | { type: "neighbors"; count: number; overlap: number }
  // A short note another session's model left for this run: untrusted plain text. `late`: the run had already ended.
  | { type: "neighbor_note"; title: string; run: string; text: string; late: boolean }
  // A line Kvist put on the person's page "how this person works" (`kept`, or `changed` for one that `replaces` an
  // earlier line) or took off it (`undone`). `message` is the whole line to show, in the person's language; it may
  // come after the turn ended. Untrusted plain text.
  | { type: "remembered"; line_id: string; state: "kept" | "changed" | "undone"; text: string; quote: string; everywhere: boolean; message: string; replaces?: string }
  // end_session closed the active session for good; `closed_notice` goes in place of the input.
  | { type: "session_ended"; session_id: string; warned_msg_id: number | null; closed_msg_id: number; reason: string; closed_notice: string }
  // A short word for the person that is not part of the conversation: shown where notifications go, never as something the agent said.
  | { type: "notice"; text: string; level?: "info" | "warn" | "error" }
  // A core on a server (UI_API.md section 8g): who may write. An observer only watches; `notice` goes
  // in place of the input and Enter sends `takeover`.
  | { type: "control"; role: "driver" | "observer"; notice: string; holder_idle_seconds?: number }
  // The link to that server, from the local proxy; `reason` is already in the person's language.
  | { type: "remote_state"; state: RemoteLinkState; host: string; reason?: string; attempt?: number; retry_in?: number }

export type RemoteLinkState = "connecting" | "connected" | "reconnecting" | "gave_up"

// What `--session-op history` returns per event: the events the stream carried, plus two the journal adds
// (UI_API.md, "Restoring a session's feed").
export type JournalEvent =
  | CoreEvent
  | { type: "user"; text: string; resumed?: boolean; woken?: boolean }
  | { type: "journal_notice"; omitted_events?: number; omitted_turns?: number }

export type Reply =
  | { request_id: string; approved: boolean; remember?: true }
  | { request_id: string; value: string | null }
