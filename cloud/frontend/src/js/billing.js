// The server creates every purchase and names the page to pay on; the browser only goes there.
// Whatever happens on that page proves nothing: access appears when the provider confirms payment.
import { api } from "./api.js";
import { nextPath } from "./format.js";
import { locale } from "./i18n.js";

export async function startCheckout(plan, method) {
  const finik = method === "finik";
  const result = await api(finik ? "/api/finik/checkout" : "/api/billing/checkout", {
    method: "POST", // The payment page brings the person back to where they were going: the task that ran out of time.
    body: method && !finik ? { plan, method, next: nextPath(location.search) } : { plan },
  });
  // The server answers {"started": "trial"}; callers only need to know that nothing is left to pay.
  if (!result.redirect) return "started";
  const page = new URL(result.redirect);
  // The trying stand (scripts/stand.py) pays on its own page, on this computer without TLS.
  if (page.protocol !== "https:" && page.origin !== location.origin) {
    throw Object.assign(new Error("redirect"), { code: "billing_unavailable" });
  }
  location.assign(result.redirect);
  return "redirect";
}

// "Check my payments": the server asks Platega about this person's open payments and answers with the plan.
export function syncPayments() {
  return api("/api/billing/sync", { method: "POST" });
}

// "3 900 ₽" in the page's language; a currency the browser does not know stays as "3900.00 XYZ".
export function money(amount, currency) {
  try {
    return new Intl.NumberFormat(locale(), { style: "currency", currency, maximumFractionDigits: 2,
      minimumFractionDigits: Number(amount) % 1 === 0 ? 0 : 2 }).format(Number(amount));
  } catch (error) {
    if (!(error instanceof RangeError)) throw error;
    return `${amount} ${currency}`;
  }
}

export function chargeLabel(config, key, usd) {
  const charge = config.finik?.prices?.[key] ? config.finik : config.charge;
  // $4.50, not $4.5; whole prices stay $5.
  return charge ? money(charge.prices[key], charge.currency) : `$${Number.isInteger(usd) ? usd : usd.toFixed(2)}`;
}
