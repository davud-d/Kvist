// The hours: what is left of the plan, what this task has used, and where they went.
// Hours run only while the agent works (cloud/docs/ARCHITECTURE.md, "Hours ledger rules").

import { account, duration, leftTime, share, workedFor, workSeconds } from "../cloud.js";
import { fill, h, meterTrack } from "../dom.js";
import { lang, t } from "../i18n.js";

const SHOWN = 8;

function when(iso) {
  return iso ? new Date(iso).toLocaleString(lang.current === "ru" ? "ru-RU" : "en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "";
}

// Rows are said in work time, like every other number here: the wallet's seconds are several times larger.
const sign = (seconds) => (Math.abs(seconds) < 60 ? "" : seconds < 0 ? "−" : "+");

function feedRow(entry, sub) {
  const seconds = workSeconds(entry.seconds, sub);
  const what = entry.kind === "usage" && entry.goal ? entry.goal.split("\n")[0] : t(`kind ${entry.kind}`);
  return h("div", { class: `feed-row ${entry.seconds < 0 ? "minus" : "plus"}`, title: what },
    h("span", { class: "feed-what" }, what),
    h("b", {}, `${sign(seconds)}${duration(Math.abs(seconds))}`),
    h("span", { class: "feed-when" }, when(entry.at)));
}

export const hours = {
  id: "hours",
  account: true,
  title: "hours",
  icon: "clock",
  badge: () => "",
  render(agent, el) {
    const sub = account.sub;
    if (!sub || sub.status === "none") {
      fill(el, h("p", { class: "dim pad" }, t("no plan")), h("a", { class: "btn primary", href: "/start" }, t("pay choose plan")));
      return;
    }
    // What the number is, said next to it: the agent's working hours left in this period of the plan.
    fill(
      el,
      h("h3", { class: "sheet-heading" }, t("agent hours left")),
      h("div", { class: "hours-big" }, sub.unmetered ? t("unmetered") : leftTime(sub)),
      sub.unmetered ? null : meterTrack(share(sub.balance_seconds, sub.plan_seconds), { big: true, warnBelow: 0.2 }),
      h("dl", { class: "spec" },
        sub.unmetered ? null : h("div", { class: "kv" }, h("dt", { class: "kv-key" }, t("in the plan")), h("dd", { class: "kv-value" }, duration(workSeconds(sub.plan_seconds, sub)))),
        h("div", { class: "kv" }, h("dt", { class: "kv-key" }, t("period ends")), h("dd", { class: "kv-value" }, when(sub.period_end).split(",")[0])),
        sub.purchased_seconds > 0 ? h("div", { class: "kv" }, h("dt", { class: "kv-key" }, t("purchased")), h("dd", { class: "kv-value" }, duration(workSeconds(sub.purchased_seconds, sub)))) : null,
        agent?.cloud ? h("div", { class: "kv" }, h("dt", { class: "kv-key" }, t("this task")), h("dd", { class: "kv-value" }, workedFor(agent.cloud.used_seconds, sub))) : null),
      h("p", { class: "dim" }, t("hours run note")),
      h("a", { class: "btn", href: "/dashboard" }, h("span", {}, t("manage plan"))),
      h("h3", { class: "sheet-heading" }, t("history")),
      h("div", {}, account.feed.length ? account.feed.slice(0, SHOWN).map((entry) => feedRow(entry, sub)) : h("p", { class: "dim" }, t("no hours history"))),
    );
  },
};
