// What the core says (docs/UI_API.md §7) folded into one agent's state. Pure
// data in, data out: no DOM, so the same function redraws a live turn and a
// journal replayed from `--session-op history`.
//
// The agent is mutated in place. `agent.rev` rises on every change and each
// feed item has its own `rev`, so a view redraws only what moved.

import { foundFiles } from "./file-kinds.js";
import { FINISHED } from "./cloud.js";
import { lang } from "./i18n.js";
import { inToolWords } from "./tool-words.js";
import { parseImageGoal } from "./views/attachments.js";

const MAX_ACTIVITY = 30;

// Commands the cloud's runner sends to keep a task in its conversation (runner/kvist_runner/task.py).
const RUNNER_COMMANDS = new Set(["new", "session", "resume", "scheduled-run"]);

export function createAgent(id, workspace, session = "") {
  return {
    id,
    workspace,
    session,
    title: "",
    // asleep: no core yet (restored tab) · starting · idle · running · paused · gone
    state: "starting",
    taskState: "",
    role: "",
    routedRole: "",
    provider: "",
    models: {},
    effort: "",
    verbose: false,
    manifest: null,
    items: [],
    nextItem: 1,
    streams: new Map(),
    calls: new Map(),
    status: { text: "", step: 0 },
    // The turn's own clock, for the spinner line: when it began, when the model last showed life, output so far.
    turn: { startedAt: 0, waitingSince: 0, outputAtStart: 0 },
    dialogs: [],
    helpers: new Map(),
    jobs: new Map(),
    screen: null,
    // Every screen the agent has open (browser, desktop), by screen_id; `screen` is the latest of them.
    screens: new Map(),
    screenDismissed: false,
    // The page of a finished food order: {address, closed}. It stays a moment after Kvist closes it, for "The order is placed".
    order: null,
    orderDismissed: false,
    // The cloud task behind this agent ({id, goal, status, reason, used_seconds}); null while it is a draft.
    cloud: null,
    // The id in the session's address (/workspace/s/<publicId>), known once the cloud has told about the task.
    publicId: "",
    context: { tokens: 0, limit: 0 },
    spend: { input: 0, output: 0 },
    changed: new Map(),
    // The files this turn made, by path, with the calls that wrote them; shown as cards when the turn ends.
    made: new Map(),
    // The paths the last finished turn made: showMade empties `made`, and the "Done" line still names them.
    lastMade: [],
    closed: null,
    // A core on a server that another frontend drives: its notice stands where the composer was and
    // Enter takes over. Null for a driver and for a core on this machine.
    observer: null,
    // The link to that server while it is down or coming back: {text} or null.
    remote: null,
    attention: false,
    needsHistory: false,
    command: null,
    rev: 0,
  };
}

function push(agent, item) {
  item.id = agent.nextItem++;
  item.rev = 1;
  agent.items.push(item);
  agent.rev++;
  return item;
}

function touch(agent, item) {
  item.rev++;
  agent.rev++;
}

// The model's words belong above the card they introduce, which a stream may have opened already.
function placeBefore(agent, item, anchor) {
  agent.items.splice(agent.items.indexOf(item), 1);
  agent.items.splice(agent.items.indexOf(anchor), 0, item);
}

export function addNote(agent, text, tone = "muted") {
  return push(agent, { kind: "note", text, tone });
}

export function beginTurn(agent) {
  const now = Date.now();
  agent.turn = { startedAt: now, waitingSince: now, outputAtStart: agent.spend.output };
  agent.state = "running";
  agent.status = { text: "", step: 0 };
  agent.rev++;
}

export function clearFeed(agent) {
  agent.items = [];
  agent.streams.clear();
  agent.calls.clear();
  agent.changed.clear();
  agent.made.clear();
  agent.lastMade = [];
  agent.rev++;
}

function reply(agent, streamId) {
  const key = `r:${streamId}`;
  let item = agent.streams.get(key);
  if (!item) {
    item = push(agent, { kind: "reply", text: "", live: true });
    agent.streams.set(key, item);
  }
  return item;
}

function thought(agent, streamId) {
  const key = `t:${streamId}`;
  let item = agent.streams.get(key);
  if (!item) {
    item = push(agent, { kind: "thought", text: "", seconds: 0, live: true });
    agent.streams.set(key, item);
  }
  return item;
}

function settleStreams(agent) {
  for (const item of agent.streams.values()) {
    item.live = false;
    touch(agent, item);
  }
  agent.streams.clear();
}

function callFor(agent, ev) {
  if (ev.call_id && agent.calls.has(ev.call_id)) return agent.calls.get(ev.call_id);
  return [...agent.calls.values()].reverse().find((call) => call.step === ev.step && call.phase === "run");
}

// The core appends a line ("Kvist closed the task's processes: ...") to an answer that was already streamed
// as a reply, so the final text is that reply plus a tail. Returns what of the final text is not on screen
// yet: "" when it is all there, the tail when only a tail is new, null when the answer was never shown.
// One italic line: the closing words the core appends. A longer tail is a different answer, not a footer.
const CLOSING_LINE = /^_[^\n]+_$/;

function unshownTail(agent, message) {
  const last = agent.items.findLast((item) => item.kind !== "note");
  if (!last || last.kind !== "reply" || last.aside) return null;
  const shown = String(last.text).trim();
  const full = String(message ?? "").trim();
  if (!shown || !full) return null;
  if (shown.endsWith(full)) return "";
  if (!full.startsWith(shown)) return null;
  const tail = full.slice(shown.length).trim();
  return CLOSING_LINE.test(tail) ? tail : null;
}

// A tail is a status line, not a second answer: it is written as a note, without its markdown emphasis.
const asNote = (tail) => tail.replace(/^_+|_+$/g, "");

// The answer itself is the last action of a response; the core sends no result for it, so it is no card.
// What Kvist asked the person and what they said is part of the conversation, not of the work.
const kindOf = (action) => (action === "ask_user" ? "question" : "call");

const TERMINAL_ACTIONS = new Set(["final_answer", "report_to_user", "refuse"]);

const WRITES = new Set(["write_file", "append_file", "replace_in_file"]);

const lineCount = (text) => (text ? text.split("\n").length - (text.endsWith("\n") ? 1 : 0) : 0);

// call_stream carries the new words of a call's text while the model is still writing it; `line` is the line
// they begin on, so a piece that does not follow on is dropped. Every piece of the first line says line 0, so
// line 0 starts the field over (a retried request) only once the text has gone past the first line.
function feedStream(call, ev) {
  const current = call.stream[ev.field] ?? "";
  const have = ev.line === 0 && current.includes("\n") ? "" : current;
  if (ev.line !== have.split("\n").length - 1) return;
  call.stream[ev.field] = have + ev.text;
  const replacing = call.actionType === "replace_in_file";
  call.added = lineCount(call.stream[replacing ? "new_text" : "content"]);
  call.removed = replacing ? lineCount(call.stream.old_text) : 0;
}

function noteWrite(agent, call) {
  if (!call.path) return;
  const was = agent.changed.get(call.path) ?? { added: 0, removed: 0, writes: 0 };
  agent.changed.set(call.path, {
    added: was.added + (call.added ?? 0),
    removed: was.removed + (call.removed ?? 0),
    writes: was.writes + 1,
  });
}

// A file counts as made by the turn when the core says it did not exist before the turn touched it
// (`file_delta.created`); a later write that leaves no change (the file deleted again) takes it back.
function noteMade(agent, call, delta) {
  if (!call.path) return;
  if (call.actionType === "delete_file") {
    agent.made.delete(call.path);
    return;
  }
  if (!delta) return;
  const made = agent.made.get(call.path);
  if (!delta.created || !delta.changed) {
    agent.made.delete(call.path);
    return;
  }
  if (made) made.calls.push(call);
  else agent.made.set(call.path, { path: call.path, calls: [call] });
}

function showMade(agent) {
  if (agent.made.size) push(agent, { kind: "files", files: [...agent.made.values()] });
  agent.lastMade = [...agent.made.keys()];
  agent.made = new Map();
}

function applyEffects(agent, name, effects = {}) {
  if (effects.role) agent.role = effects.role;
  if (effects.effort !== undefined) agent.effort = effects.effort;
  if (effects.verbose !== undefined) agent.verbose = effects.verbose;
  if (effects.provider) agent.provider = effects.provider;
  if (effects.models) agent.models = effects.models;
  if (typeof effects.session === "string") {
    const switched = effects.changed === true || effects.session !== agent.session;
    agent.session = effects.session;
    if (switched && effects.changed) {
      clearFeed(agent);
      agent.closed = null;
      agent.title = "";
      agent.helpers.clear();
      agent.jobs.clear();
      agent.screen = null;
      agent.screens.clear();
      agent.needsHistory = true;
    }
  }
  if (effects.title) agent.title = effects.title;
}

// The final report closes the turn: everything before it folds into "Worked for ..." (feed.js).
function markReport(agent, ev, replay) {
  const report = agent.items.findLast((item) => (item.kind === "reply" || item.kind === "final") && !item.aside);
  if (!report || ev.paused) return;
  const at = ev.at ?? (replay ? null : Date.now() / 1000);
  report.report = true;
  // Only a turn that ends before the person's eyes is animated; one read from the history is simply folded.
  report.fresh = !replay;
  report.worked = at && agent.askedAt ? at - agent.askedAt : null;
  touch(agent, report);
}

/**
 * The person's message, in its place the moment it is sent. The server's own copy of it, when it comes, is this item
 * (the history may have masked a secret in it); one that could not be sent is taken back.
 */
export function addPending(agent, text, images = []) {
  return push(agent, { kind: "user", text, images, pending: true });
}

export function dropPending(agent, item) {
  const at = agent.items.indexOf(item);
  if (at < 0) return;
  agent.items.splice(at, 1);
  agent.rev++;
}

function arrived(agent, goal) {
  const pending = agent.items.filter((item) => item.pending);
  const mine = pending.find((item) => item.text.trim() === goal.text.trim()) ?? pending[0];
  if (!mine) return false;
  mine.pending = false;
  if (mine.text.trim() !== goal.text.trim()) {
    mine.text = goal.text;
    touch(agent, mine);
  }
  return true;
}

/** Folds one core event into the agent. `replay` marks journal events. */
/** A window that was on its way (live-screen.js, comingWindow) and is not going to open: signed in already, or stopped. */
function dropComing(agent) {
  for (const [id, view] of agent.screens) if (view.purpose && !view.frame_url) agent.screens.delete(id);
}

export function reduce(agent, sent, { replay = false } = {}) {
  const ev = inToolWords(sent, lang.current);
  agent.rev++;
  switch (ev.type) {
    case "hello":
      agent.provider = ev.provider ?? agent.provider;
      if (ev.models && Object.keys(ev.models).length) agent.models = ev.models;
      agent.role = ev.role ?? agent.role;
      agent.effort = ev.effort ?? agent.effort;
      agent.session = ev.session ?? agent.session;
      agent.state = "idle";
      return;
    case "core_info":
      agent.provider = ev.provider || agent.provider;
      if (ev.models && Object.values(ev.models).some(Boolean)) agent.models = ev.models;
      if (ev.role && ev.role !== "auto") agent.role = ev.role;
      return;
    case "manifest":
      agent.manifest = ev;
      return;
    case "session":
      agent.session = ev.session ?? agent.session;
      if (ev.title) agent.title = ev.title;
      agent.closed = ev.closed ? (ev.closed_notice ?? "") : null;
      return;
    case "session_title":
      if (!ev.session || ev.session === agent.session) agent.title = ev.title;
      return;
    case "session_ended":
      agent.closed = ev.closed_notice ?? "";
      return;
    case "control":
      agent.observer = ev.role === "observer" ? (ev.notice ?? "") : null;
      return;
    case "remote_state": {
      // What is open beside the chat stays: the person may be typing a code there. What closed meanwhile is told later (bridge.js).
      const words = [ev.reason || ev.host];
      if (ev.state === "reconnecting" && typeof ev.retry_in === "number") words.push(`${Math.round(ev.retry_in)} s`);
      agent.remote = ev.state === "connected" ? null : { state: ev.state, text: words.join(" · ") };
      return;
    }
    case "route":
      agent.routedRole = ev.role;
      return;
    case "errand_run":
      // Nobody wrote: the schedule began this turn, and this line stands where the person's words would.
      agent.askedAt = ev.at ?? (replay ? null : Date.now() / 1000);
      push(agent, { kind: "errand", due_at: ev.due_at });
      return;
    case "remembered": {
      const about = agent.items.findLast((item) => item.kind === "remembered" && item.line_id === ev.line_id);
      if (about) {
        Object.assign(about, { text: ev.message, state: ev.state });
        touch(agent, about);
      } else push(agent, { kind: "remembered", text: ev.message, line_id: ev.line_id, state: ev.state });
      return;
    }
    case "user":
      // A woken turn has a "user" event with no words; its time counts all the same.
      agent.askedAt = ev.at ?? (replay ? null : Date.now() / 1000);
      if (ev.text) {
        const goal = parseImageGoal(ev.text);
        if (!arrived(agent, goal)) push(agent, { kind: "user", text: goal.text, images: goal.images });
      }
      return;
    case "live_start":
      if (!replay) agent.state = "running";
      return;
    case "wake":
      agent.state = "running";
      return;
    case "status":
      if (!replay && !agent.turn.startedAt) agent.turn = { startedAt: Date.now(), waitingSince: Date.now(), outputAtStart: agent.spend.output };
      agent.status = { text: ev.user_message ?? "", step: ev.step ?? 0 };
      if (!replay && agent.state !== "paused") agent.state = "running";
      return;
    case "task_state":
      agent.taskState = ev.state;
      // The core closes a dialog itself only on a timeout or a cancel; an answered one just stops being asked. Any state
      // but "awaiting_input" means nobody is waiting for an answer, so a dialog still open is a leftover of the history.
      if (ev.state !== "awaiting_input") agent.dialogs = [];
      return;
    case "step": {
      settleStreams(agent);
      const known = agent.calls.get(ev.call_id || `step-${ev.step}`);
      // Only a card that call_begin or call_stream opened and no step has confirmed; an id that comes round again is a new call.
      const early = known && known.step === 0 && known.phase === "run" ? known : undefined;
      if (ev.user_message) {
        const words = push(agent, { kind: "reply", text: ev.user_message, live: false, aside: true });
        if (early) placeBefore(agent, words, early);
      }
      if (early) {
        Object.assign(early, { step: ev.step, actionType: ev.action_type, label: ev.action_description || ev.action_type, args: ev.action_args ?? {} });
        touch(agent, early);
        return;
      }
      if (TERMINAL_ACTIONS.has(ev.action_type)) return;
      const call = push(agent, {
        kind: kindOf(ev.action_type),
        callId: ev.call_id || `step-${ev.step}`,
        step: ev.step,
        actionType: ev.action_type,
        label: ev.action_description || ev.action_type,
        args: ev.action_args ?? {},
        phase: "run",
        summary: "",
        output: "",
      });
      agent.calls.set(call.callId, call);
      return;
    }
    case "action_result": {
      if (!replay) agent.turn.waitingSince = Date.now();
      const call = callFor(agent, ev);
      if (!call) return;
      call.phase = ev.ok ? "ok" : "fail";
      call.summary = ev.summary ?? "";
      call.output = ev.output ?? call.output;
      call.exitCode = ev.exit_code ?? null;
      call.path = ev.path ?? call.args?.path ?? null;
      call.firstLine = ev.first_line ?? null;
      call.added = ev.lines_added ?? null;
      call.removed = ev.lines_removed ?? null;
      call.patch = ev.patch ?? null;
      if (ev.ok && WRITES.has(call.actionType)) noteWrite(agent, call);
      if (ev.ok) noteMade(agent, call, ev.file_delta);
      touch(agent, call);
      return;
    }
    case "call_begin": {
      if (replay || agent.calls.has(ev.call_id) || TERMINAL_ACTIONS.has(ev.tool)) return;
      const call = push(agent, { kind: kindOf(ev.tool), callId: ev.call_id, step: 0, actionType: ev.tool, label: ev.description || ev.path || ev.tool, args: { path: ev.path }, phase: "run", summary: "", output: "" });
      agent.calls.set(ev.call_id, call);
      return;
    }
    case "call_stream": {
      let call = agent.calls.get(ev.call_id);
      if (!call) {
        call = push(agent, { kind: kindOf(ev.tool), callId: ev.call_id, step: 0, actionType: ev.tool, label: ev.description || ev.path || ev.tool, args: { path: ev.path }, phase: "run", summary: "", output: "", stream: {} });
        agent.calls.set(ev.call_id, call);
      }
      if (!call.stream || call.phase !== "run") return;
      feedStream(call, ev);
      touch(agent, call);
      return;
    }
    case "action_output": {
      const call = callFor(agent, ev);
      if (!call) return;
      call.output = ev.output;
      touch(agent, call);
      return;
    }
    case "stream_start":
      reply(agent, ev.stream_id);
      return;
    case "stream_chunk": {
      if (!replay) agent.turn.waitingSince = Date.now();
      const item = reply(agent, ev.stream_id);
      // `append`: the next piece of the answer; without it (older cores) the whole answer.
      item.text = ev.append === true ? item.text + ev.text : ev.text;
      touch(agent, item);
      return;
    }
    case "stream_commit": {
      const item = reply(agent, ev.stream_id);
      item.text = ev.text;
      item.live = false;
      agent.streams.delete(`r:${ev.stream_id}`);
      if (!item.text) agent.items.splice(agent.items.indexOf(item), 1);
      touch(agent, item);
      return;
    }
    case "reasoning_start":
      thought(agent, ev.stream_id);
      return;
    case "reasoning_chunk": {
      if (!replay) agent.turn.waitingSince = Date.now();
      const item = thought(agent, ev.stream_id);
      item.text = ev.append === true ? item.text + ev.text : ev.text;
      touch(agent, item);
      return;
    }
    case "reasoning_commit": {
      const item = thought(agent, ev.stream_id);
      // The history has no pieces: there the end of a thought carries its words (the runner keeps them).
      if (typeof ev.text === "string" && ev.text) item.text = ev.text;
      item.seconds = ev.duration_seconds ?? 0;
      item.live = false;
      agent.streams.delete(`t:${ev.stream_id}`);
      touch(agent, item);
      return;
    }
    case "message":
      if (ev.source === "notice") addNote(agent, ev.markdown);
      else push(agent, { kind: "reply", text: ev.markdown, live: false });
      return;
    case "plan":
      push(agent, { kind: "plan", text: ev.markdown });
      return;
    case "final":
      settleStreams(agent);
      agent.dialogs = [];
      // `shown`: the core says the stream already drew it; older cores are guessed at.
      const tail = ev.shown ? "" : unshownTail(agent, ev.message);
      if (tail !== null) {
        if (tail) addNote(agent, asNote(tail));
      } else {
        if (ev.closed) push(agent, { kind: "reply", text: ev.message, live: false });
        else push(agent, { kind: "final", text: ev.message, outcome: ev.outcome ?? "done", paused: ev.paused === true });
        if (ev.paused && !replay) agent.state = "paused";
      }
      markReport(agent, ev, replay);
      return;
    case "error":
      push(agent, { kind: "error", text: ev.message });
      return;
    case "sandbox_notice":
      addNote(agent, ev.note);
      return;
    case "turn_end":
      settleStreams(agent);
      // The documents first: what the person asked for stands above the script that made it.
      agent.made = new Map([...foundFiles(ev).map((path) => [path, agent.made.get(path) ?? { path, calls: [] }]), ...agent.made]);
      showMade(agent);
      agent.dialogs = [];
      for (const call of agent.calls.values()) {
        if (call.phase !== "run") continue;
        call.phase = "fail";
        call.summary ||= "stopped";
        touch(agent, call);
      }
      agent.calls.clear();
      agent.status = { text: "", step: 0 };
      agent.turn = { startedAt: 0, waitingSince: 0, outputAtStart: 0 };
      if (!replay) agent.state = agent.state === "paused" || agent.taskState === "paused" ? "paused" : "idle";
      return;
    case "usage":
      if (ev.kind !== "turn") {
        agent.spend.input += ev.input_tokens ?? 0;
        agent.spend.output += ev.output_tokens ?? 0;
      }
      if (ev.context_limit) agent.context = { tokens: ev.context_tokens ?? 0, limit: ev.context_limit };
      return;
    case "context":
      agent.context = { tokens: ev.context_tokens ?? 0, limit: ev.context_limit ?? agent.context.limit };
      return;
    case "input_request":
      // The core sends a dialog again to a frontend that takes over; it is the same dialog.
      agent.dialogs = agent.dialogs.filter((d) => d.request_id !== ev.request_id);
      agent.dialogs.push({ ...ev, since: replay && ev.at ? ev.at * 1000 : Date.now() });
      agent.attention = true;
      return;
    case "input_closed":
      agent.dialogs = agent.dialogs.filter((d) => d.request_id !== ev.request_id);
      return;
    case "helper": {
      const was = agent.helpers.get(ev.agent_id);
      agent.helpers.set(ev.agent_id, { activity: [], ...was, ...ev, id: ev.agent_id, rev: (was?.rev ?? 0) + 1 });
      return;
    }
    case "helper_activity": {
      const helper = agent.helpers.get(ev.agent_id) ?? { id: ev.agent_id, agent_id: ev.agent_id, state: "running", task: "", summary: "", activity: [], rev: 0 };
      const entry = helper.activity.find((a) => a.call_id === ev.call_id);
      if (entry) Object.assign(entry, ev);
      else helper.activity.push({ ...ev });
      if (helper.activity.length > MAX_ACTIVITY) helper.activity.shift();
      helper.rev++;
      agent.helpers.set(ev.agent_id, helper);
      return;
    }
    case "job_started":
      agent.jobs.set(ev.job_id, { id: ev.job_id, command: ev.command ?? [], purpose: ev.purpose ?? "", state: "running", output: "", exitCode: null });
      return;
    case "job_output": {
      const job = agent.jobs.get(ev.job_id);
      if (job) job.output = ev.output;
      return;
    }
    case "job_finished": {
      const job = agent.jobs.get(ev.job_id);
      if (!job) return;
      job.state = ev.status;
      job.exitCode = ev.exit_code ?? null;
      job.output = ev.output ?? job.output;
      return;
    }
    case "screen":
      if (replay) return;
      if (ev.state === "closed") agent.screens.delete(ev.screen_id);
      else {
        // Kvist handed the browser over: the person has to see it to act, even if they closed the sheet.
        if (ev.control === "person" && agent.screens.get(ev.screen_id)?.control !== "person") agent.screenDismissed = false;
        agent.screens.set(ev.screen_id, ev);
      }
      agent.screen = [...agent.screens.values()].at(-1) ?? null;
      if (!agent.screen) agent.screenDismissed = false;
      return;
    case "order_page":
      if (replay) return;
      if (ev.state === "open") {
        // Shown again after a change: the person has to see it, even if they closed it before.
        agent.order = { address: ev.address, closed: false };
        agent.orderDismissed = false;
      } else if (agent.order) agent.order = { ...agent.order, closed: true };
      return;
    case "cloud_task":
      if (FINISHED.has(ev.task.status)) {
        if (agent.order) agent.order = { ...agent.order, closed: true };
        settleStreams(agent);
        agent.screens.clear();
        agent.screen = null;
        agent.screenDismissed = false;
      } else if (ev.task.status === "paused") dropComing(agent);
      agent.cloud = ev.task;
      agent.publicId = ev.task.public_id ?? agent.publicId;
      if (!agent.title) agent.title = String(ev.task.goal ?? "").trim().split("\n")[0].slice(0, 120);
      if (!replay) agent.state = taskState(ev.task.status, agent.state);
      return;
    case "artifact":
      push(agent, { kind: "artifact", name: ev.name, mime: ev.mime, caption: ev.caption, preview: ev.preview ?? "", path: ev.path });
      return;
    case "image_job":
      if (ev.state === "failed") addNote(agent, `${ev.name || "picture"}: ${ev.error}`, "error");
      return;
    case "command_result":
      agent.command = { name: ev.name, ok: ev.ok, message: ev.message, effects: ev.effects ?? {} };
      dropComing(agent);
      applyEffects(agent, ev.name, ev.effects);
      // What a person's command answered stands under it in the conversation; the cloud's own session switching
      // (new, session, resume) is not something the person asked for.
      if (ev.message && !RUNNER_COMMANDS.has(ev.name)) {
        if (ev.ok) push(agent, { kind: "reply", text: ev.message, live: false, aside: true });
        else addNote(agent, ev.message, "error");
      }
      return;
    case "gone":
      agent.state = "gone";
      agent.dialogs = [];
      addNote(agent, `The core stopped: ${ev.message}`, "error");
      return;
    default:
      // Unknown event types are ignored on purpose (docs/UI_API.md §4).
      agent.rev--;
  }
}

/** Replays a journal page (oldest first) into an empty feed. */
export function replayHistory(agent, events) {
  for (const entry of events) reduce(agent, entry.event ?? entry, { replay: true });
  // What is still open stays known: a page opened mid-turn gets the rest of the same thought or call from the live
  // stream. Forgetting it here left the card counting for ever beside a second one.
}

/** What the task's status means for the agent's own state (idle · running · paused). */
function taskState(status, current) {
  if (status === "paused") return "paused";
  if (status === "running" || status === "starting" || status === "queued") return "running";
  if (status === "waiting_for_user") return "running";
  return FINISHED.has(status) ? "idle" : current;
}

/** Short words for the dock: what this agent is doing right now. */
export function summary(agent) {
  if (agent.remote) return "offline";
  if (agent.observer !== null) return "watching";
  if (agent.dialogs.length) return "asks";
  if (agent.closed !== null) return "closed";
  if (agent.cloud?.status === "queued") return "queued";
  // A finished task says how it ended: done, cancelled or failed.
  if (agent.cloud && FINISHED.has(agent.cloud.status)) return agent.cloud.status;
  return agent.state;
}
