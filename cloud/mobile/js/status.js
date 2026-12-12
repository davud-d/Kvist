// Where the agent is right now, at the end of the conversation, as the web workspace shows it: the orb, a blue dot that
// breathes while the model speaks and a small drawing of what it is doing otherwise. Only the orb: the steps above it
// already say in words what Kvist is doing. The one thing said in words here is a queued task, because otherwise nothing
// on the page explains why Kvist has not started.

import { feedActivity } from "./feed.js";
import { BY_ACTION, makeOrb, setOrb } from "./web/orb.js";
import { h } from "./dom.js";
import { t } from "./i18n.js";

/** What the orb shows for this feed now; null when the agent is not at work. */
export function orbStateFor(feed) {
  const activity = feedActivity(feed);
  if (!activity) return null;
  if (activity.running) return BY_ACTION[activity.running.actionType] ?? "think";
  if (activity.speaking) return "speak";
  return "think";
}

/** The element at the end of the feed; `update(feed)` redraws it. */
export function createStatus() {
  const node = h("div", { class: "tail orb-scope" });
  const orb = makeOrb();
  const orbRow = h("div", { class: "orb-row" });
  const queuedNote = h("div", { class: "queued-note" });
  let feedRef = null;

  // The orb stands at the end of the words while the model speaks (as in the web: no caret), on its own line otherwise.
  const deepestLast = (el) => (el.lastElementChild && /^(UL|OL|LI|P)$/.test(el.lastElementChild.tagName) ? deepestLast(el.lastElementChild) : el);
  function place(state) {
    const items = node.parentElement ? [...node.parentElement.children].filter((el) => el.classList.contains("item")) : [];
    const last = items.at(-1);
    const words = state === "speak" && last?.classList.contains("item-reply") ? last.querySelector(".md") : null;
    const host = words ? deepestLast(words) : orbRow;
    if (orb.parentNode !== host || host.lastChild !== orb) host.append(orb);
    orbRow.hidden = Boolean(words);
  }

  function paint() {
    const state = feedRef ? orbStateFor(feedRef) : null;
    if (!state) {
      orb.remove();
      node.replaceChildren();
      orb.dataset.state = "";
      return;
    }
    if (!node.firstChild) node.append(orbRow, queuedNote);
    queuedNote.hidden = feedRef.task?.status !== "queued";
    queuedNote.textContent = t("queued for a slot");
    setOrb(orb, state);
    place(state);
  }

  return {
    node,
    update(feed) {
      feedRef = feed;
      paint();
    },
    /** After the conversation was redrawn: a repainted reply has lost the orb from the end of its words. */
    place() {
      const state = feedRef ? orbStateFor(feedRef) : null;
      if (state) place(state);
    },
  };
}
