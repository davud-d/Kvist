// The two ends of the effort dial. Beside the thumb, at the lowest level, an arrow leads one step further left: "Turn off", with
// what that costs. At the highest, an arrow leads right: Persistent Mode, whose button is a picture of somebody at a laptop
// while evenings, nights, days and weeks go by behind the window; switched on, the sky lights up.
//
// Plain DOM, no imports: the same file is cloud/mobile/js/effort-ends.js and cloud/workspace/js/effort-ends.js, and its styles
// css/effort-ends.css (a test keeps both equal).

export const OFF = "false";
export const PERSISTENT = "persistent";
/** What the track itself has stops for; the ends live behind the arrows. */
export const STOPS = ["low", "medium", "high", "xhigh", "max"];

/** The stop the thumb stands at for any level: an end is shown at the edge nearest to it. */
export const stopOf = (level) => (level === OFF ? 0 : level === PERSISTENT ? STOPS.length - 1 : Math.max(0, STOPS.indexOf(level)));

function el(tag, className, ...children) {
  const node = document.createElement(tag);
  node.className = className;
  if (tag === "button") node.type = "button";
  node.append(...children.filter((child) => child !== null));
  return node;
}

function arrow(className, label, onclick) {
  const button = el("button", `ef-arrow ${className}`);
  button.setAttribute("aria-label", label);
  button.title = label;
  button.innerHTML = '<svg viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m6 3.5 4.5 4.5L6 12.5"/></svg>';
  button.addEventListener("click", onclick);
  return button;
}

const STARS = [[18, 16], [44, 30], [70, 12], [97, 26], [168, 14], [196, 32], [222, 12], [246, 27]];
const WEEK = Array.from({ length: 7 }, (_, day) => `<circle class="pm-day" style="--day:${day}" cx="${112 + day * 8}" cy="9" r="1.7"/>`).join("");

/** The room at night, in the evening and by day: three skies over each other, the sun and the moon on one wheel. */
function scene() {
  const node = el("span", "pm-scene");
  node.setAttribute("aria-hidden", "true");
  node.innerHTML = `<i class="pm-sky night"></i><i class="pm-sky dusk"></i><i class="pm-sky day"></i><i class="pm-glow"></i>
<svg viewBox="0 0 272 112" preserveAspectRatio="xMidYMax slice">
  <g class="pm-stars">${STARS.map(([x, y]) => `<circle cx="${x}" cy="${y}" r="1"/>`).join("")}</g>
  <g class="pm-wheel"><circle class="pm-sun" cx="136" cy="26" r="9"/><path class="pm-moon" d="M139 205a9 9 0 1 0 6 14 7.4 7.4 0 0 1-6-14z"/></g>
  <g class="pm-week">${WEEK}</g>
  <path class="pm-light" d="M172 62 124 46v34l44 10z"/>
  <g class="pm-room">
    <path d="M0 97h272v15H0z"/>
    <path d="M92 62c-3-1-6 1-6 4l3 33h6l-1-34z"/>
    <path d="M98 98c-4-15-1-31 13-34 11-2 17 5 17 15l1 19z"/>
    <circle cx="117" cy="51" r="9.5"/>
    <path d="M107 50c-1-9 6-13 12-12 6 0 9 4 8 8-6-1-9 1-10 5-3-1-5 1-4 5-3 0-6-3-6-6z"/>
    <path d="M143 93h32v4h-32z"/><path d="m172 94 9-33 4 1-8 32z"/>
    <path class="pm-arm" d="M113 71l13 16 22 3" fill="none" stroke-width="6.5" stroke-linecap="round" stroke-linejoin="round"/>
    <path d="M206 97v-9h10v9z"/><path d="M216 90h2.5a2 2 0 0 1 0 5H216" fill="none" stroke-width="1.6"/>
  </g>
</svg>`;
  return node;
}

/**
 * The dial with its ends. `words`: {off, offLead, offCosts: [..], turnOff, turnOn, back, on, note} plus `persistent`;
 * `pick(level)` saves a level. Returns {node, sync(level)}: `sync` shows the level the account has now.
 */
export function effortEnds({ line, track, words, level, pick }) {
  let now = level;
  // Always the track first: the models stand over it, and the arrow beside the thumb leads back to an end that is on.
  let page = "main";
  // Where turning an end off goes back to: the level before it, or the stop beside it.
  let before = STOPS.includes(level) ? level : level === OFF ? "low" : "max";

  const left = arrow("left", words.off, () => turn("off"));
  const right = arrow("right", words.persistent, () => turn("forever"));
  const main = el("div", "ef-page", line, el("div", "ef-row", left, track, right));

  const press = el("button", "ef-switch");
  const costs = el("ul", "ef-costs", ...words.offCosts.map((text) => el("li", "", text)));
  const offBack = arrow("right there", words.back, () => turn("main"));
  const off = el("div", "ef-page ef-off", el("div", "ef-head", el("strong", "", words.off), offBack), el("p", "ef-lead", words.offLead), costs, press);

  const state = el("span", "pm-state");
  const persistent = el("button", "pm", scene());
  persistent.setAttribute("aria-label", words.persistent);
  const foreverBack = arrow("left there", words.back, () => turn("main"));
  const forever = el("div", "ef-page ef-forever", el("div", "ef-head", foreverBack, el("strong", "", words.persistent), state), persistent, el("p", "ef-lead", words.note));

  const node = el("div", "ef", main, off, forever);

  function turn(to) {
    const from = page;
    page = to;
    paint();
    const shown = to === "off" ? off : to === "forever" ? forever : main;
    shown.dataset.from = to === "forever" || (to === "main" && from === "off") ? "right" : "left";
    (to === "off" ? press : to === "forever" ? persistent : track).focus({ preventScroll: true });
  }

  function choose(next) {
    if (STOPS.includes(now)) before = now;
    now = next;
    paint();
    pick(next);
  }
  press.addEventListener("click", () => choose(now === OFF ? before : OFF));
  persistent.addEventListener("click", () => choose(now === PERSISTENT ? before : PERSISTENT));

  function paint() {
    node.dataset.page = page;
    main.hidden = page !== "main";
    off.hidden = page !== "off";
    forever.hidden = page !== "forever";
    left.classList.toggle("shown", stopOf(now) === 0);
    right.classList.toggle("shown", stopOf(now) === STOPS.length - 1);
    left.inert = stopOf(now) !== 0;
    right.inert = stopOf(now) !== STOPS.length - 1;
    off.classList.toggle("on", now === OFF);
    press.textContent = now === OFF ? words.turnOn : words.turnOff;
    persistent.setAttribute("aria-pressed", String(now === PERSISTENT));
    state.textContent = now === PERSISTENT ? words.on : "";
  }
  paint();
  return { node, sync: (next) => {
    if (STOPS.includes(next)) before = next;
    now = next;
    paint();
  } };
}
