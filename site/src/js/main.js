/**
 * main.js — the film, the run viewer, the savings calculator, copy and share
 * buttons, the language bar, reveal and nav state. Everything here is an
 * enhancement: the page is complete before this file runs.
 */
import { mountFilm } from "./film.js";

const LANG_KEY = "kvist.lang-bar";

const motionQuery = window.matchMedia("(prefers-reduced-motion: reduce)");
const reducedMotion = () => motionQuery.matches;
motionQuery.addEventListener?.("change", () => {
  window.dispatchEvent(new CustomEvent("kvist:motion"));
});

/* -- language bar ---------------------------------------------------------- */
/* No redirect: a shared link must land where it was shared. This only offers. */

function setupLangBar() {
  const bar = document.querySelector("[data-langbar]");
  if (!bar) return;
  const speaks = (navigator.language || "").toLowerCase().startsWith(bar.dataset.langbar);
  let dismissed = false;
  try {
    dismissed = localStorage.getItem(LANG_KEY) === "off";
  } catch {
    dismissed = false;
  }
  if (!speaks || dismissed) return;
  bar.hidden = false;
  // The bar is fixed, so the page gives up the height it covers.
  const reserve = () => document.body.style.setProperty("padding-bottom", `${bar.offsetHeight}px`);
  reserve();
  window.addEventListener("resize", reserve, { passive: true });
  bar.querySelector("[data-langbar-close]")?.addEventListener("click", () => {
    bar.hidden = true;
    document.body.style.removeProperty("padding-bottom");
    try {
      localStorage.setItem(LANG_KEY, "off");
    } catch {
      /* nothing to remember it with; the bar comes back next visit */
    }
  });
}

/* -- reveal and nav state ---------------------------------------------------- */

function setupReveal() {
  const groups = document.querySelectorAll(".reveal");
  if (!("IntersectionObserver" in window)) {
    for (const group of groups) group.classList.add("seen");
    return;
  }
  const watcher = new IntersectionObserver(
    (entries) => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        entry.target.classList.add("seen");
        watcher.unobserve(entry.target);
      }
    },
    { rootMargin: "0px 0px -10% 0px", threshold: 0.06 },
  );
  for (const group of groups) {
    [...group.children].forEach((child, index) => child.style.setProperty("--i", String(index)));
    watcher.observe(group);
  }
}

function setupRail() {
  const links = [...document.querySelectorAll(".rail a[href^='#']")];
  const sections = links.map((link) => document.getElementById(link.hash.slice(1))).filter(Boolean);
  if (!sections.length) return;
  const watcher = new IntersectionObserver(
    (entries) => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        for (const link of links) link.toggleAttribute("aria-current", link.hash === `#${entry.target.id}`);
      }
    },
    { rootMargin: "-45% 0px -50% 0px" },
  );
  for (const section of sections) watcher.observe(section);
}

/* -- copy and share ------------------------------------------------------------ */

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

function flash(button, text) {
  const label = button.dataset.label ?? button.textContent;
  button.dataset.label = label;
  button.textContent = text;
  clearTimeout(Number(button.dataset.timer));
  button.dataset.timer = String(setTimeout(() => (button.textContent = label), 1600));
}

/* The copy buttons ship hidden: without JavaScript the command is still
   selectable text, and a button that does nothing is worse than none. */
function setupCopy() {
  for (const button of document.querySelectorAll("[data-copy]")) {
    button.hidden = false;
    button.addEventListener("click", async () => {
      if (await copyText(button.dataset.copy)) flash(button, button.dataset.done);
    });
  }
}

/* A phone cannot run Kvist; it can send the page to the computer that will. */
function setupShare() {
  for (const button of document.querySelectorAll("[data-share]")) {
    button.addEventListener("click", async () => {
      const url = button.dataset.share;
      if (navigator.share) {
        try {
          await navigator.share({ url, title: document.title });
          return;
        } catch (error) {
          if (error?.name === "AbortError") return;
        }
      }
      if (await copyText(url)) flash(button, button.dataset.done);
    });
  }
}

/* -- the run viewer -------------------------------------------------------------- */

function setupRunViewer(film) {
  const dialog = document.querySelector("[data-run]");
  if (!dialog?.showModal) return null;
  const video = dialog.querySelector("[data-run-video]");
  const field = (name) => dialog.querySelector(`[data-run-${name}]`);
  const copy = field("copy");
  let prompt = "";

  const open = (source) => {
    const d = source.dataset;
    prompt = d.prompt;
    field("prompt").textContent = d.prompt;
    field("model").textContent = d.model;
    field("ui").textContent = d.ui;
    field("time").textContent = d.time;
    field("cost").textContent = d.cost;
    field("cost-row").hidden = !d.cost;
    copy.textContent = copy.dataset.label;
    video.poster = d.poster;
    video.src = d.video;
    film?.pause();
    dialog.showModal();
    video.play().catch(() => {});
  };

  copy.addEventListener("click", async () => {
    if (await copyText(prompt)) flash(copy, copy.dataset.done);
  });
  field("close").addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
  });
  dialog.addEventListener("close", () => {
    video.pause();
    film?.resume();
  });

  for (const link of document.querySelectorAll("[data-run-open]")) {
    link.addEventListener("click", (event) => {
      event.preventDefault();
      open(link);
    });
  }
  /** The film's "watch the whole run" opens the run it is showing. */
  return (sceneId) => {
    const source = document.querySelector(`.results [data-run-open][data-scene="${sceneId}"]`);
    if (source) open(source);
  };
}

/* -- savings ---------------------------------------------------------------------- */

function setupSavings() {
  const box = document.querySelector("[data-savings]");
  if (!box) return;
  const input = (name) => box.querySelector(`[data-in="${name}"]`);
  const output = (name) => box.querySelector(`[data-out="${name}"]`);
  const fmt = new Intl.NumberFormat(box.dataset.locale, { maximumFractionDigits: 0 });
  const currency = box.dataset.currency;
  const money = (n) => (box.dataset.locale.startsWith("ru") ? `${fmt.format(n)} ${currency}` : `${currency}${fmt.format(n)}`);
  const update = () => {
    const hours = Number(input("hours").value);
    const rate = Number(input("rate").value);
    const share = Number(input("share").value);
    const back = Math.round(hours * 4.33 * (share / 100));
    output("hours").textContent = String(hours);
    output("rate").textContent = money(rate);
    output("share").textContent = `${share}%`;
    output("back").textContent = fmt.format(back);
    output("money").textContent = money(back * rate);
    output("year").textContent = money(back * rate * 12);
  };
  for (const range of box.querySelectorAll("input[type=range]")) range.addEventListener("input", update);
  update();
}

/* -- boot ---------------------------------------------------------------------------- */

setupLangBar();
setupReveal();
setupRail();
setupCopy();
setupShare();
setupSavings();

const filmRoot = document.querySelector("[data-film]");
let film = null;
const openScene = setupRunViewer({ pause: () => film?.pause(), resume: () => film?.resume() });
if (filmRoot) {
  const ids = JSON.parse(filmRoot.querySelector("[data-film-data]").textContent).map((scene) => scene.id);
  film = mountFilm(filmRoot, {
    reducedMotion,
    openRun: (index) => openScene?.(ids[index]),
  });
  // The hero's "watch a whole run" follows the scene on screen.
  const heroLink = document.querySelector("[data-run-current]");
  filmRoot.addEventListener("film:scene", ({ detail }) => {
    const source = document.querySelector(`.results [data-run-open][data-scene="${ids[detail.index]}"]`);
    if (!heroLink || !source) return;
    for (const name of ["scene", "video", "poster", "prompt", "model", "ui", "time", "cost"]) {
      heroLink.dataset[name] = source.dataset[name];
    }
    heroLink.href = source.href;
  });
}
