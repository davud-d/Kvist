// A payment made somewhere else: on a bank's page, or in the phone's wallet when the answer about the charge got lost. What was
// being bought and what the account had before are kept in this browser, so whichever way the person comes back (this page
// again, a new load of it, the app after the bank's app), the page asks the server and says "paid" only once the account
// really holds the purchase.

import { account, changed, refresh } from "./account.js";
import { post } from "./api.js";
import { arrived, holds } from "./rules.js";

const KEY = "kvist.paying";
// Longer than anyone stands on a payment page; the page reads the account by itself all the while.
const KEPT_MS = 60 * 60 * 1000;
const FIRST_LOOK_MS = 2000;
const LONGEST_LOOK_MS = 10_000;
const LOOK_FOR_MS = 60_000;

const write = (mark) => localStorage.setItem(KEY, JSON.stringify(mark));

/** The payment under way: {kind, resumes, path, before, at, told, owner}, or null. Another account's is nobody's here. */
export function payment() {
  const mark = JSON.parse(localStorage.getItem(KEY) ?? "null");
  return mark && mark.owner === account.me?.id && Date.now() - mark.at < KEPT_MS ? mark : null;
}

/** `resumes`: a task waits for this money. */
export function startPayment(kind, resumes) {
  write({ kind, resumes, path: location.pathname, before: holds(account), at: Date.now(), told: false, owner: account.me.id });
}

export const endPayment = () => localStorage.removeItem(KEY);

/** The page the person was on before the payment page, given once: a later visit opens where they go themselves. */
export function pathBeforePayment() {
  const mark = payment();
  if (!mark?.path) return "";
  write({ ...mark, path: "" });
  return mark.path;
}

/**
 * Before the same thing is paid for again: did the last payment for it arrive? "paid", "waiting" (it did not), "unknown" (the
 * server cannot be asked now), or "" when none is under way.
 */
export async function lastPayment(kind) {
  const mark = payment();
  if (mark?.kind !== kind) return "";
  await post("/api/billing/sync").catch((error) => console.warn("payment", error.message));
  const failed = await refresh("sub", "searches");
  if (failed[kind === "searches" ? "searches" : "sub"]) return "unknown";
  if (!arrived(mark, account)) return "waiting";
  endPayment();
  return "paid";
}

let looking = null;

/**
 * Asks the server for up to a minute; resolves "paid", "waiting" (nothing yet), or "" when there is nothing to say: no payment
 * under way, or the person was told once that it has not come. After that each visit only takes one quiet look.
 */
export function lookForPayment() {
  looking ??= look().finally(() => (looking = null));
  return looking;
}

async function look() {
  const mark = payment();
  if (!mark) return "";
  if (!mark.told) {
    account.paying = true;
    changed();
  }
  try {
    const until = mark.told ? 0 : Date.now() + LOOK_FOR_MS;
    for (let wait = FIRST_LOOK_MS; ; wait = Math.min(wait * 1.5, LONGEST_LOOK_MS)) {
      await post("/api/billing/sync").catch((error) => console.warn("payment", error.message));
      await refresh("sub", "searches", "tasks", "machines");
      if (arrived(mark, account)) {
        endPayment();
        return "paid";
      }
      // Put away again (the bank's app is open): the next return asks from the start.
      if (document.hidden || !payment()) return "";
      if (Date.now() > until) {
        write({ ...payment(), told: true });
        return mark.told ? "" : "waiting";
      }
      await new Promise((resolve) => setTimeout(resolve, wait));
    }
  } finally {
    account.paying = false;
    changed();
  }
}
