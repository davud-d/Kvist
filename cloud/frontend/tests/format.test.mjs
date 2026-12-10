import assert from "node:assert/strict";
import { test } from "node:test";
import { balanceSeries, commandLine, diffLines, hoursMinutes, percentLeft, runoutForecast, wholeMinutes } from "../src/js/format.js";

const units = { "units.min": "{m} min", "units.h": "{h} h", "units.hm": "{h} h {m} min" };
const tr = (key, vars) => units[key].replace(/\{(\w+)\}/g, (_, name) => vars[name]);

test("minutes are whole and rounded down", () => {
  assert.equal(wholeMinutes(59), 0);
  assert.equal(wholeMinutes(119), 1);
  assert.equal(wholeMinutes(-5), 0);
  assert.equal(wholeMinutes("bad"), 0);
});

test("hours and minutes", () => {
  assert.equal(hoursMinutes(48 * 60 + 59, tr), "48 min");
  assert.equal(hoursMinutes(5 * 3600, tr), "5 h");
  assert.equal(hoursMinutes(4 * 3600 + 48 * 60, tr), "4 h 48 min");
});

test("percent left is clamped", () => {
  assert.equal(percentLeft(9000, 18000), 50);
  assert.equal(percentLeft(-10, 18000), 0);
  assert.equal(percentLeft(10, 0), 0);
});

test("command line from argv", () => {
  assert.equal(commandLine({ command: ["pytest", "-k", "a b"] }), 'pytest -k "a b"');
  assert.equal(commandLine({}), "");
});

test("diff lines are typed", () => {
  const lines = diffLines("--- a/x\n+++ b/x\n@@ -1 +1 @@\n-old\n+new\n same\n");
  assert.deepEqual(lines.map((line) => line.kind), ["file", "file", "hunk", "del", "add", "ctx"]);
});

const DAY = 24 * 3600 * 1000;
const iso = (ms) => new Date(ms).toISOString();

// 1 h used over 10 of 30 days with 4 h left: the pace of the whole period carried forward.
const forecast = (extra = {}) => runoutForecast({
  planSeconds: 50 * 3600, balanceSeconds: 4 * 3600, usedSeconds: 3600,
  periodStart: iso(0), periodEnd: iso(30 * DAY), nowMs: 10 * DAY, ...extra,
});

test("a runout is not guessed without a pace", () => {
  assert.equal(forecast({ usedSeconds: 0 }), null);
  assert.equal(forecast({ planSeconds: 0 }), null);
  assert.equal(forecast({ nowMs: 30 * 60 * 1000 }), null);
});

test("an empty balance says so", () => {
  const empty = forecast({ balanceSeconds: 0 });
  assert.equal(empty.tone, "empty");
  assert.equal(empty.at, null);
  assert.equal(empty.total, 3600);
});

test("a pace that lasts past the next charge is plenty", () => {
  const result = forecast({ balanceSeconds: 10 * 3600 });
  assert.equal(result.tone, "plenty");
  assert.ok(result.at > 30 * DAY); // 10 h left, 1 h a day: another 100 days
  assert.equal(result.projected, 3 * 3600); // ten days of thirty would use 3 h of the 14 h left
});

test("a runout just before the charge is tight", () => {
  const result = runoutForecast({
    planSeconds: 50 * 3600, usedSeconds: 4 * 3600, balanceSeconds: 0.78 * 3600,
    periodStart: iso(0), periodEnd: iso(30 * DAY), nowMs: 25 * DAY,
  });
  assert.equal(result.tone, "tight"); // 4.875 days of pace from day 25: three hours before the charge
});

test("a runout well before the charge is early", () => {
  const result = runoutForecast({
    planSeconds: 50 * 3600, usedSeconds: 4 * 3600, balanceSeconds: 0.6 * 3600,
    periodStart: iso(0), periodEnd: iso(30 * DAY), nowMs: 25 * DAY,
  });
  assert.equal(result.tone, "early");
});

test("the balance is walked back from now through the feed", () => {
  // Newest first, as the feed lists it: a task used 1 h on day 3, 10 h were bought on day 2,
  // a task used 2 h on day 1, the plan's 50 h were granted at the start.
  const feed = [
    { kind: "usage", seconds: -3600, at: iso(3 * DAY) },
    { kind: "purchase", seconds: 36000, at: iso(2 * DAY) },
    { kind: "usage", seconds: -7200, at: iso(1 * DAY) },
    { kind: "grant", seconds: 50 * 3600, at: iso(0) },
  ];
  const { points, after } = balanceSeries({ feed, balanceSeconds: 57 * 3600, periodStart: iso(0), nowMs: 4 * DAY });
  assert.deepEqual(feed.map((row) => after.get(row) / 3600), [57, 58, 48, 50]);
  assert.deepEqual(points.map((point) => point.seconds / 3600), [0, 0, 50, 50, 48, 48, 58, 58, 57, 57]);
  assert.equal(points.at(-1).at, 4 * DAY);
  assert.equal(points[0].at, 0);
});

test("a balance never draws below zero", () => {
  const feed = [{ kind: "usage", seconds: -7200, at: iso(DAY) }];
  const { points } = balanceSeries({ feed, balanceSeconds: 0, periodStart: iso(0), nowMs: 2 * DAY });
  assert.ok(points.every((point) => point.seconds >= 0));
});

test("a period that will use under a third suggests a lower plan", () => {
  const base = {
    planSeconds: 50 * 3600, usedSeconds: 3600, balanceSeconds: 49 * 3600,
    periodStart: iso(0), periodEnd: iso(30 * DAY), nowMs: 25 * DAY,
  };
  const lower = runoutForecast({ ...base, lowerable: true });
  assert.equal(lower.tone, "lower");
  assert.equal(lower.at, 30 * DAY); // the next charge, not a date past it
  assert.equal(lower.projected, (3600 * 30) / 25);
  assert.equal(lower.total, 50 * 3600);
  assert.equal(runoutForecast(base).tone, "plenty"); // Start has no cheaper paid plan below it
});
