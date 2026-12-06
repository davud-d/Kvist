// The rail: the only thing always on screen besides the work itself. Home (start work, see what changed),
// every task (search), and at the bottom the server and the settings. Each has a word under its icon, because
// an icon alone does not say "server". The home button carries the one dot that says something needs a look:
// yellow when a task waits for the person, blue when one finished since they last looked. Hovering the home
// button (or focusing it) opens the drawer beside it: projects to choose for the next task, and sessions to
// open back.

import { needsYou, railSignal } from "../attention.js";
import { goHome, openTask } from "../actions.js";
import { WORKING, account, displayState, onAccount } from "../cloud.js";
import { fill, frameThrottle, h, icon } from "../dom.js";
import { t } from "../i18n.js";
import { setPref, setSheet, store, subscribe } from "../store.js";
import { openPalette, taskRow } from "./palette.js";
import { toggleSettings } from "./settings.js";

const MACHINE_DOT = { ready: "idle", working: "running", waiting_for_you: "asks", creating: "starting", waking: "starting", error: "gone" };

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

/** The drawer beside the home button: projects (the one a new task goes to) and sessions. */
function mountHomeDrawer(home) {
  const nav = h("div", { class: "home-nav" });
  const drawer = h("div", { class: "home-drawer", hidden: true });
  const projectsBody = h("div", { class: "drawer-rows" });
  const sessionsBody = h("div", { class: "drawer-rows" });
  drawer.append(h("div", { class: "drawer-head" }, t("projects")), projectsBody, h("div", { class: "drawer-sep" }), h("div", { class: "drawer-head" }, t("sessions")), sessionsBody);
  nav.append(home, drawer);

  const open = () => { drawer.hidden = false; };
  const close = () => { drawer.hidden = true; };

  const paint = () => {
    const chosen = String(store.prefs.project);
    const projects = account.projects.map((project) => {
      const id = String(project.id);
      const picked = id === chosen;
      let check = null;
      if (picked) {
        check = icon("check", 16);
        check.classList.add("pick");
      }
      return h("button", {
        class: `menu-item${picked ? " on" : ""}`, type: "button", role: "menuitemradio", "aria-checked": String(picked),
        onclick: () => { setPref("project", id); close(); },
      }, icon("folder", 16), h("span", {}, project.name), check);
    });
    fill(projectsBody, projects.length ? projects : h("p", { class: "drawer-empty" }, t("warn no projects")));
    const sessions = orderedSessions();
    fill(sessionsBody, sessions.length ? sessions.map((task) => taskRow(task, { onclick: () => openTask(task) })) : h("p", { class: "drawer-empty" }, t("no tasks yet")));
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
  const home = railButton("kvist", t("home"), () => goHome(), { title: `${t("home")} (Ctrl+\\)` });
  home.classList.add("rail-home");
  const tasks = railButton("list", t("tasks"), () => openPalette(), { title: `${t("all tasks")} (Ctrl+K)` });
  const server = railButton("server", t("server"), () => setSheet({ kind: "server" }));
  const gear = railButton("gear", t("settings"), () => toggleSettings(gear), { "aria-haspopup": "dialog" });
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
