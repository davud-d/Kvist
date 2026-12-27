// What Kvist Cloud knows about the signed-in person: the server (machine), the hours, the model key and
// the task list. The rest of the page asks this module; only this module and bridge.js talk to the server.
// Pure helpers sit at the top (no DOM, no fetch) so node --test covers them.

import { claimDrafts } from "./drafts.js";
import { lang, localized } from "./i18n.js";

export const FINISHED = new Set(["done", "cancelled", "failed"]);
export const WORKING = new Set(["queued", "starting", "running"]);
/** Sign in, then come back to exactly this address (a session's link works after signing in). */
export const loginUrl = () => `/auth/choose?next=${encodeURIComponent(location.pathname)}`;
/** The account app's first page: the two consent boxes for whoever has not ticked them, else the plans. It then opens this address again. */
export const startUrl = () => `/start?next=${encodeURIComponent(location.pathname)}`;

// -- pure helpers -------------------------------------------------------------------------

export const wholeMinutes = (seconds) => Math.floor(Math.max(0, Number(seconds) || 0) / 60);

/** "4 h 48 min", from seconds; minutes are rounded down, as billed (cloud/docs/ARCHITECTURE.md). */
export function duration(seconds, language = lang.current) {
  const minutes = wholeMinutes(seconds);
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  const [h, m] = language === "ru" ? ["ч", "мин"] : ["h", "min"];
  if (hours === 0) return `${rest} ${m}`;
  return rest === 0 ? `${hours} ${h}` : `${hours} ${h} ${rest} ${m}`;
}

/** The seconds of work behind wallet seconds: one work second costs `coef` wallet seconds on the account's model. */
export const workSeconds = (walletSeconds, sub) => (Number(walletSeconds) || 0) / (sub?.coef > 0 ? sub.coef : 1);

/** How long Kvist worked, from the wallet seconds a task cost: "under a minute" instead of "0 min". */
export function workedFor(walletSeconds, sub, language = lang.current) {
  const seconds = workSeconds(walletSeconds, sub);
  if (seconds < 60) return language === "ru" ? "меньше минуты" : "under a minute";
  return duration(seconds, language);
}

/**
 * What is left, as a person reads it: "about 40 min", "about 2.5 h", "under 5 min"; nothing left says so. Down, never up: the cloud may
 * spend more than the estimate when the context is huge, so the number must not promise more than there is.
 */
export function workTime(seconds, language = lang.current) {
  const minutes = wholeMinutes(seconds);
  const ru = language === "ru";
  if (!(Number(seconds) > 0)) return ru ? "время закончилось" : "time is up";
  if (minutes < 5) return ru ? "меньше 5 мин" : "under 5 min";
  if (minutes < 60) return ru ? `примерно ${minutes} мин` : `about ${minutes} min`;
  const hours = minutes < 600 ? Math.floor(minutes / 30) / 2 : Math.floor(minutes / 60);
  const shown = ru ? String(hours).replace(".", ",") : String(hours);
  return ru ? `примерно ${shown} ч` : `about ${shown} h`;
}

/** The seconds of work left on the model the account runs on; an older server sends only the wallet. */
export const workLeft = (sub) => sub?.work_seconds_left ?? sub?.balance_seconds ?? 0;

/** No time to work on. A plan on the person's own machine has no meter, so its zero is not "used up". */
export const timeIsOut = (sub) => !sub?.unmetered && !(sub?.balance_seconds > 0);

/** What is left in words. The last seconds of the wallet round to no work at all, and are still not "time is up". */
export const leftTime = (sub) => workTime(timeIsOut(sub) ? 0 : Math.max(1, workLeft(sub)));

export const onPaidPlan = (sub) => Boolean(sub) && sub.status !== "none" && sub.status !== "trialing";

/** Where more time is bought: the plans page sends a paid plan straight back here, and that plan's own page sells more time. */
export const timeShop = (sub) => (onPaidPlan(sub) ? "/dashboard" : startUrl());

export function share(balance, total) {
  if (!total) return 0;
  return Math.max(0, Math.min(1, Math.max(0, balance) / total));
}

export const firstLine = (text) => String(text ?? "").trim().split("\n")[0].slice(0, 120);

/** "owner/repo" out of a repository link. */
export function repoLabel(url) {
  if (!url) return "";
  const parts = String(url).replace(/\.git$/, "").split("/").filter(Boolean);
  return parts.slice(-2).join("/");
}

/** The name the person gave it, or the first line of what they asked. */
export const titleOf = (task) => task.title || firstLine(task.goal);

/** A task as the rail lists it. The id is the session name, so it stays stable across reloads. */
export function listItem(task) {
  return {
    name: String(task.id),
    public_id: task.public_id,
    title: titleOf(task),
    updated_at: task.finished_at ?? task.started_at ?? task.created_at ?? "",
    closed: FINISHED.has(task.status),
  };
}

// -- addresses -------------------------------------------------------------------------------------------------
// A session is /workspace/s/<its own id>, a draft in a project /workspace/p/<project id>. The id in the address is an
// opaque one (not the row number) and opens nothing for anyone but the owner: the page asks the API, which
// answers "not found" to everyone else.

export const sessionUrl = (publicId) => `/workspace/s/${publicId}`;
export const projectUrl = (projectId) => `/workspace/p/${projectId}`;

/** What an address asks for: {kind: "session", id} | {kind: "project", id} | {kind: "task", id} (an old #/tasks/N link) | null. */
export function parseLocation(pathname, hash = "") {
  const session = pathname.match(/^\/workspace\/s\/([A-Za-z0-9_-]{6,40})\/?$/);
  if (session) return { kind: "session", id: session[1] };
  const project = pathname.match(/^\/workspace\/p\/(\d+)\/?$/);
  if (project) return { kind: "project", id: project[1] };
  const old = hash.match(/^#\/tasks\/(\d+)$/);
  return old ? { kind: "task", id: old[1] } : null;
}

// A "workspace" on this page is a project's id as text; "" holds the tasks from before projects existed.
export const workspaceOf = (task) => String(task.project_id ?? "");

/** The tasks of one project, newest first. */
export const tasksOf = (tasks, workspace) => tasks.filter((task) => workspaceOf(task) === workspace);

/** What a project is called: its name, or the old tasks' shared label. */
export function projectName(workspace, projects, fallback) {
  return projects.find((project) => String(project.id) === workspace)?.name ?? fallback;
}

// -- project names: the same rules the server applies, so the dialog can say no before asking ----------------

const NAME = /^[\p{L}\p{N}_][\p{L}\p{N}_ .\-]*$/u;
const RESERVED = /^task-\d+$/i;
export const NAME_LIMIT = 60;

/** The folder a name becomes on the server: spaces turn into hyphens. */
export const folderOf = (name) => String(name).trim().replace(/\s+/g, "-");

/** Why this cannot be a project name ("" when it can). Case and spacing do not make a new project. */
export function nameProblem(name, projects) {
  const folder = folderOf(name);
  if (!folder || folder.length > NAME_LIMIT || !NAME.test(String(name).trim()) || /[. ]$/.test(String(name).trim()) || RESERVED.test(folder)) return "bad_project_name";
  if (projects.some((project) => folderOf(project.name).toLowerCase() === folder.toLowerCase())) return "name_taken";
  return "";
}

/** "owner/repo" or "repo" from a clone link, to suggest as a project name. */
export const suggestedName = (repoName) => String(repoName).split("/").at(-1).replace(/\.git$/, "");

/**
 * Whether the model the next task runs on can read a picture. A built-in model says so in GET /api/models; a model on
 * the person's own key is not listed, so it is taken as able (they chose it).
 */
export function seesPhotos(key, models) {
  if (!key?.builtin) return true;
  return models.find((model) => model.id === key.model_id)?.vision === true;
}

/** The starting lines this account can use: a line that needs a photo only where the model can see it. */
export const usableLines = (lines, key, models) => (seesPhotos(key, models) ? lines : lines.filter((line) => !line.photo));

/** The trial's welcome line is said once per browser, while the trial still has time worth naming. */
export const trialToastDue = (sub, seen) => !seen && sub?.status === "trialing" && workLeft(sub) >= 5 * 60;

/** The country that closed a vendor, as a person reads it: the server's name for it (one string, or {ru, en}), never a bare ISO code. */
export function lockCountry(lock, language = lang.current) {
  const name = lock?.country_name;
  const text = name && typeof name === "object" ? name[language] ?? name.en ?? "" : name ?? "";
  return String(text).trim();
}

/** The rule's sentence with the vendor and the country filled in; with no country name the brackets go too. */
export function lockSentence(template, vendor, lock, language = lang.current) {
  const country = lockCountry(lock, language);
  const filled = country ? template.replace("{country}", country) : template.replace(/\s*\(\{country\}\)/, "");
  return filled.replaceAll("{vendor}", vendor);
}

/** How long a model lasts on the time left; at zero it is not "lasts 0 min". */
export const lastsWords = (seconds, say) => (seconds > 0 ? say("model lasts").replace("{time}", workTime(seconds)) : say("model lasts none"));

/** One pause of one task: the window opens again for a second pause of the same task, which has its own `paused_at`. */
export const pauseMark = (task) => `${task.id}:${task.paused_at ?? task.finished_at ?? ""}`;

const ESTIMATE_AFTER = 3;
const ESTIMATE_ANSWERS = 3;

/**
 * Whether to ask how long this finished task would have taken the person: only after three finished tasks, never
 * again once three answers are given, and once for each task (`asked` holds the ids that were already put to them).
 */
export function shouldAskEstimate(tasks, task, asked) {
  if (task.human_estimate || asked.has(String(task.id))) return false;
  if (tasks.filter((item) => item.status === "done").length < ESTIMATE_AFTER) return false;
  return tasks.filter((item) => item.human_estimate).length < ESTIMATE_ANSWERS;
}

/** No task yet and the account known: the first path, where the plain question stays and the field says nothing funny. */
export const isFirstTask = (state) => Boolean(state.ready) && state.tasks.length === 0;

/** The field's running lines are for people who come back and already did something. */
export const hintsAllowed = (state, returning) => returning && !isFirstTask(state);

/** A paused task is continued by a button; any message continues it too, with the message. */
export const canResume = (cloud) => cloud?.status === "paused";

/** The reason a message cannot be sent yet, from what the account looks like; null when it can. */
export function cannotRun(account) {
  if (!account.sub || account.sub.status === "none") return "no_subscription";
  if (timeIsOut(account.sub)) return "no_hours";
  if (!account.key?.set) return account.key?.builtin ? "model_unavailable" : account.key?.provider === "chatgpt" ? "chatgpt_login" : "no_key";
  return null;
}

export const displayState = (machine) => machine?.display_status ?? "none";

/** What a run of Kvist says about opening or switching a session is plumbing, not news; it must not reach the feed. */
export const isPlumbing = (event, announced) =>
  // The task snapshot carries the current name, including manual edits made after a recorded title.
  event.type === "session_title" || (event.type === "hello" && announced) || (event.type === "command_result" && ["session", "new"].includes(event.name));

/** A paid plan nothing has been done on yet, on one of Kvist's own models: the moment to say what the hours are worth. */
export function justPaid({ sub, key, tasks = [] }) {
  if (!onPaidPlan(sub) || sub.unmetered || !(sub.coef > 1) || !key?.builtin || !key.set) return false;
  const since = Date.parse(sub.period_start);
  return !tasks.some((task) => Date.parse(task.created_at) >= since);
}

// -- warnings ---------------------------------------------------------------------------------------------------

const LOW_SECONDS = 10 * 60;
const LOW_SHARE = 0.2;
// What the notice about a paused task offers to do about it.
const PAUSE_ACTIONS = { invalid_key: "key", hours_exhausted: "plan", region_locked: "model", no_model_for_remote: "model" };
const MACHINE_REASONS = ["create_failed", "wake_failed", "wake_timeout", "sleep_failed", "delete_failed"];
const PAUSE_REASONS = ["hours_exhausted", "region_locked", "provider_unavailable", "invalid_key", "command_time_limit", "machine_restarted", "machine_sleeping", "machine_suspended", "task_frozen", "no_model_for_remote", "daily_limit"];

/**
 * What the person should be told before it bites: nothing to run on, hours nearly gone, the server in trouble, a
 * task that stopped and why. `extra` carries what the page itself found (a session that is not theirs, no project).
 * Each warning is {id, level: "warn"|"error", text, action?: "key"|"plan"|"project"|"start"} with `text` an i18n key.
 */
export function warnings(state, agent = null, extra = []) {
  const found = [...extra];
  const { sub, key, machine } = state;
  // The server is being replaced: what the page holds may be stale and the answers are not coming, so say only that.
  if (state.updating) return [{ id: "updating", level: "warn", text: "warn updating" }, ...found];
  // Before the account has loaded there is no plan, key or machine yet; showing "none" would flash false alarms.
  if (!state.ready) return withTask(found, agent);
  if (!sub || sub.status === "none") found.push({ id: "no-plan", level: "warn", text: "warn no plan", action: "start" });
  else if (timeIsOut(sub)) found.push({ id: "no-hours", level: "error", text: "warn no hours", action: "plan" });
  else if (!sub.unmetered && (workLeft(sub) < LOW_SECONDS || share(sub.balance_seconds, sub.plan_seconds) < LOW_SHARE)) {
    found.push({ id: "low-hours", level: "warn", text: "warn low hours", action: "plan", value: leftTime(sub) });
  }
  // One of Kvist's own models that was switched off: another is picked, no key is asked for.
  if (key?.builtin && !key.set) found.push({ id: "model-unavailable", level: "warn", text: "model_unavailable", action: "model" });
  else if (!key?.set) found.push({ id: "no-key", level: "warn", text: "warn no key", action: "key" });
  if (justPaid(state)) {
    found.push({ id: `welcome-${sub.period_start}`, level: "info", text: "paid welcome", action: "own",
      value: workTime(workSeconds(sub.plan_seconds, sub)), to: duration(sub.plan_seconds) });
  }
  if (state.regionSwitch) found.push({ id: `region-${state.regionSwitch.vendor}`, level: "warn", text: state.regionSwitch.gone ? "warn model gone" : "warn region switched", value: state.regionSwitch.vendor, to: state.regionSwitch.to, action: "model" });
  if (machine?.display_status === "creating") {
    found.push({ id: "machine-preparing", level: "warn", text: "warn machine preparing" });
  }
  if (machine?.display_status === "error") {
    // A person cannot act on "wake_failed", so each known reason says what happened and what to try; the code
    // stays at the end of the sentence for whoever they write to.
    const detail = machine.detail ?? "";
    const known = MACHINE_REASONS.includes(detail);
    found.push({ id: "machine-error", level: "error", text: known ? `warn machine ${detail}` : "warn machine error",
      value: detail, action: detail === "create_failed" ? undefined : "machine" });
  }
  return withTask(found, agent);
}

/** What the open task itself says: it stopped, and why. */
function withTask(found, agent) {
  const cloud = agent?.cloud;
  if (cloud?.status === "paused" && PAUSE_REASONS.includes(cloud.reason)) {
    found.push({ id: `paused-${cloud.reason}`, level: "warn", text: "warn paused", reason: `pause: ${cloud.reason}`, action: PAUSE_ACTIONS[cloud.reason] });
  }
  if (cloud?.status === "failed") found.push({ id: "failed", level: "error", text: "warn failed", reason: cloud.reason ? `pause: ${cloud.reason}` : "" });
  return found;
}

/** The server moved the account off a model that became locked in its region, or is no longer served, and says so once: `key.switched_from`. */
export function regionSwitch(key) {
  const from = key?.switched_from;
  if (!from?.label || !["region", "gone"].includes(from.reason)) return null;
  return { vendor: from.label, to: key.label, ...(from.reason === "gone" ? { gone: true } : {}) };
}

// -- the account ----------------------------------------------------------------------------

export const account = { me: null, machine: null, sub: null, feed: [], key: { set: false }, providers: [], models: [], tasks: [], projects: [], ready: false, updating: false, regionSwitch: null,
  // What "/" offers: Kvist's own list (its last manifest the cloud kept) and what the cloud takes away from it.
  commands: { hidden: [], manifest: null } };

const listeners = new Set();
export const onAccount = (fn) => (listeners.add(fn), () => listeners.delete(fn));
const changed = () => listeners.forEach((fn) => fn());

export class ApiError extends Error {
  constructor(status, code, message) {
    super(message || code);
    this.status = status;
    this.code = code;
    this.localized = localized(message || code);
  }
}

/**
 * The proxy says the server is away, most likely because a new release is being switched in. Say so, wait until it is
 * healthy again and load the page once more, so the person gets the new code without doing anything.
 */
function markUpdating() {
  if (account.updating) return;
  account.updating = true;
  changed();
  const poll = async () => {
    try {
      const reply = await fetch("/healthz", { cache: "no-store" });
      if (reply.ok) return location.reload();
    } catch {
      // Still down: ask again.
    }
    setTimeout(poll, 2000);
  };
  setTimeout(poll, 2000);
}

export async function api(path, { method = "GET", body } = {}) {
  let response;
  try {
    response = await fetch(path, {
      method,
      credentials: "same-origin",
      headers: { "X-Kvist-Client": "1", "X-Time-Zone": Intl.DateTimeFormat().resolvedOptions().timeZone, ...(body === undefined ? {} : { "Content-Type": "application/json" }) },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    // The person's own link blinked (Wi-Fi, a laptop waking up). A release looks different: the proxy answers for it.
    throw new ApiError(0, "network", "No connection. / Нет связи.");
  }
  // 502/503/504 come from the proxy while the server restarts for a new release.
  if ([502, 503, 504].includes(response.status)) markUpdating();
  if (response.status === 401) {
    location.assign(loginUrl());
    throw new ApiError(401, "signed_out", "Signed out. / Вход не выполнен.");
  }
  if (response.status === 204) return null;
  let data = null;
  try {
    data = await response.json();
  } catch {
    if (!response.ok) throw new ApiError(response.status, "internal");
    return null;
  }
  if (!response.ok) {
    const error = data?.error ?? {};
    // Nothing on this page works before the consent boxes: send the person to them instead of showing "no key" banners.
    if (response.status === 403 && error.code === "terms_required") location.assign(startUrl());
    throw new ApiError(response.status, error.code ?? "fallback", error.message ?? "");
  }
  return data;
}

async function quietly(path) {
  try {
    return await api(path);
  } catch (error) {
    if (error.status === 401) throw error;
    console.warn(path, error.code);
    return undefined;
  }
}

export async function refreshMachine() {
  const machines = await quietly("/api/machines");
  if (machines !== undefined) account.machine = machines[0] ?? null;
  changed();
}

/** "Try again" on a machine in trouble: ask the server to start it, then look at it. */
export async function retryMachine() {
  if (!account.machine) return;
  await api(`/api/machines/${account.machine.id}/wake`, { method: "POST" });
  await refreshMachine();
}

/**
 * A plan with hours always has a model: the server starts it on Kvist's own. "No model" beside such a plan was read before
 * the payment became the plan, and it would ask a person who has just paid for a key they do not need.
 */
export const keyIsStale = (sub, key) =>
  Boolean(sub) && sub.status !== "none" && !sub.unmetered && !key?.set && !key?.provider && key?.chatgpt_state !== "connected";

export async function refreshHours() {
  const ledger = await quietly("/api/ledger");
  if (ledger) {
    account.sub = ledger.subscription;
    account.feed = ledger.feed;
  }
  // While the account loads for the first time the key is on its way; loadAccount looks at the pair itself.
  if (ledger && account.ready && keyIsStale(account.sub, account.key)) await Promise.all([refreshKey(), refreshModels()]);
  changed();
  return Boolean(ledger);
}

/**
 * Back from the payment page: the provider's notice may be on its way or lost, so the server is asked to look the payment
 * up itself. Also with some time left: a few minutes must not leave a paid plan waiting.
 */
export async function lookForPayment() {
  if (!timeIsOut(account.sub) && !(await quietly("/api/billing/eligibility"))?.payment_pending) return;
  try {
    await api("/api/billing/sync", { method: "POST" });
  } catch (error) {
    console.warn("billing sync", error.code);
    return;
  }
  await Promise.all([refreshHours(), refreshTasks()]);
}

export async function refreshTasks() {
  const tasks = await quietly("/api/tasks");
  if (tasks) account.tasks = tasks;
  changed();
  return account.tasks;
}

export async function refreshProjects() {
  const projects = await quietly("/api/projects");
  if (projects) account.projects = projects;
  changed();
  return account.projects;
}

/** A new project: a folder of that name on the server, empty or a clone of `repoUrl`. */
export async function createProject(name, repoUrl = "") {
  const project = await api("/api/projects", { method: "POST", body: { name, repo_url: repoUrl } });
  await refreshProjects();
  return project;
}

/** A session by the id in an address: the task, or null when it is not there or not yours (the cloud says the same either way). */
export async function resolveSession(publicId) {
  try {
    return await api(`/api/sessions/${encodeURIComponent(publicId)}`);
  } catch (error) {
    if (error.status === 404) return null;
    throw error;
  }
}

export async function refreshCommands() {
  const commands = await quietly("/api/commands");
  if (commands) account.commands = { hidden: commands.hidden ?? [], manifest: commands.manifest ?? null };
}

/** The built-in models: what each lasts for on the wallet, which are locked for the person's country, which serve SDK keys. */
export async function refreshModels() {
  const reply = await quietly("/api/models");
  if (reply) account.models = Array.isArray(reply) ? reply : reply.models ?? [];
  changed();
  return account.models;
}

/** The project a task goes to when none was picked: the default one. */
export const defaultProject = () => account.projects.find((project) => project.default) ?? null;

export async function refreshKey() {
  const key = await quietly("/api/model-key");
  if (key) account.key = key;
  changed();
  return Boolean(key);
}

let known;
/** Resolves once it is known who is signed in: another person's drafts in this tab are gone by then. */
export const personKnown = new Promise((resolve) => (known = resolve));

let loaded;
/** Resolves once the account is known: before that, "no plan" and "no project" only mean "not loaded yet". */
export const accountLoaded = new Promise((resolve) => (loaded = resolve));

export async function loadAccount() {
  account.me = await api("/api/me");
  // Everything else would be refused: the account app shows the two boxes, or why the account is blocked.
  if (account.me.terms_accepted === false || account.me.ban) {
    location.assign(account.me.ban ? "/dashboard" : startUrl());
    throw new ApiError(403, account.me.ban ? "banned" : "terms_required");
  }
  claimDrafts(account.me.id);
  known();
  const providers = await quietly("/api/model-providers");
  if (providers) account.providers = providers;
  const [hours, key] = await Promise.all([refreshHours(), refreshKey(), refreshMachine(), refreshTasks(), refreshProjects(), refreshCommands(), refreshModels()]);
  // Not loaded is not "no plan" and "no key": the page would tell a person who has both to go and get them.
  if (!hours || !key) throw new ApiError(0, "network", "No connection. / Нет связи.");
  if (keyIsStale(account.sub, account.key)) await Promise.all([refreshKey(), refreshModels()]);
  account.regionSwitch = regionSwitch(account.key);
  // Shown in this visit; the server stops reporting it from now on, so the next visit does not repeat it.
  if (account.regionSwitch) api("/api/model/switch-seen", { method: "POST" }).catch(() => {});
  account.ready = true;
  loaded();
  changed();
}

const SETTLED = new Set(["ready", "working", "waiting_for_you", "error", "asleep"]);

/** Keeps the server, the hours and the tasks fresh: quickly while the machine is being prepared or a task runs, calmly otherwise. */
export function keepFresh() {
  let timer = null;
  const tick = async () => {
    // The task list too: tasks run on the server while this page shows something else, and the home screen says so.
    await Promise.all([refreshMachine(), refreshHours(), refreshTasks()]);
    const working = account.tasks.some((task) => WORKING.has(task.status) || task.status === "waiting_for_user");
    timer = setTimeout(tick, SETTLED.has(account.machine?.display_status) && !working ? 15000 : 3000);
  };
  timer = setTimeout(tick, 2000);
  return () => clearTimeout(timer);
}

/** Wake, sleep and archive export all go to the server; it does them on the machine in the background. */
export async function machineAction(action) {
  const machine = account.machine;
  if (!machine) return;
  await api(`/api/machines/${machine.id}/${action}`, { method: "POST" });
  await refreshMachine();
}
