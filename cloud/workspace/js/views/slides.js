import { fill, h, icon, spinner } from "../dom.js";
import { readyExport } from "../downloads.js";
import { t } from "../i18n.js";

// Accept only the bounded baseline JPEGs produced by pdftoppm, even from a compromised runner.
export function validSlide(line) {
  if (line.length > 6 * 1024 * 1024 || line.length % 4 || !line.startsWith("/9j/")) return false;
  if (/[^A-Za-z0-9+/]/.test(line.replace(/={1,2}$/, ""))) return false;
  if (!atob(line.slice(-8)).endsWith("\xff\xd9")) return false;
  const header = atob(line.slice(0, 512));
  const word = (i) => header.charCodeAt(i) * 256 + header.charCodeAt(i + 1);
  let i = 2;
  while (i + 9 <= header.length) {
    const tag = word(i);
    if (tag === 0xffc0) return [word(i + 5), word(i + 7)].every((n) => n > 0 && n <= 1600);
    if (tag !== 0xffe0 && tag !== 0xffdb) return false;
    i += 2 + word(i + 2);
  }
  return false;
}

export function deckView(taskId, path, signal) {
  const root = h("section", { class: "deck", tabindex: "0", "aria-label": t("presentation") });
  async function load() {
    fill(root, h("div", { class: "deck-status", role: "status" }, spinner(), t("slides loading")));
    try {
      const url = await readyExport(taskId, { paths: [path], slides: true }, signal);
      const response = await fetch(url, { signal });
      if (!response.ok) throw new Error("Slide download failed");
      const pages = (await response.text()).trim().split("\n", 101);
      if (pages.length > 100 || !pages.every(validSlide)) throw new Error("Invalid slides");
      signal.throwIfAborted();
      showSlides(root, pages.map((page) => "data:image/jpeg;base64," + page));
    } catch (error) {
      if (signal.aborted) return;
      console.warn("Presentation preview failed", error);
      fill(root, h("div", { class: "deck-status", role: "alert" }, t("slides error"),
        h("button", { class: "btn", onclick: load }, t("retry machine"))));
    }
  }
  load();
  queueMicrotask(() => root.focus({ preventScroll: true }));
  return root;
}

function showSlides(root, pages) {
  let current = 0;
  const last = pages.length - 1;
  const image = h("img", { draggable: "false" });
  const stage = h("div", { class: "deck-stage" }, image);
  const counter = h("output", { "aria-live": "polite" });
  const arrow = (key, delta) => h("button", { class: "btn icon-only", title: t(key), "aria-label": t(key),
    onclick: () => select(current + delta) }, icon("arrowLeft", 19));
  const back = arrow("slide back", -1);
  const next = arrow("slide next", 1);
  const thumbs = pages.map((src, i) => h("button", { "aria-label": t("slide") + " " + (i + 1), onclick: () => select(i) },
    h("img", { src, alt: "", loading: "lazy" }), h("span", {}, String(i + 1))));
  fill(root, stage, h("div", { class: "deck-controls" }, back, counter, next), h("div", { class: "deck-strip" }, thumbs));

  function select(index) {
    if (index < 0 || index > last) return;
    thumbs[current].removeAttribute("aria-current");
    current = index;
    thumbs[index].setAttribute("aria-current", "true");
    thumbs[index].scrollIntoView({ block: "nearest", inline: "nearest" });
    image.src = pages[index];
    image.alt = t("slide") + " " + (index + 1);
    counter.textContent = (index + 1) + " / " + pages.length;
    back.disabled = index === 0;
    next.disabled = index === last;
    if (document.activeElement === document.body) root.focus();
  }

  root.onkeydown = (event) => {
    const keys = { ArrowLeft: current - 1, ArrowRight: current + 1, Home: 0, End: last };
    if (!Object.hasOwn(keys, event.key)) return;
    event.preventDefault();
    select(keys[event.key]);
  };
  let start;
  stage.onpointerdown = (event) => {
    start = event.clientX;
    stage.setPointerCapture(event.pointerId);
  };
  stage.onpointerup = (event) => {
    const distance = event.clientX - start;
    if (Math.abs(distance) > 40) select(current - Math.sign(distance));
  };
  select(0);
}
