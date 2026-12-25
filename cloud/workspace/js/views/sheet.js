// What stands beside the chat. Kvist's screen, the window she opens for the person to sign in or pay, and a finished order come
// by themselves; other sheets open from the rail, the task header, or a file card.

import { onAccount } from "../cloud.js";
import { fill, frameThrottle, h, icon } from "../dom.js";
import { t } from "../i18n.js";
import { animate, finished } from "../motion.js";
import { isDeck } from "../file-kinds.js";
import { deckView } from "./slides.js";
import { madeFileView } from "./items.js";
import { helpers } from "../panels/helpers.js";
import { hours } from "../panels/hours.js";
import { jobs } from "../panels/jobs.js";
import { orderPanel } from "../panels/order.js";
import { screen } from "../panels/screen.js";
import { windowPanel } from "../panels/window.js";
import { server } from "../panels/server.js";
import { active, savePrefs, setSheet, store, subscribe } from "../store.js";

// How much of the page the screen may take, and what the arrow keys move it by.
const LEAST_SHARE = 0.32;
const MOST_SHARE = 0.72;
const SHARE_STEP = 0.03;

function serverAndHours(el) {
  const top = h("div", { class: "sheet-part" });
  const bottom = h("div", { class: "sheet-part" });
  server.render(active(), top);
  hours.render(active(), bottom);
  fill(el, top, bottom);
}

// "file:<item id>:<index>": one of the files a turn made, from the card under the answer.
function madeFile(sheet) {
  const [, itemId, index] = sheet.kind.split(":");
  const item = active()?.items.find((x) => x.kind === "files" && x.id === Number(itemId));
  return item?.files[Number(index)] ?? null;
}

function renderMadeFile(el, sheet, signal) {
  const entry = madeFile(sheet);
  if (isDeck(entry?.path)) {
    fill(el, deckView(active().cloud.id, entry.path, signal));
    return;
  }
  fill(el, entry ? [h("div", { class: "dialog-path" }, entry.path), ...madeFileView(entry)] : null);
}

const KINDS = {
  file: { title: (sheet) => madeFile(sheet)?.path.split("/").pop() ?? t("file"), render: renderMadeFile },
  server: { title: () => t("server and hours"), render: serverAndHours, account: true },
  screen: { title: () => screen.title(active()), sub: () => screen.sub(active()), tools: () => screen.tools(active()), shape: () => screen.shape(active()),
    render: (el) => screen.render(active(), el) },
  window: { title: () => windowPanel.title(active()), sub: () => windowPanel.sub(active()), render: (el) => windowPanel.render(active(), el), close: () => windowPanel.close(active()) },
  order: { title: () => orderPanel.title(), render: () => {} },
  helpers: { title: () => t("helpers"), render: (el) => helpers.render(active(), el) },
  jobs: { title: () => t("jobs"), render: (el) => jobs.render(active(), el) },
};

const kindOf = (sheet) => KINDS[sheet.kind.split(":")[0]];

export function mountSheet(root) {
  const app = document.getElementById("app");
  const title = h("h2", { class: "sheet-title" });
  const sub = h("p", { class: "sheet-sub" });
  const tools = h("div", { class: "sheet-tools" });
  const leave = () => {
    const kind = store.sheet && kindOf(store.sheet);
    if (kind?.close) kind.close();
    else setSheet(null);
  };
  const close = h("button", { class: "btn icon-only", type: "button", title: t("close"), "aria-label": t("close"), onclick: leave }, icon("close", 18));
  const wide = h("button", { class: "btn icon-only sheet-wide", type: "button", onclick: () => widen(!app.classList.contains("screen-wide")) });
  const body = h("div", { class: "sheet-body" });
  // The order keeps a place of its own: while the person signs in or pays in the window it waits behind, not loaded anew.
  const orderBody = h("div", { class: "sheet-body order-body", hidden: true });
  const grip = h("div", { class: "sheet-grip", role: "separator", tabindex: "0", "aria-orientation": "vertical", "aria-label": t("screen width"), title: t("screen width") });
  root.append(grip, h("div", { class: "sheet-head" }, h("div", { class: "sheet-names" }, title, sub), tools, wide, close), body, orderBody);
  root.setAttribute("role", "complementary");
  let shown = null;
  let controller = new AbortController();
  let shownKey;
  let headKey = "";

  function widen(on) {
    app.classList.toggle("screen-wide", on);
    const words = t(on ? "screen narrow" : "screen wide");
    fill(wide, icon(on ? "shrink" : "expand", 18));
    wide.title = words;
    wide.setAttribute("aria-label", words);
  }
  widen(false);

  const share = (value) => {
    store.prefs.screenShare = Math.min(MOST_SHARE, Math.max(LEAST_SHARE, value));
    app.style.setProperty("--screen-share", store.prefs.screenShare);
    grip.setAttribute("aria-valuenow", String(Math.round(store.prefs.screenShare * 100)));
  };
  if (store.prefs.screenShare) share(store.prefs.screenShare);
  grip.addEventListener("pointerdown", (event) => {
    event.preventDefault();
    grip.setPointerCapture(event.pointerId);
    app.classList.add("sizing");
  });
  grip.addEventListener("pointermove", (event) => {
    if (grip.hasPointerCapture(event.pointerId)) share(1 - event.clientX / innerWidth);
  });
  grip.addEventListener("lostpointercapture", () => {
    app.classList.remove("sizing");
    savePrefs();
  });
  grip.addEventListener("dblclick", () => {
    delete store.prefs.screenShare;
    app.style.removeProperty("--screen-share");
    savePrefs();
  });
  grip.addEventListener("keydown", (event) => {
    const step = { ArrowLeft: SHARE_STEP, ArrowRight: -SHARE_STEP }[event.key];
    if (!step) return;
    event.preventDefault();
    share(root.offsetWidth / innerWidth + step);
    savePrefs();
  });

  const redraw = frameThrottle(() => {
    const sheet = store.sheet;
    const order = active()?.order;
    if (order) orderPanel.render(active(), orderBody);
    else if (orderBody.firstChild) {
      orderPanel.gone();
      fill(orderBody);
    }
    if (sheet?.kind !== "window") windowPanel.gone();
    // A task's sheet has nothing to show without the task.
    const kind = sheet && kindOf(sheet);
    if (!sheet || !kind || (!kind.account && !active())) {
      if (shown) hide();
      return;
    }
    if (!shown) show();
    const beside = sheet.kind === "window" || sheet.kind === "order";
    app.classList.toggle("has-screen", beside || sheet.kind === "screen" || (kind === KINDS.file && isDeck(madeFile(sheet)?.path)));
    app.classList.toggle("has-window", beside);
    if (beside) widen(false);
    wide.hidden = sheet.kind !== "screen";
    orderBody.hidden = sheet.kind !== "order";
    body.hidden = sheet.kind === "order";
    const key = active()?.id + "|" + sheet.kind;
    if (key === shownKey && kind === KINDS.file) return;
    if (key !== shownKey) {
      controller.abort();
      controller = new AbortController();
      shownKey = key;
    }
    shown = sheet;
    const head = [key, kind.title(sheet), String(kind.sub?.() ?? ""), kind.shape?.() ?? ""].join("|");
    if (head !== headKey) {
      headKey = head;
      title.textContent = kind.title(sheet);
      fill(sub, kind.sub?.() || null);
      fill(tools, kind.tools?.() ?? null);
    }
    kind.render(body, sheet, controller.signal);
  });
  screen.redraw = redraw;

  function show() {
    root.hidden = false;
    app.classList.add("has-sheet");
    animate(root, [{ transform: "translateX(24px)", opacity: 0 }, { transform: "none", opacity: 1 }], { curve: "drawer", ms: 260 });
  }

  async function hide() {
    shown = null;
    controller.abort();
    shownKey = null;
    headKey = "";
    app.classList.remove("has-sheet", "has-screen", "has-window");
    widen(false);
    fill(body);
    await finished(animate(root, [{ transform: "none", opacity: 1 }, { transform: "translateX(16px)", opacity: 0 }], { ms: 160, fill: "forwards" }));
    if (!store.sheet) root.hidden = true;
    root.getAnimations().forEach((animation) => animation.cancel());
  }

  // Captured, so Esc closes the sheet before it reaches the task (where it would pause the agent).
  document.addEventListener("keydown", (event) => {
    // In the window that key belongs to the page the person is on, and closing it by accident would lose what they typed.
    if (event.key === "Escape" && store.sheet && store.sheet.kind !== "window" && !document.querySelector("#modals > *")) {
      if (app.classList.contains("screen-wide")) widen(false);
      else setSheet(null);
      event.stopPropagation();
    }
  }, true);
  subscribe(redraw);
  onAccount(redraw);
}
