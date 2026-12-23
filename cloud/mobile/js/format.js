// Small pure helpers: how long, how long ago, how much. No DOM, no fetch (node --test covers them).

import { lang } from "./i18n.js";

const UNITS = { en: ["h", "min"], ru: ["ч", "мин"] };

export const wholeMinutes = (seconds) => Math.floor(Math.max(0, Number(seconds) || 0) / 60);

/** "4 h 48 min": minutes are rounded down, as they are billed. */
export function duration(seconds, language = lang.current) {
  const minutes = wholeMinutes(seconds);
  const [h, m] = UNITS[language] ?? UNITS.en;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  if (hours === 0) return `${rest} ${m}`;
  return rest === 0 ? `${hours} ${h}` : `${hours} ${h} ${rest} ${m}`;
}

// Russian counts by the last digits: 1 минута, 2-4 минуты, 5-20 минут, 21 минута.
const ruMinutes = (n) => {
  const last = n % 10;
  const teens = n % 100 >= 11 && n % 100 <= 14;
  return `${n} ${last === 1 && !teens ? "минута" : last >= 2 && last <= 4 && !teens ? "минуты" : "минут"}`;
};

const WORK = {
  en: { hours: (n) => `about ${n} h of work`, minutes: (n) => `about ${n} min of work`, under: "under 5 min of work", none: "time is up", point: "." },
  ru: { hours: (n) => `примерно ${n} ч работы`, minutes: (n) => `примерно ${ruMinutes(n)} работы`, under: "меньше 5 минут работы", none: "время закончилось", point: "," },
};

/**
 * How much work is left, in the words a person counts it by: "about 9 h of work", "about 40 min of work", "under 5 min of
 * work", and at nothing "time is up". Hours go down to a whole hour (to half an hour below ten), minutes down to a whole
 * minute. "About" because a very long context can cost more than the clock says.
 */
export function workTime(seconds, language = lang.current) {
  const words = WORK[language] ?? WORK.en;
  if (!(Number(seconds) > 0)) return words.none;
  const minutes = wholeMinutes(seconds);
  if (minutes < 5) return words.under;
  if (minutes < 60) return words.minutes(minutes);
  const halves = Math.floor(minutes / 30) / 2;
  const hours = halves < 10 ? halves : Math.floor(halves);
  return words.hours(String(hours).replace(".", words.point));
}

/** The work left on an account: what the server counted for the model in use, else the wallet over its rate (1 = own key). */
export function workSeconds(sub) {
  if (!sub || sub.status === "none") return 0;
  if (Number.isFinite(sub.work_seconds_left)) return Math.max(0, sub.work_seconds_left);
  return Math.floor(Math.max(0, sub.balance_seconds) / Math.max(1, sub.coef || 1));
}

/** "2:05" or "1:02:05" for a running clock. */
export function clock(seconds) {
  const total = Math.max(0, Math.floor(Number(seconds) || 0));
  const s = String(total % 60).padStart(2, "0");
  const m = Math.floor(total / 60) % 60;
  const h = Math.floor(total / 3600);
  return h ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
}

/** The share of the plan's hours still left, 0..1. */
export function share(balance, total) {
  if (!total) return 0;
  return Math.max(0, Math.min(1, Math.max(0, balance) / total));
}

/** A relative day for the list of sessions: today, yesterday, this week, or a date. */
export function dayBucket(iso, now = new Date()) {
  const then = new Date(iso);
  if (Number.isNaN(then.getTime())) return "older";
  const startOf = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const days = Math.round((startOf(now) - startOf(then)) / 86_400_000);
  if (days <= 0) return "today";
  if (days === 1) return "yesterday";
  if (days < 7) return "week";
  return "older";
}

// Where the sign stands: dollars and pounds before the number, rubles and soms after it, as people write them.
const MONEY = { USD: ["$", ""], EUR: ["€", ""], GBP: ["£", ""], RUB: ["", "\u00a0₽"], KGS: ["", "\u00a0сом"], KZT: ["", "\u00a0₸"] };

/** Money as the server states it: "39.00" in USD becomes "$39", "1290.00" in RUB "1 290 ₽" (thousands apart by a non-breaking space). */
export function money(amount, currency) {
  const value = Number(amount);
  if (!Number.isFinite(value)) return "";
  const [before, after] = MONEY[currency] ?? [`${currency} `, ""];
  const text = (Number.isInteger(value) ? String(value) : value.toFixed(2)).replace(/\B(?=(\d{3})+(?!\d))(?<!\.\d*)/g, "\u00a0");
  return `${before}${text}${after}`;
}

/** The files a finished turn made, as the "Done" line names them: up to two, then how many more. */
export function madeNames(paths, show = 2) {
  const names = [...paths].map((path) => String(path).split("/").pop());
  return { list: names.slice(0, show), more: Math.max(0, names.length - show) };
}

/** What a task cost in work time: the wallet time it used over the rate of its model (an own key counts 1). */
export const workedSeconds = (task, sub) => Math.max(0, Number(task?.used_seconds) || 0) / Math.max(1, sub?.coef || 1);

export const firstLine = (text) => String(text ?? "").trim().split("\n")[0].slice(0, 120);

/** The name the person gave it, or the first line of what they asked. */
export const titleOf = (task) => task.title || firstLine(task.goal);

/** "owner/repo" out of a repository link. */
export function repoLabel(url) {
  if (!url) return "";
  return String(url).replace(/\.git$/, "").split("/").filter(Boolean).slice(-2).join("/");
}

/** The messages of the server are "English. / Русский."; this takes the half in the page's language. */
export function localized(message, language = lang.current) {
  const text = String(message ?? "");
  const parts = text.split(" / ");
  if (parts.length < 2) return text;
  return language === "ru" ? parts.slice(1).join(" / ") : parts[0];
}
