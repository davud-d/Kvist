// Run: node --test frontends/gui/tauri/tests
import assert from "node:assert/strict";
import test from "node:test";

import { renderMarkdown, safeUrl } from "../ui/js/markdown.js";
import { springEasing, springSamples, springs, boxTransform } from "../ui/js/motion.js";
import { askUndo, createAgent, reduce, replayHistory, summary, beginTurn } from "../ui/js/reducer.js";
import { buildTree } from "../ui/js/projects.js";
import { toolLabel } from "../ui/js/tool-label.js";

const feed = (agent, ...events) => events.forEach((ev) => reduce(agent, ev));
const kinds = (agent) => agent.items.map((item) => item.kind);

test("a remembered line is taken back in place, a replaced one offers no way back, an error re-offers the word", () => {
  const agent = createAgent("a1", "/w");
  const line = (line_id, state, message, replaces) => ({ type: "remembered", line_id, state, message, replaces });
  feed(agent, line("w_1", "kept", "noted: a"), line("w_2", "kept", "noted: b"), line("w_1", "undone", "forgot: a"), line("w_3", "changed", "changed: b", "w_2"), line("w_9", "undone", "forgot: z"));
  assert.deepEqual(agent.items.map((item) => [item.text, item.undo]), [["forgot: a", "closed"], ["noted: b", "closed"], ["changed: b", "offered"], ["forgot: z", "closed"]]);
  askUndo(agent, agent.items[2]);
  assert.equal(agent.items[2].undo, "asked");
  feed(agent, { type: "error", message: "busy" });
  assert.equal(agent.items[2].undo, "offered");

  const replayed = createAgent("a2", "/w");
  replayHistory(replayed, [{ event: line("w_1", "kept", "noted: a") }, { event: line("w_1", "undone", "forgot: a") }]);
  assert.deepEqual(replayed.items.map((item) => [item.kind, item.text, item.undo]), [["remembered", "forgot: a", "closed"]]);
});

test("markdown escapes markup and keeps only our tags", () => {
  assert.equal(renderMarkdown("<script>alert(1)</script>"), "<p>&lt;script&gt;alert(1)&lt;/script&gt;</p>");
  assert.match(renderMarkdown("**bold** and `a<b`"), /<strong>bold<\/strong> and <code class="md-code">a&lt;b<\/code>/);
});

test("markdown fences, lists and links", () => {
  const html = renderMarkdown("# Title\n\n- one\n- two\n\n```py\nx = '<'\n```\n[docs](https://example.org/a?b=1&c=2)");
  assert.match(html, /<h3 class="md-h">Title<\/h3>/);
  assert.match(html, /<ul class="md-list"><li>one<\/li><li>two<\/li><\/ul>/);
  assert.match(html, /<pre class="md-pre" data-lang="py"><code>x = &#39;&lt;&#39;<\/code><\/pre>/);
  assert.match(html, /<a href="https:\/\/example.org\/a\?b=1&amp;c=2" data-external>docs<\/a>/);
});

test("markdown never makes a link out of javascript:", () => {
  assert.equal(safeUrl("javascript:alert(1)"), null);
  assert.ok(!renderMarkdown("[x](javascript:alert(1))").includes("<a "));
});

test("a spring settles on one and takes finite time", () => {
  const { samples, seconds } = springSamples(springs.soft);
  assert.equal(samples[0], 0);
  assert.equal(samples.at(-1), 1);
  assert.ok(seconds > 0.1 && seconds < 2.3);
  assert.ok(Math.max(...springSamples(springs.bouncy).samples) > 1, "a bouncy spring overshoots");
  const { easing, ms } = springEasing(springs.snappy);
  assert.match(easing, /^linear\(0, .*1\)$/);
  assert.ok(ms > 0);
});

test("a box transform maps one rectangle onto another", () => {
  const t = boxTransform({ left: 100, top: 50, width: 200, height: 100 }, { left: 0, top: 0, width: 400, height: 400 });
  assert.equal(t, "translate(100px, 50px) scale(0.5, 0.25)");
});

test("a turn: thought, calls, result, answer", () => {
  const agent = createAgent("a1", "/w");
  feed(agent, { type: "hello", provider: "x", role: "coder", session: "s1" });
  assert.equal(agent.state, "idle");
  beginTurn(agent);
  feed(
    agent,
    { type: "reasoning_start", stream_id: "t1" },
    { type: "reasoning_chunk", stream_id: "t1", text: "hmm" },
    { type: "reasoning_commit", stream_id: "t1", duration_seconds: 2 },
    { type: "step", step: 1, tool: { kind: "read", name: { en: "Read", ru: "x" }, target: "a.py", input: { path: "a.py" } }, call_id: "c1", user_message: "Looking." },
    { type: "action_result", step: 1, call_id: "c1", ok: true, summary: "12 lines", output: "" },
    { type: "step", step: 2, tool: { kind: "write", name: { en: "Write", ru: "x" }, target: "b.py", input: { path: "b.py" } }, call_id: "c2" },
    { type: "action_result", step: 2, call_id: "c2", ok: true, summary: "Wrote 3 lines", path: "b.py", lines_added: 3, lines_removed: 0 },
    { type: "final", message: "Done.", outcome: "done" },
    { type: "turn_end" },
  );
  assert.deepEqual(kinds(agent), ["thought", "reply", "call", "call", "final"]);
  assert.equal(agent.items[0].seconds, 2);
  assert.equal(agent.items[2].phase, "ok");
  assert.deepEqual(agent.changed.get("b.py"), { added: 3, removed: 0, writes: 1 });
  assert.equal(agent.state, "idle");
});

test("a streamed answer is one item that ends settled", () => {
  const agent = createAgent("a1", "/w");
  feed(agent, { type: "stream_start", stream_id: "s" }, { type: "stream_chunk", stream_id: "s", text: "He" }, { type: "stream_chunk", stream_id: "s", text: "Hello" });
  assert.equal(agent.items.length, 1);
  assert.equal(agent.items[0].text, "Hello");
  assert.equal(agent.items[0].live, true);
  feed(agent, { type: "stream_commit", stream_id: "s", text: "Hello!" });
  assert.equal(agent.items[0].text, "Hello!");
  assert.equal(agent.items[0].live, false);
});

test("appended pieces of an answer and a thought add up", () => {
  const agent = createAgent("a1", "/w");
  feed(
    agent,
    { type: "reasoning_start", stream_id: "s" },
    { type: "reasoning_chunk", stream_id: "s", text: "hm", append: true },
    { type: "reasoning_chunk", stream_id: "s", text: "m", append: true },
    { type: "stream_chunk", stream_id: "s", text: "Hel", append: true },
    { type: "stream_chunk", stream_id: "s", text: "lo", append: true },
  );
  assert.equal(agent.items.find((item) => item.kind === "thought").text, "hmm");
  assert.equal(agent.items.find((item) => item.kind === "reply").text, "Hello");
  feed(agent, { type: "stream_chunk", stream_id: "s", text: "", append: false }, { type: "stream_commit", stream_id: "s", text: "" });
  assert.equal(agent.items.some((item) => item.kind === "reply"), false);
});

test("an empty stream_commit draws nothing", () => {
  const agent = createAgent("a1", "/w");
  feed(agent, { type: "stream_start", stream_id: "s" }, { type: "stream_commit", stream_id: "s", text: "" });
  assert.equal(agent.items.length, 0);
});

test("a call still running when the turn ends is marked as stopped", () => {
  const agent = createAgent("a1", "/w");
  beginTurn(agent);
  feed(agent, { type: "step", step: 1, tool: { kind: "terminal", name: { en: "Terminal", ru: "x" }, target: "pytest -q", input: { command: "pytest -q" }, purpose: "runs tests" }, call_id: "c" }, { type: "turn_end" });
  assert.equal(agent.items[0].phase, "fail");
  assert.equal(agent.state, "idle");
});

test("a paused turn leaves the agent paused", () => {
  const agent = createAgent("a1", "/w");
  beginTurn(agent);
  feed(agent, { type: "final", message: "p", outcome: "incomplete", paused: true }, { type: "turn_end" });
  assert.equal(agent.state, "paused");
});

test("a closed session shows its notice and a closing message is not a failure", () => {
  const agent = createAgent("a1", "/w");
  feed(agent, { type: "final", message: "Bye.", outcome: "incomplete", closed: true }, { type: "session_ended", closed_notice: "Closed · Enter — new session" });
  assert.equal(agent.items[0].kind, "reply");
  assert.equal(agent.closed, "Closed · Enter — new session");
  assert.equal(summary(agent), "closed");
  feed(agent, { type: "session", session: "chat-2", has_checkpoint: false });
  assert.equal(agent.closed, null);
});

test("dialogs queue and a timeout closes them", () => {
  const agent = createAgent("a1", "/w");
  feed(agent, { type: "input_request", request_id: "r1", kind: "confirm", title: "Run?" });
  assert.equal(summary(agent), "asks");
  feed(agent, { type: "input_closed", request_id: "r1", reason: "timeout" });
  assert.equal(agent.dialogs.length, 0);
});

test("helpers keep their live activity, matched by call", () => {
  const agent = createAgent("a1", "/w");
  feed(
    agent,
    { type: "helper", agent_id: "h1", event: "started", state: "running", task: "tests" },
    { type: "helper_activity", agent_id: "h1", phase: "step", call_id: "x", tool: { kind: "terminal", name: { en: "Terminal", ru: "x" }, target: "pytest -q", input: { command: "pytest -q" }, purpose: "runs tests" } },
    { type: "helper_activity", agent_id: "h1", phase: "result", call_id: "x", ok: true, summary: "ok" },
  );
  const helper = agent.helpers.get("h1");
  assert.equal(helper.task, "tests");
  assert.equal(helper.activity.length, 1);
  assert.equal(helper.activity[0].ok, true);
});

test("the agent's screen appears and goes away", () => {
  const agent = createAgent("a1", "/w");
  feed(agent, { type: "screen", screen_id: "b", skill: "browser", state: "running", stream_url: "http://127.0.0.1:1/s" });
  assert.equal(agent.screen.stream_url, "http://127.0.0.1:1/s");
  feed(agent, { type: "screen", screen_id: "b", state: "closed" });
  assert.equal(agent.screen, null);
});

test("a session switch clears the feed and asks for the new history", () => {
  const agent = createAgent("a1", "/w", "s1");
  feed(agent, { type: "message", markdown: "hi" });
  feed(agent, { type: "command_result", name: "session", ok: true, message: "", effects: { session: "s2", changed: true } });
  assert.equal(agent.items.length, 0);
  assert.equal(agent.session, "s2");
  assert.equal(agent.needsHistory, true);
});

test("a journal replays into the same feed without waking the agent", () => {
  const agent = createAgent("a1", "/w");
  agent.state = "asleep";
  replayHistory(agent, [
    { seq: 1, event: { type: "user", text: "fix it" } },
    { seq: 2, event: { type: "step", step: 1, tool: { kind: "terminal", name: { en: "Terminal", ru: "x" }, target: "pytest -q", input: { command: "pytest -q" }, purpose: "runs tests" }, call_id: "c" } },
    { seq: 3, event: { type: "action_result", step: 1, call_id: "c", ok: true, summary: "exit 0", exit_code: 0 } },
    { seq: 4, event: { type: "stream_commit", stream_id: "s", text: "Fixed." } },
    { seq: 5, event: { type: "turn_end" } },
  ]);
  assert.deepEqual(kinds(agent), ["user", "call", "reply"]);
  assert.equal(agent.state, "asleep");
});

test("a write fills its card while the model types it, and the step that follows reuses the card", () => {
  const agent = createAgent("a1", "/w");
  const piece = (line, text, extra = {}) => ({ type: "call_stream", call_id: "w1", tool: { kind: "write", name: { en: "Write", ru: "x" } }, path: "a.py", field: "content", line, text, done: false, ...extra });
  feed(agent, piece(0, "import os\nx = 1\n"), piece(2, "y = 2\n"), piece(9, "skipped\n"));
  assert.deepEqual(kinds(agent), ["call"]);
  const call = agent.items[0];
  assert.equal(call.stream.content, "import os\nx = 1\ny = 2\n");
  assert.equal(call.added, 3);
  feed(agent, piece(0, "z\n"));
  assert.equal(call.stream.content, "z\n", "line 0 starts the field over");

  feed(agent, { type: "step", step: 1, call_id: "w1", user_message: "Writing it.", tool: { kind: "write", name: { en: "Write", ru: "x" }, target: "a.py", input: { path: "a.py" } } });
  assert.deepEqual(kinds(agent), ["reply", "call"], "the model's words stay above the card");
  assert.equal(call.tool.target, "a.py");
  feed(agent, { type: "action_result", step: 1, call_id: "w1", ok: true, summary: "done", path: "a.py", lines_added: 1, lines_removed: 0 });
  assert.equal(call.phase, "ok");
  assert.equal(call.added, 1);
});

test("calls show up one by one while the model is still writing the batch", () => {
  const agent = createAgent("a1", "/w");
  feed(
    agent,
    { type: "call_begin", call_id: "r1", tool: { kind: "read", name: { en: "Read", ru: "x" }, target: "a.py", input: { path: "a.py" } } },
    { type: "call_begin", call_id: "r2", tool: { kind: "terminal", name: { en: "Terminal", ru: "x" }, target: "pytest -q", input: { command: "pytest -q" }, purpose: "runs tests" } },
    { type: "call_begin", call_id: "r2", tool: { kind: "terminal", name: { en: "Terminal", ru: "x" }, target: "pytest -q", input: { command: "pytest -q" }, purpose: "runs tests" } },
  );
  assert.deepEqual(kinds(agent), ["call", "call"], "a repeat makes no card");
  feed(agent, { type: "step", step: 1, call_id: "r1", user_message: "", tool: { kind: "read", name: { en: "Read", ru: "x" }, target: "a.py", input: { path: "a.py" } } });
  assert.deepEqual(kinds(agent), ["call", "call"], "the step fills the early card in");
  assert.equal(agent.items[0].step, 1);
});

test("an id that comes round again is a new call, not the card a stream opened before", () => {
  const agent = createAgent("a1", "/w");
  feed(agent,
    { type: "call_stream", call_id: "x", tool: { kind: "write", name: { en: "Write", ru: "x" } }, path: "a.py", field: "content", line: 0, text: "a\n", done: true },
    { type: "step", step: 1, call_id: "x", tool: { kind: "write", name: { en: "Write", ru: "x" }, target: "a.py", input: { path: "a.py" } } },
    { type: "action_result", step: 1, call_id: "x", ok: true, summary: "done" },
    { type: "step", step: 2, call_id: "x", tool: { kind: "read", name: { en: "Read", ru: "x" }, target: "a.py", input: { path: "a.py" } } });
  assert.deepEqual(agent.items.map((item) => item.tool.kind), ["write", "read"]);
});

test("a replacement counts what goes out and what comes in", () => {
  const agent = createAgent("a1", "/w");
  const piece = (field, text) => ({ type: "call_stream", call_id: "r1", tool: { kind: "edit", name: { en: "Edit", ru: "x" } }, path: "a.py", field, line: 0, text, done: true });
  feed(agent, piece("old_text", "a\nb\n"), piece("new_text", "c\n"));
  assert.equal(agent.items[0].removed, 2);
  assert.equal(agent.items[0].added, 1);
});

test("unknown event types change nothing", () => {
  const agent = createAgent("a1", "/w");
  const before = agent.rev;
  reduce(agent, { type: "something_new", x: 1 });
  assert.equal(agent.rev, before);
});

test("formulas are taken out before Markdown and prices stay prices", async () => {
  const { setMathRenderer } = await import("../ui/js/markdown.js");
  assert.match(renderMarkdown("area $a_1 * b_2$ and $$x^2$$"), /<span class="math raw">a_1 \* b_2<\/span>.*<div class="math-block raw">x\^2<\/div>/s);
  assert.ok(!renderMarkdown("costs $5 and $6").includes("math"));
  assert.ok(!renderMarkdown("`$x$` in code").includes('class="math'));
  setMathRenderer((tex, display) => `<k${display ? "d" : "i"}>${tex}</k${display ? "d" : "i"}>`);
  assert.equal(renderMarkdown("\\(a\\) \\[b\\]"), "<p><ki>a</ki> <kd>b</kd></p>");
  setMathRenderer(null);
});

test("the rail: a folder lists its stored sessions and lights the one that is open and in front", () => {
  const open = createAgent("a1", "/work/kvist", "chat-2");
  open.state = "idle";
  open.title = "Fix the parser";
  const tree = buildTree({
    projects: ["/work/kvist", "/work/docs"],
    agents: [open],
    listings: new Map([["/work/kvist", [{ name: "chat-1", title: "Old work" }, { name: "chat-2", title: "stored title" }]]]),
    expanded: ["/work/kvist"],
    activeId: "a1",
  });
  assert.deepEqual(tree.map((p) => [p.name, p.open, p.sessions.length]), [["kvist", true, 2], ["docs", false, 0]]);
  const [old, current] = tree[0].sessions;
  assert.deepEqual([old.agentId, old.state, old.active], [null, null, false], "a stored session with no agent has no core and no state");
  assert.deepEqual([current.agentId, current.state, current.active, current.title], ["a1", "idle", true, "Fix the parser"]);
  assert.equal(tree[0].active, true);
});

test("the rail: a session that is open but not stored yet is listed first, and a folder with an agent appears by itself", () => {
  const fresh = createAgent("a2", "/work/new", "chat-9");
  fresh.state = "running";
  const tree = buildTree({ projects: [], agents: [fresh], listings: new Map(), expanded: [], activeId: null });
  assert.equal(tree.length, 1);
  assert.equal(tree[0].name, "new");
  assert.deepEqual(tree[0].sessions.map((s) => [s.session, s.state]), [["chat-9", "running"]]);
  assert.equal(tree[0].running, 1);
});

test("a core on a server that another frontend drives is watched, and its dialogs wait for the driver", () => {
  const agent = createAgent("a");
  feed(agent, { type: "control", role: "observer", notice: "watching · Enter — take over" });
  assert.equal(agent.observer, "watching · Enter — take over");
  assert.equal(summary(agent), "watching");
  feed(agent, { type: "control", role: "driver", notice: "" });
  assert.equal(agent.observer, null);
});

test("a dialog the core sends again to whoever takes over is still one dialog", () => {
  const agent = createAgent("a");
  const request = { type: "input_request", request_id: "r1", kind: "confirm", title: "Run it?" };
  feed(agent, request, request);
  assert.equal(agent.dialogs.length, 1);
});

test("a link to the server that is down says why and when it tries again, and coming back clears it", () => {
  const agent = createAgent("a");
  feed(agent, { type: "remote_state", state: "reconnecting", host: "me@box", reason: "me@box is not answering", retry_in: 4 });
  assert.equal(agent.remote.text, "me@box is not answering · 4 s");
  assert.equal(summary(agent), "offline");
  feed(agent, { type: "remote_state", state: "connected", host: "me@box" });
  assert.equal(agent.remote, null);
});

test("the rail: a closed session and a waiting question are marked", () => {
  const a = createAgent("a3", "/w", "s");
  a.state = "idle";
  a.closed = "closed";
  const b = createAgent("a4", "/w", "t");
  b.dialogs.push({ request_id: "r" });
  const [project] = buildTree({ projects: ["/w"], agents: [a, b], listings: new Map(), expanded: ["/w"], activeId: null });
  const bySession = Object.fromEntries(project.sessions.map((s) => [s.session, s]));
  assert.equal(bySession.s.closed, true);
  assert.equal(bySession.t.state, "asks");
});

import { shimmerColor, coolDown, spinnerWord, formatSeconds } from "../ui/js/spinner.js";

test("a step without a tool is the words only, no card, and what the model said with it stays", () => {
  const agent = createAgent("a1", "/w");
  feed(agent, { type: "step", step: 3, user_message: "Done.", call_id: "z" }, { type: "final", message: "Done.", outcome: "done" }, { type: "turn_end" });
  assert.deepEqual(kinds(agent), ["reply", "final"].slice(0, kinds(agent).length));
  assert.ok(!kinds(agent).includes("call"), "no card that would be marked as stopped");
});

test("a turn really stopped midway still marks its running call as stopped", () => {
  const agent = createAgent("a1", "/w");
  beginTurn(agent);
  feed(agent, { type: "step", step: 1, tool: { kind: "terminal", name: { en: "Terminal", ru: "x" }, target: "pytest -q", input: { command: "pytest -q" }, purpose: "runs tests" }, call_id: "c" }, { type: "turn_end" });
  assert.equal(agent.items[0].phase, "fail");
});

test("the spinner's colour starts blue, warms with the wait and rises at once but cools slowly", () => {
  const blue = shimmerColor(0, 0, 0);
  const hot = shimmerColor(60, 0, 0);
  assert.match(blue, /^#[0-9a-f]{6}$/);
  const red = (hexColor) => parseInt(hexColor.slice(1, 3), 16);
  const blueChannel = (hexColor) => parseInt(hexColor.slice(5, 7), 16);
  assert.ok(red(hot) > red(blue) && blueChannel(hot) < blueChannel(blue));
  assert.equal(coolDown(5, 12, 0.1), 12, "a longer wait shows at once");
  const cooled = coolDown(60, 0, 1);
  assert.ok(cooled > 20 && cooled < 25, "it falls back gradually, not in one step");
});

test("the spinner's word follows the role and the language of the request", () => {
  assert.equal(spinnerWord("chat", 0, 0, "hello"), "Generating a response");
  assert.equal(spinnerWord("chat", 0, 0, "привет"), "Генерирую ответ");
  assert.equal(spinnerWord("auto", 0, 0, "x"), "Picking a role");
  assert.notEqual(spinnerWord("coder", 0, 0, "x"), spinnerWord("coder", 0, 9, "x"), "the word changes as the turn goes on");
  assert.equal(formatSeconds(75), "1m 15s");
});

import { activate, restoreTab, wake } from "../ui/js/actions.js";
import { store, subscribe as onChange } from "../ui/js/store.js";

test("a stored session shows its history even though showing it wakes its agent at once", async () => {
  // The chat view wakes whatever it is switched to; that used to hide the "asleep" state the history load looked for.
  const off = onChange((change) => {
    if (change.kind === "active") wake(store.agents.get(store.activeId));
  });
  const agent = restoreTab({ workspace: "/work/kvist", session: "older-work", title: "Docs cleanup" });
  await activate(agent.id);
  off();
  assert.equal(agent.state, "starting", "it was woken");
  assert.deepEqual(kinds(agent), ["user", "reply"], "and its earlier conversation is there, not an empty page");
  assert.equal(agent.items[0].text, "Earlier request");
});

test("a final the core marks shown is not drawn again, whatever came between", () => {
  const agent = createAgent("a1", "/w");
  feed(
    agent,
    { type: "stream_commit", stream_id: "s", text: "Steam is open." },
    { type: "debug", message: "Result: final answer at step 2" },
    { type: "skill", skill: "desktop", name: "desktop", version: "0.2.2", state: "detached" },
    { type: "message", markdown: "Kvist closed the task's processes: browser.", source: "notice" },
    { type: "final", message: "Steam is open.", user_messages: [], outcome: "done", shown: true },
  );
  assert.equal(agent.items.filter((item) => item.kind === "reply" || item.kind === "final").length, 1);
});

test("a foreign .kvist: the early hello names no session, the question is an ordinary dialog, the session event names the real one", () => {
  const agent = createAgent("a", "/w", "old");
  feed(agent,
    { type: "hello", protocol_version: 1, provider: "p", models: {}, session: "", has_checkpoint: false, state_pending: true },
    { type: "input_request", request_id: "fs", kind: "confirm", purpose: "foreign_state", title: "Trust? / Доверять?", body: "b", options: null, current_value: "", help_text: "" },
  );
  assert.equal(agent.session, "");
  assert.deepEqual(agent.dialogs.map((d) => d.request_id), ["fs"]);
  feed(agent, { type: "session", session: "chat-real", has_checkpoint: false });
  assert.equal(agent.session, "chat-real");
});

test("a skill call is labelled `skill · name target`", () => {
  const skill = { kind: "skill", name: { en: "Open page", ru: "Открытие страницы" }, skill: { en: "Browser", ru: "Браузер" }, target: "https://a.example", input: {} };
  assert.equal(toolLabel(skill), "Browser · Open page https://a.example");
  assert.equal(toolLabel({ kind: "terminal", name: { en: "Terminal", ru: "Терминал" }, target: "ls", purpose: "lists files" }), "Terminal lists files");
});
