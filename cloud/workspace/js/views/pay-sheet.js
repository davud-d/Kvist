// What stands in front of the person when the working time has run out: one window, said once per event, with the
// way on. Paying itself happens on the plans page; when the time comes back (the account is refreshed when the person
// returns to this tab), the window closes and the paused task goes on by itself (the server resumes it).

import { account, duration, onAccount, onPaidPlan, pauseMark, refreshHours, timeIsOut, timeShop, titleOf } from "../cloud.js";
import { h } from "../dom.js";
import { paywallReason, reportStep } from "../funnel.js";
import { counted, t } from "../i18n.js";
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
  const { tasks_done: tasks = 0, files_made: files = 0 } = (trial && sub.trial_summary) || {};
  // "0 tasks and 0 files" is no reason to pay: what was not done is not said.
  const done = tasks && files ? t("pay trial done").replace("{tasks}", counted(tasks, ["задачу", "задачи", "задач"], ["task", "tasks"])).replace("{files}", counted(files, ["файл", "файла", "файлов"], ["file", "files"])) : "";
  const own = me?.estimated_saved_seconds > 0 ? t("pay own estimate").replace("{time}", duration(me.estimated_saved_seconds)) : "";
  const task = pausedForTime();
  const paused = task ? t("pay paused").replace("{title}", () => titleOf(task)) : "";
  return { title: t(title), lines: [done, own, paused].filter(Boolean) };
}

/** The window for "no time left" (and "no plan yet"); one at a time. */
export function openPaySheet() {
  if (modal) return;
  const { title, lines } = words();
  // A paid plan buys more time on its own page; the plans page is for a trial and for no plan.
  const more = onPaidPlan(account.sub);
  reportStep("paywall_shown", paywallReason(account.sub));
  const go = () => location.assign(timeShop(account.sub));
  modal = openModal({
    title,
    content: [
      ...lines.map((line) => h("p", {}, line)),
      h("p", {}, t(more ? "pay more line" : "pay start line")),
      h("div", { class: "dialog-buttons" },
        h("button", { class: "btn primary", type: "button", onclick: go }, t(more ? "buy hours" : "pay choose plan")),
        h("button", { class: "btn", type: "button", onclick: () => modal?.close() }, t("cancel"))),
      h("p", { class: "dim" }, t("pay fine")),
    ],
    onClose: () => {
      stop();
      modal = null;
    },
  });
  // The person pays in another tab and comes back: the account is refreshed, and the time is there again.
  // The server may have refused a message before this page heard that the time is out: "back" means it was out here first.
  let out = timeIsOut(account.sub);
  if (!out) refreshHours();
  const stop = onAccount(() => {
    const now = timeIsOut(account.sub);
    if (out && !now) {
      modal?.close();
      toast(t("pay back at work"));
    }
    out = now;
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
    // A task may still be waiting when the time is already back (it goes on with the next message).
    if (!task || !account.ready || !timeIsOut(account.sub)) return;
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
