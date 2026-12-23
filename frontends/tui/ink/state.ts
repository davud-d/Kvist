import { routeOf } from "./commands.js"
import { clipText, englishOnly } from "./format.js"
import type { CoreEvent, InputRequest, JournalEvent, ToolView } from "./protocol.js"
import type { RemoteLink } from "./remote.js"
import { inputText, toolLine } from "./toolview.js"

export type ActionResult = Omit<Extract<CoreEvent, { type: "action_result" }>, "type" | "step" | "tool">

export type Tone = "info" | "warn" | "error" | "debug"

export type Item =
  | { id: number; kind: "banner" }
  // `request` is the full text when `text` shows a paste label; the language of the turn comes from it.
  | { id: number; kind: "user"; text: string; request?: string }
  // The plan the model proposes before editing; `russian` picks the card's label, like `done`.
  | { id: number; kind: "plan"; markdown: string; russian: boolean }
  // batchIndex: the call's place in its model response (0 = the first call), so a UI can
  // show the calls of one response as a group.
  | { id: number; kind: "step"; step: number; planStep: string; tool: ToolView; batchIndex: number }
  | { id: number; kind: "tool"; step: number; planStep: string; tool: ToolView; result: ActionResult; batchIndex: number }
  | { id: number; kind: "thought"; seconds: number; text: string }
  // `calls` keeps each read-only call with its own result line, for a view that lists them one by one.
  | { id: number; kind: "explored"; counts: ExploreCounts; names: string[]; calls?: ExploredCall[] }
  | { id: number; kind: "answer"; text: string; done: boolean }
  // `skill`: said by a `skill` event, which the call that attached the skill already shows in the claude skin.
  | { id: number; kind: "note"; tone: Tone; text: string; skill?: true }
  // The closing line of a live turn: how long it ran and when it ended. `role`, `russian` and
  // `seed` (the turn's start) let a view word it; a replayed journal has no such line.
  // `paused`: the run stopped at the person's Esc (it can be resumed), not by Ctrl+C.
  | { id: number; kind: "done"; seconds: number; at: number; role: string; russian: boolean; seed: number; interrupted: boolean; paused?: boolean }
  // The words a model response carries for the person, shown once, before the calls
  // of that response.
  | { id: number; kind: "say"; text: string }
  // A line a fast model said in the agent's voice while the agent worked, shown dimmed after "· ".
  // It is not the action model's own words.
  | { id: number; kind: "aside"; text: string }
  // A background job ended. `seconds` is how long it ran; `russian` picks the card's words.
  | { id: number; kind: "job"; jobId: string; command: string[]; purpose: string; status: JobEnd; exitCode: number | null; output: string; seconds: number; russian: boolean }
  // What the model was told about background jobs before a request, shown dimmed.
  | { id: number; kind: "job_notice"; text: string; jobIds: string[]; russian: boolean }
  // What a command typed after "!" printed, right under the person's "! command" line.
  | { id: number; kind: "shell"; command: string; result: ActionResult }
  // A line Kvist put on the person's page, or took off it (`remembered`); `message` is the core's whole text.
  // `undo`: the way back is offered, was asked for (a click the core has not answered yet), or is gone.
  | { id: number; kind: "remembered"; lineId: string; message: string; undo: "offered" | "asked" | "closed" }

// A `/btw` question and what has arrived of its answer. It is drawn as a panel and is never an item of the
// feed. In the `failed` state `text` says why.
export interface Btw {
  id: string
  question: string
  text: string
  state: "answering" | "done" | "failed" | "stopped"
}

export type JobEnd = Extract<CoreEvent, { type: "job_finished" }>["status"]

// A background shell command: running until a job_finished event arrives.
export type JobView = {
  id: string
  command: string[]
  purpose: string
  status: "running" | "exited" | "timed_out" | "stopped"
  exitCode: number | null
  output: string
  startedAt: number
  endedAt: number | null
}

// A read-only call of a group: what it was about, and what the core said when it finished ("" until then).
export interface ExploredCall {
  callId: string
  step: number
  tool: ToolView
  summary: string
}

export interface ExploreCounts {
  reads: number
  searches: number
  lists: number
  git: number
}

// An action that has started and has no result yet. Static items cannot change
// once printed, so it waits here and is committed once, together with its
// result, as a single card. Several can wait at once: the read-only calls of
// one response run in parallel.
export interface Inflight {
  step: number
  callId: string
  planStep: string
  tool: ToolView
  batchIndex: number
  // When the call started, for "Running … · 25s".
  at: number
}

// A call the model has finished writing while it writes the rest of its response. It has no card yet:
// the step that follows takes it off this list. Only for a UI to say how far the response has got.
export interface Queued {
  callId: string
  tool: ToolView
}

// A read-only step that may still fail; its result arrives after it, possibly
// after the other reads of the same response have started.
interface ExploreStep {
  step: number
  callId: string
  kind: keyof ExploreCounts
  weight: number
  label: string
}

export interface Live {
  streamId: string
  answer: string
  reasoning: string
  thinking: boolean
  thinkingSince: number | null
}

export interface State {
  nextId: number
  epoch: number
  items: Item[]
  live: Live | null
  // A command typed after "!" that is still running, and the newest of its output.
  shell: { callId: string; command: string; output: string } | null
  // The aside line that is still streaming; it is committed as an item when it ends.
  aside: { id: string; text: string } | null
  // A run of read-only steps still growing. Static items cannot change once
  // printed, so the group lives here and is committed as one item when
  // anything else arrives.
  exploring: ExploreCounts | null
  // What the group above read or searched, one label per step, for a UI that lists them.
  exploringNames: string[]
  exploringCalls: ExploredCall[]
  exploreSteps: ExploreStep[]
  inflight: Inflight[]
  queued: Queued[]
  // The model response the latest step came from, and how many of its calls arrived.
  batch: { id: string; count: number } | null
  running: boolean
  // Wake-up turns the core began while a turn the person had just sent was already shown as
  // running: the core runs them first, and their turn_end must not end the person's turn.
  turnsAhead: number
  status: { text: string; step: number; planStep: string; error: boolean } | null
  pending: InputRequest | null
  // The slash command the core is running; the input stays locked meanwhile.
  command: string | null
  // The command that is a turn (`council`, `best-of`) whose turn has not ended yet. Its `command_result`
  // arrives after `turn_end`; one that arrives while this is still set is a refusal, which has no turn.
  turnCommand: string | null
  // The level `hello` announced, then the last `/effort` result.
  effort: string
  // The core's notice when end_session closed the session on screen; it takes the input's
  // place until another session is opened.
  closed: string | null
  // A core on a server that another frontend is driving: its notice takes the input's place and
  // Enter takes over. Null for a driver and for a core on this machine.
  observer: string | null
  // The link to a core on a server while it is down or coming back; null while it is up.
  remote: RemoteLink | null
  // Background jobs of the session on screen, oldest first; finished ones stay until a new session.
  jobs: JobView[]
  // `autoApproval` and `editMode`: where the person's two approval switches stand (hello, then the commands that move them).
  info: { provider: string; model: string; role: string; session: string; title?: string; routedRole?: string; kvistVersion?: string; location?: string; autoApproval?: boolean; editMode?: string }
  usage: { input: number; output: number; context: number; limit: number }
  // The `/btw` panel on screen, and every question that sent `btw` events: their `command_result` says nothing new.
  btw: Btw | null
  btwSeen: string[]
  showDebug: boolean
  startedAt: number | null
  // The person stopped the running turn; the closing line then says so.
  interrupted: boolean
  // When the model's current response began to be awaited: the turn start, then each finished
  // model call or action result. The spinner warms up the longer this stays unchanged.
  waitingSince: number | null
  // The output-token total when this turn began, so the turn's own count is `usage.output` minus this.
  turnStartOutput: number
  // The thought that just ended, for the spinner to mention for a moment.
  thought: { seconds: number; at: number } | null
  // Items up to this id were redrawn from a session's journal rather than seen live, so a UI
  // can skip the entrance effects meant for fresh work.
  settledThrough: number
  // The task's lifecycle state from the core: running, pause_requested, paused, cancelling, ...
  taskState: string
  // The agent's own screen while a skill shows one: its title, state and local viewer link.
  screen: { title: string; state: string; url: string; stream: string } | null
  // Other Kvist runs in this workspace, while a turn runs.
  neighbors: { count: number; overlap: number }
  // The view prints each item once and cannot redraw it (Ink's <Static>): what changes a shown item is said again.
  printsOnce: boolean
  // True right after a reasoning_commit, until the very next event. The step that
  // immediately follows already narrated its thinking on that stream, so it must not
  // print its own short `thought` field as a second, near-duplicate card.
  justReasoned: boolean
}

export type Action =
  | { type: "event"; event: CoreEvent; now?: number }
  // `banner`: start the redrawn feed with the welcome block, as a new session does.
  | { type: "restore"; events: JournalEvent[]; now?: number; banner?: boolean }
  | { type: "submit"; text: string; request?: string; now?: number }
  // A slash command typed by the person, shown like a request but not starting a run.
  | { type: "echo"; text: string }
  // The person asked the running turn to stop.
  | { type: "interrupt" }
  // The person pressed "undo" beside a remembered line: the request is the caller's to send.
  | { type: "undo_remembered"; lineId: string }
  | { type: "command_start"; name: string }
  | { type: "resume_start"; now?: number }
  // A command that is a turn (`council`, `best-of`; UI_API.md §8c) was sent: shown like a request,
  // and the turn runs (and can be stopped) until `turn_end`.
  | { type: "turn_command_start"; name: string; text: string; now?: number }
  | { type: "note"; tone: Tone; text: string }
  | { type: "answered" }
  // The person closed the `/btw` panel; stopping an unfinished answer is the caller's to send.
  | { type: "btw_close" }
  | { type: "core_exit"; expected: boolean; code: number | null }
  | { type: "toggle_debug" }
  | { type: "clear" }
  // What a command changed, mirrored into the state without a line in the feed (a mode switched from the keyboard).
  | { type: "effects"; effects: Record<string, unknown> }

export function initialState(effort = "", banner = false, printsOnce = false): State {
  return {
    nextId: banner ? 2 : 1,
    epoch: 0,
    items: banner ? [{ id: 1, kind: "banner" }] : [],
    live: null,
    aside: null,
    exploring: null,
    exploringNames: [],
    exploringCalls: [],
    exploreSteps: [],
    inflight: [],
    shell: null,
    queued: [],
    batch: null,
    running: false,
    turnsAhead: 0,
    status: null,
    pending: null,
    command: null,
    turnCommand: null,
    effort,
    closed: null,
    observer: null,
    remote: null,
    jobs: [],
    info: { provider: "", model: "", role: "", session: "" },
    usage: { input: 0, output: 0, context: 0, limit: 0 },
    btw: null,
    btwSeen: [],
    showDebug: false,
    startedAt: null,
    waitingSince: null,
    interrupted: false,
    turnStartOutput: 0,
    thought: null,
    settledThrough: 0,
    justReasoned: false,
    taskState: "idle",
    screen: null,
    neighbors: { count: 0, overlap: 0 },
    printsOnce,
  }
}

// The kinds of call that only look: a run of them folds into one "explored" group. A git call is not one:
// the core's view does not tell a diff from a status, and a diff's output is worth a card.
const EXPLORE_KIND: Record<string, keyof ExploreCounts> = {
  read: "reads",
  search: "searches",
  list: "lists",
}

const EXPLORE_WORDS: readonly [keyof ExploreCounts, string, string][] = [
  ["reads", "read", "reads"],
  ["searches", "search", "searches"],
  ["lists", "listing", "listings"],
  ["git", "git check", "git checks"],
]

export function exploreSummary(counts: ExploreCounts): string {
  return EXPLORE_WORDS.filter(([key]) => counts[key] > 0)
    .map(([key, one, many]) => `${counts[key]} ${counts[key] === 1 ? one : many}`)
    .join(", ")
}

function exploreWeight(kind: keyof ExploreCounts, tool: ToolView): number {
  const paths = tool.input?.paths
  return kind === "reads" && Array.isArray(paths) && paths.length ? paths.length : 1
}

function explore(state: State, kind: keyof ExploreCounts, weight: number, label: string, call: ExploredCall): State {
  const counts = state.exploring ?? { reads: 0, searches: 0, lists: 0, git: 0 }
  return { ...state, exploring: { ...counts, [kind]: counts[kind] + weight }, exploringNames: [...state.exploringNames, label], exploringCalls: [...state.exploringCalls, call] }
}

function flushExploring(state: State): State {
  if (!state.exploring) return state
  const item: Item = { id: state.nextId, kind: "explored", counts: state.exploring, names: state.exploringNames, calls: state.exploringCalls }
  return { ...state, exploring: null, exploringNames: [], exploringCalls: [], items: [...state.items, item], nextId: state.nextId + 1 }
}

// A static item cannot change once printed, so the line grows in `state.aside` and is committed whole when
// it ends. It arrives while the strong model's next call is already running: it must not settle the calls
// still in flight, and the reads gathered so far are closed first so the line lands after them.
function onAside(state: State, event: Extract<CoreEvent, { type: "aside" }>): State {
  if (!event.done) {
    const text = state.aside?.id === event.aside_id ? state.aside.text + event.text : event.text
    return { ...state, aside: { id: event.aside_id, text } }
  }
  const cleared = state.aside?.id === event.aside_id ? { ...state, aside: null } : state
  if (!event.text) return cleared
  return append(flushExploring(cleared), (id) => ({ id, kind: "aside", text: event.text }))
}

// The step line an action gets when no result ever arrives for it (blocked by
// the runtime, or the turn ended first).
function commitInflight(state: State): State {
  const items = state.inflight.map((call, index): Item => ({
    id: state.nextId + index,
    kind: "step",
    step: call.step,
    planStep: call.planStep,
    tool: call.tool,
    batchIndex: call.batchIndex,
  }))
  if (!items.length) return state
  return { ...state, inflight: [], items: [...state.items, ...items], nextId: state.nextId + items.length }
}

// The newest call still running, for a UI that shows one.
export function lastInflight(state: State): Inflight | null {
  return state.inflight.at(-1) ?? null
}

// Order matters: the read group started before the pending action did.
function settle(state: State): State {
  return commitInflight(flushExploring(state))
}

// A note (stderr chatter, a sandbox notice, an error line) can arrive while an
// action is still running; if it settled the pending step, that step would be
// printed as a bare line and its result card would be lost.
function push(state: State, item: (id: number) => Item): State {
  const settled = item(state.nextId).kind === "note" ? state : settle(state)
  return append(settled, item)
}

function append(state: State, item: (id: number) => Item): State {
  const added = item(state.nextId)
  return { ...state, items: [...state.items, added], nextId: state.nextId + 1 }
}

// The core names a command typed after "!" `shell-…` (docs/UI_API.md, "Shell mode").
export function isTypedShell(callId: string | undefined): boolean {
  return Boolean(callId?.startsWith("shell-"))
}

// A result names its call; a core older than call ids only names its step.
function answers(call: { step: number; callId: string }, event: { step: number; call_id?: string }): boolean {
  return call.callId && event.call_id ? call.callId === event.call_id : call.step === event.step
}

function withoutCount(counts: ExploreCounts, step: ExploreStep): ExploreCounts | null {
  const next = { ...counts, [step.kind]: Math.max(0, counts[step.kind] - step.weight) }
  return Object.values(next).some((n) => n > 0) ? next : null
}

// A failed read must not vanish into "Explored – 3 reads": it ends the group
// and gets its own line.
function failExploreStep(state: State, step: ExploreStep, summary: string): State {
  const remaining = state.exploring ? withoutCount(state.exploring, step) : null
  const flushed = flushExploring({ ...state, exploring: remaining })
  const text = `${step.label}: ${summary}`
  return push(flushed, (id) => ({ id, kind: "note", tone: "error", text }))
}

// A read's result line lands on its call, in the group still growing or in the one already committed.
function withReadSummary(state: State, read: ExploreStep, summary: string): State {
  const set = (calls: ExploredCall[]) => calls.map((call) => (call.callId === read.callId && call.step === read.step ? { ...call, summary } : call))
  const index = state.items.findLastIndex((item) => item.kind === "explored" && item.calls?.some((call) => call.callId === read.callId && call.step === read.step))
  const items = index < 0 ? state.items : state.items.map((item, at) => (at === index && item.kind === "explored" && item.calls ? { ...item, calls: set(item.calls) } : item))
  return { ...state, items, exploringCalls: set(state.exploringCalls) }
}

function onActionResult(state: State, event: Extract<CoreEvent, { type: "action_result" }>): State {
  const result: ActionResult = { ok: event.ok, summary: event.summary, output: event.output, exit_code: event.exit_code, path: event.path, first_line: event.first_line }
  const call = state.inflight.find((waiting) => answers(waiting, event))
  if (call) {
    // The other calls of the response may still be running: only the read group
    // before this card settles, never they.
    const done = flushExploring({ ...state, inflight: state.inflight.filter((waiting) => waiting !== call) })
    return append(done, (id) => ({ id, kind: "tool", step: call.step, planStep: call.planStep, tool: call.tool, result, batchIndex: call.batchIndex }))
  }
  const read = state.exploreSteps.find((waiting) => answers(waiting, event))
  if (!read) return state
  const pending = withReadSummary({ ...state, exploreSteps: state.exploreSteps.filter((waiting) => waiting !== read) }, read, event.summary)
  return event.ok ? pending : failExploreStep(pending, read, event.summary)
}

function withoutQueued(state: State, callId: string | undefined): State {
  if (!callId || !state.queued.some((call) => call.callId === callId)) return state
  return { ...state, queued: state.queued.filter((call) => call.callId !== callId) }
}

function ensureLive(state: State, streamId: string): Live {
  if (state.live && state.live.streamId === streamId) return state.live
  return { streamId, answer: "", reasoning: "", thinking: false, thinkingSince: null }
}

function commitLive(state: State, text: string): State {
  const next = { ...state, live: null }
  if (!text.trim()) return next
  return push(next, (id) => ({ id, kind: "answer", text, done: true }))
}

function lastAnswerText(state: State): string | null {
  const last = state.items.at(-1)
  return last?.kind === "answer" ? last.text.trim() : null
}

// The words last shown for the person, looked for past the cards of a response that is still
// running. A step carries the response's words again; showing them a second time pushes an item,
// and a push settles the calls still in flight, so their cards (and the thought lines between
// them) would be lost. Anything else on top ends the search: those words belong to an older turn.
function lastSaidText(state: State): string | null {
  for (let index = state.items.length - 1; index >= 0; index -= 1) {
    const item = state.items[index]
    if (!item) continue
    if (item.kind === "answer" || item.kind === "say") return item.text.trim() || null
    if (
      item.kind === "step" ||
      item.kind === "tool" ||
      item.kind === "explored" ||
      item.kind === "thought" ||
      item.kind === "job" ||
      item.kind === "job_notice" ||
      item.kind === "aside" ||
      item.kind === "remembered"
    ) {
      continue
    }
    return null
  }
  return null
}

// The `fromEnd`-th answer counting back from the most recent one (1 = last).
// Plain text as the model produced it: no ANSI, no UI chrome, safe to copy.
export function answerFromEnd(items: readonly Item[], fromEnd: number): string | null {
  let seen = 0
  for (let index = items.length - 1; index >= 0; index -= 1) {
    const item = items[index]
    if (!item || item.kind !== "answer") continue
    seen += 1
    if (seen === fromEnd) return item.text.trim()
  }
  return null
}

function asText(value: unknown): string {
  return typeof value === "string" ? value : ""
}

function record(value: unknown): Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : {}
}

// The verdict or the patch of a best-of decision is the `body` of its dialog, and a dialog shows a few lines of
// a body at most: the whole text goes into the feed first, and the dialog keeps the question and its options.
function withDecisionText(state: State, request: InputRequest): State {
  if (request.purpose !== "bestof_decision" || !request.body.trim()) return { ...state, pending: request }
  const isPatch = request.body.split("\n").some((line) => line.startsWith("@@ "))
  const text = isPatch ? `\`\`\`diff\n${request.body.trimEnd()}\n\`\`\`` : request.body
  const shown = push(state, (id) => ({ id, kind: "answer", text, done: true }))
  return { ...shown, pending: { ...request, body: "" } }
}

// What a finished command changed, mirrored into what the UI shows.
function applyEffects(state: State, effects: Record<string, unknown>): State {
  const info = { ...state.info }
  const role = asText(effects.role)
  if (role) {
    info.role = role
    info.routedRole = undefined
  }
  const provider = asText(effects.provider)
  if (provider) info.provider = provider
  const model = asText(record(effects.models).fast)
  if (model) info.model = asText(record(effects.model_names)[model]) || model
  const session = asText(effects.session)
  if (session) info.session = session
  const title = asText(effects.title)
  if (title) info.title = title
  if (typeof effects.auto_approval === "boolean") info.autoApproval = effects.auto_approval
  const mode = asText(effects.mode)
  if (mode === "manual" || mode === "accept_edits") info.editMode = mode
  return { ...state, info, effort: asText(effects.effort) || state.effort }
}

const REPORT_LINES = 40

function commandNotes(state: State, event: Extract<CoreEvent, { type: "command_result" }>): State {
  const effects = record(event.effects)
  // Preserve slashes and multilingual titles in workspace reports.
  if (event.name === "neighbors") {
    return push(state, id => ({ id, kind: "note", tone: "info", text: event.message }))
  }
  const raw = event.name === "changes" ? event.message : englishOnly(event.message)
  let next = raw.trim() ? push(state, (id) => ({ id, kind: "note", tone: "info", text: clipText(raw, REPORT_LINES) })) : state
  const advisory = englishOnly(asText(effects.advisory)).trim()
  if (advisory && !raw.includes(advisory)) next = push(next, (id) => ({ id, kind: "note", tone: "info", text: advisory }))
  const warnings = Array.isArray(effects.warnings) ? effects.warnings.filter((w): w is string => typeof w === "string" && w.trim() !== "") : []
  return warnings.reduce((acc, warning) => push(acc, (id) => ({ id, kind: "note", tone: "warn", text: englishOnly(warning) })), next)
}

// The core refused a command that is a turn (no question, a count out of range, a command it does not know):
// no turn ran and no `turn_end` follows, so the run shown for it ends here.
function refusedTurn(state: State): State {
  return { ...state, turnCommand: null, running: false, startedAt: null, waitingSince: null, interrupted: false, thought: null, live: null, aside: null, status: null }
}

function onCommandResult(state: State, event: Extract<CoreEvent, { type: "command_result" }>): State {
  const refused = state.turnCommand !== null && state.turnCommand === event.name
  const done = { ...(refused ? refusedTurn(state) : state), command: null, pending: null }
  // A turn command's `final` already carries everything its `message` says, and a stop the person asked for
  // is not news.
  if (routeOf(event.name) === "turn" && (event.ok || record(event.effects).stopped === true)) return done
  if (!event.ok) {
    const reason = englishOnly(event.message).trim() || `/${event.name} failed`
    return push(done, (id) => ({ id, kind: "note", tone: "error", text: reason }))
  }
  const effects = record(event.effects)
  // A cancelled dialog changed nothing, so there is nothing to report.
  if (effects.cancelled === true) return done
  const applied = applyEffects(done, effects)
  // /new and /session: what is on screen belongs to the session that was left.
  return commandNotes(effects.changed === true ? beginSession(applied) : applied, event)
}

// An empty feed under the welcome block, and a context that starts from nothing.
function beginSession(state: State): State {
  const cleared = reduce(state, { type: "clear" })
  const fresh = { ...cleared, jobs: [], usage: { ...cleared.usage, context: 0 } }
  return push({ ...fresh, btw: null }, (id) => ({ id, kind: "banner" }))
}

// The core ends every job before turn_end (or with the core itself), so one still running here
// belongs to a journal cut short or a dead core and must not stay "running" on screen.
function stopRunning(jobs: JobView[], now: number): JobView[] {
  if (!jobs.some((job) => job.status === "running")) return jobs
  return jobs.map((job) => (job.status === "running" ? { ...job, status: "stopped", endedAt: now } : job))
}

// A job's end is also a transcript card. It is appended without settling the pending calls:
// jobs end while other calls of the same response are still waiting for their results.
function onJobFinished(state: State, event: Extract<CoreEvent, { type: "job_finished" }>, now: number): State {
  const known = state.jobs.find((job) => job.id === event.job_id)
  const base: JobView = known ?? { id: event.job_id, command: [], purpose: "", status: "running", exitCode: null, output: "", startedAt: now, endedAt: null }
  const done: JobView = { ...base, status: event.status, exitCode: event.exit_code ?? null, output: event.output ?? "", endedAt: now }
  const jobs = known ? state.jobs.map((job) => (job === known ? done : job)) : [...state.jobs, done]
  const seconds = Math.max(0, (now - done.startedAt) / 1000)
  const card = (id: number): Item => ({ id, kind: "job", jobId: done.id, command: done.command, purpose: done.purpose, status: event.status, exitCode: done.exitCode, output: done.output, seconds, russian: requestIsRussian(state) })
  return append({ ...state, jobs }, card)
}

// Taking a line back rewrites the very line that told of it; where that one is already printed, a new one says it.
function onRemembered(state: State, event: Extract<CoreEvent, { type: "remembered" }>): State {
  if (!event.message) return state
  const undone = event.state === "undone"
  const at = undone ? state.items.findLastIndex((item) => item.kind === "remembered" && item.lineId === event.line_id) : -1
  const items = state.items.map((item, index): Item => {
    if (item.kind !== "remembered") return item
    if (index === at) return { ...item, message: state.printsOnce ? item.message : event.message, undo: "closed" }
    // The line this one stands for is gone from the page: there is nothing left to take back.
    return event.replaces && item.lineId === event.replaces ? { ...item, undo: "closed" } : item
  })
  if (at >= 0 && !state.printsOnce) return { ...state, items }
  const undo = !undone && event.line_id ? "offered" : "closed"
  // It arrives beside the turn, so it must not settle the calls still in flight.
  return append({ ...state, items }, (id) => ({ id, kind: "remembered", lineId: event.line_id, message: event.message, undo }))
}

// An error may be the core's answer to an undo, and it names no line: every unanswered one can be asked again.
function offerUndoAgain(state: State): State {
  if (!state.items.some((item) => item.kind === "remembered" && item.undo === "asked")) return state
  return { ...state, items: state.items.map((item): Item => (item.kind === "remembered" && item.undo === "asked" ? { ...item, undo: "offered" } : item)) }
}

// For a view where nothing can be clicked: the line says the command that takes it back.
export function rememberedLine(item: Extract<Item, { kind: "remembered" }>): string {
  return item.undo === "offered" ? `${item.message} · /memory undo` : item.message
}

function onBtw(state: State, event: Extract<CoreEvent, { type: "btw" }>): State {
  if (event.state === "started") {
    const btw: Btw = { id: event.btw_id, question: event.question, text: "", state: "answering" }
    return { ...state, btw, btwSeen: [...state.btwSeen, event.btw_id] }
  }
  // Late events of a closed panel, or of an answer a newer question replaced.
  const btw = state.btw
  if (!btw || btw.id !== event.btw_id) return state
  if (event.state === "delta") return { ...state, btw: { ...btw, text: btw.text + event.text } }
  if (event.state === "done") return { ...state, btw: { ...btw, text: event.text, state: "done" } }
  if (event.state === "failed") return { ...state, btw: { ...btw, text: englishOnly(event.text), state: "failed" } }
  return { ...state, btw: { ...btw, state: "stopped" } }
}

// The panel has said it all. A question that never got one (an empty one, no program) says why as a notice; no
// command in flight is this one, so nothing is unlocked.
function onBtwResult(state: State, event: Extract<CoreEvent, { type: "command_result" }>): State {
  if (state.btwSeen.includes(asText(record(event.effects).btw_id))) return state
  const text = englishOnly(event.message).trim()
  return text ? push(state, (id) => ({ id, kind: "note", tone: event.ok ? "info" : "error", text })) : state
}

// `justReasoned` must survive only from a reasoning_commit to the single event right
// after it (see the field's own comment); every other event type clears it, so a
// leftover `true` from an earlier, unrelated commit can never suppress a later step's
// own thought.
function onEvent(state: State, event: CoreEvent, now: number): State {
  // A remembered line comes at its own pace, also between a reasoning_commit and its step.
  if (event.type === "remembered") return onRemembered(state, event)
  // So does a side question.
  if (event.type === "btw") return onBtw(state, event)
  if (event.type === "command_result" && event.name === "btw") return onBtwResult(state, event)
  const next = applyEvent(state, event, now)
  if (event.type === "reasoning_start" || event.type === "reasoning_chunk" || event.type === "reasoning_commit" || event.type === "step") {
    return next
  }
  return next.justReasoned ? { ...next, justReasoned: false } : next
}

function applyEvent(state: State, event: CoreEvent, now: number): State {
  switch (event.type) {
    case "hello": {
      const models = event.models ?? {}
      const model = models.fast ?? models.default ?? Object.values(models)[0] ?? ""
      const info = {
        provider: event.provider ?? "",
        // The readable name: `info.model` is only ever shown, never sent back.
        model: event.model_names?.[model] ?? model,
        role: event.role ?? state.info.role,
        session: event.session ?? "",
        kvistVersion: event.kvist_version ?? state.info.kvistVersion,
        // Where a core on a server works, as `machine:/folder` (UI_API.md section 8g); a local core sends none.
        ...(event.location ? { location: event.location } : {}),
        ...(typeof event.auto_approval === "boolean" ? { autoApproval: event.auto_approval } : {}),
        ...(event.edit_mode ? { editMode: event.edit_mode } : {}),
      }
      // Any earlier routed role belonged to a core that is gone.
      const first = state.items.length === 0
      const next = { ...state, info, effort: event.effort || state.effort }
      return first ? push(next, (id) => ({ id, kind: "banner" })) : next
    }
    case "live_start":
      return { ...state, running: true }
    case "live_stop":
      return { ...state, status: null }
    case "status":
      return {
        ...state,
        status: { text: event.user_message || event.status, step: event.step, planStep: event.plan_step, error: event.is_error },
      }
    case "plan":
      return push(state, (id) => ({ id, kind: "plan", markdown: event.markdown, russian: requestIsRussian(state) }))
    case "route":
      return event.role ? { ...state, info: { ...state.info, routedRole: event.role } } : state
    case "call_begin": {
      if (!event.call_id || state.queued.some((call) => call.callId === event.call_id)) return state
      return { ...state, queued: [...state.queued, { callId: event.call_id, tool: event.tool }] }
    }
    case "step": {
      // The person's own command is no call of the model: it gets no card, only its output under their line.
      if (isTypedShell(event.call_id)) {
        const command = event.tool ? inputText(event.tool, "command") : ""
        return { ...state, shell: { callId: event.call_id ?? "", command, output: "" } }
      }
      state = withoutQueued(state, event.call_id)
      const tool = event.tool
      const kind = tool ? EXPLORE_KIND[tool.kind] : undefined
      const seconds = event.reasoning_seconds || 0
      const text = (event.thought ?? "").trim()
      const callId = event.call_id ?? ""
      const batchId = event.batch_id ?? ""
      // The calls of one response arrive one after another before their results; a new
      // response means whatever is still waiting from the last one never got a result.
      const sameBatch = batchId !== "" && state.batch?.id === batchId
      const batchIndex = sameBatch ? (state.batch?.count ?? 0) : 0
      const batch = { id: batchId, count: batchIndex + 1 }
      // A step right after a streamed reasoning_commit already narrated its thinking on
      // that stream; its own short `thought` field would only repeat it as a second,
      // near-duplicate card. A routine note on a read-only step would also end its
      // group after every read, so only real thinking time earns a break there. The
      // thinking belongs to the response, so only its first call shows it.
      const alreadyNarrated = state.justReasoned
      const shown = batchIndex === 0 && (kind ? seconds > 0 : !alreadyNarrated && (Boolean(text) || seconds > 0))
      const settled = state.inflight.length && !sameBatch ? settle(state) : state
      const withThought = shown ? push(settled, (id) => ({ id, kind: "thought", seconds, text })) : settled
      // The response's words precede the calls they introduce, reads included. Words the stream
      // already showed are not said again: the second item would settle the calls still in
      // flight and take their cards with it.
      const said = event.user_message.trim()
      const words = said && said !== lastSaidText(withThought) ? said : ""
      const next = words ? push(withThought, (id) => ({ id, kind: "say", text: words })) : withThought
      // The model's words alone: shown above, no card to draw.
      if (!tool) return { ...next, batch, justReasoned: false }
      if (kind) {
        const weight = exploreWeight(kind, tool)
        const label = toolLine(tool, requestIsRussian(state))
        const read: ExploreStep = { step: event.step, callId, kind, weight, label }
        const call: ExploredCall = { callId, step: event.step, tool, summary: "" }
        return { ...explore(next, kind, weight, label, call), exploreSteps: [...next.exploreSteps, read], batch, justReasoned: false }
      }
      // A writing call runs alone, so the read group before it is complete.
      const flushed = flushExploring(next)
      const call: Inflight = { step: event.step, callId, planStep: event.plan_step, tool, batchIndex, at: now }
      return { ...flushed, inflight: [...flushed.inflight, call], batch, justReasoned: false }
    }
    case "action_output":
      if (!state.shell || state.shell.callId !== event.call_id) return state
      return { ...state, shell: { ...state.shell, output: event.output } }
    case "action_result": {
      if (!state.shell || state.shell.callId !== event.call_id) return onActionResult(state, event)
      const result: ActionResult = { ok: event.ok, summary: event.summary, output: event.output, exit_code: event.exit_code, path: event.path, first_line: event.first_line }
      const command = state.shell.command
      return push({ ...state, shell: null }, (id) => ({ id, kind: "shell", command, result }))
    }
    case "sandbox_notice":
      return push(state, (id) => ({ id, kind: "note", tone: "info", text: event.note }))
    case "stream_start":
      return { ...state, live: ensureLive(state, event.stream_id) }
    case "stream_chunk": {
      const current = ensureLive(state, event.stream_id)
      const answer = event.append ? current.answer + event.text : event.text
      return { ...state, live: { ...current, answer } }
    }
    case "stream_commit":
      return commitLive(state, event.text)
    case "reasoning_start":
      return { ...state, live: { ...ensureLive(state, event.stream_id), thinking: true, thinkingSince: now } }
    case "reasoning_chunk": {
      const current = ensureLive(state, event.stream_id)
      const reasoning = event.append ? current.reasoning + event.text : event.text
      return { ...state, live: { ...current, thinking: true, reasoning } }
    }
    case "reasoning_commit": {
      const current = ensureLive(state, event.stream_id)
      const next = { ...state, live: { ...current, thinking: false, thinkingSince: null, reasoning: "" } }
      const text = current.reasoning.trim()
      const result = event.duration_seconds >= 1 || text
        ? push(next, (id) => ({ id, kind: "thought", seconds: event.duration_seconds, text }))
        : next
      return { ...result, justReasoned: true, thought: event.duration_seconds >= 1 ? { seconds: event.duration_seconds, at: now } : null }
    }
    case "message":
      return push(state, (id) => ({ id, kind: "answer", text: event.markdown, done: true }))
    case "final": {
      // `shown`: the core says the stream already drew this text. A core without the field is
      // guessed at: a streamed reply ends with its `final` (the words before the call come first).
      if (event.shown) return state
      const message = event.message.trim()
      if (message && lastAnswerText(state)?.endsWith(message)) return state
      return push(state, (id) => ({ id, kind: "answer", text: event.message, done: true }))
    }
    case "usage": {
      const u = state.usage
      return {
        ...state,
        usage: {
          input: u.input + (event.input_tokens || 0),
          output: u.output + (event.output_tokens || 0),
          context: event.context_tokens,
          limit: event.context_limit,
        },
      }
    }
    case "context":
      return { ...state, usage: { ...state.usage, context: event.context_tokens, limit: event.context_limit } }
    case "aside":
      return onAside(state, event)
    case "debug":
      return push(state, (id) => ({ id, kind: "note", tone: "debug", text: event.message }))
    case "error":
      return push(offerUndoAgain(state), (id) => ({ id, kind: "note", tone: "error", text: event.message }))
    case "notice":
      return push(state, (id) => ({ id, kind: "note", tone: event.level === "error" ? "error" : event.level === "warn" ? "warn" : "info", text: event.text }))
    case "input_request":
      return withDecisionText(state, event)
    case "input_closed":
      return state.pending?.request_id === event.request_id ? { ...state, pending: null } : state
    case "command_result":
      return onCommandResult(state, event)
    case "session":
      return { ...state, info: { ...state.info, session: event.session, title: event.title || undefined }, closed: event.closed === true ? (event.closed_notice ?? "") : null }
    case "session_title":
      // A title can land after the person moved to another session.
      return event.session === state.info.session ? { ...state, info: { ...state.info, title: event.title } } : state
    case "session_ended":
      return { ...state, closed: event.closed_notice }
    case "control":
      return { ...state, observer: event.role === "observer" ? event.notice : null }
    case "remote_state":
      return { ...state, remote: event.state === "connected" ? null : { state: event.state, host: event.host, reason: event.reason ?? "", retryIn: event.retry_in ?? null } }
    case "job_started": {
      const job: JobView = { id: event.job_id, command: event.command ?? [], purpose: event.purpose ?? "", status: "running", exitCode: null, output: "", startedAt: now, endedAt: null }
      return { ...state, jobs: [...state.jobs.filter((known) => known.id !== job.id), job] }
    }
    case "job_output":
      return { ...state, jobs: state.jobs.map((job) => (job.id === event.job_id ? { ...job, output: event.output } : job)) }
    case "job_finished":
      return onJobFinished(state, event, now)
    case "job_notice":
      return append(state, (id) => ({ id, kind: "job_notice", text: event.text, jobIds: event.job_ids ?? [], russian: requestIsRussian(state) }))
    case "neighbors":
      return { ...state, neighbors: { count: event.count, overlap: event.overlap } }
    case "neighbor_note":
      return push(state, (id) => ({ id, kind: "note", tone: "info", text: neighborNote(event, requestIsRussian(state)) }))
    case "task_state":
      return { ...state, taskState: event.state }
    case "screen":
      return { ...state, screen: event.state === "closed" || !event.url ? null : { title: event.title, state: event.state, url: event.url, stream: event.stream_url } }
    case "skill":
      return push(state, (id) => ({ id, kind: "note", tone: "info", text: skillNote(event, requestIsRussian(state)), skill: true }))
    case "helper":
      return event.event === "update_applied" ? state : push(state, (id) => ({ id, kind: "note", tone: event.event === "failed" ? "warn" : "info", text: helperNote(event, requestIsRussian(state)) }))
    case "artifact":
      return push(state, (id) => ({ id, kind: "note", tone: "info", text: `${event.caption || event.name}: ${event.path}` }))
    case "wake":
      if (state.running) return { ...state, turnsAhead: state.turnsAhead + 1 }
      return { ...state, running: true, startedAt: now, waitingSince: now, turnStartOutput: state.usage.output, thought: null, info: { ...state.info, routedRole: undefined } }
    case "turn_end":
      // `command` is cleared too: `resume` is dispatched as a command but ends
      // as a turn, and a core that answers any command this way must not leave
      // the input box disabled forever.
      // Jobs keep their state: a stopped one already reported job_finished, and one still
      // running was left running by an answered turn and reports its end later.
      return { ...settle(state), exploreSteps: [], queued: [], batch: null, running: false, live: null, aside: null, status: null, pending: null, startedAt: null, waitingSince: null, interrupted: false, thought: null, command: null, turnCommand: null, screen: state.taskState === "paused" ? state.screen : null, neighbors: { count: 0, overlap: 0 } }
    default:
      return state
  }
}

function skillNote(event: Extract<CoreEvent, { type: "skill" }>, russian: boolean): string {
  if (russian) return `Скилл «${event.name}» ${event.version} ${event.state === "attached" ? "подключён" : "отключён"}`
  return `Skill "${event.name}" ${event.version} ${event.state}`
}

function neighborNote(event: Extract<CoreEvent, { type: "neighbor_note" }>, russian: boolean): string {
  const late = event.late ? (russian ? " (пришла, когда задача уже закончилась)" : " (came after the task had ended)") : ""
  return russian ? `Записка от соседней сессии «${event.title}»${late}: ${event.text}` : `Note from the neighboring session "${event.title}"${late}: ${event.text}`
}

// For the line that shows a running turn; empty when nobody else works here.
export function neighborsLabel({ count, overlap }: State["neighbors"], russian: boolean): string {
  if (count === 0) return ""
  if (russian) return `рядом: ${count}${overlap ? `, в тех же файлах: ${overlap}` : ""}`
  return `${count} nearby${overlap ? `, ${overlap} in the same files` : ""}`
}

function helperNote(event: Extract<CoreEvent, { type: "helper" }>, russian: boolean): string {
  const by = event.stopped_by === "person" ? (russian ? " вами" : " by you") : ""
  const words: Record<string, [string, string]> = {
    started: ["запущена", "started"], done: ["закончила", "finished"], failed: ["завершилась ошибкой", "failed"],
    stopped: ["остановлена", "stopped"], paused: ["на паузе", "paused"],
  }
  const [ru, en] = words[event.event] ?? [event.event, event.event]
  const head = russian ? `Помощница ${event.agent_id} ${ru}${by}` : `Helper ${event.agent_id} ${en}${by}`
  const detail = event.summary || (event.event === "started" ? event.task : "")
  return detail ? `${head}: ${detail}` : head
}

function noticeText(event: Extract<JournalEvent, { type: "journal_notice" }>): string {
  if (event.omitted_turns) return `${event.omitted_turns} older turns are not shown.`
  if (event.omitted_events) return `${event.omitted_events} events of this turn are not shown.`
  // A notice with no count is the caller saying the journal it was given starts mid-way.
  return "Earlier events are not shown."
}

// A session redrawn from its journal, through the reducer live events use. Token counts are
// skipped: they describe the conversation now running, not the one being shown.
function restore(state: State, events: JournalEvent[], now: number, banner: boolean): State {
  let next = banner ? beginSession(state) : { ...reduce(state, { type: "clear" }), jobs: [] }
  for (const event of events) {
    if (event.type === "usage") continue
    if (event.type === "user") {
      // A resumed turn has no request text of its own.
      if (event.text) next = reduce(next, { type: "submit", text: event.text, now })
      continue
    }
    if (event.type === "journal_notice") {
      next = push(next, (id) => ({ id, kind: "note", tone: "info", text: noticeText(event) }))
      continue
    }
    next = onEvent(next, event, now)
  }
  // A journal cut off by a crash has no closing turn_end, and no job of a journal is still running.
  const settled = onEvent(next, { type: "turn_end" }, now)
  return { ...settled, jobs: stopRunning(settled.jobs, now), info:{ ...settled.info, routedRole: undefined }, settledThrough: settled.nextId - 1 }
}

const CYRILLIC = /\p{Script=Cyrillic}/u

// The request on screen decides the language of cards that have no text of their own.
export function requestIsRussian(state: State): boolean {
  const request = state.items.findLast((item) => item.kind === "user")
  return request?.kind === "user" && isRussian(request.request ?? request.text)
}

export function isRussian(text: string): boolean {
  return CYRILLIC.test(text)
}

// A turn that ran live ends with its closing line; `before` still knows when it began.
function closeTurn(before: State, after: State, at: number): State {
  if (before.startedAt === null) return after
  return push(after, (id) => ({
    id,
    kind: "done",
    seconds: Math.max(0, (at - before.startedAt!) / 1000),
    at,
    role: before.info.routedRole ?? before.info.role,
    russian: requestIsRussian(before),
    seed: before.startedAt!,
    interrupted: before.interrupted,
    paused: before.taskState === "paused" || before.taskState === "pause_requested",
  }))
}

export function reduce(state: State, action: Action): State {
  switch (action.type) {
    case "event": {
      const at = action.now ?? Date.now()
      if (action.event.type === "turn_end" && state.turnsAhead > 0) return { ...settle(state), turnsAhead: state.turnsAhead - 1 }
      const next = onEvent(state, action.event, at)
      if (action.event.type === "turn_end") return closeTurn(state, next, at)
      // A helper's or a side call says nothing about the answer this turn is waiting for.
      const own = action.event.type === "usage" && !action.event.agent_id && !action.event.side
      const answered = own || action.event.type === "action_result"
      return answered ? { ...next, waitingSince: at } : next
    }
    case "restore":
      return restore(state, action.events, action.now ?? Date.now(), action.banner ?? false)
    case "submit":
      return push(
        { ...state, running: true, startedAt: action.now ?? Date.now(), waitingSince: action.now ?? Date.now(), turnStartOutput: state.usage.output, thought: null, info: { ...state.info, routedRole: undefined } },
        (id) => ({ id, kind: "user", text: action.text, request: action.request }),
      )
    case "interrupt":
      return { ...state, interrupted: true }
    case "undo_remembered":
      return { ...state, items: state.items.map((item): Item => (item.kind === "remembered" && item.lineId === action.lineId && item.undo === "offered" ? { ...item, undo: "asked" } : item)) }
    case "echo":
      return push(state, (id) => ({ id, kind: "user", text: action.text }))
    case "command_start":
      return { ...state, command: action.name }
    case "turn_command_start":
      return { ...reduce(state, { type: "submit", text: action.text, request: action.text, now: action.now }), turnCommand: action.name }
    case "resume_start":
      return { ...state, running: true, startedAt: action.now ?? Date.now(), waitingSince: action.now ?? Date.now(), turnStartOutput: state.usage.output, thought: null }
    case "note":
      return push(state, (id) => ({ id, kind: "note", tone: action.tone, text: action.text }))
    case "answered":
      return { ...state, pending: null }
    case "core_exit": {
      const next = { ...settle(state), jobs: stopRunning(state.jobs, Date.now()), exploreSteps: [], batch: null, running: false, live: null, shell: null, aside: null, status: null, pending: null, command: null, turnCommand: null, btw: null }
      if (action.expected) return next
      return push(next, (id) => ({ id, kind: "note", tone: "error", text: `The Kvist core stopped unexpectedly (exit code ${action.code ?? "?"}).` }))
    }
    case "btw_close":
      return { ...state, btw: null }
    case "effects":
      return applyEffects(state, action.effects)
    case "toggle_debug":
      return { ...state, showDebug: !state.showDebug }
    case "clear":
      // Jobs are kept: /clear empties the screen, and a running job is still running.
      return { ...state, items: [], exploring: null, exploringNames: [], exploreSteps: [], inflight: [], shell: null, queued: [], batch: null, justReasoned: false, epoch: state.epoch + 1, exploringCalls: [] }
  }
}
