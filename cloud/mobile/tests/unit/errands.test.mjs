import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { afterTask, monthWords, repeatWords, stateWords } from "../../js/errand-words.js";

test("both pages say the same words", () => {
  const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");
  assert.equal(read("../../js/errand-words.js"), read("../../../workspace/js/errand-words.js"), "copy cloud/mobile/js/errand-words.js to cloud/workspace/js");
});

test("when an errand repeats is said as a person would", () => {
  const say = (repeat) => [repeatWords(repeat, "ru"), repeatWords(repeat, "en")];
  assert.deepEqual(say({ time: "09:00" }), ["Каждый день в 9:00", "Every day at 9:00"]);
  assert.deepEqual(say({ time: "18:30", weekdays: ["mon"] }), ["По понедельникам в 18:30", "On Mondays at 18:30"]);
  assert.deepEqual(say({ time: "10:00", weekdays: ["mon", "wed", "fri"] }), ["По понедельникам, средам и пятницам в 10:00", "On Mondays, Wednesdays and Fridays at 10:00"]);
  assert.deepEqual(say({ time: "09:00", weekdays: ["mon", "tue", "wed", "thu", "fri"] }), ["По будням в 9:00", "On workdays at 9:00"]);
  assert.deepEqual(say({ time: "09:00", every_days: 3, anchor: "2026-12-28" }), ["Раз в 3 дня в 9:00", "Every 3 days at 9:00"]);
  assert.deepEqual(say({ every_minutes: 120 }), ["Раз в 2 часа", "Every 2 hours"]);
  assert.deepEqual(say({ every_minutes: 91 }), ["Раз в 91 минуту", "Every 91 minutes"]);
  assert.deepEqual(say({}), ["Один раз", "Once"]);
});

test("trouble is said before the next time", () => {
  const errand = { next_run: "2026-12-29T03:00:00+00:00", last_status: "skipped", last_reason: "no_hours" };
  assert.match(stateWords(errand, "ru"), /^В последний раз не выполнено: закончилось время работы\. Следующий раз 29 декабря/);
  assert.equal(stateWords({ ...errand, paused: true, next_run: null }, "ru"), "На паузе.");
  assert.match(stateWords({ ...errand, last_status: "failed", last_reason: "crashed" }, "en"), /did not work out/);
});

test("the month's price is said only once it is known", () => {
  assert.equal(monthWords({ month_work_seconds: 0 }, () => "1 ч", "ru"), "");
  assert.equal(monthWords({ month_work_seconds: 5400 }, () => "примерно 1,5 ч работы", "ru"), "В месяц: примерно 1,5 ч работы.");
});

test("one thing is asked after a task, and not for ever", () => {
  const task = { id: 7, status: "done", files_made: 1 };
  assert.equal(afterTask({ me: { memory: "" }, task }), "memory");
  assert.equal(afterTask({ me: { memory: "off" }, task }), "again");
  assert.equal(afterTask({ me: { memory: "on" }, task: { ...task, errand: true } }), "");
  assert.equal(afterTask({ me: { memory: "on" }, task: { ...task, files_made: 0 } }), "");
  const five = ["1", "2", "3", "4", "5"];
  assert.equal(afterTask({ me: { memory: "on" }, task, offered: five }), "");
  assert.equal(afterTask({ me: { memory: "on" }, task, offered: [...five.slice(1), "7"] }), "again");
  assert.equal(afterTask({ me: { memory: "" }, task: { ...task, status: "failed" } }), "");
});
