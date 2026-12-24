import assert from "node:assert/strict";
import test from "node:test";
import { greeted, holidayLine, isNewYear } from "../../js/season.js";
import { STARTERS } from "../../js/starters.js";

const day = (month, date) => new Date(2026 + (month === 1 ? 1 : 0), month - 1, date, 12);

test("the New Year days begin on December 20 and end after January 8", () => {
  assert.deepEqual([[12, 19], [12, 20], [12, 31], [1, 1], [1, 8], [1, 9], [6, 25]].map(([m, d]) => isNewYear(day(m, d))),
    [false, true, true, true, true, false, false]);
});

test("the greeting changes with the year and is gone on other days", () => {
  assert.equal(greeted("Что сделать за вас?", "ru", day(12, 31)), "С наступающим! Что сделать за вас?");
  assert.equal(greeted("Что сделать за вас?", "ru", day(1, 1)), "С Новым годом! Что сделать за вас?");
  assert.equal(greeted("What can I do for you?", "en", day(1, 9)), "What can I do for you?");
});

test("every occupation has a holiday line, only on these days", () => {
  for (const { id } of STARTERS) {
    assert.ok(holidayLine(id, day(12, 25)).ru && holidayLine(id, day(12, 25)).en, id);
    assert.equal(holidayLine(id, day(3, 1)), null);
  }
});
