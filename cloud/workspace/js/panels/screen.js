// Kvist's own browser and desktop, as the owner of the task sees them beside the chat: what she is doing now in words, the
// live picture, and under it the steps she took, each with the picture of that moment. The pictures of the steps are kept by this page
// alone, in its memory, and go with it. How the live picture travels: js/live-screen.js.

import { fill, h, icon } from "../dom.js";
import { t } from "../i18n.js";
import { loginUrl } from "../cloud.js";
import { liveScreen } from "../live-screen.js";
import { arrive } from "../states.js";
import { ownScreens, store } from "../store.js";

const KEPT_STEPS = 24;
// What a step did reaches the picture a moment after the step says it is done.
const PICTURE_AFTER_MS = 450;
/** `${agent id}:${screen id}` -> the viewer that stays while its picture is on the page */
const viewers = new Map();
// Which of several screens the person picked, by agent.
const picked = new Map();

/** The calls of the skill whose screen it is, oldest first. The core names a skill for the person, and a screen by that name. */
const callsOf = (agent, view) => agent.items.filter((item) => item.callId && (item.args?.skill === view.skill || item.args?.skill_names?.includes(view.title)));

/** What Kvist does on this screen now, or did last; "" before anything. */
export function doing(agent, view) {
  const calls = callsOf(agent, view);
  return (calls.findLast((call) => call.phase === "run") ?? calls.at(-1))?.label ?? "";
}

/** Under a small picture there is room for what was touched; what was done to it is in the button's title and above the big one. */
const caption = (label) => label.slice(label.indexOf(": ") + 1).trim();

function makeViewer(view) {
  const key = `${view.agentId}:${view.screen_id}`;
  let live = null;
  const waiting = h("p", { class: "viewer-wait" }, t("waiting picture"));
  const lost = h("p", { class: "viewer-lost", role: "status", hidden: true }, t("screen lost"));
  const past = h("img", { class: "viewer-past", alt: "", hidden: true });
  const frame = h("div", { class: "viewer-frame" }, past, waiting, lost);
  const stage = h("div", { class: "viewer-stage" }, frame);
  const strip = h("div", { class: "viewer-strip", role: "group", "aria-label": t("screen steps") });
  const hint = h("p", { class: "viewer-note" });
  const el = h("div", { class: "viewer" }, stage, strip, hint);

  // Off the page (another task, the start screen) the picture lets go of its connection; the steps stay for when it is back.
  function connect(next) {
    live?.node.remove();
    live = liveScreen(next, { alt: t("screen"), signedOut: () => location.assign(loginUrl()), onLink: (up) => lost.toggleAttribute("hidden", up) });
    const { node } = live;
    node.addEventListener("firstpicture", () => {
      waiting.remove();
      // Her browser and a desktop differ in shape; the frame takes the picture's own.
      const { naturalWidth, naturalHeight } = node.querySelector("img");
      if (naturalHeight) el.style.setProperty("--ratio", naturalWidth / naturalHeight);
    });
    frame.prepend(node);
  }

  const steps = []; // {id, label, url}
  let known = null; // the calls already taken care of
  let looking = ""; // the step whose picture is shown instead of the live one
  let shown = "";

  function look(id) {
    looking = id;
    const step = steps.find((one) => one.id === id);
    past.hidden = !step;
    if (step) {
      past.src = step.url;
      past.alt = step.label;
      arrive(past, "none", 140);
    }
    draw();
    screen.redraw?.();
  }

  function draw() {
    const state = JSON.stringify([steps.map((step) => step.id), looking]);
    if (state === shown) return;
    shown = state;
    const buttons = steps.map((step) => h("button", { class: "viewer-step", type: "button", "aria-pressed": String(step.id === looking), title: step.label, "aria-label": step.label, onclick: () => look(step.id === looking ? "" : step.id) },
      h("img", { src: step.url, alt: "" }), h("span", {}, caption(step.label))));
    const atEnd = strip.scrollWidth - strip.scrollLeft - strip.clientWidth < 40;
    fill(strip, buttons);
    if (atEnd && !looking) strip.scrollLeft = strip.scrollWidth;
  }

  /** Every step that has just ended gets the picture of its moment. */
  function follow(agent) {
    const ended = callsOf(agent, view).filter((call) => call.phase !== "run");
    if (!known) {
      known = new Set(ended.map((call) => call.callId));
      return;
    }
    for (const call of ended) {
      if (known.has(call.callId)) continue;
      known.add(call.callId);
      setTimeout(() => {
        if (!live?.picture || !el.isConnected) return;
        steps.push({ id: call.callId, label: call.label, url: URL.createObjectURL(live.picture) });
        // The one being looked at stays, however old it is.
        const extra = steps.length - KEPT_STEPS;
        for (const old of steps.filter((step) => step.id !== looking).slice(0, Math.max(0, extra))) {
          URL.revokeObjectURL(old.url);
          steps.splice(steps.indexOf(old), 1);
        }
        draw();
      }, PICTURE_AFTER_MS);
    }
  }

  const viewer = {
    el,
    get live() { return live; },
    /** The step whose picture is looked at now; undefined while the picture is live. */
    get past() { return steps.find((step) => step.id === looking); },
    now: () => look(""),
    paint(agent, next) {
      if (!live || live.over) connect(next);
      live.update(next);
      const yours = next.control === "person";
      if (yours && looking) look("");
      el.classList.toggle("yours", yours);
      hint.replaceChildren(icon("lock", 14), t(yours ? "private screen yours" : "private screen"));
      follow(agent);
    },
    closed: () => !store.agents.get(view.agentId)?.screens.has(view.screen_id),
    drop() {
      live?.stop();
      steps.forEach((step) => URL.revokeObjectURL(step.url));
      viewers.delete(key);
    },
  };
  viewers.set(key, viewer);
  return viewer;
}

function shownView(agent) {
  const views = ownScreens(agent);
  // The person's turn comes first, then what they picked, then the newest.
  return views.find((view) => view.control === "person") ?? views.find((view) => view.screen_id === picked.get(agent.id)) ?? views.at(-1) ?? null;
}

export const screen = {
  title(agent) {
    const view = shownView(agent);
    if (view?.control === "person") return t("your turn");
    return (view && (viewers.get(`${agent.id}:${view.screen_id}`)?.past?.label || doing(agent, view))) || t("screen");
  },
  sub: (agent) => (shownView(agent)?.control === "person" ? t("screen yours") : ""),

  /** Buttons for the sheet's head: another screen, back to the live picture, "Done" while the browser is the person's. */
  tools(agent) {
    const views = ownScreens(agent), view = shownView(agent);
    if (!view) return [];
    const viewer = viewers.get(`${agent.id}:${view.screen_id}`);
    if (view.control === "person") {
      return [h("button", { class: "btn primary", type: "button", onclick: async (event) => {
        const button = event.currentTarget;
        button.disabled = true;
        await viewer?.live.done().catch((error) => {
          console.warn("screen done", error);
          button.disabled = false;
        });
      } }, t("screen done"))];
    }
    const others = views.length < 2 ? [] : views.map((one) => h("button", { class: `btn flat${one === view ? " on" : ""}`, type: "button", "aria-pressed": String(one === view), onclick: () => {
      picked.set(agent.id, one.screen_id);
      screen.redraw?.();
    } }, one.title || one.skill));
    return [...others, viewer?.past ? h("button", { class: "btn", type: "button", onclick: () => viewer.now() }, t("screen now")) : null].filter(Boolean);
  },
  /** What the head shows, to make its buttons again only when that changed. */
  shape(agent) {
    const view = shownView(agent);
    return [view?.screen_id, view?.control, ownScreens(agent).length, viewers.get(`${agent.id}:${view?.screen_id}`)?.past?.id].join("|");
  },

  render(agent, el) {
    const view = shownView(agent);
    for (const viewer of viewers.values()) if (viewer.closed()) viewer.drop();
    if (!view) {
      if (!el.querySelector(".viewer-none")) fill(el, h("p", { class: "viewer-none dim" }, t("no screen")));
      return;
    }
    const viewer = viewers.get(`${agent.id}:${view.screen_id}`) ?? makeViewer({ ...view, agentId: agent.id });
    // The same element stays where it is: taken out and put back, it would lose the keys the person is typing with.
    if (viewer.el.parentNode !== el) fill(el, viewer.el);
    viewer.paint(agent, view);
  },
};
