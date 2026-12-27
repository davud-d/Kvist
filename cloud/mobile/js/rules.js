// What the account's state means for the person: can a message be sent, what is the machine doing, what to
// say before it bites. Pure (no DOM, no fetch); the state is whatever account.js has loaded.

import { workSeconds, workTime } from "./format.js";

export const FINISHED = new Set(["done", "cancelled", "failed"]);
export const WORKING = new Set(["queued", "starting", "running"]);

// Under ten minutes of work, or what is left of the trial under a fifth (a paid plan: a tenth), is "running out".
const LOW_WORK_SECONDS = 10 * 60;
const LOW_SHARE = 0.1;
const LOW_TRIAL_SHARE = 0.2;

/** Remote works on the person's own machine and is not counted in hours, except on Kvist's own models: those run on bought packs. */
const timeIsOut = ({ sub, key }) => sub.balance_seconds <= 0 && (!sub.unmetered || Boolean(key?.builtin));

/** The reason a message cannot be sent yet, from what the account looks like; null when it can. */
export function cannotRun(account) {
  if (!account.sub || account.sub.status === "none") return "no_subscription";
  if (timeIsOut(account)) return "no_hours";
  if (!account.key?.set && !account.key?.builtin) return account.key?.provider === "chatgpt" ? "chatgpt_login" : "no_key";
  return null;
}

/**
 * A plan with hours always has a model: the server starts it on Kvist's own. "No model" beside such a plan was read before
 * the payment became the plan.
 */
export const keyIsStale = (sub, key) =>
  Boolean(sub) && sub.status !== "none" && !sub.unmetered && !key?.set && !key?.provider && key?.chatgpt_state !== "connected";

/** A paid plan nothing has been done on yet, on one of Kvist's own models: the moment to say what the hours are worth. */
export function justPaid({ sub, key, tasks = [] }) {
  if (sub?.status !== "active" || sub.unmetered || !(sub.coef > 1) || !key?.builtin || !key.set) return false;
  const since = Date.parse(sub.period_start);
  return !tasks.some((task) => Date.parse(task.created_at) >= since);
}

/** What the machine is doing in one word the UI knows: ready | working | waking | asleep | creating | off | none. */
export function machineState(machines) {
  const machine = machines?.[0];
  if (!machine) return "none";
  if (machine.updating) return "updating";
  switch (machine.display_status) {
    case "working": case "waiting_for_you": return "working";
    case "ready": case "awake": return "ready";
    case "waking": return "waking";
    case "creating": return "creating";
    case "asleep": case "sleeping": return "asleep";
    case "suspended": return "suspended";
    default: return "off";
  }
}

/** Work nearly gone: under ten minutes of it, or under a fifth of the trial (a tenth of a paid plan's hours). */
export function hoursLow(sub) {
  if (!sub || sub.status === "none" || sub.unmetered) return false;
  if (sub.balance_seconds <= 0) return false;
  const total = sub.plan_seconds || 0;
  const share = sub.status === "trialing" ? LOW_TRIAL_SHARE : LOW_SHARE;
  return workSeconds(sub) < LOW_WORK_SECONDS || sub.balance_seconds < total * share;
}

/** A session as the list shows it. The id in the address is the opaque public one. */
export function listItem(task) {
  return {
    id: task.id,
    publicId: task.public_id,
    projectId: task.project_id == null ? "" : String(task.project_id),
    title: task.title || String(task.goal ?? "").trim().split("\n")[0].slice(0, 120),
    at: task.finished_at ?? task.started_at ?? task.created_at ?? "",
    working: WORKING.has(task.status),
    paused: task.status === "paused",
    failed: task.status === "failed",
  };
}

/** The plan to suggest first: the cheapest paid one, because nothing here renews by itself. */
export const firstPaid = (plans) => plans.find((p) => p.price_usd > 0);

/** Why a payment attempt failed, as a key of the page's own words. */
export function paymentProblem(error) {
  switch (error?.code) {
    case "card_declined": return "pay declined";
    case "wallet_needs_authentication": return "pay needs auth";
    case "payment_needs_review": return "pay review";
    case "too_many_checkouts": return "pay too many";
    case "already_subscribed": return "pay already";
    case "wallet_cancelled": return "";
    default: return "pay failed";
  }
}

const PAUSE_REASONS = new Set(["hours_exhausted", "provider_unavailable", "invalid_key", "command_time_limit", "machine_restarted",
  "machine_sleeping", "machine_suspended", "core_updated", "agent_error", "user", "region_locked", "task_frozen", "no_model_for_remote", "daily_limit"]);

// Failures the person can fix themselves, so the banner says how (the runner's reasons, kvist_runner/workspace.py).
const FAILED_REASONS = new Set(["repo_access", "clone_failed", "model_unavailable"]);

/**
 * The one line to show above the composer, or null. Most urgent first: a lost connection, then whatever stops the
 * next message from running (plan, hours, key), then why a task stopped, then the hours running low, then the machine.
 * {id, level: "info" | "warn", text: i18n key, params, action: "plans" | "key" | "own" | "dismiss" | null}
 */
export function banner({ account, task = null, link = "up", seen = [] }) {
  if (link === "down") return { id: "link", level: "warn", text: "banner reconnecting", params: {}, action: null };
  if (!account.ready) return null;
  if (account.paying) return { id: "paying", level: "info", text: "pay checking", params: {}, action: "plans" };
  const blocked = cannotRun(account);
  if (blocked === "no_subscription") return { id: "plan", level: "warn", text: "banner no plan", params: {}, action: "plans" };
  if (blocked === "no_hours") return { id: "hours", level: "warn", text: "banner no hours", params: {}, action: "plans" };
  if (blocked) return { id: "key", level: "warn", text: "banner no key", params: {}, action: "key" };
  if (task?.status === "paused") {
    const reason = PAUSE_REASONS.has(task.reason) ? task.reason : "user";
    return { id: "paused", level: "info", text: `pause ${reason}`, params: {}, action: null };
  }
  if (task?.status === "failed") {
    const known = FAILED_REASONS.has(task.reason);
    return { id: "failed", level: "warn", text: known ? `banner failed ${task.reason}` : "banner failed", params: {}, action: null };
  }
  const moved = switchedNotice(account.key, seen);
  if (moved) return moved;
  if (hoursLow(account.sub)) return { id: "low", level: "warn", text: "banner low hours", params: { seconds: workSeconds(account.sub) }, action: "plans" };
  const machine = machineState(account.machines);
  if (machine === "waking" || machine === "creating") return { id: "machine", level: "info", text: `machine ${machine} long`, params: {}, action: null };
  if (machine === "suspended") return { id: "suspended", level: "warn", text: "machine suspended long", params: {}, action: null };
  if (justPaid(account)) {
    const { plan_seconds: seconds, coef } = account.sub;
    return { id: "welcome", level: "info", text: "banner welcome", params: { work: workTime(seconds / coef), hours: Math.round(seconds / 3600) }, action: "own" };
  }
  return null;
}

/**
 * The server moved the account's built-in model to the default one because the chosen vendor does not allow the person's
 * country, or because the model is no longer served (key.switched_from). Said once: `seen` holds the keys already read. The words name both models.
 */
export function switchedNotice(key, seen = []) {
  const from = key?.switched_from;
  const text = { region: "banner switched", gone: "banner model gone" }[from?.reason];
  if (!from?.label || !text) return null;
  const id = `${from.model_id}>${key.model_id ?? ""}`;
  if (seen.includes(id)) return null;
  return { id: "switched", level: "info", text, params: { from: from.label, to: key.label ?? "" }, action: "dismiss", seenKey: id };
}

/** What of the account a purchase changes. */
export const holds = ({ sub, searches }) => ({ plan: sub?.plan ?? "", start: sub?.period_start ?? "", renew: Boolean(sub?.can_renew),
  hours: sub?.purchased_seconds ?? 0, searches: searches?.bought ?? 0 });

/** Whether the account now holds what was being bought (`before`: what it held when the payment began). */
export function arrived({ kind, before }, now) {
  const after = holds(now);
  if (kind === "searches") return after.searches > before.searches;
  // Packs are counted from the start of the period: one bought as it turned over is the first of the new one.
  if (kind === "hours") return after.hours > (after.start === before.start ? before.hours : 0);
  // A plan bought near the end of the current one waits behind it: the account keeps its plan and can no longer renew.
  return (before.renew && !after.renew && after.plan === before.plan) || (after.plan === kind && (before.plan !== kind || before.start !== after.start));
}

/** The task the time ran out on; the server carries it on by itself once there is time again. */
export const stoppedForTime = (task) => task?.status === "paused" && task.reason === "hours_exhausted";

/** The key of a pause that ran out of time (the task and when it paused), or "" for any other task. */
export function timeUpKey(task) {
  if (!stoppedForTime(task)) return "";
  return `${task.id}:${task.paused_at ?? task.finished_at ?? task.started_at ?? ""}`;
}

/**
 * The key of a time-up pause the person has not been told about, or "". The balance on the page lags the task by moments
 * (the task says "paused" first), so it is read again before deciding that the time is really gone.
 */
export async function timeUpDue(task, account, reread, seen) {
  const key = timeUpKey(task);
  if (!key || seen.includes(key)) return "";
  await reread();
  return cannotRun(account) === "no_hours" ? key : "";
}

/** What "Continue" on a paused task does: "pay" while the time is still out (the server would answer 402), else "resume". */
export function resumeWay(task, account) {
  if (task?.status !== "paused") return "";
  return cannotRun(account) === "no_hours" ? "pay" : "resume";
}

/** The work time left for the drawer's strip, or null when there is no meter (no plan, or unmetered). */
export function leftSeconds(sub) {
  if (!sub || sub.status === "none" || sub.unmetered) return null;
  return workSeconds(sub);
}

/** Starter lines the current model can do: a line that works from a photo needs a model that sees (vision), unknown = no. */
export function visibleStarters(lines, model) {
  return model?.vision === true ? lines : lines.filter((line) => !line.photo);
}

/** The first path keeps its fixed question until the first task: the changing lines speak to people who have tasks. */
export const mayJoke = (account) => account.tasks.length > 0;

/** The country a model's lock names, as the server says it in the page's language; "" when it says none. */
export function lockCountry(lock, language) {
  const name = lock?.country_name;
  if (name && typeof name === "object") return name[language] ?? name.en ?? "";
  return typeof name === "string" ? name : "";
}

/** Apple's button goes first on Apple's own platform (the iOS app, or any browser on an iPhone or iPad); elsewhere Google is first. */
export const appleFirst = (platform, userAgent = "") => platform === "ios" || /iPhone|iPad|iPod/.test(userAgent);
