// The provider and model the next task runs on, picked inside the home field. A provider is a parent row with its
// mark; opening it shows what is under it: the models its saved key can use (or a field to type one), or, for a
// provider without a key yet, the way to connect one. A search at the top looks through providers and models.
//
// A key is saved per provider (the cloud keeps them encrypted and never hands them back): every provider with one
// lists its models, and picking one switches to it. DeepSeek, OpenAI and Anthropic can leave the choice to Kvist.

import { account, api, refreshKey } from "../cloud.js";
import { fill, h, icon } from "../dom.js";
import { t } from "../i18n.js";
import { animate } from "../motion.js";
import { modelName } from "../models.js";
import { PROVIDER_MARKS } from "../provider-icons.js";
import { builtinModels } from "./builtin-models.js";
import { openKeyDialog } from "./settings-dialogs.js";
import { toast } from "./toast.js";

// Brand colours for the marks. A brand that is black or white itself is left out: it follows the theme's text colour.
const MARK_COLORS = {
  anthropic: "#e07a4f", deepseek: "#4d6bfe", qwen: "#8f6bff", moonshot: "#3b82f6", kimi: "#3b82f6",
  xiaomi: "#ff6900", "xiaomi-tokenplan": "#ff6900", minimax: "#ff4f5e", qianfan: "#2d5bff", modelscope: "#8b5cf6",
  mistral: "#ff8205", perplexity: "#22b8cf", databricks: "#ff5f46", gemini: "#4c8bf5", doubao: "#2dd4ff",
  scaleway: "#b57aff",
};

// A letter tile has no brand colour, so it gets a stable hue from the provider id.
function letterHue(text) {
  let value = 0;
  for (const char of String(text)) value = (value * 31 + char.codePointAt(0)) % 360;
  return value;
}

/** A provider's mark: its logo when there is one, else its first letter, on the same neutral tile. */
export function providerMark(id, label = "") {
  const tile = h("span", { class: "provider-mark", "aria-hidden": "true" });
  const path = PROVIDER_MARKS[id];
  if (path) tile.innerHTML = `<svg viewBox="0 0 24 24" width="14" height="14" fill="currentColor"><path d="${path}"/></svg>`;
  // The person's own endpoint has no brand: it is an address on the web.
  else if (id === "other") tile.append(icon("globe", 14));
  else {
    tile.textContent = (label || id).replace(/^[^A-Za-zА-Яа-я0-9]+/, "").slice(0, 1).toUpperCase();
    tile.style.color = `hsl(${letterHue(id || label)} 70% 62%)`;
  }
  if (MARK_COLORS[id]) tile.style.color = MARK_COLORS[id];
  return tile;
}

// The search finds a model by its id or by the name the page shows for it.
const matches = (id, query) => !query || id.toLowerCase().includes(query) || modelName(id).toLowerCase().includes(query);

const labelOf = (provider) => (provider.id === "other" ? t("other") : provider.label);

/** What the field's button says: the model when the person picked one, else the provider. */
export function pickedLabel() {
  const key = account.key;
  if (!key?.set) return t("connect model");
  if (key.builtin) return key.label;
  return key.model ? modelName(key.model) : key.label || key.provider;
}

const savedKey = (id) => account.key?.saved?.find((entry) => entry.provider === id);
const isActive = (id) => Boolean(account.key?.set) && !account.key.builtin && account.key.provider === id;

// Each saved key's models, asked once per page (and again after that key changes). null while on the way.
const catalogs = new Map();
const stampOf = (entry) => `${entry.provider}:${entry.last4}:${entry.base_url}`;

function modelsOf(entry, redraw) {
  const stamp = stampOf(entry);
  if (!catalogs.has(stamp)) {
    catalogs.set(stamp, null);
    api(`/api/model-catalog/saved?provider=${encodeURIComponent(entry.provider)}`)
      .then((reply) => reply.models ?? [], (error) => {
        toast(error.localized ?? String(error), "error");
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
  // A refused model is said in words (a check code, or the server's own message) and nothing changes.
  const reply = await api("/api/model", { method: "PUT", body: { provider, model: name } }).catch((error) => ({ ok: false, text: error.localized }));
  if (!reply.ok) {
    toast(reply.text ?? t(reply.code), "error");
    return undefined;
  }
  await refreshKey();
  toast(`${t("model chosen")}: ${name ? modelName(name) : pickedLabel()}`);
  return close();
}

export function openModelMenu(host, close) {
  const search = h("input", { class: "model-search", type: "search", placeholder: t("search models"), spellcheck: "false", "aria-label": t("search models") });
  const list = h("div", { class: "model-tree", role: "tree" });
  const own = account.models.length ? h("p", { class: "model-note" }, t("own connection")) : null;
  const menu = h("div", { class: "menu model-menu", role: "dialog", "aria-label": t("model") }, h("div", { class: "model-search-row" }, icon("search", 16), search), builtinModels(close), own, list);
  let open = isActive(account.key?.provider) ? account.key.provider : "";
  // The provider the person just opened: its children unroll from under it once.
  let unroll = "";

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
      const manual = h("input", { class: "field model-manual", type: "text", placeholder: t("type model"), spellcheck: "false", value: query && !models.includes(query) ? query : "" });
      manual.addEventListener("keydown", (event) => event.key === "Enter" && manual.value.trim() && switchModel(provider.id, manual.value, close));
      // Where Kvist can choose by itself, that choice is the first row.
      const auto = provider.needs_model || query ? null : h("button", { class: `model-row${current === "" ? " on" : ""}`, type: "button", role: "treeitem", title: t("kvist picks models"), onclick: () => switchModel(provider.id, "", close) }, h("span", { class: "model-names" }, h("span", {}, t("auto model"))), current === "" ? icon("check", 16) : null);
      return [
        auto,
        listed ? null : h("p", { class: "model-note" }, t("loading")),
        ...models.map((id) => h("button", { class: `model-row${id === current ? " on" : ""}`, type: "button", role: "treeitem", onclick: () => switchModel(provider.id, id, close) }, h("span", { class: "model-names" }, h("span", {}, modelName(id)), h("span", { class: "model-id" }, id)), id === current ? icon("check", 16) : null)),
        listed && !known.length && !query ? h("p", { class: "model-note" }, t("no model list")) : null,
        manual,
      ];
    }
    return [
      h("p", { class: "model-note" }, t("needs key").replace("{name}", labelOf(provider))),
      h("button", { class: "btn", type: "button", onclick: () => { close(); openKeyDialog(provider.id); } }, t("connect key")),
    ];
  };

  // Opening one provider folds another; without this the list stays scrolled where it was and lands far below.
  function toggle(id, head) {
    const before = head.getBoundingClientRect().top;
    open = open === id ? "" : id;
    unroll = open;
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
    const providers = [...account.providers].sort((a, b) => rank(a) - rank(b))
      .filter((provider) => !query || labelOf(provider).toLowerCase().includes(query) || found(provider));
    fill(list, providers.length ? providers.map((provider) => {
      const connected = isActive(provider.id);
      const expanded = open === provider.id || found(provider);
      const state = connected ? t("connected") : savedKey(provider.id) ? t("has key") : "";
      const head = h("button", { class: `provider-row${connected ? " connected" : ""}`, type: "button", role: "treeitem", "data-provider": provider.id, "aria-expanded": String(Boolean(expanded)), onclick: () => toggle(provider.id, head) },
        providerMark(provider.id, provider.label),
        h("span", { class: "provider-name" }, labelOf(provider)),
        state ? h("span", { class: "provider-state" }, state) : null,
        icon("chev", 14));
      const children = h("div", { class: "provider-children", role: "group" }, expanded ? childrenOf(provider, query) : null);
      if (expanded && unroll === provider.id) {
        unroll = "";
        animate(children, [{ clipPath: "inset(0 0 100% 0)", opacity: 0, transform: "translateY(-4px)" }, { clipPath: "inset(0 0 0 0)", opacity: 1, transform: "none" }], { curve: "drawer", ms: 240 });
      }
      return h("div", { class: `provider${expanded ? " open" : ""}` }, head, children);
    }) : h("p", { class: "model-note" }, t("nothing found")));
  }

  search.addEventListener("input", paint);
  menu.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      event.stopPropagation();
      close();
    }
  });
  host.append(menu);
  paint();
  queueMicrotask(() => search.focus());
  return menu;
}
