// A change of state shown as a movement, not a jump. Only transforms and opacity move, so the browser's compositor runs
// it at the screen's own rate, 60 Hz or 240 Hz, whatever the page is doing meanwhile. The phone page loads this file too.

import { animate, finished, playing } from "./motion.js";

const ARRIVE_MS = 180;
const LEAVE_MS = 200;
const RISE_MS = 320;

/** What was put in place comes up in it: a screen, a line, a button's new sign. */
export const arrive = (el, from = "none", ms = ARRIVE_MS) => el && animate(el, [{ opacity: 0, transform: from }, { opacity: 1, transform: "none" }], { ms });

/** Call before `el` is taken out: a picture of it, put into `host`, sinks away from where it stood and takes no touches. */
export function sink(el, host) {
  if (!el || !playing()) return;
  const box = el.getBoundingClientRect();
  if (!box.height) return;
  const ghost = el.cloneNode(true);
  ghost.inert = true;
  ghost.setAttribute("aria-hidden", "true");
  Object.assign(ghost.style, { position: "fixed", left: `${box.left}px`, top: `${box.top}px`, width: `${box.width}px`, height: `${box.height}px`, maxWidth: "none", margin: "0", pointerEvents: "none" });
  ghost.classList.add("sinking");
  host.append(ghost);
  finished(animate(ghost, [{ opacity: 1, transform: "none" }, { opacity: 0, transform: "translateY(24px)" }], { ms: LEAVE_MS, fill: "forwards" })).then(() => ghost.remove());
}

/** A sheet that grew by `px` at the bottom edge rises by them, while `still` in it keeps its place. */
export function rise(sheet, px, still = null) {
  if (px <= 0) return;
  const move = (el, from) => animate(el, [{ transform: `translateY(${from}px)` }, { transform: "none" }], { ms: RISE_MS, curve: "drawer" });
  move(sheet, px);
  if (still) move(still, -px);
}
