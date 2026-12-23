// The plans page. The trial starts with the two consent boxes (see terms.js), so a person with a plan never sees
// this page, and one who has none yet is started here at once. A stub with a "skip (dev)" button when billing is off.
import { chargeLabel, startCheckout, syncPayments } from "../billing.js";
import { choosePayment } from "../paydialog.js";
import { api } from "../api.js";
import { fromBoot } from "../boot.js";
import { h, replace, skeleton } from "../dom.js";
import { t } from "../i18n.js";
import { nextPath, plansOpen } from "../format.js";
import { workHours } from "../../work.mjs";
import { errorBox, liveRegion, manualAccessBox } from "../ui.js";

async function waitForSubscription(tries = 60) {
  for (let i = 0; i < tries; i += 1) {
    const view = await syncPayments();
    if (!plansOpen(view)) return view;
    await new Promise((resolve) => setTimeout(resolve, 2000));
  }
  throw Object.assign(new Error("timeout"), { code: "billing_unavailable" });
}

function stubForm(onSkip) {
  return h("div.card", {},
    h("p.h3", { text: t("start.stubTitle") }),
    h("p.small", { text: t("start.stubNote") }),
    h("label.field", {}, h("span", { text: t("start.cardNumber") }),
      h("input.input", { inputmode: "numeric", autocomplete: "off", placeholder: "4242 4242 4242 4242", disabled: true })),
    h("div.row", {},
      h("label.field", { style: "flex:1" }, h("span", { text: t("start.expiry") }),
        h("input.input", { placeholder: "12 / 30", disabled: true })),
      h("label.field", { style: "flex:1" }, h("span", { text: t("start.cvc") }),
        h("input.input", { placeholder: "123", disabled: true }))),
    h("button.btn.wide", { type: "button", onclick: onSkip, text: t("start.skipDev") }));
}

export async function startScreen(root, { me }) {
  replace(root, skeleton(4));
  const [config, subscription] = await Promise.all([
    fromBoot("billing", () => api("/api/billing/config")),
    fromBoot("subscription", () => api("/api/billing/subscription")),
  ]);
  if (!plansOpen(subscription)) {
    // A full load: the workspace is its own page, not a screen of this app.
    location.replace(nextPath(location.search));
    return null;
  }
  const status = liveRegion();
  const action = h("div");
  replace(root,
    h("section.stack", {},
      h("h1.h2", { text: t("start.title") }),
      h("p.banner", { text: t("start.terms") }),
      me?.github === false ? h("a.btn.ghost", { href: "/auth/github/login?link=1&next=/start" }, "+ GitHub") : null,
      action,
      status));

  const done = () => location.replace(nextPath(location.search));
  const fail = (error) => replace(action, errorBox(error, () => location.reload()));

  if (!config.enabled && subscription.status === "none" && me?.google && (me.preview || me.full_trial)) {
    replace(action, h("button.btn.wide", { type: "button", text: t("start.addCard"), onclick: async () => {
      try {
        if (await startCheckout("trial") === "started") done();
      } catch (error) {
        fail(error);
      }
    } }));
  } else if (!config.enabled && config.dev) {
    replace(action, stubForm(async () => {
      try {
        api("/api/billing/checkout-opened", { method: "POST" }).catch(() => {});
        await api("/api/billing/dev/skip-checkout", { method: "POST" });
        done();
      } catch (error) {
        fail(error);
      }
    }));
  } else if (config.enabled) {
    const eligible = await api("/api/billing/eligibility");
    let refused = null;
    if (eligible.trial_eligible) {
      try {
        if (await startCheckout("trial") === "started") { done(); return null; }
      } catch (error) {
        // Next to the plans, not instead of them: a refused trial still leaves the paid ones.
        refused = error;
      }
    }
    if (eligible.payment_pending) {
      replace(action, h("p.hint.wait", { text: t("start.confirming") }));
      waitForSubscription().then(done).catch(fail);
      return null;
    }
    const problem = h("div", {}, refused ? errorBox(refused) : null);
    const open = (plan) => {
      // Pick how to pay, then the payment page, which returns here.
      choosePayment(config, plan);
      status.textContent = "";
    };
    replace(action, h("div.stack", {},
      h("div.row", {}, ...["start", "pro", "max"].map((plan) => {
        const found = config.plans.find((p) => p.id === plan);
        return h("button.btn.ghost", { type: "button", onclick: () => open(plan),
          text: `${plan.toUpperCase()} · ${t("start.workShort", { h: workHours(found.hours) })} · `
            + `${chargeLabel(config, plan, found.price_usd)}/${t("start.month")}` });
      })),
      config.remote && config.charge.prices.remote
        ? h("div.card", {}, h("p.h3", { text: t("start.remoteTitle") }), h("p.small", { text: t("start.remoteNote") }),
            h("button.btn.ghost", { type: "button", onclick: () => open("remote"),
              text: `REMOTE · ${chargeLabel(config, "remote", config.remote.price_usd)}/` + t("start.year") }))
        : null,
      problem));
  } else {
    replace(action, manualAccessBox());
  }
  return null;
}
