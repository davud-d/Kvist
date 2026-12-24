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

const SLOW_LOOK_MS = 10_000;

/** Resolves true once the payment has become a plan, false when the person has left the screen meanwhile (`gone`). */
async function waitForSubscription(gone, pause = 2000, tries = 60) {
  for (let i = 0; i < tries; i += 1) {
    const view = await syncPayments();
    if (gone()) return false;
    if (!plansOpen(view)) return true;
    await new Promise((resolve) => setTimeout(resolve, pause));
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
      h("p", { text: t("start.ready") }),
      h("p.hint", { text: t("start.terms") }),
      me?.github === false ? h("a.btn.ghost", { href: "/auth/github/login?link=1&next=/start" }, "+ GitHub") : null,
      action,
      // A trial is still running: this page is a look at the plans, and the work is one press away.
      subscription.status === "none" ? null : h("p", {}, h("a", { href: nextPath(location.search) }, t("accountNav.back"))),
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
    const problem = h("div", {}, refused ? errorBox(refused) : null);
    const open = (plan) => {
      // Pick how to pay, then the payment page, which returns here.
      choosePayment(config, plan);
      status.textContent = "";
    };
    const showPlans = (paid) => replace(action, h("div.stack", {},
      ...["start", "pro", "max"].map((plan) => {
        const found = config.plans.find((p) => p.id === plan);
        const name = t(`pricing.planNames.${plan}`);
        return h("div.card", {},
          h("p.spread", {}, h("span.h3", { text: name }),
            h("span.price", { text: `${chargeLabel(config, plan, found.price_usd)}/${t("start.month")}` })),
          h("p", {}, t("start.workShort", { h: workHours(found.hours) }), h("br"),
            h("span.small", { text: t("start.ownModel", { h: found.hours }) })),
          h(plan === "start" ? "button.btn.wide" : "button.btn.ghost.wide", { type: "button", "aria-label": `${t("pricing.pay")}: ${name}`,
            onclick: () => open(plan), text: t("pricing.pay") }));
      }),
      config.remote && config.charge.prices.remote
        ? h("div.card", {}, h("p.h3", { text: t("start.remoteTitle") }), h("p.small", { text: t("start.remoteNote") }),
            h("button.btn.ghost", { type: "button", onclick: () => open("remote"),
              text: `REMOTE · ${chargeLabel(config, "remote", config.remote.price_usd)}/` + t("start.year") }))
        : null,
      paid || null,
      problem));
    if (!eligible.payment_pending) {
      showPlans();
      return null;
    }
    // A payment page that was opened and left looks the same to us as one just paid on, for two days: the person says which.
    let waiting = true;
    let left = false;
    replace(action, h("div.stack", {},
      h("p.hint.wait", { text: t("start.confirming") }),
      h("button.btn.ghost", { type: "button", text: t("start.notPaid"), onclick: () => {
        waiting = false;
        showPlans(h("p.hint", { text: t("start.maybePaid") }));
      } })));
    const watch = (pause) => waitForSubscription(() => left, pause).then((paid) => paid && done()).catch((error) => {
      if (left) return;
      if (waiting) fail(error);
      // Beside the plans it goes on looking, slowly: a payment that was made after all must show up without the person's help.
      else setTimeout(watch, SLOW_LOOK_MS, SLOW_LOOK_MS);
    });
    watch();
    return () => { left = true; };
  } else {
    replace(action, manualAccessBox());
  }
  return null;
}
