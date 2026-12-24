import assert from "node:assert/strict";
import test from "node:test";
import { magnet, rubber } from "../../js/effort-track.js";
import { STOPS, stopOf } from "../../js/effort-ends.js";

test("the ends of the effort dial stand at the track's edges, and are no stops of it", () => {
  assert.deepEqual(["false", "low", "medium", "max", "persistent"].map(stopOf), [0, 0, 1, STOPS.length - 1, STOPS.length - 1]);
  assert.ok(!STOPS.includes("false") && !STOPS.includes("persistent"));
});

test("the thumb is drawn to a stop near it and still gets across between two", () => {
  assert.equal(magnet(2), 2);
  assert.ok(Math.abs(magnet(2.2) - 2) < 0.12, "close to a stop it hardly leaves it");
  assert.ok(Math.abs(magnet(2.4999) - magnet(2.5001)) < 0.01, "halfway there is no jump");
  for (let at = 0; at < 4; at += 0.05) assert.ok(magnet(at + 0.05) >= magnet(at));
});

test("an end gives less the more it is pulled", () => {
  assert.equal(rubber(0), 0);
  assert.ok(rubber(10) > rubber(40) - rubber(30));
  assert.ok(rubber(10_000) < 26);
});
