// The app's one screen: a bar, the conversation (or the start of a new one), a dock with the composer, and the
// drawer. It decides what the rest do: open a session, send a message, pause, and which sheet a problem needs.

import { account, changed, onAccount, refresh } from "./account.js";
import { api, post } from "./api.js";
import { createChat } from "./chat.js";
import { setPictureTask } from "./web/pictures.js";
import { createComposer } from "./composer.js";
import { dialogFor } from "./dialogs.js";
import { fill, h, icon } from "./dom.js";
import { createDrawer } from "./drawer.js";
import { addPending, createFeed, dropPending, working } from "./feed.js";
import { flyHomeAway, flyMessage } from "./flight.js";
import { createStatus } from "./status.js";
import { providerMark } from "./mark.js";
import { openModelMenu, pickedLabel } from "./modelmenu.js";
import { effortOf, effortWord, openDial } from "./dial.js";
import { imageGoal } from "./attachments.js";
import { openPopover } from "./popover.js";
import { clock, titleOf } from "./format.js";
import { homeView } from "./home.js";
import { lang, t } from "./i18n.js";
import { mountHints } from "./hints.js";
import * as native from "./native.js";
import { banner, cannotRun, machineState, WORKING } from "./rules.js";
import { openSheet, toast } from "./sheet.js";
import { openStream } from "./session.js";
import { accountSheet } from "./sheets/account.js";
import { plansSheet } from "./sheets/billing.js";
import { keySheet } from "./sheets/key.js";
import { projectSheet } from "./sheets/project.js";
import { reloadIfOutdated } from "./update.js";
import { askRows, noticeDrawer } from "./questions.js";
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
const STORE_TEXT = { "banner no plan": "banner no plan store", "banner no hours": "banner no hours store" };

/** What a problem sending needs from the person: the sheet that fixes it. */
function fixFor(code) {
  if (code === "no_subscription" || code === "no_hours") return native.storeBuild() ? null : plansSheet;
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
  const hints = (field) => mountHints(field, {
    account: () => ({ tasks: account.tasks, sub: account.sub, createdAt: account.me?.created_at }),
    language: () => lang.current,
    // In the middle of the screen, where the question stands, not in the box at the bottom.
    target: () => homeEl.querySelector(".home h1"),
    prop: "textContent",
    rows: 2,
  });
  let catalog;
  const mentions = () => view.feed?.mentions ?? (catalog ??= api("/api/commands")
    .then(data => data.manifest?.mentions ?? []).catch(error => { console.warn(error.message); return []; }));
  const composer = createComposer({ mentions, onSend: (text, images) => send(text, images), onStop: () => pause(), chips, onPlus: (anchor) => plusMenu(anchor), hints });
  const bannerEl = h("div", { class: "banner-slot" });
  const dialogEl = h("div", { class: "dialog-slot" });
  const note = h("p", { class: "dock-note" });
  const dock = h("footer", { class: "dock" }, bannerEl, dialogEl, composer.node, note);

  const title = h("div", { class: "t1" });
  const menuDot = h("i", { class: "dot", hidden: true });
  // New session and more: only once there is a session to leave or to act on; an empty start has neither.
  const pill = h("div", { class: "glass-pill", hidden: true },
    h("button", { type: "button", aria: { label: t("new session") }, onclick: () => go("/m/") }, icon("new-chat", 20)),
    h("button", { type: "button", aria: { label: t("more") }, onclick: () => sessionMenu() }, icon("more", 20)));
  const bar = h("header", { class: "bar" },
    h("button", { class: "glass-btn", type: "button", aria: { label: t("sessions") }, onclick: () => drawer.open() }, icon("menu", 20), menuDot),
    h("div", { class: "bar-title" }, h("button", { class: "title-btn", type: "button", "aria-haspopup": "menu", onclick: (event) => projectMenu(event.currentTarget) }, title, icon("chevron-down", 16))),
    pill);

  const drawer = createDrawer({
    onNew: () => go("/m/"),
    onSession: (publicId) => go(`/m/s/${publicId}`),
    onProject: (id) => go(`/m/p/${id}`),
    onAddProject: () => projectSheet((project) => go(`/m/p/${project.id}`)),
    onAccount: accountSheet,
  });

  root.replaceChildren(bar, homeEl, feedEl, jump, dock, drawer.node);
  // The bars are glass over the conversation, so the conversation leaves room for the dock by its height.
  new ResizeObserver(() => root.style.setProperty("--dock-h", `${dock.offsetHeight}px`)).observe(dock);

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
    title.textContent = account.projects.find((p) => String(p.id) === String(projectId))?.name || t("no project");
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
    ]);
  }

  function paintChips() {
    const key = account.key;
    const level = effortWord(effortOf());
    fill(chips,
      h("button", { class: "chip small", type: "button", "aria-haspopup": "dialog", onclick: openModelMenu },
        key?.set ? providerMark(key.provider, key.label, 16) : null,
        h("span", { class: "model-label" }, pickedLabel()), icon("chevron-down", 14)),
      key?.set ? h("button", { class: "gauge-btn", type: "button", "aria-haspopup": "dialog",
        aria: { label: `${t("effort")}, ${level}` }, onclick: openDial }, icon("gauge", 18), h("span", {}, level)) : null);
  }

  function paintBanner() {
    const found = banner({ account, task: view.task, link: link() });
    const appears = found && !bannerEl.firstElementChild;
    if (!found) {
      sink(bannerEl.firstElementChild, dock);
      return fill(bannerEl);
    }
    // A store app says what is missing and stops there: no plans to open, no hint to buy elsewhere.
    const store = native.storeBuild() && found.action === "plans";
    const action = found.action === "plans" ? (store ? null : plansSheet) : found.action === "key" ? () => keySheet() : null;
    fill(bannerEl, h("div", { class: `banner ${found.level}` },
      h("span", {}, t(store ? STORE_TEXT[found.text] ?? found.text : found.text, found.params.seconds === undefined ? {} : { time: clock(found.params.seconds).replace(/^0:/, "0:") })),
      action ? h("button", { class: "banner-action", type: "button", onclick: action }, t(found.action === "plans" ? "see plans" : "add key")) : null));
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

  // -- showing -----------------------------------------------------------------------------------------

  function stop() {
    opening += 1;
    view.stream?.close();
    view.stream = null;
    chat.reset();
  }

  /** The project the person works in stays theirs between visits; "none" is a choice too, not a gap to fill. */
  function rememberedProject() {
    const stored = localStorage.getItem("kvist.project");
    if (stored === "none") return "";
    const known = account.projects.find((p) => String(p.id) === stored) ?? account.projects[0];
    return known ? String(known.id) : "";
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
    homeEl.replaceChildren(homeView());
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
      onLink: (state) => {
        if (!live()) return;
        view.link = state;
        paintBanner();
      },
    });
    view.stream = stream;
  }

  // -- doing ---------------------------------------------------------------------------------------------------

  function guide(code) {
    const fix = fixFor(code);
    if (fix) fix();
    return Boolean(fix);
  }

  async function send(rawText, images = []) {
    const asked = view.feed?.dialogs[0];
    if (takesWords(asked) && !images.length) {
      composer.clear();
      return answer(asked, { value: rawText });
    }
    const blocked = cannotRun(account);
    if (blocked && guide(blocked)) return undefined;
    const text = imageGoal(rawText, images);
    return view.kind === "new" ? startSession(text, rawText, images) : sendInto(view, text, rawText, images);
  }

  function sendFailed(error) {
    if (error.status === 401) onAuth();
    else if (!guide(error.code)) toast(error.localized || t("send failed"), "error");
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
  async function startSession(text, rawText, images) {
    const { projectId } = view;
    // What the letter and the start screen's words leave from, measured before the page changes under them.
    const from = composer.fieldBox();
    const homeWords = homeEl.firstElementChild;
    const homeBox = homeWords?.getBoundingClientRect();
    stop();
    const mine = opening;
    const feed = createFeed();
    feed.task = { status: "starting" };
    const making = post("/api/tasks", { goal: text, ...(projectId ? { project_id: Number(projectId) } : {}) });
    view = { kind: "session", publicId: "", projectId, feed, task: null, link: "up", making };
    composer.forget(START);
    composer.open(MAKING);
    homeEl.hidden = true;
    feedEl.hidden = false;
    paint();
    flyHomeAway(homeWords, homeBox);
    place(feed, rawText, images, from);
    let task;
    try {
      task = await making;
    } catch (error) {
      if (mine === opening) showNew(projectId);
      composer.giveBack(START, rawText, images);
      return sendFailed(error);
    }
    composer.move(MAKING, task.public_id);
    refresh("tasks", "machines");
    // The person went elsewhere while it was being created: it is in the list, the screen they chose stays.
    if (mine !== opening) return undefined;
    history.replaceState(null, "", `/m/s/${task.public_id}`);
    flying = true;
    attach(task, feed);
    return undefined;
  }

  /** A later message leaves the box at once, so the next one can be typed while it is on its way. */
  async function sendInto(here, text, rawText, images) {
    const { publicId, feed } = here;
    const from = composer.fieldBox();
    composer.clear();
    // Before the history is in, the message has no place to stand yet: it comes with the history.
    const item = here.task || here.making ? place(feed, rawText, images, from) : null;
    try {
      const { id } = here.task ?? await here.making ?? await api(`/api/sessions/${publicId}`);
      await post(`/api/tasks/${id}/messages`, { text });
      refresh("tasks");
    } catch (error) {
      if (item) dropPending(feed, item);
      if (view.feed === feed) chat.render(feed);
      // The session has its address by now, or was never made: then the words go to the start screen, as the first ones did.
      composer.giveBack(publicId || (view.feed === feed && view.publicId) || START, rawText, images);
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
            try {
              await post(`/api/tasks/${task.id}/resume`);
            } catch (error) {
              toast(error.localized, "error");
            }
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

  let readAt = Date.now();
  setInterval(() => {
    const busy = account.tasks.some((task) => WORKING.has(task.status) || task.status === "waiting_for_user");
    if (document.hidden || Date.now() - readAt < (busy ? BUSY_REFRESH_MS : TASK_REFRESH_MS)) return;
    readAt = Date.now();
    refresh("tasks", "sub", "machines").catch(() => {});
  }, BUSY_REFRESH_MS);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) return;
    refresh("tasks", "sub", "machines").catch(() => {});
    reloadIfOutdated(() => composer.value.trim().length > 0);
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
