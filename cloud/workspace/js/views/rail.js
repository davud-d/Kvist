// The rail: the only thing always on screen besides the work itself. Home (start work, see what changed),
// every task (search), and at the bottom the server and the settings. Each has a word under its icon, because
// an icon alone does not say "server". The home button carries the one dot that says something needs a look:
// yellow when a task waits for the person, blue when one finished since they last looked. Hovering the home
// button (or focusing it) opens the drawer beside it: every project with the sessions that live in it hanging
// under it, and the project a new task goes to marked with a check.

import { needsYou, railSignal } from "../attention.js";
import { goHome, openTask } from "../actions.js";
import { WORKING, account, displayState, onAccount, projectName, workspaceOf } from "../cloud.js";
import { fill, frameThrottle, h, icon } from "../dom.js";
import { t } from "../i18n.js";
import { setPref, setSheet, store, subscribe } from "../store.js";
import { openPalette, taskRow } from "./palette.js";
import { openProjectDialog } from "./project-dialog.js";

const MACHINE_DOT = { ready: "idle", working: "running", waiting_for_you: "asks", creating: "starting", waking: "starting", error: "gone" };

/** The account's own pages; their "Back to workspace" leads to the address the person left from. */
function openSettings() {
  sessionStorage.setItem("kvist.back", location.pathname);
  location.assign("/settings");
}

function railButton(iconName, label, onclick, extra = {}) {
  const dot = h("span", { class: "rail-dot" });
  // Home wears Kvist's own mark (branding/icon.svg), not a line icon.
  const mark = iconName === "kvist" ? h("img", { src: "/workspace/icon.svg", alt: "", width: 32, height: 32 }) : icon(iconName, 20);
  const button = h("button", { class: "rail-btn", type: "button", onclick, ...extra }, h("span", { class: "rail-icon" }, mark, dot), h("span", { class: "rail-label" }, label));
  button.dot = dot;
  return button;
}

const timeOf = (task) => task.finished_at ?? task.started_at ?? task.created_at ?? "";
const rank = (task) => (needsYou(task) ? 0 : WORKING.has(task.status) ? 1 : 2);

/** Sessions newest first, waiting and running ahead of the rest — the same order as the task search. */
function orderedSessions() {
  return [...account.tasks].sort((a, b) => rank(a) - rank(b) || (timeOf(a) < timeOf(b) ? 1 : -1));
}

/**
 * Every project with its sessions, newest first inside each. A project with no sessions is kept: it is where
 * the next task goes. Sessions from before projects existed, or from a project that is gone, get a group of
 * their own instead of disappearing.
 */
function projectGroups() {
  const sessions = orderedSessions();
  const known = new Set(account.projects.map((project) => String(project.id)));
  const groups = account.projects.map((project) => ({
    id: String(project.id),
    name: project.name,
    pickable: true,
    sessions: sessions.filter((task) => workspaceOf(task) === String(project.id)),
  }));
  const loose = new Map();
  for (const task of sessions) {
    const id = workspaceOf(task);
    if (known.has(id)) continue;
    if (!loose.has(id)) loose.set(id, { id, name: projectName(id, account.projects, t("no project")), pickable: false, sessions: [] });
    loose.get(id).sessions.push(task);
  }
  return [...groups, ...loose.values()];
}

/** The drawer beside the home button: projects, each with its sessions under it. */
function mountHomeDrawer(home) {
  const nav = h("div", { class: "home-nav" });
  const drawer = h("div", { class: "home-drawer", hidden: true });
  const body = h("div", { class: "drawer-rows" });
  const add = h("button", { class: "drawer-project", type: "button", onclick: () => { drawer.hidden = true; openProjectDialog(); } },
    icon("plus", 16), h("span", { class: "drawer-project-name" }, t("new project")));
  drawer.append(h("div", { class: "drawer-head" }, t("projects")), body, add);
  nav.append(home, drawer);

  const open = () => { drawer.hidden = false; };
  const close = () => { drawer.hidden = true; };

  /** One project: its row (a button while it can take the next task) and its sessions under it. */
  const group = (item, chosen) => {
    const picked = item.pickable && item.id === chosen;
    let check = null;
    if (picked) {
      check = icon("check", 16);
      check.classList.add("pick");
    }
    const name = h("span", { class: "drawer-project-name" }, item.name);
    const head = item.pickable
      ? h("button", {
        class: `drawer-project${picked ? " on" : ""}`, type: "button", "aria-pressed": String(picked), title: t("project"),
        onclick: () => { setPref("project", item.id); close(); },
      }, icon("folder", 16), name, check)
      : h("div", { class: "drawer-project" }, icon("folder", 16), name);
    const sessions = item.sessions.length
      ? h("div", { class: "drawer-sessions" }, item.sessions.map((task) => taskRow(task, { showProject: false, onclick: () => { close(); openTask(task); } })))
      : h("p", { class: "drawer-empty" }, t("no project tasks"));
    return h("div", { class: "drawer-group" }, head, sessions);
  };

  const paint = () => {
    const chosen = String(store.prefs.project);
    const groups = projectGroups();
    fill(body, groups.length ? groups.map((item) => group(item, chosen)) : h("p", { class: "drawer-empty" }, t("warn no projects")));
  };

  nav.addEventListener("mouseenter", open);
  nav.addEventListener("mouseleave", close);
  home.addEventListener("focus", open);
  nav.addEventListener("focusout", (event) => { if (!nav.contains(event.relatedTarget)) close(); });
  drawer.addEventListener("keydown", (event) => {
    if (event.key === "Escape") { event.stopPropagation(); close(); home.focus(); }
  });

  return { nav, paint };
}

export function mountRail(root) {
  const home = railButton("kvist", t("home"), () => goHome(), { title: `${t("home")} (Ctrl+\\\\)` });
  home.classList.add("rail-home");
  const tasks = railButton("list", t("tasks"), () => openPalette(), { title: `${t("all tasks")} (Ctrl+K)` });
  const server = railButton("server", t("server"), () => setSheet({ kind: "server" }));
  const gear = railButton("gear", t("settings"), openSettings);
  const { nav, paint } = mountHomeDrawer(home);
  root.append(h("div", { class: "rail-top" }, nav, tasks), h("div", { class: "rail-bottom" }, server, gear));

  const redraw = frameThrottle(() => {
    home.classList.toggle("on", store.mode === "home");
    home.setAttribute("aria-current", store.mode === "home" ? "page" : "false");
    home.dot.className = `rail-dot ${railSignal(account.tasks, store.seen)}`;
    const status = displayState(account.machine);
    server.dot.className = `rail-dot machine ${MACHINE_DOT[status] ?? "quiet"}`;
    server.title = `${t("server")}: ${t(`status ${status}`)}`;
    server.classList.toggle("on", store.sheet?.kind === "server");
    fill(server.querySelector(".rail-label"), t("server"));
    paint();
  });
  subscribe(redraw);
  onAccount(redraw);
  redraw();
}
