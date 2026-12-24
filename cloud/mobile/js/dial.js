// How hard the model thinks: the level in words, the model it applies to, and a track to pull (effort-track.js) with what hides
// past its ends (effort-ends.js), both shared with the web workspace. The choice is saved once, when the finger lets go.

import { account, refresh } from "./account.js";
import { api } from "./api.js";
import { h } from "./dom.js";
import { effortEnds, OFF, PERSISTENT, STOPS, stopOf } from "./effort-ends.js";
import { effortTrack, roll } from "./effort-track.js";
import { t } from "./i18n.js";
import { providerMark } from "./mark.js";
import { pickedLabel } from "./modelmenu.js";
import * as native from "./native.js";
import { openSheet, toast } from "./sheet.js";

export const LEVELS = [OFF, ...STOPS, PERSISTENT];
const DEFAULT = "medium";

export const effortOf = () => (LEVELS.includes(account.key?.effort) ? account.key.effort : DEFAULT);
export const effortWord = (level) => t(`effort ${level}`);

/** What the hand feels: in the apps the phone's own haptics; in a browser a short buzz where there is one (not on an iPhone). */
function feel(kind) {
  if (native.inApp()) native.haptic(kind === "on" ? "success" : "tick");
  else navigator.vibrate?.(kind === "on" ? [14, 50, 22] : kind === "pull" ? 16 : 7);
}

/** The dial; `compact` under the model list: one line of words over the track. */
export function dial({ compact = false } = {}) {
  let level = effortOf();
  let saved = level;
  const word = h("div", { class: "dial-word", "aria-live": "polite" });
  const reset = h("button", { class: "dial-reset", type: "button", aria: { label: t("effort reset") }, onclick: () => {
    show(DEFAULT);
    save();
  } }, t("effort reset"));

  function say(next) {
    const rise = LEVELS.indexOf(next) > LEVELS.indexOf(level);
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
  async function save() {
    const asked = level;
    if (asked === saved) return;
    saved = asked;
    try {
      await api("/api/effort", { method: "PUT", body: { level: asked } });
      await refresh("key");
    } catch (error) {
      if (saved === asked) {
        saved = effortOf();
        show(saved);
      }
      toast(error.localized, "error");
    }
  }

  const track = effortTrack({
    className: "dial-track", count: STOPS.length, label: t("effort"), name: (i) => effortWord(STOPS[i]), feel,
    onLevel: (i) => {
      say(STOPS[i]);
      ends.sync(level, true);
    },
    onCommit: (i) => {
      ends.sync(STOPS[i]);
      save();
    },
    onPull: (side) => ends.slide(side),
    onCancel: () => show(saved),
  });
  const words = { off: t("effort off"), offLead: t("effort off lead"), offCosts: t("effort off costs"), back: t("effort back"),
    persistent: t("effort persistent name"), note: t("effort persistent note") };
  const line = compact ? h("div", { class: "dial-line" }, h("span", {}, t("effort")), word) : word;
  const ends = effortEnds({ line, track, words, level, feel, pick: (to) => {
    show(to);
    save();
  } });
  show(level);

  if (compact) return h("div", { class: "dial compact" }, ends.node);
  const key = account.key;
  return h("div", { class: "dial" },
    h("div", { class: "dial-model" }, providerMark(key.provider, key.label, 16), h("span", {}, pickedLabel())),
    ends.node,
    reset);
}

export const openDial = () => openSheet({ title: t("effort"), build: () => dial() });
