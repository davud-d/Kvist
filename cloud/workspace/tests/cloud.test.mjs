// The page's pure logic: how tasks become rail rows, what stands in place of the composer, what the
// account can do. No DOM, no network.
import assert from "node:assert/strict";
import test from "node:test";

import { hintsAllowed, justPaid, keyIsStale, pauseMark, lastsWords, lockCountry, lockSentence, trialToastDue, shouldAskEstimate, seesPhotos, usableLines, isFirstTask, regionSwitch, workedFor, workSeconds, workTime, canResume, cannotRun, duration, firstLine, folderOf, isPlumbing, listItem, nameProblem, parseLocation, projectName, projectUrl, repoLabel, sessionUrl, share, suggestedName, tasksOf, warnings, workspaceOf } from "../js/cloud.js";

const say = (key) => key;

test("hours are whole minutes, rounded down, in the person's language", () => {
  assert.equal(duration(0, "en"), "0 min");
  assert.equal(duration(59, "en"), "0 min");
  assert.equal(duration(3600, "en"), "1 h");
  assert.equal(duration(5 * 3600 - 61, "en"), "4 h 58 min");
  assert.equal(duration(2 * 3600 + 60, "ru"), "2 ч 1 мин");
  assert.equal(duration(-500, "en"), "0 min");
});

test("the meter share stays between nothing and everything", () => {
  assert.equal(share(0, 100), 0);
  assert.equal(share(50, 100), 0.5);
  assert.equal(share(500, 100), 1);
  assert.equal(share(-5, 100), 0);
  assert.equal(share(5, 0), 0);
});

test("a repository is shown as owner/repo, the empty folder as nothing", () => {
  assert.equal(repoLabel("https://github.com/anthropics/claude-code.git"), "anthropics/claude-code");
  assert.equal(repoLabel("https://github.com/o/r/"), "o/r");
  assert.equal(repoLabel(""), "");
});

test("tasks group by project and list as sessions named by their id", () => {
  const tasks = [
    { id: 3, public_id: "Xy12_abcDE", goal: "fix it\nmore words", project_id: 7, status: "running", created_at: "2026-11-06T10:00:00" },
    { id: 2, goal: "write notes", project_id: null, status: "done", finished_at: "2026-11-05T10:00:00" },
    { id: 1, goal: "older", project_id: 7, status: "failed" },
  ];
  assert.deepEqual(tasksOf(tasks, "7").map((task) => task.id), [3, 1]);
  assert.deepEqual(tasksOf(tasks, "").map((task) => task.id), [2]);
  assert.equal(workspaceOf(tasks[0]), "7");
  assert.equal(workspaceOf(tasks[1]), "");
  assert.deepEqual(listItem(tasks[0]), { name: "3", public_id: "Xy12_abcDE", title: "fix it", updated_at: "2026-11-06T10:00:00", closed: false });
  assert.equal(listItem(tasks[1]).closed, true);
  assert.equal(firstLine("  one\ntwo"), "one");
});

test("a project is shown by its name; the older tasks have a shared label", () => {
  const projects = [{ id: 7, name: "My app" }];
  assert.equal(projectName("7", projects, "none"), "My app");
  assert.equal(projectName("", projects, "none"), "none");
});

test("project names follow the server's rules, and repeats are caught however they are spelled", () => {
  const projects = [{ id: 1, name: "My app" }];
  for (const name of ["Новый", "site", "a.b_c-d", "x".repeat(60), "日本語"]) assert.equal(nameProblem(name, projects), "", name);
  for (const name of ["My app", "my app", "MY APP", "my-app", " My  app "]) assert.equal(nameProblem(name, projects), "name_taken", name);
  for (const name of ["", "   ", "../x", "a/b", "a\\b", ".hidden", "-x", "x.", "x".repeat(61), "task-7", "Task-12"]) assert.equal(nameProblem(name, projects), "bad_project_name", JSON.stringify(name));
  assert.equal(folderOf("  My   app "), "My-app");
});

test("a repository suggests its name for the project", () => {
  assert.equal(suggestedName("anthropics/claude-code"), "claude-code");
  assert.equal(suggestedName("repo.git"), "repo");
});

test("only a paused task is continued by a button; every other task is continued by writing to it", () => {
  assert.equal(canResume(null), false);
  assert.equal(canResume({ status: "paused" }), true);
  for (const status of ["queued", "starting", "running", "waiting_for_user", "done", "cancelled", "failed"]) assert.equal(canResume({ status }), false);
});

test("a message is held back, with the reason, until the account can run it", () => {
  const ready = { sub: { status: "trialing", balance_seconds: 60 }, key: { set: true } };
  assert.equal(cannotRun(ready), null);
  assert.equal(cannotRun({ ...ready, sub: { status: "none" } }), "no_subscription");
  assert.equal(cannotRun({ ...ready, key: { set: false, provider: "chatgpt" } }), "chatgpt_login");
  assert.equal(cannotRun({ ...ready, key: { set: false, provider: "" } }), "no_key");
  assert.equal(cannotRun({ ...ready, sub: null }), "no_subscription");
  assert.equal(cannotRun({ ...ready, sub: { status: "active", balance_seconds: 0 } }), "no_hours");
  assert.equal(cannotRun({ ...ready, key: { set: false } }), "no_key");
});

test("a session is addressed by its own id, and an address says exactly what it asks for", () => {
  assert.equal(sessionUrl("aB3_xY-9kQ"), "/workspace/s/aB3_xY-9kQ");
  assert.equal(projectUrl(7), "/workspace/p/7");
  assert.deepEqual(parseLocation("/workspace/s/aB3_xY-9kQ2"), { kind: "session", id: "aB3_xY-9kQ2" });
  assert.deepEqual(parseLocation("/workspace/s/aB3_xY-9kQ2/"), { kind: "session", id: "aB3_xY-9kQ2" });
  assert.deepEqual(parseLocation("/workspace/p/12"), { kind: "project", id: "12" });
  assert.deepEqual(parseLocation("/workspace/", "#/tasks/5"), { kind: "task", id: "5" });
  for (const bad of ["/workspace/", "/workspace/s/", "/workspace/s/abc", "/workspace/s/../x", "/workspace/s/a b c d e f", "/workspace/p/x", "/other/s/aB3_xY-9kQ2"]) assert.equal(parseLocation(bad), null, bad);
});

test("what Kvist says about opening or switching a session never reaches the feed, or it would wipe it", () => {
  assert.equal(isPlumbing({ type: "command_result", name: "new", ok: true, effects: { session: "task-7", changed: true } }, false), true);
  assert.equal(isPlumbing({ type: "command_result", name: "session", ok: true }, false), true);
  assert.equal(isPlumbing({ type: "command_result", name: "role", ok: true }, false), false);
  assert.equal(isPlumbing({ type: "session_title", title: "Old name" }, true), true);
  assert.equal(isPlumbing({ type: "hello" }, true), true);
  assert.equal(isPlumbing({ type: "hello" }, false), false);
  assert.equal(isPlumbing({ type: "final" }, true), false);
});

test("warnings come before the trouble: no plan, no hours, few hours, no key, no project, a stopped task", () => {
  const fine = { ready: true, sub: { status: "active", balance_seconds: 4 * 3600, plan_seconds: 5 * 3600 }, key: { set: true }, machine: { display_status: "ready" }, projects: [{ id: 1 }] };
  const ids = (state, agent) => warnings(state, agent).map((item) => item.id);
  assert.deepEqual(ids(fine), []);
  assert.deepEqual(ids({ ...fine, sub: null }), ["no-plan"]);
  assert.deepEqual(ids({ ...fine, sub: { ...fine.sub, balance_seconds: 0 } }), ["no-hours"]);
  assert.deepEqual(ids({ ...fine, sub: { ...fine.sub, balance_seconds: 9 * 60 } }), ["low-hours"]);
  assert.deepEqual(ids({ ...fine, sub: { ...fine.sub, balance_seconds: 0.05 * 5 * 3600 + 4000, plan_seconds: 100 * 3600 } }), ["low-hours"]);
  assert.deepEqual(ids({ ...fine, key: { set: false } }), ["no-key"]);
  // The default project is made by the cloud: no project is not a trouble.
  assert.deepEqual(ids({ ...fine, projects: [] }), []);
  // Few hours is counted in work time on the account's model, not in wallet minutes.
  assert.deepEqual(ids({ ...fine, sub: { ...fine.sub, work_seconds_left: 9 * 60 } }), ["low-hours"]);
  assert.deepEqual(ids({ ...fine, sub: { ...fine.sub, balance_seconds: 4 * 3600, work_seconds_left: 3 * 3600 } }), []);
  assert.deepEqual(ids({ ...fine, ready: false, projects: [] }), []);
  assert.deepEqual(ids({ ...fine, machine: { display_status: "error", detail: "x" } }), ["machine-error"]);
  // A machine on its first boot says so, instead of letting the silence look like a fault.
  assert.deepEqual(ids({ ...fine, machine: { display_status: "creating" } }), ["machine-preparing"]);
  assert.deepEqual(ids({ ...fine, machine: { display_status: "waking" } }), []);
  // A person cannot act on a code: a known one gets a sentence of its own and a retry, with the code kept in it.
  const trouble = (detail) => warnings({ ...fine, machine: { display_status: "error", detail } })[0];
  assert.deepEqual([trouble("wake_failed").text, trouble("wake_failed").value, trouble("wake_failed").action],
    ["warn machine wake_failed", "wake_failed", "machine"]);
  assert.equal(trouble("create_failed").action, undefined);
  assert.equal(trouble("something_new").text, "warn machine error");
  assert.deepEqual(ids(fine, { cloud: { status: "paused", reason: "hours_exhausted" } }), ["paused-hours_exhausted"]);
  assert.deepEqual(ids(fine, { cloud: { status: "paused", reason: "user" } }), []);
  assert.deepEqual(ids(fine, { cloud: { status: "failed", reason: "agent_error" } }), ["failed"]);
  assert.equal(warnings({ ...fine, sub: { ...fine.sub, balance_seconds: 0 } })[0].level, "error");
  assert.deepEqual(warnings(fine, null, [{ id: "session-missing", level: "error", text: "x" }]).map((item) => item.id), ["session-missing"]);
});

test("work time is said as a person reads it, rounded down, in both languages", () => {
  assert.equal(workTime(4 * 60 + 59, "en"), "under 5 min");
  assert.equal(workTime(40 * 60 + 30, "en"), "about 40 min");
  assert.equal(workTime(40 * 60, "ru"), "примерно 40 мин");
  assert.equal(workTime(2.5 * 3600 + 100, "en"), "about 2.5 h");
  assert.equal(workTime(2.5 * 3600 + 100, "ru"), "примерно 2,5 ч");
  assert.equal(workTime(9.9 * 3600, "en"), "about 9.5 h");
  assert.equal(workTime(12.9 * 3600, "en"), "about 12 h");
  assert.equal(workTime(-5, "ru"), "время закончилось");
  assert.equal(workTime(0, "en"), "time is up");
  assert.equal(workTime(30, "ru"), "меньше 5 мин");
});

test("the server's one-time switch notice becomes the region banner, and nothing without it", () => {
  const key = { set: true, builtin: true, model_id: "ds", label: "DeepSeek V4.1 Flash", switched_from: { model_id: "claude", label: "Claude Haiku", reason: "region" } };
  assert.deepEqual(regionSwitch(key), { vendor: "Claude Haiku", to: "DeepSeek V4.1 Flash" });
  assert.equal(regionSwitch({ ...key, switched_from: undefined }), null);
  assert.deepEqual(regionSwitch({ ...key, switched_from: { label: "GPT-6.2 Sol", reason: "gone" } }), { vendor: "GPT-6.2 Sol", to: "DeepSeek V4.1 Flash", gone: true });
  assert.equal(regionSwitch({ ...key, switched_from: { label: "X", reason: "other" } }), null);
  assert.equal(regionSwitch({ set: true, provider: "openai" }), null);
  assert.equal(warnings({ ready: true, sub: { status: "active", balance_seconds: 9e4, plan_seconds: 1e5 }, key, machine: { display_status: "ready" }, regionSwitch: { vendor: "Anthropic", to: "X" } })[0].action, "model");
});

test("a terms_required answer sends the person to the consent screen, which brings them back to this address", async () => {
  const { api, ApiError } = await import("../js/cloud.js");
  const sent = [];
  const before = { fetch: globalThis.fetch, location: globalThis.location };
  globalThis.location = { assign: (to) => sent.push(to), pathname: "/workspace/s/abc123" };
  globalThis.fetch = async () => ({ ok: false, status: 403, json: async () => ({ error: { code: "terms_required", message: "x" } }) });
  try {
    await assert.rejects(api("/api/me"), (error) => error instanceof ApiError && error.code === "terms_required");
    assert.deepEqual(sent, ["/start?next=%2Fworkspace%2Fs%2Fabc123"]);
  } finally {
    globalThis.fetch = before.fetch;
    globalThis.location = before.location;
  }
});

test("how long Kvist worked is work time, not wallet time, and never '0 min'", () => {
  const sub = { coef: 5 };
  assert.equal(workSeconds(3000, sub), 600);
  assert.equal(workedFor(3000, sub, "en"), "10 min");
  assert.equal(workedFor(1, { coef: 5 }, "ru"), "меньше минуты");
  assert.equal(workedFor(100, undefined, "en"), "1 min", "an older server without coef is shown as it is");
});

test("until the first task the field says nothing funny, even on a second visit", () => {
  assert.equal(isFirstTask({ ready: true, tasks: [] }), true);
  assert.equal(isFirstTask({ ready: false, tasks: [] }), false, "an account not yet loaded is not a first task");
  assert.equal(hintsAllowed({ ready: true, tasks: [] }, true), false);
  assert.equal(hintsAllowed({ ready: true, tasks: [{}] }, true), true);
  assert.equal(hintsAllowed({ ready: true, tasks: [{}] }, false), false);
});

test("photo starting lines are offered only where the model can see photos", () => {
  const models = [{ id: "flash", vision: false }, { id: "sonnet", vision: true }];
  const lines = [{ ru: "a", photo: true }, { ru: "b", photo: false }];
  assert.deepEqual(usableLines(lines, { builtin: true, model_id: "flash" }, models).map((line) => line.ru), ["b"]);
  assert.deepEqual(usableLines(lines, { builtin: true, model_id: "sonnet" }, models).length, 2);
  assert.equal(seesPhotos({ builtin: true, model_id: "unlisted" }, models), false, "an unknown built-in model is not promised to see");
  assert.equal(seesPhotos({ set: true, provider: "openai" }, models), true);
});

test("the estimate question comes after three done tasks, once for each, and never after three answers", () => {
  const done = (id, human_estimate = "") => ({ id, status: "done", human_estimate });
  const three = [done(1), done(2), done(3)];
  assert.equal(shouldAskEstimate([done(1), done(2)], done(2), new Set()), false, "too early");
  assert.equal(shouldAskEstimate(three, three[2], new Set()), true);
  assert.equal(shouldAskEstimate(three, three[2], new Set(["3"])), false, "once for a task");
  const answered = [done(1, "1h"), done(2, "10m"), done(3, "unknown"), done(4)];
  assert.equal(shouldAskEstimate(answered, answered[3], new Set()), false, "three answers are enough");
});

test("the trial toast is due once, only on a trial that still has time", () => {
  assert.equal(trialToastDue({ status: "trialing", balance_seconds: 900 }, null), true);
  assert.equal(trialToastDue({ status: "trialing", balance_seconds: 900 }, "1"), false);
  assert.equal(trialToastDue({ status: "trialing", balance_seconds: 0 }, null), false);
  assert.equal(trialToastDue({ status: "active", balance_seconds: 900 }, null), false);
});

test("the words on the first path have English, not their Russian keys", async () => {
  const { lang, t } = await import("../js/i18n.js");
  const before = lang.current;
  lang.current = "en";
  try {
    for (const key of ["cancel", "settings", "send", "stop", "save", "buy hours", "start trial"]) {
      assert.notEqual(t(key), key, key);
    }
  } finally {
    lang.current = before;
  }
});

test("a lock names the country that closed it, by its name, and drops the brackets when it has none", () => {
  const rule = "{vendor} does not allow this country ({country}). It is {vendor}'s rule.";
  assert.equal(lockSentence(rule, "Anthropic", { country: "KG", country_name: "Kyrgyzstan" }, "en"), "Anthropic does not allow this country (Kyrgyzstan). It is Anthropic's rule.");
  assert.equal(lockCountry({ country: "KG", country_name: { ru: "Киргизия", en: "Kyrgyzstan" } }, "ru"), "Киргизия");
  assert.equal(lockSentence(rule, "Anthropic", { country: "KG" }, "en"), "Anthropic does not allow this country. It is Anthropic's rule.", "never a raw ISO code");
});

test("a model with no time left says so instead of 'lasts 0 min'", () => {
  const say = (key) => ({ "model lasts": "lasts {time}", "model lasts none": "time is up" })[key];
  assert.equal(lastsWords(0, say), "time is up");
  assert.equal(lastsWords(3 * 3600, say), "lasts about 3 h");
});

test("a second pause of the same task is a new event for the time-up window", () => {
  const first = { id: 3, paused_at: "2026-12-20T10:00:00Z" };
  const second = { id: 3, paused_at: "2026-12-20T15:30:00Z" };
  assert.notEqual(pauseMark(first), pauseMark(second));
  assert.equal(pauseMark(first), pauseMark({ ...first }), "the same pause redrawn is the same event");
});

test("a paid plan with its time out is sent where time is sold: the plans page would only send it back", async () => {
  const { timeShop } = await import("../js/cloud.js");
  const before = globalThis.location;
  globalThis.location = { pathname: "/workspace/" };
  try {
    assert.equal(timeShop({ status: "active", balance_seconds: 0 }), "/dashboard");
    assert.equal(timeShop({ status: "trialing", balance_seconds: 0 }), "/start?next=%2Fworkspace%2F");
    assert.equal(timeShop({ status: "none" }), "/start?next=%2Fworkspace%2F");
    assert.equal(timeShop(null), "/start?next=%2Fworkspace%2F");
  } finally {
    globalThis.location = before;
  }
});

test("a plan on the person's own machine has no meter: its zero is not 'time is up'", () => {
  const remote = { status: "active", unmetered: true, balance_seconds: 0, work_seconds_left: 0, plan_seconds: 0 };
  const state = { ready: true, sub: remote, key: { set: true }, machine: { display_status: "ready" }, projects: [] };
  assert.equal(cannotRun(state), null);
  assert.deepEqual(warnings(state).map((item) => item.id), []);
  assert.equal(cannotRun({ ...state, sub: { ...remote, unmetered: false } }), "no_hours");
});

test("the wallet's last seconds are 'under 5 min', not 'time is up' while Kvist can still run", () => {
  const sub = { status: "trialing", coef: 5, balance_seconds: 4, work_seconds_left: 0, plan_seconds: 4500 };
  const low = warnings({ ready: true, sub, key: { set: true }, machine: { display_status: "ready" } }).find((item) => item.id === "low-hours");
  assert.match(low.value, /5/);
});

test("an account that did not load is asked for again, never shown as one with no plan and no key", async () => {
  const { account, loadAccount } = await import("../js/cloud.js");
  const before = globalThis.fetch;
  globalThis.fetch = async (path) => (path === "/api/ledger" ? { ok: false, status: 500, json: async () => ({}) }
    : { ok: true, status: 200, json: async () => (path === "/api/me" ? { id: 1, terms_accepted: true } : []) });
  try {
    await assert.rejects(loadAccount(), (error) => error.status === 0);
    assert.equal(account.ready, false);
  } finally {
    globalThis.fetch = before;
  }
});

test("every reason the server stops a task for is said in words, not by its code", async () => {
  const { readFileSync } = await import("node:fs");
  const { lang, t } = await import("../js/i18n.js");
  const server = readFileSync(new URL("../../backend/kvist_cloud/tasks.py", import.meta.url), "utf8");
  const reasons = [...server.match(/PAUSE_REASONS = frozenset\(([^)]*)\)/)[1].matchAll(/"([a-z_]+)"/g)].map((found) => found[1]);
  assert.ok(reasons.length > 5);
  const before = lang.current;
  try {
    for (lang.current of ["en", "ru"]) {
      for (const reason of reasons) assert.notEqual(t(`pause: ${reason}`), `pause: ${reason}`, `${lang.current}: ${reason}`);
    }
  } finally {
    lang.current = before;
  }
});

test("a built-in model that was switched off asks for another model, never for a key", () => {
  const state = { ready: true, sub: { status: "active", balance_seconds: 9e4, plan_seconds: 1e5 }, key: { set: false, builtin: true, provider: "kvist", model_id: "gone" }, machine: { display_status: "ready" } };
  assert.equal(cannotRun(state), "model_unavailable");
  assert.deepEqual(warnings(state).map((item) => [item.id, item.action]), [["model-unavailable", "model"]]);
  assert.equal(cannotRun({ ...state, key: { set: false } }), "no_key");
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
