// "Advanced": everything a first path leaves out. One row each, nothing removed: the model, how hard it thinks, the folders,
// a model key of the person's own, the keys for their programs, GitHub, the machine. A person who looks for these finds
// them in one tap from the account.

import { account, follow, refresh } from "../account.js";
import { post } from "../api.js";
import { h, icon } from "../dom.js";
import { effortOf, effortWord, openDial } from "../dial.js";
import { t } from "../i18n.js";
import { openModelMenu, pickedLabel } from "../modelmenu.js";
import * as native from "../native.js";
import { machineState } from "../rules.js";
import { closeAllSheets, openSheet, toast } from "../sheet.js";
import { linkGithubHref } from "./billing.js";
import { keySheet } from "./key.js";
import { projectSheet } from "./project.js";
import { sdkKeysSheet } from "./sdkkeys.js";

const next = (label, detail, onclick, mark = "chevron-right") => h("button", { class: "row", type: "button", onclick },
  h("span", { class: "row-main" }, h("span", {}, label), detail ? h("small", { class: "dim" }, detail) : null), icon(mark, 18));

function machineRow() {
  const state = machineState(account.machines);
  const machine = account.machines[0];
  const action = (() => {
    if (!machine || machine.suspended) return null;
    if (state === "asleep") return { label: t("wake"), run: () => post(`/api/machines/${machine.id}/wake`) };
    if (state === "ready") return { label: t("sleep"), run: () => post(`/api/machines/${machine.id}/sleep`) };
    return null;
  })();
  return h("div", { class: "row static" },
    icon("server", 20),
    h("span", { class: "row-main" }, h("span", {}, t("machine")), h("small", { class: "dim" }, t(`machine ${state}`))),
    action ? h("button", { class: "btn small", type: "button", onclick: async ({ currentTarget: button }) => {
      button.disabled = true;
      try {
        await action.run();
        setTimeout(() => refresh("machines"), 1500);
      } catch (error) {
        toast(error.localized, "error");
        button.disabled = false;
      }
    } }, action.label) : null);
}

/** Only for an account made with Apple and no GitHub yet: connecting it opens repositories and the trial. */
function githubRow() {
  if (account.me?.github !== false) return null;
  return h("div", { class: "row static" },
    icon("github", 20),
    h("span", { class: "row-main" }, h("span", {}, t("github")), h("small", { class: "dim" }, t("github not connected"))),
    native.inApp() ? null : h("a", { class: "btn small", href: linkGithubHref }, t("connect github")));
}

/** The rows as the account is now: a model picked or a machine put to sleep over this sheet shows on it at once. */
function groups(go) {
  const key = account.key;
  const plan = account.billing?.plans?.find((p) => p.id === account.sub?.plan);
  // The keys for a person's own programs are a paid plan's: on the trial the row says so instead of opening.
  const paid = account.sub && account.sub.status !== "none" && account.sub.status !== "trialing";
  return [
    h("div", { class: "group" },
      next(t("model"), pickedLabel(), () => openModelMenu()),
      key?.set ? next(t("effort"), effortWord(effortOf()), openDial) : null,
      next(t("model key"), key?.set && !key.builtin ? `${key.label || key.provider} · •••• ${key.last4}` : t("not set"), () => keySheet())),
    h("div", { class: "group" },
      next(t("projects"), t("projects detail"), () => projectSheet((project) => {
        closeAllSheets();
        go(`/m/p/${project.id}`);
      })),
      plan ? h("div", { class: "row static" }, h("span", { class: "row-main" }, h("span", {}, t("parallel tasks")),
        h("small", { class: "dim" }, t("parallel", { n: plan.max_parallel_tasks })))) : null,
      paid ? next(t("sdk keys"), t("sdk keys detail"), sdkKeysSheet)
        : h("div", { class: "row static" }, h("span", { class: "row-main" }, h("span", {}, t("sdk keys")), h("small", { class: "dim" }, t("sdk paid only short"))))),
    h("div", { class: "group" }, githubRow(), machineRow()),
  ];
}

export function advancedSheet({ go }) {
  const rows = h("div", { class: "sheet-part" });
  const stop = follow(rows, () => [account.key, account.sub?.plan, account.sub?.status, account.machines, account.me?.github], () => groups(go));
  openSheet({ title: t("advanced"), variant: "tall", build: () => rows, onClose: stop });
}
