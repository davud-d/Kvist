// How hard the model thinks, as a dial: the level in words, the model it applies to, and a track with a stop per
// level. Dragging shows each level as it passes; the choice is saved once, when the finger or mouse lets go
// (every save is a request and a toast). The keyboard moves it one stop at a time.

import { effortNow, setEffort } from "../actions.js";
import { h, icon } from "../dom.js";
import { effortEnds, STOPS, stopOf } from "../effort-ends.js";
import { t } from "../i18n.js";
import { animate } from "../motion.js";
import { pickedLabel } from "./model-picker.js";

const DEFAULT = "medium";
const SAVE_AFTER_MS = 400;
const LAST = STOPS.length - 1;

export const effortWord = (level) => t(`effort ${level}`);

/** The dial. `compact`: under the model list, one line of words over the track; else it also names the model and can be reset. */
export function effortDial({ compact = false } = {}) {
  let level = effortNow();
  let index = stopOf(level);
  let ends = null;
  const word = h("div", { class: "effort-word", "aria-live": "polite" });
  const reset = h("button", { class: "effort-reset", type: "button", title: t("effort reset"), "aria-label": t("effort reset"), onclick: () => choose(STOPS.indexOf(DEFAULT)) }, icon("reset", 16));
  const fillBar = h("div", { class: "effort-fill" });
  const thumb = h("div", { class: "effort-thumb" });
  const stops = STOPS.map((_, i) => h("i", { class: "effort-stop", style: `left:${stopAt(i)}` }));
  const track = h("div", { class: "effort-track", role: "slider", tabindex: "0", "aria-label": t("effort"), "aria-valuemin": "0", "aria-valuemax": String(LAST) }, fillBar, ...stops, thumb);

  function show(i, glide = true, to = STOPS[i]) {
    // Where the thumb is right now, mid-glide included, so a second step carries on from there.
    const from = { left: parseFloat(getComputedStyle(thumb).left), width: parseFloat(getComputedStyle(fillBar).width) };
    index = i;
    level = to;
    word.textContent = effortWord(level);
    fillBar.style.width = stopAt(i);
    thumb.style.left = stopAt(i);
    stops.forEach((stop, n) => stop.classList.toggle("passed", n < i));
    track.classList.toggle("max", i === LAST);
    track.setAttribute("aria-valuenow", String(i));
    track.setAttribute("aria-valuetext", effortWord(level));
    reset.disabled = level === DEFAULT;
    ends?.sync(level);
    if (glide && track.isConnected) travel(from);
  }

  // Every step travels to its stop, a drag's included, quickly enough to keep up with the hand.
  function settle() {
    thumb.getAnimations().forEach((a) => a.cancel());
    fillBar.getAnimations().forEach((a) => a.cancel());
  }
  function travel(from) {
    settle();
    const to = { left: thumb.offsetLeft, width: fillBar.offsetWidth };
    if (to.left === from.left) return;
    animate(thumb, [{ left: `${from.left}px` }, { left: `${to.left}px` }], { ms: GLIDE_MS });
    animate(fillBar, [{ width: `${from.width}px` }, { width: `${to.width}px` }], { ms: GLIDE_MS });
  }

  // Several quick steps save once, the last one: each save is a request and a toast, and comparing with the
  // server's answer mid-flight would drop a step that lands back on the level the request is about to replace.
  let saved = effortNow();
  let timer = 0;
  function save(wait) {
    clearTimeout(timer);
    timer = setTimeout(() => {
      if (level === saved) return;
      saved = level;
      setEffort(level, { quiet: true });
    }, wait);
  }

  function choose(i) {
    show(i);
    save(SAVE_AFTER_MS);
  }

  // The nearest stop under the pointer.
  const indexAt = (clientX) => {
    const box = track.getBoundingClientRect();
    const share = Math.min(1, Math.max(0, (clientX - box.left - INSET) / (box.width - 2 * INSET)));
    return Math.round(share * LAST);
  };
  track.addEventListener("pointerdown", (event) => {
    track.setPointerCapture(event.pointerId);
    track.classList.add("dragging");
    show(indexAt(event.clientX));
  });
  track.addEventListener("pointermove", (event) => {
    if (!track.hasPointerCapture(event.pointerId)) return;
    const i = indexAt(event.clientX);
    if (i !== index) show(i);
  });
  track.addEventListener("pointerup", () => {
    track.classList.remove("dragging");
    save(0);
  });
  track.addEventListener("keydown", (event) => {
    const step = { ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1 }[event.key];
    const to = event.key === "Home" ? 0 : event.key === "End" ? LAST : step === undefined ? null : Math.min(LAST, Math.max(0, index + step));
    if (to === null) return;
    event.preventDefault();
    choose(to);
  });

  show(index, false, level);
  const words = {
    off: t("effort off"), offLead: t("effort off lead"), offCosts: [t("effort off cost 1"), t("effort off cost 2"), t("effort off cost 3")],
    turnOff: t("effort turn off"), turnOn: t("effort turn on"), back: t("effort back"), persistent: t("effort persistent name"),
    on: t("effort persistent on"), note: t("effort persistent note"),
  };
  const head = compact ? h("div", { class: "effort-line", title: t("effort note") }, h("span", {}, t("effort")), word)
    : h("div", { class: "effort-head" }, h("span", { class: "effort-gauge" }, icon("gauge", 16)), word, reset);
  ends = effortEnds({ line: head, track, words, level, pick: (to) => {
    show(stopOf(to), false, to);
    save(0);
  } });
  if (compact) return h("div", { class: "effort-dial compact" }, ends.node);
  const model = h("div", { class: "effort-model" }, h("span", {}, pickedLabel()));
  return h("div", { class: "effort-dial" }, model, ends.node);
}

// The first and last stops sit inside the track's rounded ends, so the thumb never hangs over its edge.
const INSET = 14;
function stopAt(i) {
  return `calc(${INSET}px + (100% - ${2 * INSET}px) * ${i / LAST})`;
}

// Short and ease-out: the dial answers the hand, it does not perform.
const GLIDE_MS = 160;
