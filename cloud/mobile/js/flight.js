// A sent message leaves the box like a letter and flies to its place in the conversation, while the start screen's words
// drift up and away. It starts with the press, not with the server's answer, and is one movement from end to end: it
// gathers speed, bends and settles without ever stopping on the way. Only a transform moves, so the compositor runs it at
// the screen's own rate. The message itself is already in its place, hidden until the letter lies exactly over it.

import { h } from "./dom.js";
import { animate, finished, playing } from "./web/motion.js";

const FLIGHT_MS = 460;
const AWAY_MS = 260;
// Points along the way, close enough together that the straight lines between them are not seen at 240 Hz.
const POINTS = 72;
// Where the words stand inside the field and inside the bubble.
const FIELD_PAD = { x: 6, y: 7 };
const BUBBLE_PAD = { x: 16, y: 10 };

/** The start screen's words lift away from where they stood. */
export function flyHomeAway(node, rect) {
  if (!playing() || !node) return;
  const ghost = node.cloneNode(true);
  Object.assign(ghost.style, { position: "fixed", left: `${rect.left}px`, top: `${rect.top}px`, width: `${rect.width}px`, margin: "0", pointerEvents: "none", zIndex: "19" });
  document.body.append(ghost);
  const run = animate(ghost, [{ opacity: 1, transform: "none" }, { opacity: 0, transform: "translateY(-28px)" }], { ms: AWAY_MS, fill: "forwards" });
  finished(run).then(() => ghost.remove());
}

/** A spring with no bounce, from 0 to 1 over `t` from 0 to 1: it starts from rest and settles softly. */
const settle = (t, pull) => (1 - (1 + pull * t) * Math.exp(-pull * t)) / (1 - (1 + pull) * Math.exp(-pull));

/** The whole way from `dx, dy` to the place. The height is made up sooner than the width, and that bends the path. */
export function wayHome(dx, dy) {
  return Array.from({ length: POINTS + 1 }, (_, index) => {
    const t = index / POINTS;
    const x = dx * (1 - settle(t, 7));
    const y = dy * (1 - settle(t, 9));
    // The letter folds a little while it is fastest.
    const fold = Math.sin(Math.PI * Math.sqrt(t)) ** 2;
    return { x, y, transform: `translate(${x.toFixed(2)}px, ${y.toFixed(2)}px) scale(${(1 - 0.04 * fold).toFixed(4)}, ${(1 - 0.14 * fold).toFixed(4)})` };
  });
}

/** `from` is the field's box the words leave, `bubble` the message where it will stay. */
export async function flyMessage(from, bubble) {
  if (!playing() || !bubble) return;
  // The letter is its arrival: the message's own would put it a few pixels off while it is measured.
  bubble.closest(".item").getAnimations().forEach((animation) => animation.cancel());
  const box = bubble.getBoundingClientRect();
  const letter = h("div", { class: "user-text flight" }, bubble.textContent);
  Object.assign(letter.style, { left: `${box.left}px`, top: `${box.top}px`, width: `${box.width}px`, height: `${box.height}px` });
  const way = wayHome(from.left + FIELD_PAD.x - box.left - BUBBLE_PAD.x, from.top + FIELD_PAD.y - box.top - BUBBLE_PAD.y);
  bubble.style.visibility = "hidden";
  document.body.append(letter);
  try {
    await finished(animate(letter, way.map(({ transform }) => ({ transform })), { ms: FLIGHT_MS, curve: "linear", fill: "both" }));
  } finally {
    bubble.style.visibility = "";
    letter.remove();
  }
}
