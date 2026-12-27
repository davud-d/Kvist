// The app's one screen: a bar, the conversation (or the start of a new one), a dock with the composer, and the
// drawer. It decides what the rest do: open a session, send a message, pause, and which sheet a problem needs.

import { account, changed, currentModel, defaultProject, onAccount, refresh } from "./account.js";
import { payment } from "./paying.js";
import { api, post } from "./api.js";
import { createChat } from "./chat.js";
import { setPictureTask } from "./web/pictures.js";
import { createComposer } from "./composer.js";
import { dialogFor } from "./dialogs.js";
import { fill, h, icon } from "./dom.js";
import { createDrawer } from "./drawer.js";
import { addPending, createFeed, dropPending, madeThisTurn, working } from "./feed.js";
import { flyHomeAway, flyMessage } from "./flight.js";
import { createStatus } from "./status.js";
import { providerMark } from "./mark.js";
import { openModelMenu, pickedLabel } from "./modelmenu.js";
import { effortOf, effortWord } from "./dial.js";
import { markOf } from "./model-groups.js";
import { imageGoal } from "./attachments.js";
import { openPopover } from "./popover.js";
import { afterTask, AGAIN, offeredTasks } from "./errand-words.js";
import { duration, madeNames, titleOf, workSeconds, workTime, workedSeconds, wholeMinutes } from "./format.js";
import { homeView } from "./home.js";
import { lang, t } from "./i18n.js";
import { mountHints } from "./hints.js";
import * as native from "./native.js";
import { arrived, banner, cannotRun, machineState, mayJoke, resumeWay, timeUpDue, timeUpKey, WORKING } from "./rules.js";
import { reportStep, starterLabel } from "./funnel.js";
import { openSheet, sheetOpen, toast } from "./sheet.js";
import { openStream } from "./session.js";
import { accountSheet } from "./sheets/account.js";
import { plansSheet, settlePayment, timeUpSheet } from "./sheets/billing.js";
import { keySheet } from "./sheets/key.js";
import { projectSheet } from "./sheets/project.js";
import { reloadIfOutdated } from "./update.js";
import { askRows, noticeDrawer } from "./questions.js";
import { createBeside } from "./beside.js";
import { nextEnd, stillOpen, takesWords, watchLeftQuestions } from "/workspace/js/questions.js";
import { arrive, rise, sink } from "/workspace/js/states.js";
import { showSky } from "./stars.js";

// How often the sessions are read again: quickly while one of them works, so the page can say it finished.
const BUSY_REFRESH_MS = 5000;
const TASK_REFRESH_MS = 30_000;
// The start screen's place among the drafts; a session's is its public id.
const START = "new";
// A session the server is still making: what is typed into it meanwhile moves to its address.
const MAKING = "making";
// In a store app the plans are not on offer, so "pick a plan" would point nowhere.
// A time-up sheet opens once for each pause that ran out of time, not on every repaint (and not again after a reload).
const TIMEUP_SEEN = "kvist.timeup.seen";
// The notice that the server moved the built-in model to the default one is said once for each move.
const SWITCH_SEEN = "kvist.switched.seen";
const STORE_TEXT = { "banner no plan": "banner no plan store", "banner no hours": "banner no hours store" };

/** What a problem sending needs from the person: the sheet that fixes it. */
function fixFor(code, task) {
  if (code === "no_hours" || code === "hours_exhausted") return () => timeUpSheet(task);
  if (code === "no_subscription") return native.storeBuild() ? null : plansSheet;
  if (code === "no_key" || code === "chatgpt_login") return () => keySheet();
  return null;
}

export function startShell(root, { go, onAuth }) {
  const feedEl = h("main", { class: "feed", id: "feed" });
  const jump = h("button", { class: "jump hidden", type: "button", aria: { label: t("latest") } }, icon("arrow-down", 18));
  const status = createStatus();
  const chat = createChat(feedEl, jump, status.node, () => status.place());
  const homeEl = h("div", { class: "home-wrap" });

  const chips = h("div", { class: "chips" });
  const hints = (field) => speakOnceThereAreTasks(mountHints(field, {
    account: () => ({ tasks: account.tasks, sub: account.sub, createdAt: account.me?.created_at }),
    language: () => lang.current,
    // In the middle of the screen, where the question stands, not in the box at the bottom.
    target: () => homeEl.querySelector(".home h1"),
    prop: "textContent",
    rows: 2,
  }));
  // Until the first task the start screen keeps its plain question (the changing lines are for people who have tasks).
  const speakOnceThereAreTasks = (lines) => ({ ...lines, start: () => mayJoke(account) && lines.start() });
  let catalog;
  const mentions = () => view.feed?.mentions ?? (catalog ??= api("/api/commands")
    .then(data => data.manifest?.mentions ?? []).catch(error => { console.warn(error.message); return []; }));
  const composer = createComposer({ mentions, onSend: (text, held) => send(text, held), onStop: () => pause(), chips, onPlus: (anchor) => plusMenu(anchor), hints,
    projectId: () => currentProject(), onAttach: () => paintHome() });
  const bannerEl = h("div", { class: "banner-slot" });
  const dialogEl = h("div", { class: "dialog-slot" });
  const note = h("p", { class: "dock-note" });
  // What the finished task did, and (after a few) one question about how long it would have taken the person.
  const doneEl = h("div", { class: "done-slot" });
  const besideEl = h("div", { class: "banner-slot" });
  const beside = createBeside(besideEl, { onAuth, onStop: () => view.task && post(`/api/tasks/${view.task.id}/cancel`).catch((error) => toast(error.localized, "error")) });
  const dock = h("footer", { class: "dock" }, bannerEl, besideEl, dialogEl, doneEl, composer.node, note);

  const title = h("div", { class: "t1" });
  const chevron = icon("chevron-down", 16);
  const titleBtn = h("button", { class: "title-btn", type: "button", "aria-haspopup": "menu", onclick: (event) => projectMenu(event.currentTarget) }, title, chevron);
  const menuDot = h("i", { class: "dot", hidden: true });
  // New session and more: only once there is a session to leave or to act on; an empty start has neither.
  const pill = h("div", { class: "glass-pill", hidden: true },
    h("button", { type: "button", aria: { label: t("new session") }, onclick: () => go("/m/") }, icon("new-chat", 20)),
    h("button", { type: "button", aria: { label: t("more") }, onclick: () => sessionMenu() }, icon("more", 20)));
  const bar = h("header", { class: "bar" },
    h("button", { class: "glass-btn", type: "button", aria: { label: t("sessions") }, onclick: () => drawer.open() }, icon("menu", 20), menuDot),
    h("div", { class: "bar-title" }, titleBtn),
    pill);

  const drawer = createDrawer({
    onNew: () => go("/m/"),
    onSession: (publicId) => go(`/m/s/${publicId}`),
    onProject: (id) => go(`/m/p/${id}`),
    onAddProject: () => projectSheet((project) => go(`/m/p/${project.id}`)),
    onAccount: () => accountSheet({ go }),
  });

  root.replaceChildren(bar, homeEl, feedEl, jump, dock, drawer.node);
  // The bars are glass over the conversation, so the conversation leaves room for the dock by its height.
  // On the document, not the page: the short messages stand over the dock too, and they are outside of it.
  new ResizeObserver(() => document.documentElement.style.setProperty("--dock-h", `${dock.offsetHeight}px`)).observe(dock);

  /** {kind: "new", projectId} or {kind: "session", publicId, task, feed, stream, link}. */
  let view = { kind: "new", projectId: "" };
  setPictureTask(() => view.task?.id);
  // Every opening of a screen takes a number; an answer that arrives after a later opening is for a screen gone.
  let opening = 0;

  let flying = false;
  let shownDialog;
  let endTimer = 0;

  const link = () => view.link ?? "up";

  function paintBar() {
    const task = view.task;
    const projectId = task ? task.project_id : view.projectId;
    // Until there are two projects there is nothing to choose between: the bar names the chat, not a folder.
    const several = account.projects.length >= 2;
    title.textContent = several ? account.projects.find((p) => String(p.id) === String(projectId))?.name || t("no project")
      : task ? titleOf(task) : "Kvist";
    titleBtn.disabled = !several;
    titleBtn.classList.toggle("plain", !several);
    if (task?.delivery) title.textContent = "→ " + (task.delivery.includes("@") ? task.delivery : "Telegram " + task.delivery);
    // The dot on the menu: another session is waiting for an answer.
    pill.hidden = view.kind !== "session";
    bar.classList.toggle("with-pill", !pill.hidden);
    menuDot.hidden = !account.tasks.some((item) => item.status === "waiting_for_user" && item.public_id !== view.publicId);
  }

  /** The menu behind the plus: a photo from the camera or the library. */
  function plusMenu(anchor) {
    openPopover(anchor, [
      { icon: icon("camera", 20), label: t("camera"), onSelect: () => composer.attachments.takePhoto() },
      { icon: icon("image", 20), label: t("photo"), onSelect: () => composer.attachments.pickPhoto() },
      { icon: icon("file", 20), label: t("file"), onSelect: () => composer.attachments.pickFile() },
    ]);
  }

  function paintChips() {
    const key = account.key;
    // One button for both: the sheet it opens holds the models and, under them, the depth.
    const vendor = key?.builtin ? currentModel()?.vendor : key?.provider;
    return fill(chips, h("button", { class: "chip small", type: "button", "aria-haspopup": "dialog", onclick: openModelMenu,
      aria: { label: [`${t("model")}, ${pickedLabel()}`, key?.set ? `${t("effort")}, ${effortWord(effortOf())}` : ""].filter(Boolean).join("; ") } },
      key?.set ? providerMark(markOf(vendor ?? ""), pickedLabel(), 16) : null,
      h("span", { class: "model-label" }, pickedLabel()), key?.set ? h("span", { class: `chip-level level-${effortOf()}` }, effortWord(effortOf())) : null, icon("chevron-down", 14)));
  }

  function paintBanner() {
    const found = banner({ account, task: view.task, link: link(), seen: JSON.parse(localStorage.getItem(SWITCH_SEEN) ?? "[]") });
    const appears = found && !bannerEl.firstElementChild;
    if (!found) {
      sink(bannerEl.firstElementChild, dock);
      return fill(bannerEl);
    }
    // A store app says what is missing and stops there: no plans to open, no hint to buy elsewhere.
    const store = native.storeBuild() && found.action === "plans";
    const action = found.action === "plans" ? (store ? null : found.id === "hours" ? () => timeUpSheet(view.task) : plansSheet)
      : found.action === "key" || found.action === "own" ? () => keySheet() : found.action === "dismiss" ? () => dismissSwitched(found.seenKey) : null;
    fill(bannerEl, h("div", { class: `banner ${found.level}` },
      h("span", {}, t(store ? STORE_TEXT[found.text] ?? found.text : found.text, found.params.seconds === undefined ? found.params : { left: workTime(found.params.seconds) })),
      action ? h("button", { class: "banner-action", type: "button", onclick: action }, t(found.id === "low" ? "extend" : found.action === "plans" ? "see plans" : found.action === "dismiss" ? "got it" : found.action === "own" ? "connect own" : "add key")) : null));
    if (appears) arrive(bannerEl.firstElementChild, "translateY(8px)");
    return undefined;
  }

  function paintDock() {
    const feed = view.feed;
    const state = feed ? working(feed) : "";
    composer.setStarting(view.kind === "new");
    // "Pause" exists once the agent is running: before that (queued, starting) the server has nothing to pause yet.
    if (feed) feed.dialogs = stillOpen(feed.dialogs, feed.task?.status);
    composer.setBusy(feed?.task?.status === "running" || state === "waiting", takesWords(feed?.dialogs[0]));
    clearTimeout(endTimer);
    const end = feed ? nextEnd(feed.dialogs) : null;
    if (end !== null) endTimer = setTimeout(paintDock, end + 50);
    const dialog = feed?.dialogs[0];
    const asksAnew = dialog !== shownDialog;
    const was = asksAnew ? dock.offsetHeight : 0;
    if (asksAnew) sink(dialogEl.firstElementChild, dock);
    // Kvist's own question may be answered from the box too; an approval takes its place.
    composer.node.hidden = Boolean(dialog) && !takesWords(dialog);
    dock.classList.toggle("asking", Boolean(dialog));
    // The same question keeps its card: the dock is painted on every event, and an answer may be half typed.
    if (asksAnew) {
      shownDialog = dialog;
      fill(dialogEl, !dialog ? null : takesWords(dialog) ? askRows(dialog, (value) => answer(dialog, { value }))
        : dialogFor(dialog, (reply) => answer(dialog, reply)));
      if (dialog) rise(dock, dock.offsetHeight - was, composer.node.hidden ? null : composer.node);
    }
    status.update(feed);
    paintDone(dialog);
  }

  const ESTIMATES = [["10m", "est 10m"], ["1h", "est 1h"], ["4h", "est 4h"], ["unknown", "est unknown"]];

  /** Under a finished task: what it made, how long Kvist worked, how much work is left. Real numbers only. */
  function paintDone(dialog) {
    const task = view.task;
    const shows = view.kind === "session" && task?.status === "done" && !dialog;
    if (!shows) return fill(doneEl);
    const { list, more } = madeNames(view.feed ? madeThisTurn(view.feed) : []);
    const names = more ? t("files and more", { list: list.join(", "), n: more }) : list.join(", ");
    // In work time (the wallet's seconds over the model's rate), and not at all while it is under a minute: "0 min" says nothing.
    const worked = workedSeconds(task, account.sub);
    const remaining = workSeconds(account.sub);
    const left = account.sub?.unmetered || remaining <= 0 ? "" : t("left of work", { left: workTime(remaining) });
    const sentence = [t(names ? "done files" : "done plain", { files: names }),
      wholeMinutes(worked) > 0 ? t("kvist worked", { time: duration(worked) }) : "", left].filter(Boolean).join(" ");
    // Asked after the third finished task, once for each, and only where the server keeps the answer.
    const finished = account.tasks.filter((item) => item.status === "done").length;
    const asks = finished >= 3 && task.human_estimate === "";
    return fill(doneEl, h("p", { class: "done-line" }, sentence),
      asks ? h("div", { class: "estimate" }, h("span", { class: "estimate-q" }, t("est question")),
        h("div", { class: "estimate-row" }, ESTIMATES.map(([bucket, label]) => h("button", { type: "button", onclick: async () => {
          task.human_estimate = bucket;
          paintDone(dialog);
          try {
            await post(`/api/tasks/${task.id}/estimate`, { bucket });
            refresh("tasks");
          } catch (error) {
            task.human_estimate = "";
            paintDone(dialog);
            toast(error.localized, "error");
          }
        } }, t(label))))) : offerAfter(task));
  }

  /** One thing to ask under a finished answer: whether to remember, or whether to do this regularly. */
  function offerAfter(task) {
    const what = afterTask({ me: account.me, task, offered: offeredTasks() });
    if (what === "again") {
      offeredTasks(task.id);
      return h("div", { class: "estimate-row" }, h("button", { type: "button", onclick: () => composer.insert(AGAIN[lang.current] ?? AGAIN.en) }, t("make errand")));
    }
    if (what !== "memory") return null;
    const say = async (memory) => {
      try {
        account.me = await api("/api/me", { method: "PATCH", body: { memory } });
        paintDone(null);
      } catch (error) {
        toast(error.localized, "error");
      }
    };
    return h("div", { class: "estimate" }, h("span", { class: "estimate-q" }, t("memory ask")),
      h("div", { class: "estimate-row" }, h("button", { type: "button", onclick: () => say("on") }, t("memory yes")),
        h("button", { type: "button", onclick: () => say("off") }, t("memory no"))));
  }

  document.addEventListener("kvist:forget", (event) => {
    if (!view.task) return;
    post(`/api/tasks/${view.task.id}/forget`, { line_id: event.detail.line }).catch((error) => {
      event.detail.failed();
      toast(error.localized, "error");
    });
  });

  /** The time ran out under a task: the sheet comes up by itself, once for this pause. */
  const checkingTimeUp = new Set();
  async function sayTimeUp(task) {
    const key = timeUpKey(task);
    if (!key || checkingTimeUp.has(key)) return;
    checkingTimeUp.add(key);
    try {
      const seen = JSON.parse(localStorage.getItem(TIMEUP_SEEN) ?? "[]");
      if (!await timeUpDue(task, account, () => refresh("sub"), seen)) return;
      localStorage.setItem(TIMEUP_SEEN, JSON.stringify([...seen, key].slice(-50)));
      if (!native.storeBuild()) timeUpSheet(task);
    } catch (error) {
      console.warn(error.message);
    } finally {
      checkingTimeUp.delete(key);
    }
  }

  async function dismissSwitched(id) {
    const seen = JSON.parse(localStorage.getItem(SWITCH_SEEN) ?? "[]");
    localStorage.setItem(SWITCH_SEEN, JSON.stringify([...seen, id].slice(-20)));
    paintBanner();
    // The server keeps the notice until it is told it was seen, so it does not come back on another phone.
    try {
      account.key = await post("/api/model/switch-seen");
    } catch (error) {
      console.warn("switch-seen", error.message);
    }
  }

  function paint() {
    document.body.classList.toggle("in-session", view.kind === "session");
    note.textContent = t("disclaimer");
    showSky(view.kind === "new");
    paintBar();
    paintChips();
    paintBanner();
    paintDock();
  }
  onAccount(paint);
  const left = watchLeftQuestions({ draw: noticeDrawer(document.getElementById("notice")), api, open: (publicId) => go(`/m/s/${publicId}`),
    onScreen: () => (view.kind === "session" ? view.publicId : "") });
  const lookForQuestions = () => account.ready && left.tasksChanged(account.tasks);
  onAccount(lookForQuestions);
  const seePayment = () => settlePayment().catch((error) => (error.status === 401 ? onAuth() : console.warn("payment", error.message)));
  // Money that came later than the page was looking for it is still said.
  onAccount(() => payment() && !account.paying && arrived(payment(), account) && seePayment());
  // A file refused because the computer was still being made goes by itself once it is up.
  const isUp = () => ["ready", "working"].includes(machineState(account.machines));
  let up = isUp();
  onAccount(() => {
    const now = isUp();
    if (now && !up) composer.attachments.retry();
    else composer.attachments.retryPaid();
    up = now;
  });

  // -- showing -----------------------------------------------------------------------------------------

  function stop() {
    opening += 1;
    view.stream?.close();
    view.stream = null;
    beside.clear();
    chat.reset();
  }

  /** The project the person works in stays theirs between visits; "none" is a choice too, not a gap to fill. */
  function rememberedProject() {
    const stored = localStorage.getItem("kvist.project");
    if (stored === "none") return "";
    const known = account.projects.find((p) => String(p.id) === stored) ?? account.projects[0];
    return known ? String(known.id) : "";
  }

  /** The start screen: the question, and while the person has no task yet, first tasks to start from. */
  function paintHome() {
    if (view.kind !== "new") return;
    homeEl.replaceChildren(homeView({ starters: account.tasks.length === 0, vision: currentModel()?.vision === true, files: composer.attachments.files.length > 0, onPick: pickStarter }));
  }

  function pickStarter(line, role, index) {
    reportStep("starter_used", starterLabel(role, index));
    composer.insert(line[lang.current] ?? line.en);
    if (line.photo) composer.attachments.pickPhoto();
    paintHome();
  }

  function showNew(projectId = "") {
    stop();
    projectId = projectId || rememberedProject();
    if (projectId) localStorage.setItem("kvist.project", String(projectId));
    view = { kind: "new", projectId };
    composer.open(START);
    drawer.setCurrent("");
    homeEl.hidden = false;
    jump.classList.add("hidden");
    feedEl.hidden = true;
    // A new heading: the lines start over on it, from its own words.
    composer.setStarting(false);
    paintHome();
    paint();
    arrive(homeEl);
    lookForQuestions();
  }

  async function showSession(publicId) {
    stop();
    drawer.setCurrent(publicId);
    homeEl.hidden = true;
    feedEl.hidden = false;
    const feed = createFeed();
    const mine = opening;
    view = { kind: "session", publicId, feed, task: null, link: "up" };
    composer.open(publicId);
    paint();
    lookForQuestions();
    let task;
    try {
      task = await api(`/api/sessions/${publicId}`);
    } catch (error) {
      if (mine !== opening) return undefined;
      if (error.status === 401) return onAuth();
      toast(error.status === 404 ? t("session not found") : error.localized, "error");
      return go("/m/", true);
    }
    // Tapped away (or back to this very session) while it loaded: the later opening draws the screen, not this one.
    if (mine !== opening) return undefined;
    attach(task, feed);
    return undefined;
  }

  /** Connects a task's stream to the feed on screen. */
  function attach(task, feed) {
    view.stream?.close();
    view = { ...view, kind: "session", publicId: task.public_id, task, feed };
    feed.task = task;
    composer.open(task.public_id);
    drawer.setCurrent(task.public_id);
    homeEl.hidden = true;
    feedEl.hidden = false;
    let refreshTimer = 0;
    // A stream closed on leaving may still deliver what was already on its way: only the stream on screen draws.
    const live = () => view.stream === stream;
    const stream = openStream(task.id, feed, {
      onChange: (done) => {
        if (!live()) return;
        if (done) {
          chat.renderNow(feed);
          // The history stands at once; a first message has its own flight (flight.js).
          if (!flying) arrive(chat.column);
          flying = false;
        } else chat.render(feed);
        paintDock();
      },
      onTask: (next) => {
        if (!live()) return;
        const finished = view.task?.status !== next.status;
        view.task = next;
        if (["done", "failed", "cancelled", "paused"].includes(next.status)) beside.ended();
        if (finished) sayTimeUp(next);
        const listed = account.tasks.find((item) => item.id === next.id);
        if (listed && listed.title !== next.title) {
          listed.title = next.title;
          changed();
        } else {
          paint();
        }
        if (finished) {
          clearTimeout(refreshTimer);
          refreshTimer = setTimeout(() => refresh("tasks", "sub", "machines"), 600);
        }
      },
      onAuth,
      onBeside: (event) => live() && beside.event(event),
      onAgain: () => live() && beside.again(),
      onLink: (state) => {
        if (!live()) return;
        view.link = state;
        paintBanner();
      },
    });
    view.stream = stream;
    beside.begin();
    sayTimeUp(task);
  }

  // -- doing ---------------------------------------------------------------------------------------------------

  function guide(code) {
    const fix = fixFor(code, view.task);
    if (fix) fix();
    return Boolean(fix);
  }

  /** The project the next message belongs to, as the uploads name it: its id, or "default" for the server's own folder. */
  function currentProject() {
    const id = view.kind === "session" ? view.task?.project_id : view.projectId;
    return String(id || defaultProject()?.id || "default");
  }

  async function send(rawText, held = { images: [], files: [] }) {
    const { images } = held;
    const asked = view.feed?.dialogs[0];
    if (takesWords(asked) && !images.length) {
      // The answer is words only: a file chosen meanwhile stays for the next message.
      composer.sent({ images: [], files: [] });
      return answer(asked, { value: rawText });
    }
    const blocked = cannotRun(account);
    if (blocked && guide(blocked)) return undefined;
    const text = imageGoal(rawText, images);
    return view.kind === "new" ? startSession(text, rawText, held) : sendInto(view, text, rawText, held);
  }

  function sendFailed(error) {
    if (error.status === 401) onAuth();
    else if (!guide(error.code)) toast(error.code === "no_model_for_remote" ? t("no model for remote") : error.localized || t("send failed"), "error");
  }

  /** The message is in the conversation at once, and flies there from the box. */
  function place(feed, rawText, images, from) {
    const item = addPending(feed, rawText, images);
    chat.renderNow(feed);
    chat.toEnd();
    flyMessage(from, chat.column.querySelector(`[data-key="${item.id}"] .user-text`));
    return item;
  }

  /** The first message opens the session on screen while the server is still making it. */
  async function startSession(text, rawText, held) {
    const { projectId } = view;
    const { images } = held;
    const here = opening;
    const files = await composer.attachments.pathsIn(currentProject());
    // A file that did not go says so itself; a person who left or went on typing meanwhile has not sent this yet.
    if (!files || here !== opening || composer.value.trim() !== rawText) return undefined;
    // What the letter and the start screen's words leave from, measured before the page changes under them.
    const from = composer.fieldBox();
    const homeWords = homeEl.firstElementChild;
    const homeBox = homeWords?.getBoundingClientRect();
    stop();
    const mine = opening;
    const feed = createFeed();
    feed.task = { status: "starting" };
    const making = post("/api/tasks", { goal: text, ...(projectId ? { project_id: Number(projectId) } : {}), ...(files.length ? { files } : {}) });
    view = { kind: "session", publicId: "", projectId, feed, task: null, link: "up", making };
    composer.sent(held);
    composer.move(START, MAKING);
    homeEl.hidden = true;
    feedEl.hidden = false;
    paint();
    flyHomeAway(homeWords, homeBox);
    place(feed, rawText, images, from);
    let task;
    try {
      task = await making;
    } catch (error) {
      if (mine === opening) {
        composer.move(MAKING, START);
        showNew(projectId);
      }
      composer.giveBack(START, rawText, held);
      return sendFailed(error);
    }
    composer.move(MAKING, task.public_id);
    refresh("tasks", "machines", "projects");
    // The person went elsewhere while it was being created: it is in the list, the screen they chose stays.
    if (mine !== opening) return undefined;
    history.replaceState(null, "", `/m/s/${task.public_id}`);
    flying = true;
    attach(task, feed);
    return undefined;
  }

  /** A later message leaves the box at once, so the next one can be typed while it is on its way. */
  async function sendInto(here, text, rawText, held) {
    const { publicId, feed } = here;
    const { images } = held;
    const now = opening;
    const files = await composer.attachments.pathsIn(currentProject());
    if (!files || now !== opening || composer.value.trim() !== rawText) return undefined;
    const from = composer.fieldBox();
    composer.sent(held);
    // Before the history is in, the message has no place to stand yet: it comes with the history.
    const item = here.task || here.making ? place(feed, rawText, images, from) : null;
    try {
      const { id } = here.task ?? await here.making ?? await api(`/api/sessions/${publicId}`);
      await post(`/api/tasks/${id}/messages`, { text, ...(files.length ? { files } : {}) });
      refresh("tasks");
    } catch (error) {
      if (item) dropPending(feed, item);
      if (view.feed === feed) chat.render(feed);
      // The session has its address by now, or was never made: then the words go to the start screen, as the first ones did.
      composer.giveBack(publicId || (view.feed === feed && view.publicId) || START, rawText, held);
      sendFailed(error);
    }
  }

  async function pause() {
    if (!view.task) return;
    try {
      await post(`/api/tasks/${view.task.id}/pause`);
    } catch (error) {
      toast(error.localized, "error");
    }
  }

  async function answer(request, reply) {
    const { feed, task } = view;
    const others = () => feed.dialogs.filter((d) => d.request_id !== request.request_id);
    feed.dialogs = others();
    paintDock();
    try {
      await post(`/api/tasks/${task.id}/input`, { request_id: request.request_id, ...reply });
    } catch (error) {
      // The agent is still waiting for this answer, so the question comes back.
      if (error.code !== "not_waiting") feed.dialogs = [request, ...others()];
      paintDock();
      toast(error.localized, "error");
    }
  }

  /** Under the project's name: the projects to look through, and a new one (made the way the web workspace makes it). */
  function projectMenu(anchor) {
    const current = view.kind === "session" ? view.task?.project_id : view.projectId;
    openPopover(anchor, [
      { icon: icon("folder", 20), label: t("no project"), on: !current, check: icon("check", 18), onSelect: () => {
        localStorage.setItem("kvist.project", "none");
        go("/m/", true);
      } },
      ...account.projects.map((project) => ({ icon: icon("folder", 20), label: project.name, on: String(project.id) === String(current), check: icon("check", 18), onSelect: () => go(`/m/p/${project.id}`, true) })),
      { divider: true },
      { icon: icon("plus", 20), label: t("new project"), onSelect: () => projectSheet((project) => go(`/m/p/${project.id}`, true)) },
    ], { below: true });
  }

  function sessionMenu() {
    if (view.kind !== "session" || !view.task) return;
    const task = view.task;
    openSheet({
      title: titleOf(task) || t("session"),
      build: (close) => [
        h("button", { class: "row", type: "button", onclick: () => {
          close();
          rename();
        } }, icon("edit", 20), h("span", { class: "row-main" }, t("rename"))),
        task.status === "paused"
          ? h("button", { class: "row", type: "button", onclick: async () => {
            close();
            // While the time is out the server would answer 402: offer the way to pay instead of a button that fails.
            if (resumeWay(task, account) === "pay") return timeUpSheet(task);
            try {
              await post(`/api/tasks/${task.id}/resume`);
            } catch (error) {
              if (!guide(error.code)) toast(error.localized, "error");
            }
            return undefined;
          } }, icon("play", 20), h("span", { class: "row-main" }, t("continue")))
          : null,
        h("button", { class: "row", type: "button", onclick: async () => {
          close();
          await native.copy(`${location.origin}/m/s/${task.public_id}`);
          toast(t("link copied"));
        } }, icon("copy", 20), h("span", { class: "row-main" }, t("copy link"))),
      ],
    });
  }

  function rename() {
    const task = view.task;
    openSheet({
      title: t("rename"),
      build: (close) => {
        const input = h("input", { class: "field", value: titleOf(task), maxlength: "120", enterkeyhint: "done" });
        const save = async () => {
          try {
            view.task = await api(`/api/tasks/${task.id}`, { method: "PATCH", body: { title: input.value } });
            refresh("tasks");
            close();
            paint();
          } catch (error) {
            toast(error.localized, "error");
          }
        };
        input.addEventListener("keydown", (event) => event.key === "Enter" && save());
        setTimeout(() => input.focus(), 250);
        return [input, h("button", { class: "btn primary", type: "button", onclick: save }, t("save"))];
      },
    });
  }

  // While a payment is under way the bought searches are read too: they may be what is being waited for.
  const readAgain = () => refresh("tasks", "sub", "machines", ...(payment() ? ["searches"] : [])).catch(() => {});
  let readAt = Date.now();
  setInterval(() => {
    const busy = account.tasks.some((task) => WORKING.has(task.status) || task.status === "waiting_for_user");
    if (document.hidden || Date.now() - readAt < (busy ? BUSY_REFRESH_MS : TASK_REFRESH_MS)) return;
    readAt = Date.now();
    readAgain();
  }, BUSY_REFRESH_MS);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) return;
    readAgain();
    if (payment()) seePayment();
    const { images, files } = composer.attachments;
    reloadIfOutdated(() => composer.value.trim().length > 0 || images.length > 0 || files.length > 0 || sheetOpen());
  });

  return {
    showNew,
    showSession,
    /** The phone's back key: true when something closed. */
    back: () => {
      if (drawer.isOpen()) {
        drawer.close();
        return true;
      }
      return false;
    },
    machineState: () => machineState(account.machines),
    /** The address of what is on screen. */
    path: () => (view.publicId ? `/m/s/${view.publicId}` : view.projectId ? `/m/p/${view.projectId}` : "/m/"),
  };
}
