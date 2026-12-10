import assert from "node:assert/strict";
import test from "node:test";
import { pointAt, wheelSteps } from "../js/panels/screen.js";

test("a click lands on the screen picture as drawn, bars excluded", () => {
  // A 1920x1080 screen drawn into a 400x400 box: 400x225 with bars of 87.5 px above and below.
  const rect = { left: 0, top: 0, width: 400, height: 400 };
  const natural = { width: 1920, height: 1080 };
  assert.deepEqual(pointAt(rect, natural, 200, 200), { x: 0.5, y: 0.5 });
  assert.equal(pointAt(rect, natural, 200, 40), null, "a click on a bar is no click on the page");
  assert.deepEqual(pointAt(rect, natural, 0, 87.5), { x: 0, y: 0 });
});

test("wheel pixels become notches, never zero for a real turn", () => {
  assert.equal(wheelSteps(0), 0);
  assert.equal(wheelSteps(3), 1);
  assert.equal(wheelSteps(-210), -2);
});
