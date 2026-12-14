// Settings: the plan with a visible one-click cancel, the model key, language, account, machine.
import { api } from "../api.js";
import { choosePayment } from "../paydialog.js";
import { h, modal, replace, skeleton } from "../dom.js";
import { shortDate } from "../format.js";
import { locale, rememberLocale, setLocale, t } from "../i18n.js";
import { keyWidget } from "../keywidget.js";
import { gmailCard } from "../gmail.js";
import { resetMachineDialog } from "../machinereset.js";
import { errorBox } from "../ui.js";
import { workspaceLink } from "../workspace.js";

const PRICES = { start: 15, pro: 39, max: 99 };

function planText(view) {
  const date = shortDate(view.cancel_at_period_end ? view.period_end : view.trial_ends_at || view.period_end, locale());
  if (view.cancel_at_period_end || view.status === "cancelled") return t("settings.cancelledUntil", { date });
  if (view.status === "trialing") return t("settings.trialUntil", { date, price: view.price_after_trial_usd });
  return t("settings.activeUntil", { plan: t(`pricing.planNames.${view.plan}`), price: PRICES[view.plan] || "", date });
}

export async function settingsScreen(root, { me, navigate }) {
  replace(root, skeleton(6));
  const [view, providers, saved, machines] = await Promise.all([
    api("/api/billing/subscription"), api("/api/model-providers"), api("/api/model-key"), api("/api/machines"),
  ]);
  const planBox = h("div.stack");
  const drawPlan = (current) => {
    const cancel = h("button.btn.danger", { type: "button", text: t("settings.cancel") });
    cancel.addEventListener("click", () => modal((close) => h("div.stack", {},
      h("h2.h3", {}, t("settings.cancelTitle")),
      h("p.dim", {}, t("settings.cancelBody", { date: shortDate(current.trial_ends_at || current.period_end, locale()) })),
      h("div.row", {},
        h("button.btn.danger", { type: "button", text: t("settings.cancelYes"), onclick: async () => {
          close();
          try {
            drawPlan(await api("/api/billing/cancel", { method: "POST" }));
          } catch (error) {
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
    replace(planBox,
      current.can_renew ? h("p", {}, renew) : null,
      current.status === "none"
        ? h("p.dim", {}, t("dashboard.noPlan"))
        : h("p", {}, planText(current)),
      current.status !== "none" && !current.cancel_at_period_end && current.status !== "cancelled" ? h("p", {}, cancel) : null);
  };
  drawPlan(view);

  // Sent here by a button that needs a key: say so, and once the key is good, offer the way back.
  const needKey = new URLSearchParams(location.search).get("need") === "key" && !saved.set;
  const onward = h("p", { hidden: true }, workspaceLink("btn", t("settings.toWorkspace"), navigate));
  const keyBox = h("div.stack", {},
    needKey ? h("div.banner.warn", { role: "status" }, h("p", {}, t("settings.needKey"))) : null,
    keyWidget({ providers, saved, onValid: (valid) => { if (needKey) onward.hidden = !valid; } }),
    onward,
    saved.set ? h("p", {}, h("button.linkbtn", { type: "button",
      text: saved.provider === "chatgpt" ? t("chatgpt.disconnect") : t("settings.removeKey"), onclick: async () => {
      await api(saved.provider === "chatgpt" ? "/api/chatgpt" : "/api/model-key", { method: "DELETE" });
      navigate("/settings", { replace: true });
    } })) : null);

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

  replace(root, h("div.stack-lg", {},
    h("h1.h2", {}, t("settings.title")),
    gmailCard(me?.gmail),
    h("section.card", { id: "plan" }, h("h2.h3", {}, t("settings.planTitle")), planBox),
    h("section.card", { id: "model" }, h("h2.h3", {}, t("settings.keyTitle")), keyBox),
    h("section.card", { id: "language" }, h("h2.h3", {}, t("settings.langTitle")), language),
    h("section.card", { id: "account" }, h("h2.h3", {}, t("settings.accountTitle")),
      h("p.dim", {}, me?.github ? t("settings.signedInAs", { login: me.login }) : me?.name || (me?.google ? "Google" : "Apple")),
      h("a.btn.ghost", { href: "/connections" }, "Telegram · Gmail"),
      me?.github === false ? h("a.btn.ghost", { href: "/auth/github/login?link=1&next=/settings" }, "+ GitHub") : null,
      h("p", {}, h("button.btn.ghost", { type: "button", text: t("common.signOut"), onclick: async () => {
        await fetch("/auth/logout", { method: "POST", credentials: "same-origin" });
        location.href = "/";
      } }))),
    h("section.card", { id: "machine" }, h("h2.h3", {}, t("settings.machineTitle")), machineBox)));
  const target = document.getElementById(location.hash.slice(1));
  if (target && root.contains(target)) target.scrollIntoView();
  return null;
}
