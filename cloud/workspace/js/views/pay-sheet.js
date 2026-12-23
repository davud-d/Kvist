// What stands in front of the person when the working time has run out: one window, said once per event, with the
// way on. Paying itself happens on the plans page; when the time comes back (the account is refreshed when the person
// returns to this tab), the window closes and the paused task goes on by itself (the server resumes it).

import { account, duration, onAccount, pauseMark, titleOf, workLeft } from "../cloud.js";
import { h } from "../dom.js";
import { paywallReason, reportStep } from "../funnel.js";
import { t } from "../i18n.js";
import { openModal } from "./modal.js";
import { toast } from "./toast.js";

const SEEN_KEY = "kvist.paysheet.seen";
const SEEN_KEPT = 30;

let modal = null;

const pausedForTime = () => account.tasks.find((task) => task.status === "paused" && task.reason === "hours_exhausted");

function words() {
  const { sub, me } = account;
  const trial = sub?.status === "trialing";
  const title = !sub || sub.status === "none" ? "pay title plan" : trial ? "pay title trial" : "pay title time";
  const done = trial && sub.trial_summary ? t("pay trial done").replace("{tasks}", sub.trial_summary.tasks_done ?? 0).replace("{files}", sub.trial_summary.files_made ?? 0) : "";
  const own = me?.estimated_saved_seconds > 0 ? t("pay own estimate").replace("{time}", duration(me.estimated_saved_seconds)) : "";
  const task = pausedForTime();
  const paused = task ? t("pay paused").replace("{title}", titleOf(task)) : "";
  return { title: t(title), lines: [done, own, paused].filter(Boolean) };
}

/** The window for "no time left" (and "no plan yet"); one at a time. */
export function openPaySheet() {
  if (modal) return;
  const { title, lines } = words();
  reportStep("paywall_shown", paywallReason(account.sub));
  const go = () => location.assign("/start");
  modal = openModal({
    title,
    content: [
      ...lines.map((line) => h("p", {}, line)),
      h("p", {}, t("pay start line")),
      h("div", { class: "dialog-buttons" },
        h("button", { class: "btn primary", type: "button", onclick: go }, t("pay choose plan")),
        h("button", { class: "btn", type: "button", onclick: () => modal?.close() }, t("cancel"))),
      h("p", { class: "dim" }, t("pay fine")),
    ],
    onClose: () => {
      stop();
      modal = null;
    },
  });
  // The person pays in another tab and comes back: the account is refreshed, and the time is there again.
  const stop = onAccount(() => {
    if (account.sub?.status === "none" || workLeft(account.sub) <= 0) return;
    modal?.close();
    toast(t("pay back at work"));
  });
}

function seenBefore() {
  try {
    return JSON.parse(localStorage.getItem(SEEN_KEY)) ?? [];
  } catch (error) {
    // Storage blocked or not JSON: the window may open once more than needed.
    if (error instanceof SyntaxError || error instanceof DOMException) return [];
    throw error;
  }
}

/** Opens the window by itself once for each task that was stopped for lack of time, not at every redraw. */
export function watchPause() {
  const look = () => {
    const task = pausedForTime();
    if (!task || !account.ready) return;
    const mark = pauseMark(task);
    const seen = seenBefore();
    if (seen.includes(mark)) return;
    try {
      localStorage.setItem(SEEN_KEY, JSON.stringify([...seen, mark].slice(-SEEN_KEPT)));
    } catch (error) {
      if (!(error instanceof DOMException)) throw error;
    }
    openPaySheet();
  };
  onAccount(look);
  look();
}
