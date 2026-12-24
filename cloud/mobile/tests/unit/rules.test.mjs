import assert from "node:assert/strict";
import { test } from "node:test";
import { appleFirst, banner, cannotRun, hoursLow, leftSeconds, listItem, lockCountry, machineState, mayJoke, paymentProblem, resumeWay,
  switchedNotice, timeUpDue, timeUpKey, visibleStarters, justPaid, keyIsStale } from "../../js/rules.js";

const ready = () => ({
  ready: true,
  sub: { status: "active", plan: "start", balance_seconds: 40 * 3600, plan_seconds: 50 * 3600 },
  key: { set: true },
  projects: [{ id: 1 }],
  machines: [{ display_status: "ready" }],
});

test("what blocks a message, in order", () => {
  assert.equal(cannotRun({ sub: null }), "no_subscription");
  assert.equal(cannotRun({ sub: { status: "none" } }), "no_subscription");
  assert.equal(cannotRun({ sub: { status: "active", balance_seconds: 0 }, key: { set: true } }), "no_hours");
  assert.equal(cannotRun({ sub: { status: "active", balance_seconds: 5 }, key: { set: false } }), "no_key");
  assert.equal(cannotRun({ sub: { status: "active", balance_seconds: 5 }, key: { set: false, provider: "chatgpt" } }), "chatgpt_login");
  assert.equal(cannotRun(ready()), null);
});

test("the machine in one word", () => {
  assert.equal(machineState([]), "none");
  assert.equal(machineState([{ display_status: "waiting_for_you" }]), "working");
  assert.equal(machineState([{ display_status: "sleeping" }]), "asleep");
  assert.equal(machineState([{ display_status: "ready", updating: true }]), "updating");
});

test("work is low under ten minutes of it, or a fifth of the trial, never when out or unmetered", () => {
  assert.equal(hoursLow({ status: "active", balance_seconds: 500, plan_seconds: 180000 }), true);
  assert.equal(hoursLow({ status: "active", balance_seconds: 20000, plan_seconds: 180000 }), false);
  assert.equal(hoursLow({ status: "active", balance_seconds: 17000, plan_seconds: 180000 }), true);
  assert.equal(hoursLow({ status: "trialing", balance_seconds: 3000, plan_seconds: 4500 }), false);
  assert.equal(hoursLow({ status: "trialing", balance_seconds: 800, plan_seconds: 4500 }), true);
  // Five minutes of wallet is one minute of work at five to one: low, though the wallet looks like plenty.
  assert.equal(hoursLow({ status: "active", balance_seconds: 20 * 60, plan_seconds: 20 * 60, coef: 5 }), true);
  assert.equal(hoursLow({ status: "active", balance_seconds: 0, plan_seconds: 180000 }), false);
  assert.equal(hoursLow({ status: "active", balance_seconds: 5, plan_seconds: 0, unmetered: true }), false);
});

test("a built-in model is not a missing key", () => {
  assert.equal(cannotRun({ sub: { status: "trialing", balance_seconds: 5 }, key: { set: false, builtin: true } }), null);
});

test("one banner, the most urgent", () => {
  assert.equal(banner({ account: ready() }), null);
  assert.equal(banner({ account: ready(), link: "down" }).id, "link");
  assert.equal(banner({ account: { ...ready(), sub: null } }).action, "plans");
  assert.equal(banner({ account: { ...ready(), key: { set: false } } }).action, "key");
  const paused = banner({ account: ready(), task: { status: "paused", reason: "hours_exhausted" } });
  assert.equal(paused.text, "pause hours_exhausted");
  assert.equal(banner({ account: ready(), task: { status: "paused", reason: "something new" } }).text, "pause user");
  assert.equal(banner({ account: { ...ready(), machines: [{ display_status: "waking" }] } }).id, "machine");
  assert.equal(banner({ account: { ...ready(), ready: false } }), null, "nothing is said before the account has loaded");
});

test("a session as the list shows it", () => {
  const item = listItem({ id: 4, public_id: "abc", project_id: 2, goal: "Fix the bug\nmore", status: "running", created_at: "2026-11-24T10:00:00Z" });
  assert.equal(item.title, "Fix the bug");
  assert.equal(item.projectId, "2");
  assert.equal(item.working, true);
  assert.equal(listItem({ id: 1, public_id: "x", goal: "g", title: "Mine", status: "done" }).title, "Mine");
});

test("payment problems have words of their own; a closed sheet is not a problem", () => {
  assert.equal(paymentProblem({ code: "card_declined" }), "pay declined");
  assert.equal(paymentProblem({ code: "wallet_cancelled" }), "");
  assert.equal(paymentProblem({ code: "who knows" }), "pay failed");
});

test("a failure the person can fix says how", () => {
  assert.equal(banner({ account: ready(), task: { status: "failed", reason: "repo_access" } }).text, "banner failed repo_access");
  assert.equal(banner({ account: ready(), task: { status: "failed", reason: "crashed" } }).text, "banner failed");
});

// -- the fix round ---------------------------------------------------------------------------------------------------

const paused = (extra = {}) => ({ id: 7, status: "paused", reason: "hours_exhausted", paused_at: "2026-12-20T10:00:00Z", ...extra });

test("H3: the time-up sheet waits for the balance to be read again, and opens when it is really out", async () => {
  // The task says "paused" before the page's balance has caught up: the old check looked at the stale balance and gave up.
  const account = { sub: { status: "active", balance_seconds: 600 }, key: { set: true } };
  const reread = async () => { account.sub = { status: "active", balance_seconds: 0 }; };
  assert.equal(await timeUpDue(paused(), account, reread, []), "7:2026-12-20T10:00:00Z");
});

test("H3: no sheet when the person has paid meanwhile, for another pause reason, or for a pause already told", async () => {
  const account = { sub: { status: "active", balance_seconds: 600 }, key: { set: true } };
  const noop = async () => {};
  assert.equal(await timeUpDue(paused(), account, noop, []), "", "time is left");
  account.sub.balance_seconds = 0;
  assert.equal(await timeUpDue(paused({ reason: "user" }), account, noop, []), "");
  assert.equal(await timeUpDue({ id: 7, status: "running" }, account, noop, []), "");
  assert.equal(await timeUpDue(paused(), account, noop, [timeUpKey(paused())]), "", "told once for this pause");
  assert.notEqual(timeUpKey(paused()), timeUpKey(paused({ paused_at: "2026-12-21T10:00:00Z" })), "a second pause of the task is a new event");
});

test("Continue on a task that ran out of time offers to pay instead of answering 402", () => {
  const out = { sub: { status: "active", balance_seconds: 0 }, key: { set: true } };
  const funded = { sub: { status: "active", balance_seconds: 900 }, key: { set: true } };
  assert.equal(resumeWay(paused(), out), "pay");
  assert.equal(resumeWay(paused(), funded), "resume");
  assert.equal(resumeWay({ status: "running" }, out), "");
});

test("M2: the drawer's strip counts work, not the wallet", () => {
  assert.equal(leftSeconds({ status: "active", balance_seconds: 4500, coef: 5 }), 900);
  assert.equal(leftSeconds({ status: "active", balance_seconds: 4500, work_seconds_left: 800 }), 800);
  assert.equal(leftSeconds({ status: "none" }), null);
  assert.equal(leftSeconds({ status: "active", unmetered: true, balance_seconds: 1 }), null);
  assert.equal(leftSeconds(null), null);
});

test("M9: a line that works from a photo is shown only when the model sees", () => {
  const lines = [{ ru: "a", photo: true }, { ru: "b", photo: false }];
  assert.deepEqual(visibleStarters(lines, { vision: true }), lines);
  assert.deepEqual(visibleStarters(lines, { vision: false }), [lines[1]]);
  assert.deepEqual(visibleStarters(lines, null), [lines[1]], "an unknown model is not trusted with photos");
});

test("L8: the changing lines start only once there is a task", () => {
  assert.equal(mayJoke({ tasks: [] }), false);
  assert.equal(mayJoke({ tasks: [{ id: 1 }] }), true);
});

test("M4: a lock names its country as the server says it, never as a code", () => {
  assert.equal(lockCountry({ country: "KG", country_name: { ru: "Кыргызстан", en: "Kyrgyzstan" } }, "ru"), "Кыргызстан");
  assert.equal(lockCountry({ country: "KG", country_name: "Kyrgyzstan" }, "en"), "Kyrgyzstan");
  assert.equal(lockCountry({ country: "KG" }, "en"), "", "no name: the plain phrase, not 'KG'");
  assert.equal(lockCountry(null, "en"), "");
});

test("L9: Apple's button goes first only on Apple's platform", () => {
  assert.equal(appleFirst("ios", ""), true);
  assert.equal(appleFirst("web", "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Safari/604.1"), true);
  assert.equal(appleFirst("android", "Mozilla/5.0 (Linux; Android 14; Pixel 7) Chrome/120"), false);
  assert.equal(appleFirst("web", "Mozilla/5.0 (X11; Linux x86_64) Firefox/120"), false);
});

test("M5: the switch to the default model is said once, naming both models", () => {
  const key = { model_id: "deepseek-flash", label: "DeepSeek Flash", switched_from: { model_id: "claude-haiku", label: "Claude", reason: "region" } };
  const found = switchedNotice(key, []);
  assert.equal(found.id, "switched");
  assert.deepEqual(found.params, { from: "Claude", to: "DeepSeek Flash" });
  assert.equal(switchedNotice(key, [found.seenKey]), null, "once told, never again");
  assert.equal(switchedNotice({ ...key, switched_from: undefined }, []), null, "no switch, no notice");
  assert.equal(switchedNotice({ ...key, switched_from: { ...key.switched_from, reason: "other" } }, []), null);
  const account = { ...ready(), key: { ...ready().key, ...key } };
  assert.equal(banner({ account }).id, "switched");
  assert.equal(banner({ account, seen: [found.seenKey] }), null);
});

test("one banner at a time: running out of time outranks the model switch", () => {
  const account = { ...ready(), sub: { status: "active", balance_seconds: 0 }, key: { set: true, model_id: "b", label: "B", switched_from: { model_id: "a", label: "A", reason: "region" } } };
  assert.equal(banner({ account }).id, "hours");
});

const bought = { status: "active", plan: "start", coef: 5, plan_seconds: 180000, balance_seconds: 180000, work_seconds_left: 36000, period_start: "2026-12-25T10:00:00+00:00" };
const kvistModel = { set: true, builtin: true, provider: "kvist", model_id: "deepseek-flash" };

test("a key read before the payment became the plan is read again, a real gap is not asked for forever", () => {
  const none = { set: false, provider: "", chatgpt_state: "" };
  assert.equal(keyIsStale(bought, none), true);
  assert.equal(keyIsStale({ status: "none" }, none), false);
  assert.equal(keyIsStale({ ...bought, unmetered: true }, none), false);
  assert.equal(keyIsStale(bought, { ...none, provider: "chatgpt" }), false);
  assert.equal(keyIsStale(bought, kvistModel), false);
});

test("a plan just paid for is welcomed until its first task, and only on Kvist's own model", () => {
  assert.equal(justPaid({ sub: bought, key: kvistModel, tasks: [{ created_at: "2026-12-24T10:00:00+00:00" }] }), true);
  assert.equal(justPaid({ sub: bought, key: kvistModel, tasks: [{ created_at: "2026-12-25T10:05:00+00:00" }] }), false);
  assert.equal(justPaid({ sub: { ...bought, coef: 1 }, key: { set: true, builtin: false, provider: "openai" }, tasks: [] }), false);
  assert.equal(justPaid({ sub: { ...bought, status: "trialing" }, key: kvistModel, tasks: [] }), false);
});
