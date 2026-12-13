// A file the agent is writing, as call_stream pieces arrive, and the colours its lines get. No DOM.
import assert from "node:assert/strict";
import test from "node:test";

import { familyOf, highlightLine } from "../js/highlight.js";
import { createAgent, reduce, replayHistory } from "../js/reducer.js";
import { addAgent, dispatch, setActive, setMode, setSheet, store } from "../js/store.js";

test("only the active task opens a preview and a dismissed screen stays closed until its next run", () => {
  const browser = { type: "screen", screen_id: "browser", state: "running" };
  for (const id of ["chat", "other"]) addAgent(createAgent(id, "1"));
  setActive("chat");
  setMode("chat");
  dispatch("other", browser);
  assert.equal(store.sheet, null);
  setActive("other");
  assert.equal(store.sheet.kind, "screen");
  setSheet(null);
  dispatch("other", browser);
  assert.equal(store.sheet, null);
  dispatch("other", { ...browser, state: "closed" });
  dispatch("other", browser);
  assert.equal(store.sheet.kind, "screen");
  setMode("home");
  assert.equal(store.sheet, null);
  setMode("chat");
  assert.equal(store.sheet.kind, "screen");
  dispatch("other", { type: "cloud_task", task: { status: "done" } });
  assert.equal(store.sheet, null);
});

const piece = (line, text) => ({ type: "call_stream", call_id: "w1", tool: "write_file", path: "notes.md", field: "content", line, text, done: false });

function written(pieces) {
  const agent = createAgent("a1", "1");
  for (const event of pieces) reduce(agent, event);
  return agent.items.find((item) => item.kind === "call").stream.content;
}

test("the words of the first line add up instead of starting over", () => {
  assert.equal(written([piece(0, "# Cloud "), piece(0, "notes\n\nFirst "), piece(2, "line\n")]), "# Cloud notes\n\nFirst line\n");
});

test("line 0 after the first line is a retried request and starts the field over", () => {
  assert.equal(written([piece(0, "one\ntwo\n"), piece(0, "again\n")]), "again\n");
});

test("a piece that does not follow on is dropped", () => {
  assert.equal(written([piece(0, "a\n"), piece(5, "far\n")]), "a\n");
});

test("code is coloured by its language and everything else stays escaped text", () => {
  assert.equal(familyOf("app/main.py"), "py");
  assert.equal(familyOf("notes.md"), "");
  assert.equal(highlightLine("def total(x): # sum", "py"), '<span class="tk-kw">def</span> <span class="tk-fn">total</span>(x): <span class="tk-com"># sum</span>');
  assert.equal(highlightLine('x = "<b>"', "js"), 'x = <span class="tk-str">&quot;&lt;b&gt;&quot;</span>');
  assert.equal(highlightLine("<script>", ""), "&lt;script&gt;");
});

test("what the agent did between two messages is one block of work", async () => {
  const { feedBlocks, workSummary } = await import("../js/feed.js");
  const items = [
    { id: 1, kind: "user", rev: 1 },
    { id: 2, kind: "thought", rev: 1, text: "which file?", live: false },
    { id: 3, kind: "call", rev: 2, phase: "ok", args: { path: "a.py" }, patch: "+x" },
    // A thought the provider kept to itself: nothing to show, and the work around it stays one block.
    { id: 7, kind: "thought", rev: 1, text: "", live: false },
    { id: 4, kind: "call", rev: 1, phase: "fail", args: {} },
    { id: 5, kind: "reply", rev: 1 },
    { id: 6, kind: "note", tone: "error", rev: 1 },
  ];
  const blocks = feedBlocks(items);
  // The thought stands on its own in the conversation, as in Kvist Glass.
  assert.deepEqual(blocks.map((b) => b.kind), ["user", "thought", "work", "reply", "note"]);
  assert.equal(blocks[2].rev, "3.2,4.1");
  assert.deepEqual(workSummary(blocks[2].items), { actions: 2, failed: 1, files: ["a.py"], running: false });
});

test("a thought read back from the history keeps its words and can be opened again", async () => {
  const { feedBlocks } = await import("../js/feed.js");
  const agent = createAgent("a1", "1");
  for (const event of [
    { type: "user", text: "hi" },
    { type: "reasoning_start", stream_id: "s1" },
    { type: "reasoning_commit", stream_id: "s1", duration_seconds: 4, text: "The person says hi." },
  ]) reduce(agent, event, { replay: true });
  const thought = feedBlocks(agent.items).find((block) => block.kind === "thought");
  assert.equal(thought.text, "The person says hi.");
  assert.equal(thought.seconds, 4);
});

test("an answer already shown is not drawn again when the core adds its closing line", () => {
  const agent = createAgent("dup", "1");
  reduce(agent, { type: "stream_commit", stream_id: "s", text: "All done." });
  reduce(agent, { type: "final", message: "All done.\n\n_Kvist closed the task's processes: skill app_screen._", outcome: "done" });
  assert.deepEqual(agent.items.map((item) => item.kind), ["reply", "note"]);
});

test("an answer the model wrote twice shows once; a long different tail is not turned into a note", () => {
  const said = "tkinter works: Tk 8.6 lives in ~/.local/tk, the app runs on the virtual screen.";
  const twice = createAgent("twice", "1");
  reduce(twice, { type: "stream_commit", stream_id: "s", text: `${said}\n\nMore.\n\n${said}\n\nMore.` });
  reduce(twice, { type: "final", message: `${said}\n\nMore.`, outcome: "done" });
  assert.deepEqual(twice.items.map((item) => item.kind), ["reply"]);
  const other = createAgent("other", "1");
  reduce(other, { type: "stream_commit", stream_id: "s", text: "Short opening." });
  reduce(other, { type: "final", message: "Short opening.\n\nA whole other paragraph of the answer.", outcome: "done" });
  assert.deepEqual(other.items.map((item) => item.kind), ["reply", "final"]);
});

test("a final the core marks shown is not drawn again, whatever came between", () => {
  const agent = createAgent("shown", "1");
  for (const event of [
    { type: "stream_commit", stream_id: "s", text: "Steam is open." },
    { type: "debug", message: "Result: final answer at step 2" },
    { type: "skill", skill: "desktop", name: "desktop", version: "0.2.2", state: "detached" },
    { type: "message", markdown: "Kvist closed the task's processes: browser.", source: "notice" },
    { type: "final", message: "Steam is open.", user_messages: [], outcome: "done", shown: true },
  ]) reduce(agent, event);
  assert.equal(agent.items.filter((item) => item.text === "Steam is open.").length, 1);
});

test("a page opened while the model thinks goes on with the same thought, not a second one", () => {
  const agent = createAgent("late", "1");
  replayHistory(agent, [{ type: "user", text: "go" }, { type: "reasoning_start", stream_id: "t1" }]);
  reduce(agent, { type: "reasoning_chunk", stream_id: "t1", text: "so", append: true });
  reduce(agent, { type: "reasoning_commit", stream_id: "t1", duration_seconds: 70 });
  const thoughts = agent.items.filter((item) => item.kind === "thought");
  assert.equal(thoughts.length, 1);
  assert.equal(thoughts[0].live, false);
});
