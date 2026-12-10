// The agent's own screens: the browser skill and the desktop skill draw on a virtual screen, and this is
// how the owner watches it.
//
// Privacy is the point of how it works. The picture never has an address a page could share: the cloud
// hands it only to the signed-in owner of the task (anyone else gets "not found"), keeps it in memory
// only, and the machine sends pictures only while this panel keeps asking for them. The panel opens a
// WebSocket of its own task's screen (cookie, same origin), shows each picture as a blob that dies with
// it, and says "ack" once it is drawn: the cloud picks 60, 30 or 15 frames a second from how fast those
// come back. Where the socket cannot open, the panel polls for pictures instead, as it used to.
//
// When Kvist hands its browser to the person (to sign in to their own account), the view's `control` is
// "person": the picture then takes their pointer and keys, sends them in order next to the picture's
// address, and "Done" gives the browser back. Any other time it is only a picture.

import { fill, h } from "../dom.js";
import { t } from "../i18n.js";
import { loginUrl } from "../cloud.js";

const FRAME_PATH = /^\/api\/tasks\/\d+\/screens\/[\w.-]+\/frame\.jpg$/;
const POLL_VISIBLE_MS = 600;
// While the person drives the browser they must see what a click did.
const POLL_CONTROL_MS = 150;
const POLL_HIDDEN_MS = 3000;
/** `${agent id}:${screen id}` -> the card that keeps asking for pictures while it is on the page */
const watchers = new Map();

const RETRY_MS = 2000;
// A socket that failed this often in a row is given up for polling.
const MAX_FAILURES = 3;

/** Shows `blob` on `picture`; resolves once it is drawn (or could not be), so the next one may come. */
async function show(picture, waiting, blob, previous) {
  const next = URL.createObjectURL(blob);
  picture.src = next;
  try {
    await picture.decode();
  } catch (error) {
    // A picture the browser cannot decode still counts as taken: the next one replaces it.
    console.warn("screen picture", error);
  }
  picture.hidden = false;
  waiting.hidden = true;
  if (previous) URL.revokeObjectURL(previous);
  return next;
}

/** Pictures pushed over the screen's socket for as long as `picture` is on the page; falls back to polling. */
function live(key, frameUrl, picture, waiting, driving, onPace) {
  const address = `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}${frameUrl.replace(/frame\.jpg$/, "live")}`;
  let previous = "";
  let failures = 0;
  let socket = null;
  let drawing = Promise.resolve();
  const open = () => {
    if (socket || !picture.isConnected || document.visibilityState !== "visible") return;
    let opened = false;
    socket = new WebSocket(address);
    socket.binaryType = "blob";
    socket.onopen = () => { opened = true; failures = 0; };
    socket.onmessage = (message) => {
      if (typeof message.data === "string") {
        const note = JSON.parse(message.data);
        if (note.type === "pace") onPace(note.fps);
        return;
      }
      const current = socket;
      // In order, one at a time: "ack" means drawn, which is what the rate is judged by.
      drawing = drawing.then(async () => {
        previous = await show(picture, waiting, message.data, previous);
        if (current.readyState === WebSocket.OPEN) current.send("ack");
      });
    };
    socket.onclose = (event) => {
      socket = null;
      onPace(0);
      if (!picture.isConnected) return finish();
      // Closed because the tab was hidden: it opens again when the tab is seen.
      if (document.visibilityState !== "visible") return;
      if (event.code === 4401 || event.code === 4403) return watch(key, frameUrl, picture, waiting, driving);
      failures += opened ? 0 : 1;
      if (failures >= MAX_FAILURES) return watch(key, frameUrl, picture, waiting, driving);
      setTimeout(open, RETRY_MS);
    };
  };
  const finish = () => {
    document.removeEventListener("visibilitychange", visibility);
    watchers.delete(key);
    if (previous) URL.revokeObjectURL(previous);
  };
  // A hidden tab draws nothing, which would read as a slow link; it closes and starts afresh when seen again.
  const visibility = () => {
    if (document.visibilityState === "visible" && !socket) open();
    else if (document.visibilityState !== "visible" && socket) socket.close();
  };
  document.addEventListener("visibilitychange", visibility);
  // Leaving the page: the panel was redrawn for another agent or tab, so nobody looks any more.
  const check = setInterval(() => {
    if (picture.isConnected) return;
    clearInterval(check);
    if (socket) socket.close();
    else finish();
  }, 1000);
  setTimeout(open, 0);
}

/** Asks for a picture now and then, for as long as `picture` is on the page. */
function watch(key, frameUrl, picture, waiting, driving) {
  let previous = "";
  const tick = async () => {
    // The panel was redrawn for another agent or another tab: nobody looks, so stop asking.
    if (!picture.isConnected) {
      watchers.delete(key);
      if (previous) URL.revokeObjectURL(previous);
      return;
    }
    try {
      const reply = await fetch(frameUrl, { credentials: "same-origin", cache: "no-store", headers: { "X-Kvist-Client": "1" } });
      if (reply.status === 401) location.assign(loginUrl());
      else if (reply.status === 200) {
        const next = URL.createObjectURL(await reply.blob());
        picture.src = next;
        picture.hidden = false;
        waiting.hidden = true;
        if (previous) URL.revokeObjectURL(previous);
        previous = next;
      }
    } catch (error) {
      console.warn("screen picture", error);
    }
    const visible = document.visibilityState === "visible";
    setTimeout(tick, !visible ? POLL_HIDDEN_MS : driving() ? POLL_CONTROL_MS : POLL_VISIBLE_MS);
  };
  // The card is attached to the page right after it is built; the first look happens a moment later.
  setTimeout(tick, 0);
}

/** Where a pointer event falls on the picture as drawn, as fractions of the screen; null outside it. */
export function pointAt(rect, natural, clientX, clientY) {
  const width = natural.width || rect.width, height = natural.height || rect.height;
  const scale = Math.min(rect.width / width, rect.height / height);
  const left = rect.left + (rect.width - width * scale) / 2, top = rect.top + (rect.height - height * scale) / 2;
  const x = (clientX - left) / (width * scale), y = (clientY - top) / (height * scale);
  return x < 0 || y < 0 || x > 1 || y > 1 ? null : { x, y };
}

/** Wheel pixels as the notches a mouse would click. */
export const wheelSteps = (delta) => (delta === 0 ? 0 : Math.sign(delta) * Math.max(1, Math.round(Math.abs(delta) / 100)));

const post = (url, body) =>
  fetch(url, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-Kvist-Client": "1" }, body: JSON.stringify(body) });

/** The person's pointer and keys on `picture`, sent in order while `driving()` says the browser is theirs. */
function controls(picture, base, driving) {
  let queue = [];
  let sending = false;
  const flush = async () => {
    if (sending || !queue.length) return;
    sending = true;
    const events = queue.splice(0, 200);
    try {
      await post(`${base}/input`, { events });
    } catch (error) {
      console.warn("screen input", error);
    }
    sending = false;
    if (queue.length && driving()) flush();
  };
  const push = (event) => {
    if (!driving()) return;
    queue.push(event);
    flush();
  };
  const at = (e) => pointAt(picture.getBoundingClientRect(), { width: picture.naturalWidth, height: picture.naturalHeight }, e.clientX, e.clientY);
  let moved = null;
  picture.addEventListener("pointermove", (e) => {
    const point = at(e);
    if (!point || !driving()) return;
    if (!moved) requestAnimationFrame(() => { push({ t: "move", ...moved }); moved = null; });
    moved = point;
  });
  const button = (e) => [1, 2, 3][e.button] || 1;
  picture.addEventListener("pointerdown", (e) => {
    const point = at(e);
    if (!point || !driving()) return;
    e.preventDefault();
    picture.focus();
    picture.setPointerCapture(e.pointerId);
    push({ t: "down", button: button(e), ...point });
  });
  picture.addEventListener("pointerup", (e) => {
    const point = at(e);
    if (point) push({ t: "up", button: button(e), ...point });
  });
  picture.addEventListener("contextmenu", (e) => { if (driving()) e.preventDefault(); });
  picture.addEventListener("wheel", (e) => {
    const point = at(e);
    if (!point || !driving()) return;
    e.preventDefault();
    push({ t: "wheel", dx: wheelSteps(e.deltaX), dy: wheelSteps(e.deltaY), ...point });
  }, { passive: false });
  for (const kind of ["keydown", "keyup"]) {
    picture.addEventListener(kind, (e) => {
      if (!driving() || e.isComposing) return;
      // Ctrl+V reaches the remote page; the paste event below brings the text itself.
      if (!(e.ctrlKey && e.key.toLowerCase() === "v")) e.preventDefault();
      push({ t: "key", key: e.key, down: kind === "keydown" });
    });
  }
  picture.addEventListener("paste", (e) => {
    const text = e.clipboardData?.getData("text/plain");
    if (!text || !driving()) return;
    e.preventDefault();
    push({ t: "text", text: text.slice(0, 4000) });
  });
  picture.addEventListener("blur", () => { queue = queue.filter((event) => event.t !== "move"); });
}

function card(agent, view) {
  const key = `${agent.id}:${view.screen_id}`;
  const known = watchers.get(key);
  if (known && known.frameUrl === view.frame_url) return known.paint(view);
  const picture = h("img", { class: "screen-view", alt: view.title || view.skill, draggable: "false", hidden: true, tabindex: "0" });
  const waiting = h("p", { class: "dim pad" }, t("waiting picture"));
  const bar = h("div", { class: "screen-bar" });
  const hint = h("p", { class: "screen-hint pad", hidden: true }, t("screen yours"));
  const el = h("div", { class: "screen-card" }, bar, hint, picture, waiting);
  const current = { control: view.control, view, fps: 0 };
  const driving = () => current.control === "person";
  const base = view.frame_url.replace(/\/frame\.jpg$/, "");
  const done = h("button", { class: "btn primary", type: "button" }, t("screen done"));
  done.addEventListener("click", async () => {
    done.disabled = true;
    try {
      await post(`${base}/done`, {});
    } catch (error) {
      console.warn("screen done", error);
      done.disabled = false;
    }
  });
  const paint = (next) => {
    current.view = next;
    const was = current.control;
    current.control = next.control;
    const yours = driving();
    if (yours && was !== "person") done.disabled = false;
    el.classList.toggle("driving", yours);
    hint.hidden = !yours;
    const chip = yours ? t("screen yours chip") : next.state;
    const rate = current.fps ? h("span", { class: "chip dim", title: t("screen fps hint") }, t("screen fps").replace("{n}", current.fps)) : null;
    bar.replaceChildren(h("span", { class: `state-dot ${next.state}` }), h("span", { class: "screen-title" }, next.title || next.skill), h("span", { class: "chip" }, chip), ...(rate ? [rate] : []), ...(yours ? [done] : []));
    if (yours && was !== "person") picture.focus();
    return el;
  };
  paint(view);
  // Only the cloud's own picture address is ever requested, whatever an event says.
  if (FRAME_PATH.test(view.frame_url)) {
    watchers.set(key, { frameUrl: view.frame_url, paint });
    const onPace = (fps) => {
      current.fps = fps;
      paint({ ...current.view });
    };
    if (typeof WebSocket === "function") live(key, view.frame_url, picture, waiting, driving, onPace);
    else watch(key, view.frame_url, picture, waiting, driving);
    controls(picture, base, driving);
  }
  return el;
}

export const screen = {
  id: "screen",
  title: "screen",
  icon: "globe",
  badge: (agent) => (agent.screens.size ? "●" : ""),
  render(agent, el) {
    const views = [...agent.screens.values()];
    if (!views.length) {
      fill(el, h("p", { class: "dim pad" }, t("no screen")));
      return;
    }
    const yours = views.some((view) => view.control === "person");
    fill(el, ...views.map((view) => card(agent, view)), h("p", { class: "dim pad privacy" }, t(yours ? "private screen yours" : "private screen")));
  },
};
