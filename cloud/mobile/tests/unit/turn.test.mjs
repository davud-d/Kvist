// A finished turn folds into one block over its final report.
import assert from "node:assert/strict";
import test from "node:test";

import { createFeed, reduce } from "../../js/feed.js";
import { feedBlocks } from "../../js/web/feed.js";

const turn = [
  { type: "user", text: "go", at: 100 },
  { type: "step", step: 1, call_id: "a", action_type: "run_shell", action_args: {}, at: 110 },
  { type: "action_result", step: 1, call_id: "a", ok: true, at: 120 },
  { type: "artifact", name: "a.png", mime: "image/png", path: "a.png", at: 121 },
];
const play = (events) => {
  const feed = createFeed();
  for (const event of events) reduce(feed, event, { replay: true });
  return feedBlocks(feed.items);
};

test("the final report folds what led to it, and says how long it took", () => {
  const blocks = play([...turn, { type: "final", message: "Done.", at: 225 }]);
  assert.deepEqual(blocks.map((b) => b.kind), ["user", "turn", "artifact", "final"]);
  assert.equal(blocks[1].seconds, 125);
});

test("a report that was streamed folds the turn too", () => {
  const blocks = play([...turn, { type: "stream_commit", stream_id: "s", text: "Done.", at: 200 },
    { type: "final", message: "Done.", shown: true, at: 201 }]);
  assert.deepEqual(blocks.map((b) => b.kind), ["user", "turn", "artifact", "reply"]);
  assert.equal(blocks[1].seconds, 101);
});

test("a running turn and a paused one stay open", () => {
  assert.equal(play(turn).some((b) => b.kind === "turn"), false);
  assert.equal(play([...turn, { type: "final", message: "Paused.", paused: true, at: 130 }]).some((b) => b.kind === "turn"), false);
});
