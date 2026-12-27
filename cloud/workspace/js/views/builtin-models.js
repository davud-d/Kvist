// The one panel for what the next message runs on: Kvist's own models, each with how long the plan's hours last on it, the
// person's own connections, and how hard the model thinks. It opens from the message field and from "Advanced". Kept short on
// purpose: a row for each kind of model, the older versions behind "More", a closed vendor in one row with its reason.

import { account, api, refreshHours, refreshKey, lockSentence, refreshModels } from "../cloud.js";
import { fill, h, icon } from "../dom.js";
import { lang, t } from "../i18n.js";
import { everyModel, markOf, modelGroups, shortTime } from "../model-groups.js";
import { modelName } from "../models.js";
import { effortDial } from "./effort.js";
import { openModal } from "./modal.js";
import { providerMark, switchModel } from "./model-picker.js";
import { openKeyDialog } from "./settings-dialogs.js";
import { toast } from "./toast.js";

const chosen = (model) => Boolean(account.key?.builtin) && account.key.model_id === model.id;

async function choose(model, close) {
  if (chosen(model) && !account.key.builtin_default) return close();
  try {
    await api("/api/model", { method: "PUT", body: { builtin: model.id } });
  } catch (error) {
    toast(error.code === "region_locked" ? t("model locked") : error.localized ?? String(error), "error");
    return undefined;
  }
  await Promise.all([refreshKey(), refreshHours(), refreshModels()]);
  return close();
}

function lockWords({ lock, name }) {
  return lock ? lockSentence(t("model lock rule"), lock.vendor_label || name, lock) : t("model locked");
}

/** What an own connection is called in a row: its model when one was picked, GPT for a ChatGPT sign-in. */
const ownName = (entry) => (entry.provider === "chatgpt" ? "GPT" : entry.model ? modelName(entry.model) : entry.label || entry.provider);

/** The panel; `close` is called once a model is picked, `onOwn` opens the way to the person's own models. */
export function modelPanel(close, onOwn) {
  const list = h("div", { class: "pick-list" });
  // Outside the list that scrolls: the way to make the hours last is always in sight.
  const own = h("button", { class: "pick-row pick-own", type: "button", onclick: onOwn });
  let more = false;
  // The whole list with its search in place of the short one.
  let every = false;
  let reason = "";
  const pick = (run) => async () => {
    // One choice at a time: the next one waits for the server's word on this.
    list.inert = true;
    await run();
    list.inert = false;
  };
  const row = ({ mark, name, end, on, run }) => h("button", { class: `pick-row${on ? " on" : ""}`, type: "button", "aria-pressed": String(on), onclick: pick(run) },
    providerMark(mark, name), h("span", { class: "pick-name" }, name), h("span", { class: "pick-end" }, end),
    h("span", { class: "pick-check" }, on ? icon("check", 16) : null));
  const modelRow = (model) => row({ mark: markOf(model.vendor), name: model.label, end: shortTime(model.work_seconds_left, lang.current), on: chosen(model), run: () => choose(model, close) });

  function paintEvery() {
    const results = h("div", { class: "pick-results" });
    const search = h("input", { class: "model-search", type: "search", placeholder: t("search every model"), "aria-label": t("search every model"), spellcheck: "false" });
    const find = () => {
      const makers = everyModel(account.models, search.value);
      fill(results, ...makers.flatMap((maker) => [h("div", { class: "pick-maker" }, maker.name), ...maker.models.map(modelRow)]),
        makers.length ? null : h("p", { class: "model-note" }, t("no such model")));
      results.scrollTop = 0;
    };
    search.addEventListener("input", find);
    fill(list, h("div", { class: "model-search-row" }, h("button", { class: "pick-back", type: "button", "aria-label": t("short model list"), onclick: () => { every = false; paint(); } }, icon("chev", 16)), search), results);
    find();
    search.focus();
  }

  function paint() {
    if (every) return;
    const { key, sub } = account;
    const { main, older, closed } = modelGroups(account.models, key?.builtin ? key.model_id : "");
    // On an own model an hour of work takes one hour of the plan; a plan on the person's own machine counts none.
    const ownTime = !sub || sub.status === "none" || sub.unmetered ? "" : shortTime(sub.balance_seconds, lang.current);
    fill(list,
      ownTime ? h("div", { class: "pick-head" }, h("span", {}, t("model")), h("span", {}, t("hours last"))) : null,
      // The person's own come first: they chose to have them, and the hours last longest there.
      ...(key?.saved ?? []).map((entry) => row({ mark: markOf(entry.provider), name: ownName(entry), end: ownTime,
        on: Boolean(key.set) && !key.builtin && key.provider === entry.provider, run: () => switchModel(entry.provider, entry.model, close) })),
      ...main.map(modelRow),
      ...(more ? older.map(modelRow) : []),
      older.length && !more ? h("button", { class: "pick-row quiet", type: "button", onclick: () => { more = true; paint(); } }, h("span", { class: "pick-name" }, t("more models").replace("{n}", older.length))) : null,
      account.models.some((model) => model.featured === false) ? h("button", { class: "pick-row quiet", type: "button", onclick: () => { every = true; paintEvery(); } },
        h("span", { class: "pick-plus" }, icon("search", 16)), h("span", { class: "pick-name" }, t("every model"))) : null,
      ...closed.map((group) => h("div", {},
        h("button", { class: "pick-row quiet", type: "button", "aria-expanded": String(reason === group.vendor), onclick: () => { reason = reason === group.vendor ? "" : group.vendor; paint(); } },
          providerMark(markOf(group.vendor), group.name), h("span", { class: "pick-name" }, group.name), h("span", { class: "pick-check" }, icon("lock", 14))),
        reason === group.vendor ? h("p", { class: "model-note" }, lockWords(group), " ", h("a", { href: "mailto:support@kvist.site" }, t("model moved"))) : null)));
    fill(own, h("span", { class: "pick-plus" }, icon("plus", 16)), h("span", { class: "pick-name" }, t("own model")),
      h("span", { class: "pick-end" }, key?.saved?.length ? "" : ownTime), h("span", { class: "pick-check" }, icon("chev", 14)));
  }
  paint();
  refreshModels().then(paint);
  return h("div", { class: "pick" }, list, own, account.key?.set ? effortDial({ compact: true }) : null);
}

/** The same panel as a window: "Advanced → Model", and a notice about a model that cannot be used. */
export function openModelDialog() {
  const modal = openModal({
    title: t("model"),
    content: [
      modelPanel(() => modal.close(), () => { modal.close(); openKeyDialog(); }),
      h("div", { class: "dialog-buttons" }, h("button", { class: "btn", type: "button", onclick: () => modal.close() }, t("close"))),
    ],
  });
  return modal;
}
