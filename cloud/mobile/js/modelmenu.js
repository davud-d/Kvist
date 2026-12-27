// The model list scrolls independently below the search field, even with the keyboard open.

import { account, refresh } from "./account.js";
import { api } from "./api.js";
import { dial } from "./dial.js";
import { fill, h, icon } from "./dom.js";
import { lang, t } from "./i18n.js";
import { providerMark } from "./mark.js";
import { everyModel, markOf, modelGroups, shortTime } from "./model-groups.js";
import { lockCountry } from "./rules.js";
import { openSheet, toast } from "./sheet.js";
import { keySheet } from "./sheets/key.js";
import { supportSentence } from "./support.js";
import { modelName } from "./web/models.js";

const labelOf = (provider) => (provider.id === "other" ? t("other") : provider.label);
const matches = (id, query) => !query || id.toLowerCase().includes(query) || modelName(id).toLowerCase().includes(query);

/** What the chip says: the model the person picked, else the provider, else an invitation to connect one. */
export function pickedLabel() {
  const key = account.key;
  if (!key?.set) return t("connect model");
  if (key.builtin) return key.label || key.model_id;
  return key.model ? modelName(key.model) : key.label || key.provider;
}

const savedKey = (id) => account.key?.saved?.find((entry) => entry.provider === id);
const isActive = (id) => Boolean(account.key?.set) && account.key.provider === id;

// Each saved key's models, asked once (and again after that key changes). null while on the way.
const catalogs = new Map();
const stampOf = (entry) => `${entry.provider}:${entry.last4}:${entry.base_url}`;

function modelsOf(entry, redraw) {
  const stamp = stampOf(entry);
  if (!catalogs.has(stamp)) {
    catalogs.set(stamp, null);
    api(`/api/model-catalog/saved?provider=${encodeURIComponent(entry.provider)}`)
      .then((reply) => reply.models ?? [], (error) => {
        toast(error.localized, "error");
        return [];
      })
      .then((models) => {
        catalogs.set(stamp, models);
        redraw();
      });
  }
  return catalogs.get(stamp);
}

async function switchModel(provider, model, close) {
  const name = model.trim();
  if (isActive(provider) && name === account.key.model) return close();
  // A refused model is said in words and nothing changes.
  const reply = await api("/api/model", { method: "PUT", body: { provider, model: name } }).catch((error) => ({ ok: false, text: error.localized }));
  if (!reply.ok) {
    toast(reply.text ?? t(`key ${reply.code}`), "error");
    return undefined;
  }
  await refresh("key");
  return close();
}

async function pickBuiltin(model, close) {
  // Picking the model already in use still counts when the person never chose: from now on the choice is theirs and shows.
  if (account.key?.builtin && account.key.model_id === model.id && !account.key.builtin_default) return close();
  try {
    const reply = await api("/api/model", { method: "PUT", body: { builtin: model.id } });
    if (reply.key) account.key = reply.key;
  } catch (error) {
    toast(error.localized, "error");
    return undefined;
  }
  await refresh("key", "models");
  return close();
}

const ownName = (entry) => (entry.provider === "chatgpt" ? "GPT" : entry.model ? modelName(entry.model) : entry.label || entry.provider);

function lockWhy({ lock, name }) {
  if (!lock) return t("model unavailable");
  // The server names the country by its name in the person's language, never by its code.
  const country = lockCountry(lock, lang.current);
  return t(country ? "lock why" : "lock why plain", { vendor: lock.vendor_label || name, country });
}

/** The list: Kvist's own models with how long the hours last on each, the person's connections, then what the country closes. */
function modelList(close) {
  const list = h("div", { class: "pick-list" });
  let more = false;
  let reason = "";
  const pick = (run) => async () => {
    // One choice at a time: the next one waits for the server's word on this.
    list.inert = true;
    await run();
    list.inert = false;
  };
  const row = ({ mark, name, end, on, run }) => h("button", { class: `pick-row${on ? " on" : ""}`, type: "button", aria: { pressed: String(on) }, onclick: pick(run) },
    providerMark(mark, name, 20), h("span", { class: "pick-name" }, name), h("span", { class: "pick-end" }, end),
    h("span", { class: "pick-check" }, on ? icon("check", 18) : null));

  const modelRow = (m) => row({ mark: markOf(m.vendor), name: m.label, end: shortTime(m.work_seconds_left, lang.current),
    on: Boolean(account.key?.builtin) && account.key.model_id === m.id, run: () => pickBuiltin(m, close) });

  /** The whole list with its search in place of the short one. */
  function paintEvery() {
    const results = h("div", {});
    const search = h("input", { class: "model-search", type: "search", placeholder: t("search every model"), aria: { label: t("search every model") }, spellcheck: "false", autocomplete: "off" });
    const find = () => {
      const makers = everyModel(account.models, search.value);
      fill(results, makers.map((maker) => h("div", {}, h("div", { class: "pick-maker" }, maker.name), maker.models.map(modelRow))),
        makers.length ? null : h("p", { class: "model-note" }, t("no such model")));
    };
    search.addEventListener("input", find);
    fill(list, h("div", { class: "pick-search" }, h("div", { class: "model-search-row" },
      h("button", { class: "pick-back", type: "button", aria: { label: t("short model list") }, onclick: paint }, icon("chevron-right", 18)), search)), results);
    find();
  }

  function paint() {
    const { key, sub, models } = account;
    const { main, older, closed } = modelGroups(models, key?.builtin ? key.model_id : "");
    // On an own model an hour of work takes one hour of the plan; a plan on the person's own machine counts none.
    const ownTime = !sub || sub.status === "none" || sub.unmetered ? "" : shortTime(sub.balance_seconds, lang.current);
    fill(list,
      ownTime ? h("div", { class: "pick-head" }, t("hours last")) : null,
      (key?.saved ?? []).map((entry) => row({ mark: markOf(entry.provider), name: ownName(entry), end: ownTime,
        on: isActive(entry.provider), run: () => switchModel(entry.provider, entry.model, close) })),
      main.map(modelRow),
      more ? older.map(modelRow) : null,
      older.length && !more ? h("button", { class: "pick-row quiet", type: "button", onclick: () => {
        more = true;
        paint();
      } }, h("span", { class: "pick-name" }, t("more models", { n: older.length }))) : null,
      models.some((m) => m.featured === false) ? h("button", { class: "pick-row quiet", type: "button", onclick: paintEvery },
        h("span", { class: "mark-tile", style: { "--size": "20px" } }, icon("search", 18)), h("span", { class: "pick-name" }, t("every model")),
        h("span", { class: "pick-check" }, icon("chevron-right", 16))) : null,
      h("button", { class: "pick-row", type: "button", onclick: () => {
        close();
        openOwnModels();
      } }, h("span", { class: "mark-tile", style: { "--size": "20px" } }, icon("plus", 18)), h("span", { class: "pick-name" }, t("own model")),
      h("span", { class: "pick-end" }, key?.saved?.length ? "" : ownTime), h("span", { class: "pick-check" }, icon("chevron-right", 16))),
      closed.map((group) => h("div", {},
        h("button", { class: "pick-row quiet", type: "button", aria: { expanded: String(reason === group.vendor) }, onclick: () => {
          reason = reason === group.vendor ? "" : group.vendor;
          paint();
        } }, providerMark(markOf(group.vendor), group.name, 20), h("span", { class: "pick-name" }, group.name), h("span", { class: "pick-check" }, icon("lock", 16))),
        reason === group.vendor ? h("p", { class: "model-note" }, lockWhy(group), " ", supportSentence(t("lock moved", { link: "{link}" }), t("write to support"))) : null)));
  }
  paint();
  return list;
}

/** One sheet for what the next message runs on: the model and, under the list, how hard it thinks. */
export function openModelMenu() {
  let close = () => {};
  close = openSheet({ title: t("model"), build: () => h("div", { class: "pick" }, modelList(() => close()), account.key?.set ? dial({ compact: true }) : null) }).close;
  return close;
}

/** The person's own models, by provider. */
function openOwnModels() {
  const search = h("input", { class: "model-search", type: "search", placeholder: t("search models"), spellcheck: "false", autocapitalize: "off", "aria-label": t("search models") });
  const list = h("div", { class: "model-tree", role: "tree" });
  const card = h("div", { class: "model-menu" }, h("div", { class: "model-search-row" }, icon("search", 16), search), list);
  let open = account.key?.set && !account.key.builtin ? account.key.provider : "";
  let close = () => {};

  const childrenOf = (provider, query) => {
    const entry = savedKey(provider.id);
    const active = isActive(provider.id);
    if (provider.sign_in && entry) {
      return [
        h("p", { class: "model-note" }, t("chatgpt models note")),
        active ? null : h("button", { class: "btn", type: "button", onclick: () => switchModel(provider.id, "", close) }, t("use provider")),
      ];
    }
    if (entry) {
      const listed = modelsOf(entry, paint);
      // The model last used with this provider comes first: switching back is then one tap.
      const known = entry.model && listed ? [entry.model, ...listed.filter((id) => id !== entry.model)] : listed ?? [];
      const models = known.filter((id) => matches(id, query));
      const current = active ? account.key.model : null;
      const manual = h("input", { class: "field model-manual", type: "text", placeholder: t("type model"), spellcheck: "false", autocapitalize: "off", enterkeyhint: "done", value: query && !models.includes(query) ? query : "" });
      manual.addEventListener("keydown", (event) => event.key === "Enter" && manual.value.trim() && switchModel(provider.id, manual.value, close));
      // Where Kvist can choose by itself, that choice is the first row.
      const auto = provider.needs_model || query ? null : h("button", { class: `model-row${current === "" ? " on" : ""}`, type: "button", role: "treeitem", onclick: () => switchModel(provider.id, "", close) },
        h("span", { class: "model-names" }, h("span", {}, t("auto model")), h("small", {}, t("kvist picks models"))),
        current === "" ? icon("check", 16) : null);
      return [
        auto,
        listed ? null : h("p", { class: "model-note" }, t("loading")),
        ...models.map((id) => h("button", { class: `model-row${id === current ? " on" : ""}`, type: "button", role: "treeitem", onclick: () => switchModel(provider.id, id, close) },
          h("span", { class: "model-names" }, h("span", {}, modelName(id)), modelName(id) !== id ? h("small", {}, id) : null),
          id === current ? icon("check", 16) : null)),
        listed && !known.length && !query ? h("p", { class: "model-note" }, t("no model list")) : null,
        manual,
      ];
    }
    return [
      h("p", { class: "model-note" }, t("needs key", { name: labelOf(provider) })),
      h("button", { class: "btn", type: "button", onclick: () => {
        close();
        keySheet(() => {}, provider.id);
      } }, t("connect key")),
    ];
  };

  // Opening one provider folds another; without this the list stays scrolled where it was and lands far below.
  function toggle(id, head) {
    const before = head.getBoundingClientRect().top;
    open = open === id ? "" : id;
    paint();
    list.scrollTop += list.querySelector(`[data-provider="${id}"]`).getBoundingClientRect().top - before;
  }

  function paint() {
    const query = search.value.trim().toLowerCase();
    // The provider in use first, then the others with a saved key: those are what a person switches between.
    const rank = (p) => (isActive(p.id) ? 0 : savedKey(p.id) ? 1 : 2);
    const found = (p) => {
      const entry = savedKey(p.id);
      return Boolean(query && entry) && (catalogs.get(stampOf(entry)) ?? []).some((id) => matches(id, query));
    };
    const providers = account.providers.filter((p) => !p.sign_in || savedKey(p.id) || isActive(p.id))
      .sort((a, b) => rank(a) - rank(b))
      .filter((provider) => !query || labelOf(provider).toLowerCase().includes(query) || found(provider));
    const rows = providers.length ? providers.map((provider) => {
      const connected = isActive(provider.id);
      const expanded = open === provider.id || found(provider);
      const state = connected ? t("connected") : savedKey(provider.id) ? t("has key") : "";
      const head = h("button", { class: `provider-row${connected ? " connected" : ""}`, type: "button", role: "treeitem", "data-provider": provider.id, aria: { expanded: String(Boolean(expanded)) }, onclick: () => toggle(provider.id, head) },
        providerMark(provider.id, provider.label, 16), h("span", { class: "provider-name" }, labelOf(provider)),
        state ? h("span", { class: "provider-state" }, state) : null,
        h("span", { class: `chev${expanded ? " up" : ""}` }, icon("chevron-down", 14)));
      return h("div", { class: `provider${expanded ? " open" : ""}` },
        head,
        h("div", { class: "provider-children", role: "group" }, expanded ? childrenOf(provider, query) : null));
    }) : null;
    fill(list, rows ?? h("p", { class: "model-note" }, t("nothing found")));
  }
  search.addEventListener("input", paint);
  paint();
  close = openSheet({ title: t("own model"), variant: "models", build: () => card }).close;
  return close;
}
