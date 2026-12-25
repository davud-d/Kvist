import assert from "node:assert/strict";
import test from "node:test";
import { fieldAt, pointAt, typedSince, wheelSteps } from "../js/live-screen.js";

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

test("a finger near a field of the page opens the keyboard for it", () => {
  const fields = [{ x: 0.1, y: 0.3, w: 0.8, h: 0.05, kind: "tel" }, { x: 0.1, y: 0.5, w: 0.8, h: 0.05, kind: "code" }];
  assert.equal(fieldAt(fields, { x: 0.5, y: 0.32 }).kind, "tel");
  assert.equal(fieldAt(fields, { x: 0.5, y: 0.558 }).kind, "code", "fingers are wide");
  assert.equal(fieldAt(fields, { x: 0.5, y: 0.42 }), null);
  assert.equal(fieldAt(undefined, { x: 0.5, y: 0.42 }), null, "an older Kvist names no fields");
});

test("what a phone's keyboard did to its field becomes keys and text", () => {
  const back = [{ t: "key", key: "Backspace", down: true }, { t: "key", key: "Backspace", down: false }];
  const kept = "\u200b";
  assert.deepEqual(typedSince(kept, `${kept}5`), [{ t: "text", text: "5" }]);
  assert.deepEqual(typedSince(`${kept}55`, `${kept}5`), back);
  assert.deepEqual(typedSince(kept, ""), back, "Backspace in an empty field reaches the page too");
  assert.deepEqual(typedSince(`${kept}привт`, `${kept}привет`), [...back, { t: "text", text: "ет" }], "the keyboard corrected the word");
  assert.deepEqual(typedSince(kept, "493817"), [...back, { t: "text", text: "493817" }], "a code filled in from a message");
  assert.deepEqual(typedSince(`${kept}5`, `${kept}5`), []);
});
