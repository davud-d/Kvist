// What only this page knows, told to the server's own funnel table (POST /api/funnel/step): that the "time is up"
// window opened, and that the first task began from one of the starting lines. A label each, never the person's words.

import { api, workLeft } from "./cloud.js";

/** Why the window opened, in the server's three words: a trial that ran out of days or of time, or a paid plan's hours. */
export function paywallReason(sub, now = Date.now()) {
  if (sub?.status !== "trialing") return !sub || sub.status === "none" ? "trial_out" : "hours_out";
  const ended = sub.trial_ends_at && new Date(sub.trial_ends_at).getTime() <= now;
  return ended && workLeft(sub) > 0 ? "trial_days" : "trial_out";
}

/** "accounting.2": the occupation and the line's place in its list, counted from one. */
export const starterDetail = (role, index) => `${role}.${index + 1}`;

/** The text still is the starter's, with only the [bracketed] words (or the tail) changed: what is before the first bracket stands. */
export function isStarterText(text, line) {
  const fixed = line.split("[")[0].trim();
  return fixed.length > 0 && text.trim().startsWith(fixed);
}

/** Fire and forget: a counter must never get in the way of the work. */
export function reportStep(step, detail) {
  api("/api/funnel/step", { method: "POST", body: { step, detail } }).catch((error) => console.warn("funnel", step, error.code));
}
