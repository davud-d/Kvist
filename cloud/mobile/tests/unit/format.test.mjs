import assert from "node:assert/strict";
import { test } from "node:test";
import { clock, dayBucket, duration, localized, madeNames, money, repoLabel, share, wholeMinutes, workSeconds, workTime, workedSeconds } from "../../js/format.js";

test("durations round minutes down, as they are billed", () => {
  assert.equal(wholeMinutes(119), 1);
  assert.equal(duration(4 * 3600 + 48 * 60 + 59, "en"), "4 h 48 min");
  assert.equal(duration(2 * 3600, "ru"), "2 ч");
  assert.equal(duration(59, "en"), "0 min");
  assert.equal(duration(-5, "en"), "0 min");
});

test("a running clock", () => {
  assert.equal(clock(5), "0:05");
  assert.equal(clock(125), "2:05");
  assert.equal(clock(3725), "1:02:05");
});

test("the share of hours left stays between zero and one", () => {
  assert.equal(share(25, 50), 0.5);
  assert.equal(share(-5, 50), 0);
  assert.equal(share(80, 50), 1);
  assert.equal(share(5, 0), 0);
});

test("day buckets", () => {
  const now = new Date(2026, 10, 24, 15, 0);
  assert.equal(dayBucket(new Date(2026, 10, 24, 1, 0).toISOString(), now), "today");
  assert.equal(dayBucket(new Date(2026, 10, 23, 23, 0).toISOString(), now), "yesterday");
  assert.equal(dayBucket(new Date(2026, 10, 20, 9, 0).toISOString(), now), "week");
  assert.equal(dayBucket(new Date(2026, 9, 1).toISOString(), now), "older");
  assert.equal(dayBucket("not a date", now), "older");
});

test("money as the server states it", () => {
  assert.equal(money("39.00", "USD"), "$39");
  assert.equal(money("12.50", "EUR"), "€12.50");
  assert.equal(money("5", "GBP"), "£5");
  assert.equal(money("x", "USD"), "");
  assert.equal(money("100", "RUB"), "100\u00a0₽");
  assert.equal(money("1290.00", "RUB"), "1\u00a0290\u00a0₽");
  assert.equal(money("15.00", "USD"), "$15");
  assert.equal(money("1234567", "USD"), "$1\u00a0234\u00a0567");
  assert.equal(money("1999.5", "USD"), "$1\u00a0999.50");
  assert.equal(money("450", "KGS"), "450\u00a0сом");
  assert.equal(money("7", "XYZ"), "XYZ 7");
});

test("the server's bilingual messages are split by language", () => {
  assert.equal(localized("Start the trial first. / Сначала начните пробный период.", "en"), "Start the trial first.");
  assert.equal(localized("Start the trial first. / Сначала начните пробный период.", "ru"), "Сначала начните пробный период.");
  assert.equal(localized("plain", "ru"), "plain");
});

test("a repository link as owner/repo", () => {
  assert.equal(repoLabel("https://github.com/octo/cat.git"), "octo/cat");
  assert.equal(repoLabel(""), "");
});

test("work left is said in work, rounded down, never claiming more", () => {
  assert.equal(workTime(9 * 3600 + 1800, "en"), "about 9.5 h of work".replace("9.5", "9.5"));
  assert.equal(workTime(12 * 3600 + 3000, "en"), "about 12 h of work");
  assert.equal(workTime(2.5 * 3600, "ru"), "примерно 2,5 ч работы");
  assert.equal(workTime(40 * 60 + 59, "ru"), "примерно 40 минут работы");
  assert.equal(workTime(299, "en"), "under 5 min of work");
  assert.equal(workTime(300, "ru"), "примерно 5 минут работы");
  assert.equal(workTime(1, "en"), "under 5 min of work");
});

test("at nothing left the work is out, not 'under five minutes'", () => {
  assert.equal(workTime(0, "ru"), "время закончилось");
  assert.equal(workTime(-1, "en"), "time is up");
  assert.equal(workTime(undefined, "en"), "time is up");
});

test("Russian minutes agree with their number", () => {
  const say = (n) => workTime(n * 60, "ru");
  assert.equal(say(5), "примерно 5 минут работы");
  assert.equal(say(21), "примерно 21 минута работы");
  assert.equal(say(22), "примерно 22 минуты работы");
  assert.equal(say(11), "примерно 11 минут работы");
  assert.equal(say(14), "примерно 14 минут работы");
  assert.equal(say(31), "примерно 31 минута работы");
  assert.equal(say(54), "примерно 54 минуты работы");
});

test("the Done line names up to two files, then counts the rest", () => {
  assert.deepEqual(madeNames(["out/a.xlsx", "b.pdf", "c/d/e.docx"]), { list: ["a.xlsx", "b.pdf"], more: 1 });
  assert.deepEqual(madeNames(["a.txt"]), { list: ["a.txt"], more: 0 });
  assert.deepEqual(madeNames([]), { list: [], more: 0 });
});

test("the work a task took is its wallet time over the model's rate", () => {
  assert.equal(workedSeconds({ used_seconds: 600 }, { coef: 5 }), 120);
  assert.equal(workedSeconds({ used_seconds: 600 }, { coef: 0 }), 600, "no rate: the wallet's own seconds");
  assert.equal(workedSeconds({ used_seconds: 1 }, { coef: 5 }) < 60, true, "a second of work is under a minute, so the line leaves it out");
  assert.equal(workedSeconds(null, null), 0);
});

test("the server's work left wins; without it the wallet is divided by the rate", () => {
  assert.equal(workSeconds({ status: "active", balance_seconds: 6000, coef: 5, work_seconds_left: 1000 }), 1000);
  assert.equal(workSeconds({ status: "active", balance_seconds: 6000, coef: 5 }), 1200);
  assert.equal(workSeconds({ status: "active", balance_seconds: 6000 }), 6000);
  assert.equal(workSeconds({ status: "none" }), 0);
  assert.equal(workSeconds({ status: "active", balance_seconds: -10 }), 0);
});
