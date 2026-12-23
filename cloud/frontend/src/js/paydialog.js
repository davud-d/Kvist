// The payment picker: the way to pay on the left, what is bought and its total on the right.
// It only chooses; the server decides the amount and the methods it accepts (see billing.py).
import { startCheckout } from "./billing.js";
import { h, modal, replace } from "./dom.js";
import { paymentPicker } from "../../../mobile/js/paymentpicker.js";
import { locale, t } from "./i18n.js";
import { errorBox } from "./ui.js";
import { workHours } from "../work.mjs";

// Methods that run through Russian banks: they tend to fail from a foreign address or behind a VPN.
const RUSSIAN_METHODS = new Set([2, 3, 11, 14]);

// "3 900 ₽" in the page's language; a currency the browser does not know stays as "3900.00 XYZ".
function money(amount, currency) {
  try {
    return new Intl.NumberFormat(locale(), { style: "currency", currency, maximumFractionDigits: 2,
      minimumFractionDigits: Number(amount) % 1 === 0 ? 0 : 2 }).format(Number(amount));
  } catch (error) {
    if (!(error instanceof RangeError)) throw error;
    return `${amount} ${currency}`;
  }
}

function summary(config, plan) {
  if (plan === "searches") {
    return { name: t("pay.searchPack"), searches: config.search_pack.searches,
      period: t("pay.untilUsed") };
  }
  if (plan === "hours") {
    return { name: t("pay.pack"), hours: workHours(config.hour_pack.hours), period: t("pay.thisPeriod") };
  }
  if (plan === "remote") {
    return { name: t("pricing.planNames.remote"), hours: null, period: t("pay.oneYear") };
  }
  const found = config.plans.find((item) => item.id === plan);
  return { name: t(`pricing.planNames.${plan}`), hours: workHours(found.hours), period: t("pay.thirtyDays") };
}

function whatRow(bought) {
  if (bought.searches) {
    return h("div", {}, h("span", { text: t("pay.searches") }), h("span", { text: String(bought.searches) }));
  }
  if (bought.hours === null) {
    return h("div", {}, h("span", { text: t("pay.machine") }), h("span", { text: t("pay.yours") }));
  }
  return h("div", {}, h("span", { text: t("pay.hours") }), h("span", { text: t("start.workShort", { h: bought.hours }) }));
}

export function choosePayment(config, plan) {
  const bought = summary(config, plan);
  modal((close) => {
    let chosen;
    const problem = h("div", { "aria-live": "polite" });
    const warning = h("p.banner.err.pay-warning", { role: "note", text: t("pay.ruIp") });
    const total = h("p.pay-sum");
    const note = h("p.hint");
    const go = h("button.btn.wide", { type: "button", text: t("pay.go") });
    const picker = paymentPicker(h, config, plan, locale(), (offer) => {
      chosen = offer?.id;
      replace(problem);
      warning.hidden = !RUSSIAN_METHODS.has(chosen);
      total.textContent = offer ? money(offer.price, offer.currency) : "—";
      note.textContent = offer ? t(chosen === "finik" ? "pay.finikNote" : "pay.note") : t("pay.selectRussia");
      go.disabled = !offer;
    });
    const busy = (on) => {
      go.disabled = on;
      picker.inert = on;
    };
    go.addEventListener("click", async () => {
      busy(true);
      replace(problem);
      // "Back" from the payment page brings this very page out of the browser's memory, as it was left: the button works again.
      window.addEventListener("pageshow", () => busy(false), { once: true });
      try {
        await startCheckout(plan, chosen);
      } catch (error) {
        busy(false);
        replace(problem, errorBox(error));
      }
    });
    return h("div", {},
      h("div.pay-header", {}, h("h2.h3", {}, t("pay.title")),
        h("button.pay-close", { type: "button", "aria-label": t("common.cancel"), onclick: close }, "×")),
      h("div.pay", {},
        h("div.stack", {}, picker, warning),
        h("div.pay-total", { "aria-live": "polite" },
          h("p.kicker", { text: t("pay.total") }),
          total,
          h("div.pay-rows", {},
            h("div", {}, h("span", { text: t("pay.item") }), h("span", { text: bought.name })),
            whatRow(bought),
            h("div", {}, h("span", { text: t("pay.valid") }), h("span", { text: bought.period }))),
          go,
          note, problem)));
  });
}
