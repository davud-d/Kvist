// What hides past the two ends of the effort track. At Max a bracket appears to the right of the track: pressed, it slides the
// track along and a small round button comes out from behind its end, somebody at a laptop while days and nights go by. That is
// Persistent Mode; switched on, the button and the whole track light up. At Low the same bracket on the left brings out "Turn
// off", which says what that costs. Nothing opens over anything: it is one strip, moved.
//
// Plain DOM, no imports: the same file is cloud/mobile/js/effort-ends.js and cloud/workspace/js/effort-ends.js, and its styles
// css/effort-ends.css (a test keeps both equal).

export const OFF = "false";
export const PERSISTENT = "persistent";
/** What the track itself has stops for; the ends live past it. */
export const STOPS = ["low", "medium", "high", "xhigh", "max"];

/** The stop the thumb stands at for any level: an end is shown at the edge nearest to it. */
export const stopOf = (level) => (level === OFF ? 0 : level === PERSISTENT ? STOPS.length - 1 : Math.max(0, STOPS.indexOf(level)));

function el(tag, className, ...children) {
  const node = document.createElement(tag);
  node.className = className;
  if (tag === "button") node.type = "button";
  node.append(...children);
  return node;
}

function button(className, label, picture, onclick) {
  const node = el("button", className);
  node.setAttribute("aria-label", label);
  node.title = label;
  node.innerHTML = picture;
  node.addEventListener("click", onclick);
  return node;
}

const BRACKET = '<svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m6 3.5 4.5 4.5L6 12.5"/></svg>';
const POWER = '<svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><path d="M12 3.5v8"/><path d="M7 6.6a7.5 7.5 0 1 0 10 0"/></svg>';

// Three skies over each other, the sun and the moon on one wheel, and somebody who goes on typing.
const SCENE = `<i class="pm-sky night"></i><i class="pm-sky dusk"></i><i class="pm-sky day"></i><i class="pm-glow"></i>
<svg viewBox="84 8 104 104" aria-hidden="true">
  <g class="pm-stars"><circle cx="101" cy="38" r="1.8"/><circle cx="122" cy="22" r="1.5"/><circle cx="152" cy="30" r="1.8"/><circle cx="171" cy="46" r="1.5"/></g>
  <g class="pm-wheel"><circle class="pm-sun" cx="136" cy="25" r="9"/><path class="pm-moon" d="M139 205a9 9 0 1 0 6 14 7.4 7.4 0 0 1-6-14z"/></g>
  <path class="pm-light" d="M172 62 124 46v34l44 10z"/>
  <g class="pm-room">
    <path d="M80 97h112v20H80z"/>
    <path d="M98 98c-4-15-1-31 13-34 11-2 17 5 17 15l1 19z"/>
    <circle cx="117" cy="51" r="10.5"/>
    <path d="M143 92h33v5h-33z"/><path d="m171 94 9-34 5 1-8 33z"/>
    <path class="pm-arm" d="M113 71l13 16 22 3" fill="none" stroke-width="7" stroke-linecap="round" stroke-linejoin="round"/>
  </g>
</svg>`;

/**
 * The dial with its ends. `words`: {off, offLead, offCosts, back, persistent, note}; `pick(level)` saves a level.
 * `track` is {node, tip} of effort-track.js. Returns {node, sync(level, held), slide(side)}: `sync` shows the level the track or
 * the account has now (`held`: a hand is on the track, which must not move from under it), `slide` brings out an end.
 */
export function effortEnds({ line, track, words, level, pick, feel = () => {} }) {
  let now = level;
  // An end that is on is in sight from the start: it is what the track shows.
  let side = level === OFF ? "left" : level === PERSISTENT ? "right" : "";
  // Where pressing an end again goes back to.
  let before = STOPS.includes(level) ? level : level === OFF ? "low" : "max";

  const off = button("ef-end ef-off", words.off, POWER, () => choose(now === OFF ? before : OFF));
  const persistent = button("ef-end pm", words.persistent, SCENE, () => choose(now === PERSISTENT ? before : PERSISTENT));
  const left = button("ef-arrow left", "", BRACKET, () => slide(side === "right" ? "" : "left"));
  const right = button("ef-arrow right", "", BRACKET, () => slide(side === "left" ? "" : "right"));
  const note = el("p", "ef-note");
  note.setAttribute("aria-live", "polite");
  const node = el("div", "ef", line, el("div", "ef-row", left, el("div", "ef-view", el("div", "ef-strip", off, track.node, persistent)), right, track.tip), note);

  function slide(to) {
    side = to;
    paint();
    (to === "left" ? off : to === "right" ? persistent : track.node).focus({ preventScroll: true });
  }

  function choose(next) {
    if (STOPS.includes(now)) before = now;
    now = next;
    feel(next === PERSISTENT ? "on" : "tick");
    paint();
    pick(next);
  }

  function show(arrow, shown, label) {
    arrow.classList.toggle("shown", shown);
    arrow.inert = !shown;
    arrow.title = label;
    arrow.setAttribute("aria-label", label);
  }

  function paint() {
    node.dataset.side = side;
    node.dataset.on = now === OFF ? "off" : now === PERSISTENT ? "persistent" : "";
    // A bracket stands where there is something further on: past the end, or back on the track.
    show(left, side === "right" || (!side && stopOf(now) === 0), side ? words.back : words.off);
    show(right, side === "left" || (!side && stopOf(now) === STOPS.length - 1), side ? words.back : words.persistent);
    off.inert = side !== "left";
    persistent.inert = side !== "right";
    off.setAttribute("aria-pressed", String(now === OFF));
    persistent.setAttribute("aria-pressed", String(now === PERSISTENT));
    note.hidden = !side;
    const text = side === "left" ? [words.off, now === OFF ? words.offCosts : words.offLead] : [words.persistent, words.note];
    if (side) note.replaceChildren(el("b", "", `${text[0]}. `), text[1]);
  }
  // The bracket leans after the pull, so the hand sees that there is something to pull at.
  track.node.addEventListener("et-pull", (event) => node.style.setProperty("--pull", String(event.detail)));
  paint();
  return { node, slide, sync: (next, held = false) => {
    if (STOPS.includes(next)) {
      before = next;
      // The track was used: it comes back to its place, but never from under the hand that is on it.
      if (!held) side = "";
    }
    now = next;
    paint();
  } };
}
