// A live picture of a screen on the person's machine: Kvist's own browser, or a window handed to the person to sign in or to
// pay. The workspace and the phone page both load this file; it knows nothing of either's looks.
//
// Privacy is the point of how it works. The picture never has an address a page could share: the cloud hands it only to the
// signed-in owner of the task (anyone else gets "not found"), keeps it in memory only, and the machine sends pictures only
// while a page keeps asking for them. The page opens a WebSocket of its own task's screen (cookie, same origin), shows each
// picture as a blob that dies with it, and says "ack" once it is drawn: the cloud picks 60, 30 or 15 frames a second from how
// fast those come back. Where the socket cannot open, the page polls for pictures instead.
//
// While the view's `control` is "person", the picture takes their pointer, finger and keys and sends them in order.

const FRAME_PATH = /^\/api\/tasks\/\d+\/screens\/[\w.-]+\/frame\.jpg$/;
const POLL_VISIBLE_MS = 600;
// While the person drives the browser they must see what a click did.
const POLL_CONTROL_MS = 150;
const POLL_HIDDEN_MS = 3000;
const RETRY_MS = 2000;
// A socket that failed this often in a row is given up for polling.
const MAX_FAILURES = 3;
const RESIZE_SETTLE_MS = 300;
// A finger that moved less than this pressed; one that moved more scrolled.
const TAP_SLOP_PX = 9;
// Something must stay in the hidden field for Backspace to have an effect there.
const KEPT = "\u200b";
// How wide the pages on the machine are, in their own pixels (kernel/food/cloud_window.py; Kvist's own browser).
const WINDOW_WIDTH = 420;
const BROWSER_WIDTH = 1280;
const MODIFIERS = new Set(["Alt", "AltGraph", "Control", "Meta", "Shift"]);
const KEYBOARDS = { tel: "tel", number: "numeric", code: "numeric", email: "email", search: "search", password: "text", text: "text" };

/**
 * The window as it stands from the press of "Connect" until the machine has opened the real one, which takes its place (the same
 * `screen_id`). A machine that was asleep needs a while, and a page that says nothing meanwhile looks broken.
 */
export const comingWindow = (service) => ({ type: "screen", screen_id: `window-${service}`, skill: "window", title: "Kvist", state: "starting",
  frame_url: "", control: "person", purpose: "sign_in", service, address: "", fields: [] });

// The cloud names what is open right after the history, so a second is plenty.
const SWEEP_MS = 1000;

/**
 * Keeps count of the screens and order pages that are open. They are told of live only: one that closed while the link was down closes here when
 * the link is back and the cloud no longer names it. `saw(event)` takes every such event, `again()` is called at the end of the
 * history, `drop(event)` gets the closing event that never came.
 */
export function openThings(drop) {
  const open = new Map();
  let stale = null;
  const key = (event) => `${event.type} ${event.screen_id ?? event.page_id}`;
  return {
    saw(event) {
      stale?.delete(key(event));
      if (event.state === "closed") open.delete(key(event));
      else open.set(key(event), event);
    },
    again() {
      if (!open.size) return;
      const mine = stale = new Map(open);
      setTimeout(() => {
        for (const [name, event] of mine) {
          open.delete(name);
          drop({ ...event, state: "closed" });
        }
      }, SWEEP_MS);
    },
  };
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

/** The place under a finger that takes words, with a little room around it: fingers are wide. */
export const fieldAt = (fields, point, slop = 0.012) =>
  (fields ?? []).find((f) => point.x >= f.x - slop && point.x <= f.x + f.w + slop && point.y >= f.y - slop && point.y <= f.y + f.h + slop) ?? null;

/**
 * What the keys did to the hidden field, as input events: a phone's keyboard rewrites whole words and fills in codes from
 * messages, so the two texts are compared instead of the keys.
 */
export function typedSince(before, after) {
  let same = 0;
  while (same < before.length && same < after.length && before[same] === after[same]) same += 1;
  const events = [];
  for (let i = same; i < before.length; i += 1) events.push({ t: "key", key: "Backspace", down: true }, { t: "key", key: "Backspace", down: false });
  const added = after.slice(same).replaceAll(KEPT, "");
  if (added) events.push({ t: "text", text: added.slice(0, 4000) });
  return events;
}

const post = (url, body) =>
  fetch(url, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-Kvist-Client": "1" }, body: JSON.stringify(body) });

/** Sends input in order, one request at a time, for as long as `driving()` says the screen is the person's. */
function sender(base, driving) {
  let queue = [];
  let sending = false;
  const flush = async () => {
    if (sending || !queue.length) return;
    sending = true;
    try {
      await post(`${base}/input`, { events: queue.splice(0, 200) });
    } catch (error) {
      console.warn("screen input", error);
    }
    sending = false;
    if (queue.length && driving()) flush();
  };
  return (...events) => {
    if (!driving()) return;
    queue.push(...events);
    flush();
  };
}

/**
 * liveScreen(view, {alt, signedOut, onLink}) -> {node, update, done, picture, stop}. `view` is a `screen` event of this task. `onLink(up)` hears
 * whether pictures come; `signedOut()` is called when the session ended. The connection lives while `node` is on the page.
 */
export function liveScreen(view, { alt = "", signedOut = () => {}, onLink = () => {} } = {}) {
  let current = view;
  let last = null; // the newest picture, a Blob
  let shownUrl = "";
  let gone = false;
  const driving = () => current.control === "person";
  const base = view.frame_url.replace(/\/frame\.jpg$/, "");
  const send = sender(base, driving);

  const picture = document.createElement("img");
  Object.assign(picture, { className: "live-picture", alt, draggable: false, hidden: true, tabIndex: 0 });
  const keys = document.createElement("input");
  Object.assign(keys, { className: "live-keys", type: "text", tabIndex: -1, spellcheck: false, autocapitalize: "off" });
  keys.setAttribute("aria-hidden", "true");
  keys.setAttribute("autocorrect", "off");
  const node = document.createElement("div");
  node.className = "live";
  node.append(picture, keys);

  async function show(blob) {
    const next = URL.createObjectURL(blob);
    picture.src = next;
    try {
      await picture.decode();
    } catch (error) {
      // A picture the browser cannot decode still counts as taken: the next one replaces it.
      console.warn("screen picture", error);
    }
    if (shownUrl) URL.revokeObjectURL(shownUrl);
    shownUrl = next;
    last = blob;
    if (picture.hidden) {
      picture.hidden = false;
      node.dispatchEvent(new CustomEvent("firstpicture"));
    }
  }

  function finish() {
    gone = true;
    sizes.disconnect();
    if (shownUrl) URL.revokeObjectURL(shownUrl);
    shownUrl = "";
  }

  // -- pushed pictures ----------------------------------------------------------------------------------------------

  let socket = null;
  let wantedWidth = 0;
  const sayWidth = () => wantedWidth && socket?.readyState === WebSocket.OPEN && socket.send(`width:${wantedWidth}`);
  let settle = 0;
  const sizes = new ResizeObserver(() => {
    clearTimeout(settle);
    settle = setTimeout(() => {
      const width = Math.round(picture.getBoundingClientRect().width * devicePixelRatio);
      if (!width || width === wantedWidth) return;
      wantedWidth = width;
      sayWidth();
    }, RESIZE_SETTLE_MS);
  });
  sizes.observe(node);

  function live() {
    const address = `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}${base}/live`;
    let failures = 0;
    let drawing = Promise.resolve();
    const open = () => {
      if (socket || gone || !node.isConnected || document.visibilityState !== "visible") return;
      let opened = false;
      socket = new WebSocket(address);
      socket.binaryType = "blob";
      socket.onopen = () => {
        opened = true;
        failures = 0;
        sayWidth();
      };
      socket.onmessage = (message) => {
        if (typeof message.data === "string") return;
        const from = socket;
        // In order, one at a time: "ack" means drawn, which is what the rate is judged by.
        drawing = drawing.then(async () => {
          if (gone) return;
          await show(message.data);
          onLink(true);
          if (from.readyState === WebSocket.OPEN) from.send("ack");
        });
      };
      socket.onclose = (event) => {
        socket = null;
        if (gone || !node.isConnected) return end();
        // Closed because the tab was hidden: it opens again when the tab is seen.
        if (document.visibilityState !== "visible") return;
        onLink(false);
        failures += opened ? 0 : 1;
        if (event.code === 4401 || event.code === 4403 || failures >= MAX_FAILURES) {
          document.removeEventListener("visibilitychange", visibility);
          clearInterval(check);
          return poll();
        }
        setTimeout(open, RETRY_MS);
      };
    };
    // A hidden tab draws nothing, which would read as a slow link; it closes and starts afresh when seen again.
    const visibility = () => {
      if (document.visibilityState === "visible" && !socket) open();
      else if (document.visibilityState !== "visible" && socket) socket.close();
    };
    const end = () => {
      document.removeEventListener("visibilitychange", visibility);
      clearInterval(check);
      if (!gone) finish();
    };
    document.addEventListener("visibilitychange", visibility);
    // Leaving the page: another agent or tab is shown there now, so nobody looks any more.
    const check = setInterval(() => {
      if (node.isConnected && !gone) return;
      if (socket) socket.close();
      else end();
    }, 1000);
    setTimeout(open, 0);
  }

  // -- asked-for pictures --------------------------------------------------------------------------------------------

  async function poll() {
    if (gone) return;
    if (!node.isConnected) return finish();
    try {
      const reply = await fetch(view.frame_url, { credentials: "same-origin", cache: "no-store", headers: { "X-Kvist-Client": "1" } });
      if (reply.status === 401) return signedOut();
      if (reply.status === 200) {
        await show(await reply.blob());
        onLink(true);
      }
    } catch (error) {
      console.warn("screen picture", error);
      onLink(false);
    }
    const visible = document.visibilityState === "visible";
    setTimeout(poll, !visible ? POLL_HIDDEN_MS : driving() ? POLL_CONTROL_MS : POLL_VISIBLE_MS);
  }

  // -- the person's hands -------------------------------------------------------------------------------------------

  const at = (e) => pointAt(picture.getBoundingClientRect(), { width: picture.naturalWidth, height: picture.naturalHeight }, e.clientX, e.clientY);
  // Only a window of Kvist's own opening scrolls by pixels; the browser skill plays notches.
  const wheel = (dx, dy, point) => (current.purpose ? { t: "wheel", dx: Math.round(dx), dy: Math.round(dy), px: true, ...point }
    : { t: "wheel", dx: wheelSteps(dx), dy: wheelSteps(dy), ...point });
  const button = (e) => [1, 2, 3][e.button] || 1;
  let moved = null;
  const held = new Set(); // Alt, Ctrl and the like that went down on the picture
  let finger = null; // {x, y, scrolled} of the touch in progress
  let tapped = null; // where a finger has just pressed

  function openKeyboard(field) {
    if (!field) return keys.blur();
    const drawn = picture.getBoundingClientRect(), box = node.getBoundingClientRect();
    // Over the real field, so that the phone brings that place above its keyboard.
    Object.assign(keys.style, { left: `${drawn.left - box.left + field.x * drawn.width}px`, top: `${drawn.top - box.top + field.y * drawn.height}px`,
      width: `${field.w * drawn.width}px`, height: `${field.h * drawn.height}px` });
    keys.type = field.kind === "password" ? "password" : "text";
    keys.inputMode = KEYBOARDS[field.kind] ?? "text";
    // The phone offers the code from the message by itself.
    keys.autocomplete = field.kind === "code" ? "one-time-code" : "off";
    keys.value = KEPT;
    typed = KEPT;
    keys.focus({ preventScroll: false });
    return undefined;
  }

  picture.addEventListener("pointerdown", (e) => {
    const point = at(e);
    if (!point || !driving()) return;
    if (e.pointerType === "touch") {
      finger = { x: e.clientX, y: e.clientY, scrolled: false };
      picture.setPointerCapture(e.pointerId);
      return;
    }
    e.preventDefault();
    picture.focus({ preventScroll: true });
    picture.setPointerCapture(e.pointerId);
    send({ t: "down", button: button(e), ...point });
  });
  picture.addEventListener("pointermove", (e) => {
    const point = at(e);
    if (!driving()) return;
    if (finger) {
      const dx = finger.x - e.clientX, dy = finger.y - e.clientY;
      if (!point || (!finger.scrolled && Math.hypot(dx, dy) < TAP_SLOP_PX)) return;
      // The page moves with the finger: its own pixels are not the picture's.
      const scale = (current.purpose ? WINDOW_WIDTH : BROWSER_WIDTH) / picture.getBoundingClientRect().width;
      finger = { x: e.clientX, y: e.clientY, scrolled: true };
      send(wheel(dx * scale, dy * scale, point));
      return;
    }
    if (!point || e.pointerType === "touch") return;
    if (!moved) requestAnimationFrame(() => { send({ t: "move", ...moved }); moved = null; });
    moved = point;
  });
  picture.addEventListener("pointerup", (e) => {
    const point = at(e);
    const tap = finger && !finger.scrolled;
    const touched = Boolean(finger);
    finger = null;
    if (!point || !driving()) return;
    if (!touched) return send({ t: "up", button: button(e), ...point });
    if (!tap) return undefined;
    send({ t: "move", ...point }, { t: "down", button: 1, ...point }, { t: "up", button: 1, ...point });
    tapped = point;
    return undefined;
  });
  // A phone opens its keyboard only from the touch itself, and the click is the last of it: before that the picture under the finger
  // would take the focus back.
  picture.addEventListener("click", () => {
    const point = tapped;
    tapped = null;
    if (point && driving()) openKeyboard(fieldAt(current.fields, point));
  });
  picture.addEventListener("pointercancel", () => { finger = null; });
  picture.addEventListener("contextmenu", (e) => { if (driving()) e.preventDefault(); });
  picture.addEventListener("wheel", (e) => {
    const point = at(e);
    if (!point || !driving()) return;
    e.preventDefault();
    const line = e.deltaMode === 1 ? 32 : 1;
    send(wheel(e.deltaX * line, e.deltaY * line, point));
  }, { passive: false });
  for (const kind of ["keydown", "keyup"]) {
    picture.addEventListener(kind, (e) => {
      if (!driving() || e.isComposing) return;
      // Ctrl+V reaches the remote page; the paste event below brings the text itself.
      if (!((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "v")) e.preventDefault();
      if (MODIFIERS.has(e.key)) held[kind === "keydown" ? "add" : "delete"](e.key);
      send({ t: "key", key: e.key, down: kind === "keydown" });
    });
  }
  // Alt+Tab to the password manager: the release happens elsewhere, and every letter after it would be Alt with that letter.
  picture.addEventListener("blur", () => {
    send(...[...held].map((key) => ({ t: "key", key, down: false })));
    held.clear();
  });
  picture.addEventListener("paste", (e) => {
    const text = e.clipboardData?.getData("text/plain");
    if (!text || !driving()) return;
    e.preventDefault();
    send({ t: "text", text: text.slice(0, 4000) });
  });

  let typed = KEPT;
  keys.addEventListener("input", () => {
    send(...typedSince(typed, keys.value));
    if (!keys.value.startsWith(KEPT)) keys.value = KEPT + keys.value;
    typed = keys.value;
  });
  keys.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || e.isComposing) return;
    e.preventDefault();
    send({ t: "key", key: "Enter", down: true }, { t: "key", key: "Enter", down: false });
  });

  // Only the cloud's own picture address is ever requested, whatever an event says.
  if (FRAME_PATH.test(view.frame_url)) {
    if (typeof WebSocket === "function") live();
    else setTimeout(poll, 0);
  }

  return {
    node,
    get picture() { return last; },
    /** It was off the page and has let go of everything: a new one is made to look again. */
    get over() { return gone; },
    /** The next event of the same screen. */
    update(next) {
      const was = driving();
      current = next;
      node.classList.toggle("driving", driving());
      if (driving() && !was) picture.focus({ preventScroll: true });
      if (!driving()) keys.blur();
    },
    /** The person is done, or closes the window. Rejects when it did not reach the machine, which then still waits. */
    async done() {
      const reply = await post(`${base}/done`, {});
      // Not theirs, or not there: it has closed already.
      if (!reply.ok && ![404, 409].includes(reply.status)) throw new Error(`done: ${reply.status}`);
      return reply.ok;
    },
    stop: () => finish(),
  };
}
