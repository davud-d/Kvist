// The window Kvist opens for the person alone: to sign in to Yandex or Wildberries, or to pay. It is a phone-shaped browser on their own
// machine (kernel/food/cloud_window.py); here it stands beside the chat, says whose page it is and closes by itself.

import { stopAll } from "../actions.js";
import { fill, h, icon } from "../dom.js";
import { t } from "../i18n.js";
import { loginUrl } from "../cloud.js";
import { liveScreen } from "../live-screen.js";
import { arrive } from "../states.js";
import { toast } from "../views/toast.js";
import { dispatch, personWindow } from "../store.js";

let open = null; // {key, el, live}

const words = (view, name) => t(`window ${view.purpose === "pay" ? "pay" : view.service} ${name}`);

function make(key, view) {
  const live = liveScreen(view, { alt: words(view, "title"), signedOut: () => location.assign(loginUrl()), onLink: (up) => lost.toggleAttribute("hidden", up) });
  const waiting = h("p", { class: "viewer-wait" }, words(view, "opening"));
  const lost = h("p", { class: "viewer-lost", role: "status", hidden: true }, t("screen lost"));
  const frame = h("div", { class: "window-frame" }, live.node, waiting, lost);
  const el = h("div", { class: "window" }, frame, h("p", { class: "window-note" }, words(view, "note")));
  const paint = (next) => {
    live.update(next);
    // The page is on its way: until it is there the picture would show an empty sheet.
    const there = next.state !== "starting";
    if (there && waiting.isConnected) {
      waiting.remove();
      arrive(live.node, "none", 200);
    }
    live.node.classList.toggle("covered", !there);
  };
  return { key, el, live, paint };
}

export const windowPanel = {
  title: (agent) => words(personWindow(agent), "title"),
  sub(agent) {
    const { address } = personWindow(agent);
    return address ? [icon("lock", 13), address] : "";
  },
  /** The cross: nothing is signed in to and nothing is paid. Kvist closes the window itself when she hears of it. */
  close(agent) {
    // Before the machine has opened it there is only the task to stop.
    if (!personWindow(agent).frame_url) return stopAll(agent);
    const { screen_id: id } = personWindow(agent);
    return open?.live.done().then((there) => {
      // It had closed while the link was down, and only the picture was left.
      if (!there) dispatch(agent.id, { type: "screen", screen_id: id, state: "closed" });
    }, (error) => {
      // The machine has not heard of it and still waits, so the window stays.
      console.warn("window", error);
      toast(t("send failed"), "error");
    });
  },
  render(agent, el) {
    const view = personWindow(agent);
    const key = `${agent.id}:${view.screen_id}:${view.purpose}:${view.frame_url}`;
    if (open?.key !== key || (view.frame_url && open.live.over)) {
      open?.live.stop();
      open = make(key, view);
    }
    if (open.el.parentNode !== el) fill(el, open.el);
    open.paint(view);
  },
  gone() {
    open?.live.stop();
    open = null;
  },
};
