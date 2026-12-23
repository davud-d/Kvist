// `/btw <question>` (docs/UI_API.md §7): what the person asked beside the work, one slot per agent. Pure; the
// panel is views/btw.js. Nothing here enters the feed or the journal.

const UNFINISHED = new Set(["waiting", "streaming"]);

/** The question of a "/btw" line, "" while none is written; null when the line is something else. */
export function sideQuestion(text) {
  const match = /^\/(?:btw|иец)(?:\s+([\s\S]*))?$/i.exec(String(text).trim());
  return match ? (match[1] || "").trim() : null;
}

export const createSlot = () => ({ panel: null, unstarted: 0, seen: new Set() });

export const unfinished = (panel) => UNFINISHED.has(panel?.status);

// The id of an answer that is still being written and no longer wanted, else "".
const unwanted = (panel) => (panel?.id && unfinished(panel) ? panel.id : "");

export function ask(slot, question, session) {
  const stop = unwanted(slot.panel);
  slot.panel = { id: "", question, session, text: "", reason: "", status: "waiting" };
  slot.unstarted++;
  return stop;
}

export function close(slot) {
  const stop = unwanted(slot.panel);
  slot.panel = null;
  return stop;
}

function move(panel, state, text) {
  if (state === "delta") {
    panel.text += text;
    panel.status = "streaming";
    return;
  }
  if (state === "done") panel.text = text;
  if (state === "failed") panel.reason = text;
  panel.status = state;
}

/**
 * Folds a `btw` event, its `command_result` or the core's end into the slot. Returns {stop: id} for an answer
 * to stop, {notice: message} for a refusal to show.
 */
export function receive(slot, event) {
  const panel = slot.panel;
  if (event.type === "gone") {
    if (unfinished(panel)) move(panel, "failed", `The core stopped: ${event.message} / Ядро остановилось: ${event.message}`);
    slot.unstarted = 0;
    return {};
  }
  if (event.type === "btw" && event.state === "started") {
    if (!slot.unstarted) return {};
    slot.unstarted--;
    slot.seen.add(event.btw_id);
    // Answers start in the order asked: with questions still to start, this one was replaced.
    if (slot.unstarted || !panel) return { stop: event.btw_id };
    panel.id = event.btw_id;
    return {};
  }
  if (event.type === "btw") {
    if (panel?.id === event.btw_id) move(panel, event.state, event.text);
    return {};
  }
  const id = event.effects?.btw_id || "";
  if (id && panel?.id === id) {
    if (unfinished(panel)) move(panel, event.ok ? "done" : event.message ? "failed" : "stopped", event.message);
    return {};
  }
  if (slot.seen.has(id)) return {};
  // It broke off after it had started: that result carries no id.
  if (!id && !event.ok && panel?.id && unfinished(panel)) {
    move(panel, "failed", event.message);
    return {};
  }
  if (!slot.unstarted) return {};
  // It ended without ever starting: a usage line, a missing program, an older core.
  slot.unstarted--;
  if (!slot.unstarted && panel && !panel.id) slot.panel = null;
  return event.ok ? {} : { notice: event.message };
}
