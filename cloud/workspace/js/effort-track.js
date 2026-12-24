// The effort track, made to be touched. The thumb goes with the pointer and not from stop to stop; near a stop it is drawn to
// it, and each stop passed is felt (a tick on a phone). Let go, it settles on a spring. Past an end it gives like a rubber
// band and the track stretches after the hand; pulled a little further, it lets out what hides there (effort-ends.js). A finger
// covers what it holds, so under one the level's name rises above it.
//
// One loop moves everything by `transform` and stops when all is still. Plain DOM, no imports: the same file is
// cloud/mobile/js/effort-track.js and cloud/workspace/js/effort-track.js; its styles are in css/effort-ends.css (a test keeps
// both equal).

const PULL_PX = 34; // past the end's stop before what hides there comes out
const GRAB_PX = 26; // a press this near the thumb takes hold of it where it is, without a jump
const RUBBER = 0.5;
const HOLD = { stiffness: 2400, damping: 90 };
const SETTLE = { stiffness: 420, damping: 30 };
const REST = 0.0015;

const still = () => matchMedia("(prefers-reduced-motion: reduce)").matches || document.documentElement.dataset.motion === "off";

/** Where the thumb stands for a pointer at `at` (in steps): slow near a stop, quick between two. */
export function magnet(at) {
  const stop = Math.round(at);
  const off = (at - stop) * 2;
  return stop + (Math.sign(off) * Math.abs(off) ** 1.7) / 2;
}

/** How far the end gives under a pull of `px`: less and less, never more than `most`. */
export const rubber = (px, most = 26) => (1 - 1 / ((px * RUBBER) / most + 1)) * most;

function part(className) {
  const node = document.createElement("i");
  node.className = className;
  return node;
}

/** Changes a word by rolling it: up when the level rises, down when it falls. */
export function roll(node, text, up) {
  if (node.textContent === text) return;
  const first = !node.textContent;
  node.textContent = text;
  if (first || !node.isConnected || still()) return;
  node.getAnimations().forEach((animation) => animation.cancel());
  node.animate([{ opacity: 0, transform: `translateY(${up ? 9 : -9}px)`, filter: "blur(3px)" }, { opacity: 1, transform: "none", filter: "none" }],
    { duration: 220, easing: "cubic-bezier(.23, 1, .32, 1)" });
}

/**
 * `count` stops. `onLevel(index)`: the stop under the hand changed; `onCommit(index)`: the hand let go of it, or a key moved it;
 * `onPull(side)`: pulled past an end; `onCancel()`: the system took the touch away. `feel(kind)`: "tick" | "pull". `name(index)` is the
 * level's word. Returns {node, tip, set(index, end)}: `end` "off" | "persistent" sends the thumb out past that side.
 */
export function effortTrack({ className = "", count, label, name, onLevel, onCommit, onPull, onCancel, feel = () => {} }) {
  const last = count - 1;
  const node = document.createElement("div");
  node.className = `et ${className}`;
  node.tabIndex = 0;
  node.setAttribute("role", "slider");
  node.setAttribute("aria-label", label);
  node.setAttribute("aria-valuemin", "0");
  node.setAttribute("aria-valuemax", String(last));
  const bar = part("et-bar");
  const fill = part("et-fill");
  const glow = part("et-glow");
  const stops = Array.from({ length: count }, () => part("et-stop"));
  const thumb = part("et-thumb");
  const ring = part("et-ring");
  bar.append(fill, ...stops, glow);
  node.append(bar, ring, thumb);
  const tip = document.createElement("span");
  tip.className = "et-tip";
  tip.setAttribute("aria-hidden", "true");
  // The word rolls inside it: the tip's own transform is its place over the finger.
  const tipWord = document.createElement("span");
  tip.append(tipWord);
  let tipHalf = 0;

  let index = 0;
  let end = "";
  let width = 0;
  let height = 0;
  let held = null; // {left, grab, touch}
  let hover = false;
  let over = 0; // px pulled past an end, signed
  // Each is moved by its own spring: the place in steps, and the thumb's size.
  const place = { at: 0, speed: 0, to: 0 };
  const size = { at: 1, speed: 0, to: 1 };
  let frame = 0;
  let before = 0;
  let placed = false;

  const inset = () => height / 2;
  const step = () => (width - 2 * inset()) / last;

  function draw() {
    if (!width) return;
    const x = inset() + place.at * step();
    // A quick thumb is drawn out along its way, as a drop would be.
    const stretch = 1 + Math.min(0.22, Math.abs(place.speed) * 0.012);
    thumb.style.transform = `translate(${x}px, -50%) translateX(-50%) scale(${size.at * stretch}, ${size.at / Math.sqrt(stretch)})`;
    fill.style.transform = `translateX(${Math.min(0, x + inset() - width)}px)`;
    const give = rubber(Math.abs(over));
    node.style.transform = give ? `scale(${1 + give / width}, ${1 - give * 0.006})` : "";
    node.style.transformOrigin = over > 0 ? "0 50%" : "100% 50%";
    stops.forEach((stop, i) => {
      const near = held ? Math.exp(-(((i - place.at) / 0.55) ** 2)) : 0;
      stop.style.transform = `translate(${inset() + i * step()}px, -50%) translateX(-50%) scale(${1 + near * 1.3})`;
      stop.classList.toggle("passed", i < place.at - 0.2);
    });
    if (held?.touch) {
      tip.style.transform = `translateX(${Math.min(width - tipHalf, Math.max(tipHalf, x))}px) translateX(-50%)`;
    }
  }

  function spring(what, { stiffness, damping }, seconds) {
    const parts = Math.max(1, Math.ceil(seconds / 0.004));
    for (let i = 0; i < parts; i += 1) {
      what.speed += (-stiffness * (what.at - what.to) - damping * what.speed) * (seconds / parts);
      what.at += what.speed * (seconds / parts);
    }
  }

  function run(now) {
    const seconds = Math.min(0.032, before ? (now - before) / 1000 : 0.008);
    before = now;
    spring(place, held ? HOLD : SETTLE, seconds);
    spring(size, SETTLE, seconds);
    if (!held && over) over = Math.abs(over) < 0.6 ? 0 : over * Math.exp(-seconds * 16);
    const calm = [place, size].every((what) => Math.abs(what.at - what.to) < REST && Math.abs(what.speed) < 0.02) && (held || !over);
    if (calm) for (const what of [place, size]) Object.assign(what, { at: what.to, speed: 0 });
    draw();
    frame = calm ? 0 : requestAnimationFrame(run);
    if (calm) before = 0;
  }

  function move() {
    if (still() || !placed) {
      Object.assign(place, { at: place.to, speed: 0 });
      Object.assign(size, { at: 1, speed: 0 });
      if (!held) over = 0;
      draw();
      return;
    }
    if (!frame) frame = requestAnimationFrame(run);
  }

  /** The thumb's rest place: its stop, or out of sight past the side whose end is on. */
  const restPlace = () => (end && step() > 0 ? (end === "off" ? 0 : last) + ((end === "off" ? -1 : 1) * height * 1.1) / step() : index);

  function paint(rise) {
    node.setAttribute("aria-valuenow", String(index));
    node.setAttribute("aria-valuetext", name(index));
    node.classList.toggle("max", index === last && !end);
    roll(tipWord, name(index), rise);
    if (held) tipHalf = tip.offsetWidth / 2;
  }

  function set(next, nextEnd = "") {
    const rise = next > index;
    index = next;
    end = nextEnd;
    if (!held) place.to = restPlace();
    paint(rise);
    move();
  }

  function pass(next) {
    if (next === index && !end) return;
    const rise = next > index;
    index = next;
    end = "";
    paint(rise);
    feel("tick");
    if (index === last && !still()) {
      ring.getAnimations().forEach((animation) => animation.cancel());
      ring.animate([{ opacity: 0.7, transform: "translate(50%, -50%) scale(.8)" }, { opacity: 0, transform: "translate(50%, -50%) scale(2.1)" }], { duration: 520, easing: "cubic-bezier(.23, 1, .32, 1)" });
    }
    onLevel(index);
  }

  function follow(clientX) {
    const x = clientX - held.left - held.grab;
    const [from, to] = [inset(), width - inset()];
    over = x < from ? x - from : x > to ? x - to : 0;
    const at = Math.min(last, Math.max(0, (x - from) / step()));
    pass(Math.round(at));
    place.to = magnet(at);
    node.dispatchEvent(new CustomEvent("et-pull", { detail: Math.max(-1, Math.min(1, over / PULL_PX)) }));
    if (Math.abs(over) >= PULL_PX) {
      const side = over < 0 ? "left" : "right";
      feel("pull");
      letGo();
      onCommit(index);
      onPull(side);
      return;
    }
    move();
  }

  function letGo() {
    held = null;
    node.classList.remove("held");
    tip.classList.remove("shown");
    place.to = restPlace();
    size.to = hover ? 1.06 : 1;
    node.dispatchEvent(new CustomEvent("et-pull", { detail: 0 }));
    move();
  }

  node.addEventListener("pointerdown", (event) => {
    if (event.button || held) return;
    node.setPointerCapture(event.pointerId);
    const { left } = node.getBoundingClientRect();
    const from = event.clientX - left - (inset() + place.at * step());
    held = { left, grab: !end && Math.abs(from) < GRAB_PX ? from : 0, touch: event.pointerType === "touch", id: event.pointerId };
    tipHalf = tip.offsetWidth / 2;
    size.to = 1.14;
    node.classList.add("held");
    tip.classList.toggle("shown", held.touch);
    follow(event.clientX);
  });
  node.addEventListener("pointermove", (event) => held?.id === event.pointerId && follow(event.clientX));
  node.addEventListener("pointerup", (event) => {
    if (held?.id !== event.pointerId) return;
    letGo();
    onCommit(index);
  });
  node.addEventListener("pointercancel", (event) => {
    if (held?.id !== event.pointerId) return;
    letGo();
    onCancel();
  });
  node.addEventListener("pointerenter", (event) => {
    hover = event.pointerType === "mouse";
    if (!hover || held) return;
    size.to = 1.06;
    move();
  });
  node.addEventListener("pointerleave", () => {
    hover = false;
    if (held) return;
    size.to = 1;
    move();
  });
  node.addEventListener("keydown", (event) => {
    const by = { ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1 }[event.key];
    const to = event.key === "Home" ? 0 : event.key === "End" ? last : by === undefined ? null : index + by;
    if (to === null) return;
    event.preventDefault();
    // One more press at an end is the keyboard's pull.
    if (to < 0 || to > last) {
      onPull(to < 0 ? "left" : "right");
      return;
    }
    pass(to);
    place.to = restPlace();
    move();
    onCommit(index);
  });
  // Its size is known once it is on the page, and again whenever the page changes it.
  new ResizeObserver(() => {
    [width, height] = [node.clientWidth, node.clientHeight];
    if (!held) place.to = restPlace();
    if (!placed) Object.assign(place, { at: place.to, speed: 0 });
    placed = width > 0;
    draw();
  }).observe(node);
  return { node, tip, set };
}
