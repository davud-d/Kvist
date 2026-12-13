// The provider and model, picked in a menu that stands above the model chip, as in the web workspace: a search, the providers
// with their marks (the connected one first, open), and under it the models its saved key can use, or a field to type one. A
// provider without a key sends the person to connect one. Nothing slides in from the edge: it grows out of the chip.

import { account, refresh } from "./account.js";
import { api } from "./api.js";
import { fill, h, icon } from "./dom.js";
import { t } from "./i18n.js";
import { providerMark } from "./mark.js";
import { openPopover } from "./popover.js";
import { toast } from "./sheet.js";
import { keySheet } from "./sheets/key.js";
import { modelName } from "./web/models.js";

const labelOf = (provider) => (provider.id === "other" ? t("other") : provider.label);
const matches = (id, query) => !query || id.toLowerCase().includes(query) || modelName(id).toLowerCase().includes(query);

/** What the chip says: the model the person picked, else the provider, else an invitation to connect one. */
export function pickedLabel() {
  const key = account.key;
  if (!key?.set) return t("connect model");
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

export function openModelMenu(anchor) {
  const search = h("input", { class: "model-search", type: "search", placeholder: t("search models"), spellcheck: "false", autocapitalize: "off", "aria-label": t("search models") });
  const list = h("div", { class: "model-tree", role: "tree" });
  const card = h("div", { class: "model-menu" }, h("div", { class: "model-search-row" }, icon("search", 16), search), list);
  let open = account.key?.set ? account.key.provider : "";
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
    fill(list, providers.length ? providers.map((provider) => {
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
    }) : h("p", { class: "model-note" }, t("nothing found")));
  }
  search.addEventListener("input", paint);
  paint();
  close = openPopover(anchor, [], { content: card, wide: true });
  return close;
}
