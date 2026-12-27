// Settings: how the pages look, language, the plan with a visible one-click cancel, keys, account, machine.
import { api, signOut } from "../api.js";
import { appearanceCard } from "../appearance-card.js";
import { choosePayment } from "../paydialog.js";
import { h, modal, replace, skeleton } from "../dom.js";
import { plansOpen, shortDate } from "../format.js";
import { locale, rememberLocale, setLocale, t } from "../i18n.js";
import { gmailCard } from "../gmail.js";
import { deleteAccount, errandsCard, memoryCard, telegramCard } from "../errands.js";
import { servicesCard } from "../services.js";
import { resetMachineDialog } from "../machinereset.js";
import { errorBox } from "../ui.js";

const PRICES = { start: 15, pro: 39, max: 99 };
const INSTALL_WINDOWS = "irm https://github.com/davud-d/Kvist/releases/download/latest-plugin-build/install.ps1 | iex";
const INSTALL_UNIX = "curl -fsSL https://github.com/davud-d/Kvist/releases/download/latest-plugin-build/install.sh | bash";

function platformId() {
  const name = navigator.userAgentData?.platform || navigator.platform || navigator.userAgent || "";
  if (/mac|iphone|ipad/i.test(name)) return "macos";
  if (/win/i.test(name)) return "windows";
  return "linux";
}

// After a subscription is cancelled the cloud machine is no longer needed: Kvist itself installs on any computer with one command.
function installOffer() {
  const platforms = [
    { id: "windows", label: "Windows", command: INSTALL_WINDOWS },
    { id: "linux", label: "Linux", command: INSTALL_UNIX },
    { id: "macos", label: "macOS", command: INSTALL_UNIX },
  ];
  let active = platformId();
  const current = () => platforms.find((platform) => platform.id === active);
  const command = h("pre.code");
  const copy = h("button.btn.ghost", { type: "button", text: t("settings.copy") });
  const chips = platforms.map((platform) => h("button.chip", {
    type: "button", "aria-pressed": String(platform.id === active), text: platform.label,
    onclick: () => { active = platform.id; draw(); },
  }));
  const draw = () => {
    platforms.forEach((platform, index) => chips[index].setAttribute("aria-pressed", String(platform.id === active)));
    command.textContent = current().command;
    copy.textContent = t("settings.copy");
  };
  copy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(current().command);
      copy.textContent = t("settings.copied");
    } catch (error) {
      if (!(error instanceof DOMException)) throw error;
    }
  });
  draw();
  return h("div.install", {},
    h("h3", { text: t("settings.installTitle") }),
    h("p.dim", { text: t("settings.installBody") }),
    h("div.row", { role: "group", "aria-label": t("settings.installTitle") }, chips),
    command,
    h("div.row", {}, copy));
}

function planText(view) {
  const date = shortDate(view.cancel_at_period_end ? view.period_end : view.trial_ends_at || view.period_end, locale());
  if (view.cancel_at_period_end || view.status === "cancelled") return t("settings.cancelledUntil", { date });
  if (view.status === "trialing") return t("settings.trialUntil", { date, price: view.price_after_trial_usd });
  return t("settings.activeUntil", { plan: t(`pricing.planNames.${view.plan}`), price: PRICES[view.plan] || "", date });
}

export async function settingsScreen(root, { me, navigate }) {
  if (location.hash === "#model" || new URLSearchParams(location.search).get("need") === "key") {
    location.replace("/workspace/?settings=model");
    return;
  }
  replace(root, skeleton(5));
  const [view, machines, services, errands, telegram] = await Promise.all([
    api("/api/billing/subscription"), api("/api/machines"), api("/api/services"),
    api("/api/errands"), api("/api/telegram"),
  ]);
  const planBox = h("div.stack", { "aria-live": "polite" });
  const drawPlan = (current) => {
    const cancel = h("button.btn.danger", { type: "button", text: t("settings.cancel") });
    cancel.addEventListener("click", () => modal((close) => h("div.stack", {},
      h("h2.h3", {}, t("settings.cancelTitle")),
      h("p.dim", {}, t("settings.cancelBody", { date: shortDate(current.trial_ends_at || current.period_end, locale()) })),
      h("div.row", {},
        h("button.btn.danger", { type: "button", text: t("settings.cancelYes"), onclick: async () => {
          close();
          cancel.disabled = true;
          try {
            let updated = await api("/api/billing/cancel", { method: "POST" });
            if (!updated?.period_end || !updated.status) updated = await api("/api/billing/subscription");
            if (!updated?.period_end || !(updated.cancel_at_period_end || updated.status === "cancelled")) {
              drawPlan(current);
              planBox.append(errorBox({ code: "cancel_unconfirmed" }));
              return;
            }
            drawPlan(updated);
          } catch (error) {
            cancel.disabled = false;
            planBox.append(errorBox(error));
          }
        } }),
        h("button.btn.ghost", { type: "button", autofocus: true, onclick: close, text: t("settings.cancelKeep") })))));
    // Plans do not renew by themselves: near the end the person pays again, and the new month follows this one.
    const renew = h("button.btn", { type: "button", text: t("settings.renew") });
    renew.addEventListener("click", async () => {
      try {
        choosePayment(await api("/api/billing/config"), current.plan);
      } catch (error) {
        planBox.append(errorBox(error));
      }
    });
    const isCancelled = current.cancel_at_period_end || current.status === "cancelled";
    replace(planBox,
      current.can_renew ? h("p", {}, renew) : null,
      current.status === "none"
        ? h("p.dim", {}, t("dashboard.noPlan"))
        : h("p", {}, planText(current)),
      // The trial's texts send the person here to pick a plan: this is the way to them.
      plansOpen(current) ? h("p", {}, h("a.btn", { href: "/start", "data-link": "" }, t("dashboard.startTrial"))) : null,
      current.status !== "none" && !isCancelled ? h("p", {}, cancel) : null,
      isCancelled ? installOffer() : null);
  };
  drawPlan(view);

  const language = h("div.row", { role: "group", "aria-label": t("settings.langTitle") },
    [["en", "English"], ["ru", "Русский"]].map(([code, name]) => h("button.chip", {
      type: "button", "aria-pressed": String(locale() === code), lang: code, text: name,
      onclick: async () => {
        setLocale(code);
        rememberLocale(code);
        await api("/api/me", { method: "PATCH", body: { locale: code } }).catch(() => {});
        navigate("/settings", { replace: true });
      },
    })));

  const machine = machines[0];
  const machineBox = view.own_machine
    ? h("p.dim", {}, t("machine.ownNote"))
    : machine
      ? h("div.stack", {},
          h("p.dim", {}, t("machine.resetNote")),
          h("p", {}, h("button.btn.danger", { type: "button", text: t("machine.reset"),
            onclick: () => resetMachineDialog(machine, () => navigate("/dashboard")) })))
      : h("p.dim", {}, t("dashboard.noMachine"));

  replace(root, h("div.stack-lg.settings-page", {},
    h("h1.h2", {}, t("settings.title")),
    appearanceCard(),
    h("section.card", { id: "language" }, h("h2.h3", {}, t("settings.langTitle")), language),
    h("section.card", { id: "plan" }, h("h2.h3", {}, t("settings.planTitle")), planBox),
    errandsCard(errands),
    telegram.available ? telegramCard(telegram) : null,
    servicesCard(services),
    me ? memoryCard(me) : null,
    gmailCard(me?.gmail, me?.gmail_read),
    // Both windows belong to the workspace, which opens them by this address.
    h("section.card", { id: "keys" }, h("h2.h3", {}, t("settings.keysTitle")),
      h("div.row", {},
        h("a.btn.ghost", { href: "/workspace/?settings=model" }, t("settings.ownModel")),
        h("a.btn.ghost", { href: "/workspace/?settings=sdk" }, t("settings.sdkKeys")))),
    h("section.card", { id: "account" }, h("h2.h3", {}, t("settings.accountTitle")),
      h("p.dim", {}, me?.github ? t("settings.signedInAs", { login: me.login }) : me?.name || (me?.google ? "Google" : "Apple")),
      h("a.btn.ghost", { href: "/connections" }, t("settings.sending")),
      me?.github === false ? h("a.btn.ghost", { href: "/auth/github/login?link=1&next=/settings" }, "+ GitHub") : null,
      h("p", {}, h("button.btn.ghost", { type: "button", text: t("common.signOut"), onclick: signOut })),
      h("p", {}, h("button.btn.ghost", { type: "button", text: t("settings.deleteAccount"), onclick: deleteAccount }))),
    h("section.card", { id: "machine" }, h("h2.h3", {}, t("settings.machineTitle")), machineBox)));
  const target = document.getElementById(location.hash.slice(1));
  if (target && root.contains(target)) target.scrollIntoView();
  return null;
}
