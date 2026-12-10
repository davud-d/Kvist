/**
 * main.js — theme, language offer, copy buttons, the recordings' switch, and
 * the three things on the page that answer the reader: the gate (Fig. 1), the
 * journal's /revert (Fig. 4) and the running head. Everything here is an
 * addition: the page is complete before this file runs.
 */
import { mountColophon } from "./colophon.js";
import { mountGate } from "./gate.js";
import { mountMotion } from "./motion.js";

const THEME_KEY = "kvist.theme";
const LANG_KEY = "kvist.lang-bar";

const motionQuery = window.matchMedia("(prefers-reduced-motion: reduce)");
const reducedMotion = () => motionQuery.matches;

/* -- theme: paper or carbon ------------------------------------------------ */
/* The first value is applied by the inline script in <head>; this wires the
   switch. The button names the theme it switches to. */

function currentTheme() {
  const explicit = document.documentElement.dataset.theme;
  if (explicit) return explicit;
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

function setupTheme() {
  const button = document.querySelector("[data-theme-toggle]");
  if (!button) return;
  const label = () => {
    const next = currentTheme() === "dark" ? "light" : "dark";
    button.textContent = button.dataset[next];
  };
  label();
  button.addEventListener("click", () => {
    const next = currentTheme() === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    try {
      localStorage.setItem(THEME_KEY, next);
    } catch {
      /* private mode: the choice lasts as long as the tab */
    }
    label();
  });
}

/* -- language offer: no redirect, a shared link lands where it was shared.
   Whether it shows is decided by the inline script in <head>; this only
   dismisses it. -- */

function setupLangBar() {
  const bar = document.querySelector("[data-langbar]");
  bar?.querySelector("[data-langbar-close]")?.addEventListener("click", () => {
    document.documentElement.classList.remove("offer");
    try {
      localStorage.setItem(LANG_KEY, "off");
    } catch {
      /* nothing to remember it with; the offer comes back next visit */
    }
  });
}

/* -- the running head: the chapter you are in ------------------------------ */

function setupRunningHead() {
  const head = document.querySelector("[data-running]");
  const chapters = [...document.querySelectorAll("[data-chapter]")];
  if (!head || !chapters.length || !("IntersectionObserver" in window)) return;
  const first = head.textContent;
  const visible = new Set();
  const update = () => {
    const current = chapters.filter((chapter) => visible.has(chapter)).at(-1);
    head.textContent = current ? current.dataset.chapter : first;
  };
  const watcher = new IntersectionObserver(
    (entries) => {
      for (const entry of entries) {
        if (entry.isIntersecting) visible.add(entry.target);
        else visible.delete(entry.target);
      }
      update();
    },
    { rootMargin: "-64px 0px -70% 0px" },
  );
  for (const chapter of chapters) watcher.observe(chapter);
}

/* -- copy buttons ------------------------------------------------------------ */
/* They ship hidden: without a script the command is still selectable text, and
   a button that does nothing is worse than none. */

async function copyText(text) {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      /* not a secure context, or permission refused: fall through */
    }
  }
  const area = document.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "");
  area.style.position = "fixed";
  area.style.opacity = "0";
  document.body.append(area);
  area.select();
  const ok = document.execCommand("copy");
  area.remove();
  return ok;
}

function setupCopy() {
  for (const button of document.querySelectorAll("[data-copy]")) {
    button.hidden = false;
    const label = button.textContent;
    let timer = 0;
    button.addEventListener("click", async () => {
      if (!(await copyText(button.dataset.copy))) return;
      button.textContent = button.dataset.done;
      clearTimeout(timer);
      timer = setTimeout(() => {
        button.textContent = label;
      }, 1600);
    });
  }
}

/* -- the recordings: one interface at a time ------------------------------ */

function setupClips() {
  for (const box of document.querySelectorAll("[data-clips]")) {
    const tabs = box.querySelectorAll("[data-clip-tab]");
    const clips = box.querySelectorAll("[data-clip]");
    const show = (id) => {
      for (const clip of clips) {
        const chosen = clip.dataset.clip === id;
        clip.hidden = !chosen;
        if (!chosen) clip.pause();
      }
      for (const tab of tabs) tab.setAttribute("aria-pressed", String(tab.dataset.clipTab === id));
    };
    for (const tab of tabs) tab.addEventListener("click", () => show(tab.dataset.clipTab));
    show(tabs[0].dataset.clipTab);
  }
}

/* -- Fig. 4: /revert strikes the journal through, and back ---------------- */

function setupJournal() {
  const figure = document.querySelector("[data-journal]");
  const button = figure?.querySelector("[data-revert]");
  if (!button) return;
  const label = button.textContent;
  button.hidden = false;
  button.setAttribute("aria-pressed", "false");
  button.addEventListener("click", () => {
    const reverted = figure.classList.toggle("reverted");
    button.setAttribute("aria-pressed", String(reverted));
    button.textContent = reverted ? button.dataset.undo : label;
  });
}

/* -- the install command: the visitor's own system first ------------------ */

function setupInstallTabs() {
  const box = document.querySelector("[data-install-tabs]");
  if (!box) return;
  const tabs = [...box.querySelectorAll("[data-os]")];
  const panels = [...box.querySelectorAll("[data-os-panel]")];
  const show = (id) => {
    for (const tab of tabs) tab.setAttribute("aria-selected", String(tab.dataset.os === id));
    for (const panel of panels) panel.classList.toggle("on", panel.dataset.osPanel === id);
  };
  for (const tab of tabs) tab.addEventListener("click", () => show(tab.dataset.os));
  show(/windows/i.test(navigator.userAgent) ? "win" : "unix");
}

/* -- boot ------------------------------------------------------------------- */

setupTheme();
setupLangBar();
setupRunningHead();
setupCopy();
setupClips();
setupJournal();
setupInstallTabs();

const gate = document.querySelector("[data-gate]");
if (gate) mountGate(gate, { reducedMotion });

mountColophon(document.querySelector("[data-colophon]"));
mountMotion({ reducedMotion });
