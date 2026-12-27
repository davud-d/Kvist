// Vendored from cloud/workspace/js/feed.js (the web workspace). Keep in step by hand.
// How a task's items are laid out: what the person and the agent said stand on their own, and so does what the
// agent thought (as in Kvist Glass: its thinking is part of the conversation, not of the work); everything it did
// between two of those (its calls, the muted notes) is one block of work that folds into a single line once it is
// over. A long history then reads as a conversation, not as a wall of calls. Pure data.

const WORK = new Set(["call", "note"]);

// A thought that ended with no words (the provider hides its thinking) has nothing to show and does not split
// the work around it.
const isEmptyThought = (item) => item.kind === "thought" && !item.live && !String(item.text ?? "").trim();
// A question still open stands as a card by the field; it joins the conversation with its answer.
const isSilent = (item) => isEmptyThought(item) || (item.kind === "question" && item.phase === "run");

const isWork = (item) => WORK.has(item.kind) && !(item.kind === "note" && item.tone === "error");

/** The items as blocks: an item, or {kind: "work", id, items, rev} for a run of work. */
export function feedBlocks(items) {
  const blocks = [];
  let run = null;
  for (const item of items) {
    if (isSilent(item)) continue;
    if (!isWork(item)) {
      run = null;
      blocks.push(item);
      continue;
    }
    if (!run) {
      run = { kind: "work", id: `w:${item.id}`, items: [], rev: "" };
      blocks.push(run);
    }
    run.items.push(item);
  }
  for (const block of blocks) if (block.kind === "work") block.rev = block.items.map((item) => `${item.id}.${item.rev}`).join(",");
  return foldTurns(blocks);
}

// What was made for the person, and what went wrong, stay in sight when a turn folds.
const staysOut = (block) => block.kind === "artifact" || block.kind === "question" || block.kind === "remembered" || block.kind === "error" || block.tone === "error";

/** Once a turn has its final report, what led to it becomes one {kind: "turn", blocks, seconds} block. */
function foldTurns(blocks) {
  const out = [];
  let start = 0;
  for (const block of blocks) {
    if (block.report) {
      const before = out.splice(start);
      const inside = before.filter((b) => !staysOut(b));
      if (inside.length) out.push({ kind: "turn", id: `t:${block.id}`, blocks: inside, seconds: block.worked, fresh: block.fresh === true, rev: inside.map((b) => `${b.id}.${b.rev}`).join(";") });
      out.push(...before.filter(staysOut));
    }
    out.push(block);
    if (block.report || block.kind === "user" || block.kind === "errand") start = out.length;
  }
  return out;
}

/** One line about a block of work: how many actions, how many failed, which files changed, whether it still runs. */
export function workSummary(items) {
  const calls = items.filter((item) => item.kind === "call");
  const files = new Set(calls.filter((call) => call.args?.path && (call.patch || call.stream || call.added)).map((call) => call.args.path));
  return {
    actions: calls.length,
    failed: calls.filter((call) => call.phase === "fail").length,
    files: [...files],
    running: items.some((item) => item.live === true || (item.kind === "call" && item.phase === "run")),
  };
}
