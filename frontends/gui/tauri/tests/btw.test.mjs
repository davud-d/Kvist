// `/btw` (docs/UI_API.md §7): the slot an agent keeps beside its feed.
// Run: node --test frontends/gui/tauri/tests
import assert from "node:assert/strict";
import test from "node:test";

import { ask, close, createSlot, receive, sideQuestion } from "../ui/js/btw.js";
import { createAgent, reduce } from "../ui/js/reducer.js";
import { createMock } from "../ui/js/mock-core.js";

const btw = (btw_id, state, text = "") => ({ type: "btw", btw_id, question: "q", state, text });
const result = (ok, message, btw_id) => ({ type: "command_result", name: "btw", ok, message, effects: btw_id ? { btw_id } : {} });

test('a "/btw" line is told from other lines', () => {
  assert.equal(sideQuestion("/btw how is it\ngoing "), "how is it\ngoing");
  assert.equal(sideQuestion("/иец как дела"), "как дела");
  assert.equal(sideQuestion("/btw"), "");
  for (const text of ["/btwx", "see /btw", "/new"]) assert.equal(sideQuestion(text), null, text);
});

test("a second question stops the first, whose late lines are ignored", () => {
  const slot = createSlot();
  ask(slot, "first", "s");
  receive(slot, btw("1", "started"));
  receive(slot, btw("1", "delta", "a"));
  assert.equal(ask(slot, "second", "s"), "1");
  receive(slot, btw("1", "delta", "old"));
  receive(slot, btw("2", "started"));
  receive(slot, btw("1", "stopped"));
  receive(slot, result(false, "", "1"));
  receive(slot, btw("2", "delta", "b"));
  receive(slot, btw("2", "done", "b."));
  assert.deepEqual([slot.panel.question, slot.panel.text, slot.panel.status], ["second", "b.", "done"]);
  assert.equal(close(slot), "", "a finished answer needs no stop");
});

test("closed before the start, the answer is stopped as it starts", () => {
  const slot = createSlot();
  ask(slot, "q", "s");
  assert.equal(close(slot), "");
  assert.deepEqual(receive(slot, btw("1", "started")), { stop: "1" });
  assert.equal(slot.panel, null);
});

test("a failure before any btw event is a notice; after it, the panel says why; so does a core that stops", () => {
  const slot = createSlot();
  ask(slot, "q", "s");
  assert.deepEqual(receive(slot, result(false, "needs the program")), { notice: "needs the program" });
  assert.equal(slot.panel, null);
  ask(slot, "q", "s");
  receive(slot, btw("1", "started"));
  receive(slot, result(false, "broke"));
  assert.deepEqual([slot.panel.status, slot.panel.reason], ["failed", "broke"]);
  ask(slot, "q", "s");
  receive(slot, { type: "gone", message: "the core exited" });
  assert.equal(slot.panel.status, "failed");
});

test("btw events add nothing to the feed of a running turn", () => {
  const agent = createAgent("a1", "/w");
  agent.state = "running";
  reduce(agent, btw("1", "started"));
  reduce(agent, btw("1", "done", "x"));
  assert.deepEqual([agent.items.length, agent.state], [0, "running"]);
});

test("the stand-in core answers a side question and stops it", async () => {
  const events = [];
  const mock = createMock((_agent, event) => events.push(event));
  await mock.invoke("agent_send", { id: "a", message: { type: "command", name: "btw", args: ["how"] } });
  await new Promise((resolve) => setTimeout(resolve, 100));
  await mock.invoke("agent_send", { id: "a", message: { type: "btw_stop", btw_id: "btw-1" } });
  await new Promise((resolve) => setTimeout(resolve, 500));
  assert.deepEqual(events.map((event) => event.state), ["started"]);
});
