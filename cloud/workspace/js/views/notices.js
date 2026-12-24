// Warnings above the chat: said before the thing bites (hours nearly gone, no key, no project, a task that
// stopped and why). Each says what to do about it where there is something to do.

import { account, onAccount, retryMachine, startUrl, timeShop, warnings } from "../cloud.js";
import { fill, frameThrottle, h, icon } from "../dom.js";
import { lang, t } from "../i18n.js";
import { toast } from "./toast.js";
import { active, subscribe } from "../store.js";
import { openModelDialog } from "./builtin-models.js";
import { openProjectDialog } from "./project-dialog.js";
import { openKeyDialog } from "./settings-dialogs.js";

/** What the page itself found (an address that is not the person's), as opposed to what the account says. */
let found = [];
const dismissed = new Set();
let redraw = () => {};

export function setNotices(list) {
  found = list;
  redraw();
}

const ACTIONS = {
  key: ["warn fix key", () => openKeyDialog()],
  own: ["connect own", () => openKeyDialog()],
  plan: ["extend", () => location.assign(timeShop(account.sub))],
  model: ["details", () => openModelDialog()],
  start: ["pay choose plan", () => location.assign(startUrl())],
  project: ["add project", () => openProjectDialog()],
  machine: ["retry machine", () => retryMachine().catch((error) => toast(error.localized ?? String(error), "error"))],
};

function bar(item) {
  const text = [t(item.text).replace("{value}", item.value ?? "").replace("{to}", item.to ?? ""), item.reason ? `(${t(item.reason)})` : "", item.value && !t(item.text).includes("{value}") && !item.to ? `: ${item.value}` : ""].filter(Boolean).join(" ");
  const [label, run] = ACTIONS[item.action] ?? [];
  return h(
    "div",
    { class: `notice ${item.level}`, role: item.level === "error" ? "alert" : "status" },
    h("span", { class: "notice-text" }, text),
    run ? h("button", { class: "btn", type: "button", onclick: run }, t(label)) : null,
    h("button", { class: "btn flat", type: "button", title: t("dismiss"), "aria-label": t("dismiss"), onclick: () => { dismissed.add(item.id); redraw(); } }, icon("close", 16)),
  );
}

// The home screen and the open task each have a place for them; both show the same list.
const roots = new Set();
let drawn = "";

export function mountNotices(root) {
  roots.add(root);
  if (roots.size > 1) {
    redraw();
    return;
  }
  redraw = frameThrottle(() => {
    const shown = warnings(account, active(), found).filter((item) => !dismissed.has(item.id));
    // The account is refreshed every few seconds: bars made again would take a button from under the finger, move the
    // focus away and be read aloud once more.
    const shape = JSON.stringify([roots.size, lang.current, shown]);
    if (shape === drawn) return;
    drawn = shape;
    for (const each of roots) fill(each, shown.map(bar));
  });
  subscribe(redraw);
  onAccount(redraw);
  redraw();
}

