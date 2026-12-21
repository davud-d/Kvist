// What only the page sees, told to the server's funnel: a paywall opened, a starter line used. A label each, never the
// person's words. A failed report is only logged: the funnel must never get in the person's way.

import { post } from "./api.js";

/** The reason a paywall opens for: the trial's time is gone, or a paid plan's. */
export const paywallReason = (sub) => (sub?.status === "trialing" ? "trial_out" : "hours_out");

/** The label of a starter line: the occupation and the line's number from one (the line about a file is the fourth). */
export const starterLabel = (occupation, index) => `${occupation}.${index === "file" ? 4 : Number(index) + 1}`;

export function reportStep(step, detail) {
  post("/api/funnel/step", { step, detail }).catch((error) => console.warn("funnel", step, error.message));
}
