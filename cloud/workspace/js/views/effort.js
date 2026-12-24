// How hard the model thinks, as a dial: the level in words, the model it applies to, and a track with a stop per
// level (effort-track.js), with what hides past its ends (effort-ends.js). The choice is saved once, when the hand lets go
// (every save is a request).

import { effortNow, setEffort } from "../actions.js";
import { h, icon } from "../dom.js";
import { effortEnds, OFF, PERSISTENT, STOPS, stopOf } from "../effort-ends.js";
import { effortTrack, roll } from "../effort-track.js";
import { t } from "../i18n.js";
import { pickedLabel } from "./model-picker.js";

const DEFAULT = "medium";
const SAVE_AFTER_MS = 400;
const LADDER = [OFF, ...STOPS, PERSISTENT];

export const effortWord = (level) => t(`effort ${level}`);

/** The dial. `compact`: under the model list, one line of words over the track; else it also names the model and can be reset. */
export function effortDial({ compact = false } = {}) {
  let level = effortNow();
  const word = h("div", { class: "effort-word", "aria-live": "polite" });
  const reset = h("button", { class: "effort-reset", type: "button", title: t("effort reset"), "aria-label": t("effort reset"), onclick: () => {
    show(DEFAULT);
    save(0);
  } }, icon("reset", 16));

  // Several quick steps save once, the last one: each save is a request and a toast, and comparing with the
  // server's answer mid-flight would drop a step that lands back on the level the request is about to replace.
  let saved = level;
  let timer = 0;
  function save(wait) {
    clearTimeout(timer);
    timer = setTimeout(() => {
      if (level === saved) return;
      saved = level;
      setEffort(level, { quiet: true });
    }, wait);
  }

  function say(next) {
    const rise = LADDER.indexOf(next) > LADDER.indexOf(level);
    level = next;
    roll(word, effortWord(level), rise);
    reset.disabled = level === DEFAULT;
  }
  /** Any level, from outside the track: the thumb travels to it. */
  function show(next) {
    say(next);
    track.set(stopOf(next), next === OFF ? "off" : next === PERSISTENT ? "persistent" : "");
    ends.sync(next);
  }

  const track = effortTrack({
    count: STOPS.length, label: t("effort"), name: (i) => effortWord(STOPS[i]),
    onLevel: (i) => {
      say(STOPS[i]);
      ends.sync(level, true);
    },
    onCommit: (i) => {
      ends.sync(STOPS[i]);
      save(SAVE_AFTER_MS);
    },
    onPull: (side) => ends.slide(side),
    onCancel: () => show(saved),
  });
  const words = { off: t("effort off"), offLead: t("effort off lead"), offCosts: t("effort off costs"), back: t("effort back"),
    persistent: t("effort persistent name"), note: t("effort persistent note") };
  const head = compact ? h("div", { class: "effort-line", title: t("effort note") }, h("span", {}, t("effort")), word)
    : h("div", { class: "effort-head" }, h("span", { class: "effort-gauge" }, icon("gauge", 16)), word, reset);
  const ends = effortEnds({ line: head, track, words, level, pick: (to) => {
    show(to);
    save(0);
  } });
  show(level);
  if (compact) return h("div", { class: "effort-dial compact" }, ends.node);
  return h("div", { class: "effort-dial" }, h("div", { class: "effort-model" }, h("span", {}, pickedLabel())), ends.node);
}
