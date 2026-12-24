// Interface preferences as CSS: light or dark (or the system's), size, motion.

import { setSpeed } from "./motion.js";
import { announce, store } from "./store.js";

export const THEMES = ["system", "light", "dark"];

/** A web page has nothing behind it to see through, so the glass is always solid. */
export const windowState = { transparent: false, safe: false };

// The pixel window had five palettes; "paper" was its light one, the others were dark.
const LEGACY = { paper: "light", dusk: "dark", moss: "dark", ember: "dark", mono: "dark" };

export function themeOf(prefs) {
  if (THEMES.includes(prefs.theme)) return prefs.theme;
  return LEGACY[prefs.theme] ?? "system";
}

const systemDark = () => typeof matchMedia === "function" && matchMedia("(prefers-color-scheme: dark)").matches;

/** What is on screen now: "light" or "dark". */
export function resolvedTheme(prefs = store.prefs) {
  const theme = themeOf(prefs);
  if (theme !== "system") return theme;
  return systemDark() ? "dark" : "light";
}

export function applyPrefs(prefs) {
  const root = document.documentElement;
  root.dataset.theme = themeOf(prefs);
  root.dataset.motion = prefs.speed > 0 ? "on" : "off";
  root.style.setProperty("--zoom", String(prefs.scale));
  setSpeed(prefs.speed);
}

// "As the system" follows the system while the page is open.
if (typeof matchMedia === "function") {
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
    if (themeOf(store.prefs) === "system") announce({ kind: "prefs", key: "theme" });
  });
}
