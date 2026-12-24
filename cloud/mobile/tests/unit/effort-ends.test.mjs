import assert from "node:assert/strict";
import test from "node:test";
import { STOPS, stopOf } from "../../js/effort-ends.js";

test("the ends of the effort dial stand at the track's edges, and are no stops of it", () => {
  assert.deepEqual(["false", "low", "medium", "max", "persistent"].map(stopOf), [0, 0, 1, STOPS.length - 1, STOPS.length - 1]);
  assert.ok(!STOPS.includes("false") && !STOPS.includes("persistent"));
});
