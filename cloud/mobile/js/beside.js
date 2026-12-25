// What on a computer stands beside the chat, on the phone as sheets over it: the window to sign in or pay in, the finished order, and
// Kvist's own browser. The first two come up by themselves, because Kvist waits for them; put away, an order leaves a line
// over the message box that brings it back. The live picture and its keyboard are the web's (cloud/workspace/js/live-screen.js).

import { fill, h, icon } from "./dom.js";
import { t } from "./i18n.js";
import { openSheet } from "./sheet.js";
import { arrive } from "/workspace/js/states.js";
import { comingWindow, liveScreen, openThings } from "/workspace/js/live-screen.js";

const ORDER = /^\/api\/tasks\/\d+\/pages\/[a-z0-9_-]+\/$/;
// The order page says "The order is placed" for five seconds; when it says nothing any more, its sheet goes all the same.
const LAST_WORDS_MS = 9000;

// The service whose window the next session on screen is opened for (js/sheets/services.js).
let expected = "";
export const expectWindow = (service) => { expected = service; };

/**
 * `slot` takes the line over the message box; `onAuth` is called when the session ended, `onStop` when the person closes a window that
 * has not opened yet. Returns {event(ev), begin(), ended(), clear()}.
 */
export function createBeside(slot, { onAuth, onStop }) {
  const screens = new Map();
  const givenUp = new Set(); // windows the person closed, until the machine says so too
  const known = openThings((event) => take(event));
  let order = null; // {address, frame, sheet, leaving}
  let shown = null; // the sheet with a picture: {id, live, sheet, view, byPerson}

  const windowOf = () => [...screens.values()].find((view) => view.purpose);
  const ownOf = () => [...screens.values()].filter((view) => !view.purpose).at(-1);
  const words = (view, name) => t(`window ${view.purpose === "pay" ? "pay" : view.service} ${name}`);

  // -- a picture in a sheet ---------------------------------------------------------------------------------------

  function openPicture(view) {
    const waiting = h("p", { class: "live-wait" }, view.purpose ? words(view, "opening") : t("screen opening"));
    const lost = h("p", { class: "live-lost", role: "status", hidden: true }, t("screen lost"));
    const live = liveScreen(view, { alt: view.purpose ? words(view, "title") : t("browser"), signedOut: onAuth, onLink: (up) => lost.toggleAttribute("hidden", up) });
    live.node.addEventListener("firstpicture", () => shown?.view.state !== "starting" && uncover());
    const address = h("p", { class: "sheet-address" });
    const done = h("button", { class: "btn primary wide", type: "button", hidden: true, onclick: () => {
      done.disabled = true;
      live.done().catch((error) => { console.warn("screen done", error); done.disabled = false; });
    } }, t("screen done"));
    const uncover = () => {
      if (!waiting.isConnected) return;
      waiting.remove();
      arrive(live.node, "none", 200);
    };
    const mine = { id: view.screen_id, live, view, byPerson: true };
    mine.paint = (next) => {
      mine.view = next;
      live.update(next);
      fill(address, next.address ? [icon("lock", 13), next.address] : null);
      address.hidden = !next.address;
      const covered = next.state === "starting";
      live.node.classList.toggle("covered", covered);
      if (!covered && live.picture) uncover();
      done.hidden = Boolean(next.purpose) || next.control !== "person";
    };
    mine.sheet = openSheet({
      title: view.purpose ? words(view, "title") : t(view.control === "person" ? "your turn" : "browser"),
      variant: `live-sheet${view.purpose ? " window-sheet" : ""}`,
      onClose: () => {
        live.stop();
        if (shown === mine) shown = null;
        // Put away by the person: a window is given up with it, Kvist's own browser goes on unseen.
        if (mine.byPerson && view.purpose) giveUp(view, live);
        paint();
      },
      // What is kept of a sign-in is said before it, not under a picture as tall as the phone.
      build: () => [address, view.purpose ? h("p", { class: "fine" }, words(view, "note")) : null,
        h("div", { class: "live-frame" }, live.node, waiting, lost), done, view.purpose ? null : h("p", { class: "fine" }, t("private screen"))],
    });
    shown = mine;
    mine.paint(view);
  }

  function giveUp(view, live) {
    if (!view.frame_url) return onStop();
    givenUp.add(view.screen_id);
    live.done().catch((error) => {
      // The machine has not heard of it and still waits: the line over the box brings the window back.
      console.warn("window", error);
      givenUp.delete(view.screen_id);
      paint();
    });
    return undefined;
  }

  function closePicture() {
    if (!shown) return;
    shown.byPerson = false;
    shown.sheet.close();
  }

  // -- the order --------------------------------------------------------------------------------------------------

  function openOrder() {
    if (order.sheet) return;
    const mine = order;
    mine.sheet = openSheet({
      title: t("your order"),
      variant: "order-sheet",
      onClose: () => { mine.sheet = null; paint(); },
      build: () => mine.frame,
    });
    paint();
  }

  function dropOrder() {
    clearTimeout(order?.leaving);
    const sheet = order?.sheet;
    order = null;
    sheet?.close();
    paint();
  }

  addEventListener("message", (event) => {
    if (event.origin === location.origin && order && event.source === order.frame.contentWindow && event.data?.kvistOrder === "over") dropOrder();
  });

  function orderEvent(ev) {
    if (ev.state !== "open") {
      if (order && !order.leaving) order.leaving = setTimeout(dropOrder, LAST_WORDS_MS);
      return;
    }
    if (!ORDER.test(ev.address)) return;
    if (order) {
      clearTimeout(order.leaving);
      order.leaving = 0;
    }
    if (order?.address !== ev.address) {
      order?.sheet?.close();
      order = { address: ev.address, sheet: null, leaving: 0, frame: h("iframe", { class: "order-frame", src: `/order/?at=${encodeURIComponent(ev.address)}`, title: t("your order") }) };
    }
    openOrder();
  }

  // -- the line over the message box -----------------------------------------------------------------------------

  function paint() {
    const own = ownOf(), left = windowOf();
    const line = left && !shown && !givenUp.has(left.screen_id) ? [t("window waits"), () => openPicture(left)] : order && !order.sheet ? [t("order waits"), openOrder] : own && !shown ? [t(own.control === "person" ? "browser yours" : "browser at work"), () => openPicture(own)] : null;
    fill(slot, line ? h("div", { class: "banner info" }, h("span", {}, line[0]), h("button", { class: "banner-action", type: "button", onclick: line[1] }, t("show"))) : null);
  }

  function take(ev) {
    if (ev.type === "order_page") return orderEvent(ev);
    let before = screens.get(ev.screen_id);
    if (before?.purpose && !before.frame_url) before = undefined; // the one that was on its way has come
    if (ev.state === "closed") {
      screens.delete(ev.screen_id);
      givenUp.delete(ev.screen_id);
    } else screens.set(ev.screen_id, ev);
    if (shown && !screens.has(shown.id)) closePicture();
    if (shown?.id === ev.screen_id) shown.paint(ev);
    const handedOver = ev.state !== "closed" && ev.control === "person" && before?.control !== "person";
    if (handedOver) {
      closePicture();
      openPicture(windowOf() ?? ev);
    }
    return paint();
  }

  return {
    event(ev) {
      known.saw(ev);
      take(ev);
    },
    /** The link is back and the history is told: what closed meanwhile closes now. */
    again: known.again,
    /** A session comes on screen; the one made by "Connect" shows its window at once, before the machine has it. */
    begin() {
      const service = expected;
      expected = "";
      if (service && !windowOf()) take(comingWindow(service));
    },
    /** The run is over: what it showed is gone, and a window that was on its way will not come. The order says its last words. */
    ended() {
      closePicture();
      screens.clear();
      if (order && !order.leaving) order.leaving = setTimeout(dropOrder, LAST_WORDS_MS);
      paint();
    },
    /** Another session, or the start screen: nothing of this one stays. */
    clear() {
      closePicture();
      screens.clear();
      dropOrder();
    },
  };
}
