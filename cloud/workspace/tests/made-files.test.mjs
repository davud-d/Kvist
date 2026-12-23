// The files a turn made stand as cards under its answer: only new files, not edits of existing ones, and not a
// file made and deleted again in the same turn. No DOM.
import assert from "node:assert/strict";
import test from "node:test";

import { createAgent, reduce } from "../js/reducer.js";

let next = 0;

function write(agent, tool, path, fileDelta) {
  const id = `c${next++}`;
  reduce(agent, { type: "step", step: next, call_id: id, action_type: tool, action_args: { path } });
  reduce(agent, { type: "action_result", step: next, call_id: id, action_type: tool, ok: true, path, patch: `--- /dev/null\n+++ b/${path}\n@@ -0,0 +1 @@\n+hi`, file_delta: fileDelta });
}

const made = (agent) => agent.items.filter((item) => item.kind === "files");

test("a turn's new files become one card list when the turn ends", () => {
  const agent = createAgent("a", "1");
  write(agent, "write_file", "privet2.txt", { added: 1, removed: 0, created: true, changed: true });
  write(agent, "write_file", "privet3.txt", { added: 1, removed: 0, created: true, changed: true });
  write(agent, "replace_in_file", "privet2.txt", { added: 2, removed: 0, created: true, changed: true });
  write(agent, "replace_in_file", "README.md", { added: 1, removed: 1, created: false, changed: true });
  write(agent, "write_file", "scratch.txt", { added: 1, removed: 0, created: true, changed: true });
  write(agent, "delete_file", "scratch.txt", { added: 0, removed: 0, created: false, changed: false });
  assert.equal(made(agent).length, 0, "nothing is shown while the turn runs");
  reduce(agent, { type: "final", message: "done", shown: true });
  reduce(agent, { type: "turn_end" });

  const [cards] = made(agent);
  assert.deepEqual(cards.files.map((entry) => entry.path), ["privet2.txt", "privet3.txt"]);
  assert.equal(cards.files[0].calls.length, 2, "a later edit of a made file is kept to show with it");
  assert.equal(agent.items.at(-1), cards, "the cards stand after the answer");
});

test("a turn that made nothing adds no cards, and the next turn starts its own list", () => {
  const agent = createAgent("b", "1");
  write(agent, "write_file", "a.txt", { added: 1, removed: 0, created: true, changed: true });
  reduce(agent, { type: "turn_end" });
  reduce(agent, { type: "turn_end" });
  write(agent, "write_file", "b.txt", { added: 1, removed: 0, created: true, changed: true });
  reduce(agent, { type: "turn_end" });
  assert.deepEqual(made(agent).map((item) => item.files.map((entry) => entry.path)), [["a.txt"], ["b.txt"]]);
});

test("events from older cores without file_delta make no cards", () => {
  const agent = createAgent("c", "1");
  write(agent, "write_file", "old.txt", undefined);
  reduce(agent, { type: "turn_end" });
  assert.equal(made(agent).length, 0);
});

test("script-generated decks appear once in replay alongside ordinary files", () => {
  const agent = createAgent("a", "1");
  write(agent, "write_file", "deck.pptx", { created: true, changed: true });
  reduce(agent, { type: "turn_end", presentations: ["deck.pptx", "out/Доклад.ODP", "skip.html"] });
  assert.deepEqual(made(agent)[0].files.map((entry) => entry.path), ["deck.pptx", "out/Доклад.ODP"]);
});

test("preview rejects active content and excessive JPEG dimensions", async () => {
  const { validSlide } = await import("../js/views/slides.js");
  const header = (height) => Buffer.from([255, 216, 255, 192, 0, 17, 8, height, 0, 4, 0, 255, 217]).toString("base64");
  assert.equal(validSlide(header(4)), true);
  assert.equal(validSlide(header(7)), false);
  assert.equal(validSlide("<svg onload='alert(1)'></svg>"), false);
  assert.equal(validSlide("data:text/html;base64,AAAA"), false);
});

test("the paths of the finished turn stay known for the 'Done' line after the cards are made", () => {
  const agent = createAgent("d", "1");
  write(agent, "write_file", "выписка.xlsx", { added: 1, removed: 0, created: true, changed: true });
  reduce(agent, { type: "turn_end" });
  assert.deepEqual(agent.lastMade, ["выписка.xlsx"]);
  reduce(agent, { type: "turn_end" });
  assert.deepEqual(agent.lastMade, [], "a turn that made nothing names nothing");
});
