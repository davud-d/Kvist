// The server creates every purchase and names the page to pay on; the browser only goes there.
// Whatever happens on that page proves nothing: access appears when the provider confirms payment.
import { api } from "./api.js";
import { nextPath } from "./format.js";

export async function startCheckout(plan, method) {
  const finik = method === "finik";
  const result = await api(finik ? "/api/finik/checkout" : "/api/billing/checkout", {
    method: "POST", // The payment page brings the person back to where they were going: the task that ran out of time.
    body: method && !finik ? { plan, method, next: nextPath(location.search) } : { plan },
  });
  // The server answers {"started": "trial"}; callers only need to know that nothing is left to pay.
  if (!result.redirect) return "started";
  if (new URL(result.redirect).protocol !== "https:") {
    throw Object.assign(new Error("redirect"), { code: "billing_unavailable" });
  }
  location.assign(result.redirect);
  return "redirect";
}

// "Check my payments": the server asks Platega about this person's open payments and answers with the plan.
export function syncPayments() {
  return api("/api/billing/sync", { method: "POST" });
}

export function chargeLabel(config, key, usd) {
  const charge = config.finik?.prices?.[key] ? config.finik : config.charge;
  // $4.50, not $4.5; whole prices stay $5.
  return charge ? `${charge.prices[key]} ${charge.currency}` : `$${Number.isInteger(usd) ? usd : usd.toFixed(2)}`;
}
