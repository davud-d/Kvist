// Kvist's own models, in the model picker and in "Advanced": each row says how long the time left lasts on it, the
// multiplier small on the right. A model the person's country may not use stands apart, with the rule said in
// words when it is pressed; it picks nothing.

import { account, api, refreshHours, refreshKey, lastsWords, lockSentence, refreshModels } from "../cloud.js";
import { fill, h, icon } from "../dom.js";
import { t } from "../i18n.js";
import { openModal } from "./modal.js";
import { openKeyDialog } from "./settings-dialogs.js";
import { toast } from "./toast.js";

const chosen = (model) => Boolean(account.key?.builtin) && account.key.model_id === model.id;

async function choose(model, close) {
  if (chosen(model)) return close();
  try {
    await api("/api/model", { method: "PUT", body: { builtin: model.id } });
  } catch (error) {
    toast(error.code === "region_locked" ? t("model locked") : error.localized ?? String(error), "error");
    return undefined;
  }
  await Promise.all([refreshKey(), refreshHours(), refreshModels()]);
  toast(`${t("model chosen")}: ${model.label}`);
  return close();
}

function lockWords(model) {
  const vendor = model.lock?.vendor_label || model.vendor_label || model.label;
  return lockSentence(t("model lock rule"), vendor, model.lock);
}

/** The built-in models as rows; `close` is called once one is picked. Empty while the cloud has not said which there are. */
export function builtinModels(close, { coef = false } = {}) {
  const list = h("div", { class: "builtin-models" });
  let openLock = "";
  const paint = () => {
    const free = account.models.filter((model) => !model.locked);
    const locked = account.models.filter((model) => model.locked);
    fill(list,
      ...free.map((model) => h("button", { class: `model-row${chosen(model) ? " on" : ""}`, type: "button", onclick: async () => {
        // One choice at a time: the next one waits for the server's word on this.
        list.inert = true;
        await choose(model, close);
        list.inert = false;
      } },
        h("span", { class: "model-names" }, h("span", {}, model.label), h("span", { class: "model-id" }, lastsWords(model.work_seconds_left, t))),
        coef ? h("span", { class: "model-id" }, `×${model.coef}`) : null,
        chosen(model) ? icon("check", 16) : null)),
      locked.length ? h("p", { class: "model-note" }, t("models locked")) : null,
      ...locked.map((model) => h("div", {},
        h("button", { class: "model-row locked", type: "button", "aria-expanded": String(openLock === model.id), onclick: () => { openLock = openLock === model.id ? "" : model.id; paint(); } },
          h("span", { class: "model-names" }, h("span", {}, model.label)),
          icon("lock", 16)),
        openLock === model.id ? h("p", { class: "model-note" }, lockWords(model), " ", h("a", { href: "mailto:support@kvist.site" }, t("model moved"))) : null)));
  };
  paint();
  refreshModels().then(paint);
  return list;
}

/** "Advanced → Model": the built-in models, and the way to the person's own connection. */
export function openModelDialog() {
  const modal = openModal({
    title: t("model"),
    content: [
      builtinModels(() => modal.close(), { coef: true }),
      h("div", { class: "dialog-buttons" },
        h("button", { class: "btn", type: "button", onclick: () => { modal.close(); openKeyDialog(); } }, t("own connection")),
        h("button", { class: "btn", type: "button", onclick: () => modal.close() }, t("close"))),
    ],
  });
  return modal;
}
