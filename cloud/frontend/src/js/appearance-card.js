// How the pages look: colours, size, motion. Kept in this browser under the key the workspace reads (workspace/js/store.js),
// so a choice made here is there at once; workspace/js/appearance.js applies the first two before any page is painted.
import { h, replace } from "./dom.js";
import { t } from "./i18n.js";

const KEY = "kvist.cloud.prefs";
const THEMES = ["system", "light", "dark"];
const SCALES = [1, 1.15, 1.3];
// The workspace's older palettes, as its theme.js reads them.
const LEGACY = { paper: "light", dusk: "dark", moss: "dark", ember: "dark", mono: "dark" };

function read() {
  try {
    return JSON.parse(localStorage.getItem(KEY)) ?? {};
  } catch (error) {
    // Storage blocked or not JSON: the page looks as the system says.
    if (error instanceof SyntaxError || error instanceof DOMException) return {};
    throw error;
  }
}

export const themeOf = (prefs) => (THEMES.includes(prefs.theme) ? prefs.theme : LEGACY[prefs.theme] ?? "system");

export function appearanceCard() {
  const body = h("div.stack");
  const set = (key, value) => {
    // Read again: the workspace keeps more under the same key, and may be open in another tab.
    const prefs = { ...read(), [key]: value };
    localStorage.setItem(KEY, JSON.stringify(prefs));
    document.documentElement.dataset.theme = themeOf(prefs);
    document.documentElement.dataset.motion = prefs.speed === 0 ? "off" : "on";
    draw();
  };
  const row = (name, options, current, key) => h("div.look-row", { role: "group", "aria-label": name },
    h("span", { text: name }),
    h("div.row", {}, options.map(([value, text]) => h("button.chip", { type: "button", "aria-pressed": String(value === current), text,
      onclick: () => set(key, value) }))));
  function draw() {
    const prefs = read();
    replace(body,
      row(t("settings.theme"), THEMES.map((theme) => [theme, t(`settings.themes.${theme}`)]), themeOf(prefs), "theme"),
      row(t("settings.size"), SCALES.map((scale) => [scale, `${Math.round(scale * 100)}%`]), prefs.scale ?? 1, "scale"),
      row(t("settings.motion"), [[1, t("settings.on")], [0, t("settings.off")]], prefs.speed === 0 ? 0 : 1, "speed"));
  }
  draw();
  return h("section.card", { id: "look" }, h("h2.h3", {}, t("settings.lookTitle")), body);
}
