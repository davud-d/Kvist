// The account: the hours left and when they renew, the machine, the model, the language, the legal pages, sign out.
// The one place that answers "what am I paying for and what is left".

import { account, follow } from "../account.js";
import { forgetVisit } from "../held.js";
import { endPayment } from "../paying.js";
import { api, post } from "../api.js";
import { h, icon } from "../dom.js";
import { duration, share, workSeconds, workTime } from "../format.js";
import { lang, setLang, t } from "../i18n.js";
import * as native from "../native.js";
import { openSheet, toast } from "../sheet.js";
import { advancedSheet } from "./advanced.js";
import { paySheet, plansSheet } from "./billing.js";
import { errandsSheet } from "./errands.js";
import { servicesSheet } from "./services.js";
import { telegramSheet } from "./telegram.js";

export function hoursCard(sub, closeSheet) {
  // A store app shows what the account has and sells nothing (native.storeBuild).
  const sells = !native.storeBuild();
  if (!sub || sub.status === "none") {
    return h("div", { class: "card hours" }, h("div", { class: "dim" }, t("no plan")),
      sells ? h("button", { class: "btn primary", type: "button", onclick: plansSheet }, t("choose plan")) : null);
  }
  if (sub.unmetered) {
    return h("div", { class: "card hours" }, h("div", { class: "hours-big" }, t("unmetered")), h("div", { class: "dim" }, t("plan named", { name: t(`plan ${sub.plan}`) })),
      // Packs are for Kvist's own models there; what is left of them is said, or a bought one would leave no trace.
      sub.balance_seconds > 0 ? h("div", { class: "dim" }, t("left of work", { left: workTime(workSeconds(sub)) })) : null,
      sells ? h("button", { class: "btn", type: "button", onclick: () => paySheet("hours") }, t("buy hours")) : null);
  }
  const left = Math.max(0, sub.balance_seconds);
  const saved = account.me?.estimated_saved_seconds ?? 0;
  const ratio = share(left, sub.plan_seconds + (sub.purchased_seconds ?? 0));
  const renews = sub.period_end ? new Date(sub.period_end).toLocaleDateString(document.documentElement.lang, { day: "numeric", month: "long" }) : "";
  return h("div", { class: "card hours" },
    h("div", { class: "hours-line" }, h("span", { class: "hours-big" }, workTime(workSeconds(sub)))),
    h("div", { class: "meter", role: "progressbar", aria: { valuemin: 0, valuemax: 100, valuenow: Math.round(ratio * 100) } }, h("i", { style: { width: `${ratio * 100}%` } })),
    h("div", { class: "hours-meta dim" },
      h("span", {}, t("plan named", { name: t(`plan ${sub.plan}`) })),
      renews ? h("span", {}, sub.status === "trialing" ? t("trial ends", { date: renews }) : t("renews", { date: renews })) : null),
    saved >= 600 ? h("div", { class: "hours-meta dim" }, h("span", {}, t("time up saved", { time: duration(saved) }))) : null,
    sells ? h("div", { class: "btn-row" },
      h("button", { class: "btn", type: "button", onclick: plansSheet }, t("plans")),
      h("button", { class: "btn", type: "button", onclick: plansSheet }, t("buy hours"))) : null,
    searchesPart(account.searches, closeSheet, sells));
}

/** Under the hours: the free web searches left, the bought ones, and the pack's button. Paying closes the account
 * sheet too, so it is opened again with the new count rather than left showing the old one. */
function searchesPart(usage, closeSheet, sells) {
  if (!usage?.enabled) return null;
  const out = (usage.day === 0 || usage.week === 0) && usage.bought === 0;
  const left = t("searches left", { day: usage.day, perDay: usage.per_day, week: usage.week, perWeek: usage.per_week });
  return h("div", { class: "searches" },
    out ? h("p", { class: "searches-out", role: "status" }, t(sells ? "searches out" : "searches out store")) : null,
    h("div", { class: "hours-meta dim" },
      h("span", {}, left),
      usage.bought > 0 ? h("span", {}, t("searches bought", { n: usage.bought })) : null),
    sells ? h("div", { class: "btn-row" },
      h("button", { class: `btn${out ? " primary" : ""}`, type: "button", onclick: () => paySheet("searches", closeSheet) },
        t("buy searches"))) : null);
}

/** The next person to sign in here meets neither this one's words and files nor a payment that was not theirs. */
async function leaveNothing() {
  endPayment();
  await forgetVisit();
}

async function setMemory(value, button) {
  try {
    account.me = await api("/api/me", { method: "PATCH", body: { memory: value } });
    for (const other of button.parentElement.children) other.classList.toggle("on", other === button);
  } catch (error) {
    toast(error.localized, "error");
  }
}

export function accountSheet({ go }) {
  const hours = h("div");
  let stop = () => {};
  openSheet({
    title: account.me?.name || account.me?.login || t("account"),
    variant: "tall",
    onClose: () => stop(),
    build: (close) => {
      // Paying happens in a sheet over this one: what it bought is here when that sheet is gone.
      stop = follow(hours, () => [account.sub, account.searches], () => hoursCard(account.sub, close));
      return [
        hours,
        h("div", { class: "group" },
          h("button", { class: "row", type: "button", onclick: () => errandsSheet({ go, leave: close }) },
            icon("clock", 20), h("span", { class: "row-main" }, t("errands")), icon("chevron-right", 18)),
          h("button", { class: "row", type: "button", onclick: telegramSheet },
            icon("plane", 20), h("span", { class: "row-main" }, "Telegram"), icon("chevron-right", 18)),
          h("button", { class: "row", type: "button", onclick: () => servicesSheet({ go, leave: close }) },
            icon("bag", 20), h("span", { class: "row-main" }, t("food and shopping")), icon("chevron-right", 18)),
          native.inApp() ? null : h("a", { class: "row", href: "/connections?mobile=1" },
            account.me?.gmail != null ? h("img", { src: "/assets/gmail.svg", width: 22, height: 17, alt: "" }) : null,
            t("auto sending")),
          h("button", { class: "row", type: "button", onclick: () => advancedSheet({ go }) },
            icon("key", 20), h("span", { class: "row-main" }, t("advanced")), icon("chevron-right", 18))),
        h("div", { class: "group" },
          h("div", { class: "row static" }, icon("sliders", 20), h("span", { class: "row-main" }, t("language")),
            h("div", { class: "segments inline" }, ["en", "ru"].map((code) => h("button", { type: "button", class: lang.current === code ? "on" : "",
              onclick: async () => {
                setLang(code);
                api("/api/me", { method: "PATCH", body: { locale: code } }).catch(() => {});
                close();
                location.reload();
              } }, code.toUpperCase())))),
          h("div", { class: "row static" }, icon("bookmark", 20), h("span", { class: "row-main" }, t("memory"), h("small", { class: "whole" }, t("memory about"))),
            h("div", { class: "segments inline" }, ["on", "off"].map((value) => h("button", { type: "button", class: account.me?.memory === value ? "on" : "",
              onclick: (event) => setMemory(value, event.currentTarget) }, t(`memory ${value}`))))),
          h("a", { class: "row", href: "/terms", onclick: (event) => { event.preventDefault(); native.open(`${location.origin}/terms`); } }, icon("file", 20), h("span", { class: "row-main" }, t("terms")), icon("external", 16)),
          h("a", { class: "row", href: "/privacy", onclick: (event) => { event.preventDefault(); native.open(`${location.origin}/privacy`); } }, icon("lock", 20), h("span", { class: "row-main" }, t("privacy row")), icon("external", 16))),
        h("button", { class: "row danger", type: "button", onclick: async () => {
          try {
            await post("/auth/logout");
          } catch (error) {
            toast(error.localized, "error");
            return;
          }
          await leaveNothing();
          location.assign("/m/");
        } }, icon("logout", 20), h("span", { class: "row-main" }, t("sign out"))),
        h("button", { class: "link-danger", type: "button", onclick: deleteSheet }, t("delete account")),
      ];
    },
  });
}

/** Asked twice: this sheet is the second question. The account is erased only after the grace period, and signing in
 * again before then keeps it; the sheet says both before and after. */
function deleteSheet() {
  openSheet({
    title: t("delete account q"),
    build: (close, body) => {
      const go = h("button", { class: "btn danger wide", type: "button", onclick: async () => {
        go.disabled = true;
        try {
          const { erase_after: after } = await post("/api/me/delete", { confirm: true });
          await leaveNothing();
          const date = new Date(after).toLocaleDateString(document.documentElement.lang, { day: "numeric", month: "long", year: "numeric" });
          body.replaceChildren(
            h("p", { class: "lead" }, t("delete account done", { date })),
            h("button", { class: "btn primary wide", type: "button", onclick: () => location.assign("/m/") }, t("accept")));
        } catch (error) {
          toast(error.localized, "error");
          go.disabled = false;
        }
      } }, t("delete account yes"));
      return [
        h("p", { class: "lead" }, t("delete account body")),
        h("div", { class: "stack" }, go, h("button", { class: "btn wide", type: "button", onclick: close }, t("cancel"))),
      ];
    },
  });
}
