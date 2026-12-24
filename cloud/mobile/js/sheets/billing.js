// Plans and paying. The price on the button is the server's: the phone asks the server for a checkout, the server
// names the amount, and only then does the operating system's sheet open. Nothing here holds a card.

import { account, refresh, walletToUse } from "../account.js";
import { post } from "../api.js";
import { h, icon } from "../dom.js";
import { duration, money, titleOf, workSeconds, workTime } from "../format.js";
import { lang, t } from "../i18n.js";
import * as native from "../native.js";
import { paywallReason, reportStep } from "../funnel.js";
import { openingOffer, paymentPicker } from "../paymentpicker.js";
import { endPayment, lastPayment, lookForPayment, payment, startPayment } from "../paying.js";
import { firstPaid, paymentProblem, stoppedForTime } from "../rules.js";
import { openSheet, toast } from "../sheet.js";
import { walletButton } from "../walletbutton.js";

const planName = (id) => t(`plan ${id}`);
const hoursLabel = (hours) => t("n hours", { n: hours });

/** The coefficient of the model a new account works on (the catalog's default), or 0 until the models are read. */
const defaultCoef = () => account.models?.find((m) => m.default)?.coef ?? 0;

/** What a plan's hours are in work on the default model: "about 10 h of work a month". "" until the catalog is read. */
function workOf(hours, monthly) {
  const coef = defaultCoef();
  if (!coef) return "";
  const work = workTime(hours * 3600 / coef);
  return monthly ? t("plan work", { work }) : work;
}

/** The plan's size in words, work first, its hours with an own connection second. */
function planGives(plan, monthly = true) {
  const work = workOf(plan.hours, monthly);
  return work ? [work, t("own hours", { n: plan.hours })] : [`${hoursLabel(plan.hours)}, ${t("30 days")}`, ""];
}

/** What a purchase gives, one line, for the pay sheet. */
function whatYouGet(kind) {
  if (kind === "searches") return t("searches pack gives", { n: account.billing.search_pack.searches });
  if (kind === "hours") return packGives();
  const plan = account.billing.plans.find((p) => p.id === kind);
  return planGives(plan).filter(Boolean).join(". ");
}

/** The hour pack in work: "about 2 h of work, or 10 h with your own model". */
function packGives() {
  const hours = account.billing.hour_pack.hours;
  const work = workOf(hours, false);
  // On Remote an own connection is not counted at all: a pack is only for Kvist's models.
  if (work && account.sub?.unmetered) return work;
  return work ? t("pack gives work", { work, n: hours }) : t("hours pack gives", { n: hours });
}

/** The wallet price when the server offers a wallet here, else the one the ways to pay open on, in that country's money. */
function priceOf(kind) {
  const wallet = account.wallet;
  if (walletToUse() && wallet.prices?.[kind]) return money(wallet.prices[kind], wallet.currency);
  const offer = openingOffer(account.billing, kind);
  if (offer) return money(offer.price, offer.currency);
  const packs = { hours: account.billing.hour_pack, searches: account.billing.search_pack };
  const plan = packs[kind] ?? account.billing.plans.find((p) => p.id === kind);
  return money(plan.price_usd, "USD");
}

/** What was waiting for the money: a task the time ran out on. The server carries it on by itself once it is paid. */
const waitingForTime = () => account.tasks.some(stoppedForTime);

async function afterPaid(close) {
  const resumes = waitingForTime();
  await refresh("sub", "machines", "searches", "tasks");
  native.haptic("success");
  toast(t(resumes ? "pay done resumed" : "pay done"));
  close();
}

// The sheet the payment under way was started from: {status, say, closeAll}.
let started = null;
let settling = null;

/** What became of a payment made elsewhere, said where the person is: in the sheet it was started from, or over the page. */
export function settlePayment() {
  settling ??= settle().finally(() => (settling = null));
  return settling;
}

async function settle() {
  const mark = payment();
  const sheet = started?.status.isConnected ? started : null;
  if (mark && !mark.told) sheet?.say("pay checking");
  const found = await lookForPayment();
  if (found === "paid") {
    native.haptic("success");
    sheet?.closeAll();
    toast(t(mark.resumes ? "pay done resumed" : "pay done"));
  } else if (found === "waiting") {
    if (sheet) sheet.say("pay not here yet");
    else toast(t("pay not here yet"));
  }
}

const CHARGE_AGAIN_MS = [1000, 3000];

/** An answer lost on the way says nothing about the charge. Asked again with the same checkout, the server charges once. */
async function charge(body) {
  for (const wait of CHARGE_AGAIN_MS) {
    try {
      return await post("/api/wallet/pay", body);
    } catch (error) {
      if (error.status !== 0) throw error;
    }
    await new Promise((resolve) => setTimeout(resolve, wait));
  }
  return post("/api/wallet/pay", body);
}

/**
 * One purchase through the phone's wallet. Resolves "paid", "" when the person closed the sheet, "unsure" (the answer about the
 * charge is lost), or "unknown" (it was lost earlier, and the server still cannot be asked).
 */
async function payWithWallet(kind, wallet) {
  // A charge whose answer was lost may have gone through: its checkout is closed then, and a new one would charge again.
  const before = await lastPayment(kind);
  if (before === "paid" || before === "unknown") return before;
  const checkout = await post("/api/wallet/checkout", { plan: kind, wallet });
  const result = await native.pay(wallet, checkout.request, account.wallet.google_environment);
  if (result.cancelled) return "";
  startPayment(kind, waitingForTime());
  try {
    await charge({ checkout: checkout.checkout, wallet, token: result.token });
  } catch (error) {
    // The sheet is still open (Apple's) and must be told it failed, or it would hang until it gives up by itself.
    await native.payDone(wallet, false);
    if (error.status === 0 || error.status >= 500) return "unsure";
    endPayment();
    throw error;
  }
  endPayment();
  await native.payDone(wallet, true);
  return "paid";
}

export function payRows(kind, closeAll) {
  const wallet = walletToUse();
  const status = h("p", { class: "pay-status", role: "status" });
  const say = (key) => status.replaceChildren(key ? t(key) : "");
  const from = { status, say, closeAll };
  const rows = [];
  if (wallet) {
    let busy = false;
    const button = walletButton(wallet, async () => {
      if (busy) return;
      busy = true;
      say("");
      try {
        const result = await payWithWallet(kind, wallet);
        if (result === "paid") await afterPaid(closeAll);
        if (result === "unknown") say("pay not here yet");
        if (result === "unsure") {
          started = from;
          await settlePayment();
        }
      } catch (error) {
        native.haptic("warn");
        // Without a network nothing was even asked for: that is not a payment that failed.
        if (error.status === 0) {
          status.replaceChildren(error.localized);
          return;
        }
        const problem = paymentProblem(error);
        say(problem);
        // The page's own words say it all for a problem it knows; the server's explain the rest.
        if (problem === "pay failed" && error.localized) status.append(` ${error.localized}`);
      } finally {
        busy = false;
      }
    }, account.wallet.google_environment);
    rows.push(h("div", { class: "wallet-slot" }, button));
  }
  const other = otherWays(kind, from);
  if (other) rows.push(other);
  if (account.billing?.dev) rows.push(devSkip(kind, closeAll));
  if (!rows.length) rows.push(h("p", { class: "dim" }, t("pay unavailable")));
  rows.push(status);
  return rows;
}

/**
 * Opens a hosted payment page. An app opens the system browser and stays; a browser goes there in this very tab: a tab
 * opened after an answer from the network is a pop-up, which phones block without a word. Coming back, the page asks the
 * server what became of the payment (settlePayment). Resolves true when this page is being left.
 */
async function payOnPage(path, body, kind, from) {
  from.say("pay opening");
  try {
    const { redirect } = await post(path, body);
    startPayment(kind, waitingForTime());
    started = from;
    if (!native.inApp()) {
      location.assign(redirect);
      return true;
    }
    await native.open(redirect);
    from.say("pay opened");
  } catch (error) {
    const problem = paymentProblem(error);
    from.say(problem === "pay failed" ? "pay no page" : problem);
  }
  return false;
}

// The bank's page takes a while to come up; until then a second press would only ask for the same link again.
const LEAVING_MS = 5000;

function otherWays(kind, from) {
  const { say } = from;
  const charge = account.billing?.enabled ? account.billing.charge : null;
  const freedom = account.billing?.freedompay;
  const finik = account.billing?.finik;
  if (!charge && !freedom && !finik) return null;
  const rows = [];
  if (finik?.prices?.[kind] || charge?.prices?.[kind]) {
    let chosen;
    const go = h("button", { class: "btn primary wide", type: "button" });
    const picker = paymentPicker(h, account.billing, kind, lang.current, (offer) => {
      chosen = offer?.id;
      say("");
      go.disabled = !offer;
      go.textContent = offer ? t("pay amount", { amount: money(offer.price, offer.currency) }) : t("pay unavailable");
    });
    go.addEventListener("click", async () => {
      const hold = (on) => {
        picker.inert = on;
        go.disabled = on;
      };
      hold(true);
      const leaving = chosen === "finik" ? await payOnPage("/api/finik/checkout", { plan: kind, mobile: true }, kind, from)
        : await payOnPage("/api/billing/checkout", { plan: kind, method: chosen, next: location.pathname }, kind, from);
      if (leaving) setTimeout(hold, LEAVING_MS, false);
      else hold(false);
    });
    rows.push(picker, go);
  }
  // The search pack is optional on a server: offered only where its price is set.
  if (freedom && (kind !== "searches" || freedom.prices?.searches)) {
    // Freedom Pay's own page shows its cards and, where connected, Apple Pay and Google Pay.
    const freedomRow = h("button", { class: "row", type: "button", onclick: async () => {
      freedomRow.disabled = true;
      const leaving = await payOnPage("/api/freedompay/checkout", { plan: kind }, kind, from);
      setTimeout(() => (freedomRow.disabled = false), leaving ? LEAVING_MS : 0);
    } },
      icon("card", 20),
      h("span", { class: "row-main" }, t("method freedom")),
      freedom.prices?.[kind] ? h("span", { class: "row-end" }, money(freedom.prices[kind], freedom.currency)) : null);
    rows.push(freedomRow);
  }
  return rows.length ? h("div", { class: "payment-options" }, rows) : null;
}

function devSkip(kind, closeAll) {
  return h("button", { class: "row dev", type: "button", onclick: async () => {
    try {
      const paths = { hours: "/api/billing/dev/buy-hours", searches: "/api/billing/dev/buy-searches" };
      await post(paths[kind] ?? "/api/billing/dev/skip-checkout");
      await afterPaid(closeAll);
    } catch (error) {
      toast(error.localized, "error");
    }
  } }, icon("lock", 20), h("span", { class: "row-main" }, t("pay dev skip")));
}

/** One price for every way to pay; with countries to choose from only the button names it, for the way that is chosen. */
const hasOnePrice = (kind) => Boolean(walletToUse()) || !openingOffer(account.billing, kind);

function periodOf(kind) {
  if (kind === "searches") return t("until used");
  if (kind === "hours") return t("one time");
  return t("per period", { days: account.billing.plans.find((p) => p.id === kind)?.days ?? 30 });
}

/** The sheet where a plan, the hour pack or the search pack is paid for. */
export function paySheet(kind, parent) {
  openSheet({
    title: { hours: t("buy hours"), searches: t("buy searches") }[kind] ?? t("plan named", { name: planName(kind) }),
    build: (close) => [
      h("div", { class: "pay-summary" },
        hasOnePrice(kind) ? h("div", { class: "pay-price" }, priceOf(kind)) : null,
        h("div", { class: "dim" }, periodOf(kind)),
        h("p", { class: "pay-gets" }, whatYouGet(kind))),
      payRows(kind, () => {
        close();
        parent?.();
      }),
      h("p", { class: "fine" }, t("pay fine")),
    ],
  });
}

/** Starts the free trial the account is entitled to: the Google preview, or the GitHub week. */
export async function grantTrial() {
  try {
    // With billing off (a local run) the trial starts through the development path, as the web app's stub does.
    await post(account.billing?.enabled || account.me?.preview ? "/api/billing/checkout" : "/api/billing/dev/skip-checkout", { plan: "trial" });
    await refresh("sub", "machines");
    toast(t("trial begun", { time: workTime(workSeconds(account.sub)) }));
    return true;
  } catch (error) {
    toast(error.localized, "error");
    return false;
  }
}

/** The trial taken from the plans sheet. Nothing else is asked: the built-in model needs no key. */
async function startTrial(close) {
  if (await grantTrial()) close();
}

/** Connecting GitHub happens in this browser's own session, which the apps' web views do not share. */
export const linkGithubHref = `/auth/github/login?link=1&next=${encodeURIComponent("/m/")}`;

function trialNeedsGithub(trial) {
  return h("div", { class: "plan-card static" },
    h("div", { class: "plan-top" }, h("strong", {}, t("plan trial")), h("span", { class: "plan-price" }, t("free"))),
    h("div", { class: "dim" }, `${workOf(trial.hours, false) || hoursLabel(trial.hours)}, ${t("days n", { n: trial.trial_days })}`),
    h("p", { class: "fine" }, t(native.inApp() ? "trial needs github app" : "trial needs github")),
    native.inApp() ? null : h("a", { class: "btn small", href: linkGithubHref }, icon("github", 16), t("connect github")));
}

/** The plans, the hour pack and, if it is still free for this person, the trial. */
export function plansSheet() {
  openSheet({
    title: t("plans"),
    variant: "tall",
    build: (close) => {
      const sub = account.sub ?? { status: "none" };
      const catalog = account.billing?.plans ?? [];
      const canBuyPlan = sub.status === "none" || sub.plan === "trial" || sub.can_renew;
      const trial = catalog.find((p) => p.id === "trial");
      const items = [];
      if (sub.status === "none" && account.me?.preview) {
        items.push(h("button", { class: "plan-card", type: "button", onclick: () => startTrial(close) }, t("google preview")));
      }
      if (sub.status === "none" && trial && account.me?.github === false) {
        // An account made with Apple: the trial waits for a GitHub account older than a month; the plans below
        // can be bought straight away without one.
        items.push(trialNeedsGithub(trial));
      } else if (sub.status === "none" && trial && (!account.me?.google || account.me.full_trial)) {
        items.push(h("button", { class: "plan-card", type: "button", onclick: () => startTrial(close) },
          h("div", { class: "plan-top" }, h("strong", {}, t("plan trial")), h("span", { class: "plan-price" }, t("free"))),
          h("div", { class: "dim" }, `${workOf(trial.hours, false) || hoursLabel(trial.hours)}, ${t("days n", { n: trial.trial_days })}`)));
      }
      for (const plan of catalog.filter((p) => p.price_usd > 0)) {
        const current = sub.plan === plan.id && sub.status !== "none";
        items.push(h("button", { class: `plan-card${current ? " current" : ""}`, type: "button", disabled: !canBuyPlan,
          onclick: () => paySheet(plan.id, close) },
        h("div", { class: "plan-top" }, h("strong", {}, planName(plan.id)), h("span", { class: "plan-price" }, priceOf(plan.id))),
        h("div", { class: "dim" }, planGives(plan)[0]),
        planGives(plan)[1] ? h("div", { class: "dim small" }, planGives(plan)[1]) : null,
        current ? h("div", { class: "tag" }, t("current")) : null));
      }
      const note = !canBuyPlan && sub.period_end
        ? h("p", { class: "fine" }, t("renew later", { date: new Date(sub.period_end).toLocaleDateString(document.documentElement.lang) }))
        : null;
      const pack = account.billing?.hour_pack;
      return [
        canBuyPlan ? h("p", { class: "dim" }, t("plans lead")) : null,
        ...items,
        note,
        pack && sub.status !== "none" ? h("button", { class: "plan-card pack", type: "button", onclick: () => paySheet("hours", close) },
          h("div", { class: "plan-top" }, h("strong", {}, t("buy hours")), h("span", { class: "plan-price" }, priceOf("hours"))),
          h("div", { class: "dim" }, packGives())) : null,
      ];
    },
  });
}

/**
 * The time ran out in the middle of a task: one recommended plan, the way to pay under it, and what Kvist did meanwhile.
 * A store app sells nothing, so there it only says so. `task` is the one on screen: when it is the one the time stopped, its
 * work continues by itself after paying.
 */
export function timeUpSheet(task) {
  // Remote has no hours of its own to run out: what it lacks for Kvist's models is a pack, not another plan.
  if (account.sub?.unmetered && !native.storeBuild()) return paySheet("hours");
  const trialing = account.sub?.status === "trialing";
  const plan = firstPaid(account.billing?.plans ?? []);
  const summary = account.sub?.trial_summary;
  const saved = account.me?.estimated_saved_seconds ?? 0;
  reportStep("paywall_shown", paywallReason(account.sub));
  openSheet({
    title: t(trialing ? "time up trial" : "time up"),
    variant: "tall",
    build: (close) => {
      if (native.storeBuild() || !plan) return [h("p", { class: "lead" }, t("time up store"))];
      const [work] = planGives(plan);
      return [
        trialing && summary?.tasks_done > 0 ? h("p", { class: "lead" }, t("time up done", { tasks: summary.tasks_done, files: summary.files_made })) : null,
        saved >= 600 ? h("p", { class: "dim" }, t("time up saved", { time: duration(saved) })) : null,
        stoppedForTime(task) ? h("p", { class: "lead" }, t("time up paused", { title: titleOf(task) || t("session") })) : null,
        h("div", { class: "group" }, h("div", { class: "row static" },
          h("span", { class: "row-main" }, h("span", {}, planName(plan.id)), h("small", { class: "dim" }, work)),
          hasOnePrice(plan.id) ? h("span", { class: "row-end" }, priceOf(plan.id)) : null)),
        payRows(plan.id, close),
        h("button", { class: "link", type: "button", onclick: () => {
          close();
          plansSheet();
        } }, t("other plans")),
        h("p", { class: "fine" }, t("pay fine")),
      ];
    },
  });
  return undefined;
}
