// "Advanced → Keys for your own programs": keys (kvk_…) that let the person's own tools use Kvist's models on their plan.
// A new key is shown once, right after it is made, with a button to copy it; the server keeps only a hash of it.

import { account, api, refreshModels } from "../cloud.js";
import { fill, h, icon } from "../dom.js";
import { lang, t } from "../i18n.js";
import { openModal } from "./modal.js";
import { toast } from "./toast.js";

const said = (error) => {
  const own = t(`error ${error.code}`);
  return own === `error ${error.code}` ? error.localized ?? String(error) : own;
};

const day = (iso) => (iso ? new Date(iso).toLocaleDateString(lang.current === "ru" ? "ru-RU" : "en-GB", { day: "numeric", month: "short" }) : "");

export function openSdkKeys() {
  const body = h("div", { class: "field-stack" });
  const modal = openModal({ title: t("sdk title"), content: [body, h("div", { class: "dialog-buttons" }, h("button", { class: "btn", type: "button", onclick: () => modal.close() }, t("close")))] });
  let data = null;
  // The key just made, shown until the window closes or another is made.
  let fresh = "";
  let sure = 0;
  const name = h("input", { class: "field", type: "text", maxlength: 60, spellcheck: "false", placeholder: t("sdk name") });

  async function load() {
    try {
      [data] = await Promise.all([api("/api/sdk-keys"), refreshModels()]);
    } catch (error) {
      body.textContent = said(error);
      return;
    }
    paint();
  }

  async function create() {
    const label = name.value.trim();
    if (!label) return name.focus();
    try {
      fresh = (await api("/api/sdk-keys", { method: "POST", body: { name: label } })).key;
    } catch (error) {
      toast(said(error), "error");
      return undefined;
    }
    name.value = "";
    await load();
    return undefined;
  }

  async function revoke(key) {
    // Pressed twice: the first press asks, the second does it (a browser's confirm box is not used).
    if (sure !== key.id) {
      sure = key.id;
      paint();
      return;
    }
    try {
      await api(`/api/sdk-keys/${key.id}`, { method: "DELETE" });
    } catch (error) {
      toast(said(error), "error");
      return;
    }
    sure = 0;
    await load();
  }

  const copy = (text) => navigator.clipboard.writeText(text).then(() => toast(t("copied")), () => toast(t("copy failed"), "error"));

  function row(key) {
    const state = key.revoked ? t("sdk revoked") : key.frozen ? t("sdk frozen") : key.last_used_at ? `${t("sdk used")} ${day(key.last_used_at)}` : t("sdk unused");
    return h("div", { class: `setting${key.revoked ? " locked" : ""}` },
      h("span", { class: "row-label" }, h("b", {}, key.name), " ", h("span", { class: "dim" }, `${key.prefix}… · ${state}`)),
      key.revoked ? null : h("button", { class: "btn", type: "button", onclick: () => revoke(key) }, sure === key.id ? t("sdk revoke sure") : t("sdk revoke")));
  }

  function paint() {
    const open = account.models.filter((model) => model.sdk_open).map((model) => model.label);
    const active = data.keys.filter((key) => !key.revoked).length;
    fill(body,
      h("p", {}, t("sdk about")),
      open.length ? h("p", { class: "dim" }, `${t("sdk models")}: ${open.join(", ")}.`) : null,
      data.plan_allows_sdk ? null : h("p", {}, t("sdk paid only")),
      fresh ? h("div", { class: "field-stack" },
        h("p", {}, t("sdk once")),
        h("input", { class: "field", type: "text", readonly: true, value: fresh, "aria-label": t("sdk title"), onfocus: (event) => event.target.select() }),
        h("button", { class: "btn primary", type: "button", onclick: () => copy(fresh) }, icon("copy", 16), h("span", {}, t("copy")))) : null,
      data.plan_allows_sdk ? h("div", { class: "field-stack" }, name,
        h("button", { class: "btn", type: "button", disabled: active >= data.max_active_keys, onclick: create }, t("sdk create")),
        active >= data.max_active_keys ? h("p", { class: "dim" }, t("sdk too many").replace("{n}", data.max_active_keys)) : null) : null,
      ...data.keys.map(row),
      h("p", { class: "dim" }, t("sdk addresses")),
      ...Object.entries(data.base_urls).map(([vendor, url]) => h("button", { class: "btn flat", type: "button", title: t("copy"), onclick: () => copy(url) }, h("span", {}, `${vendor}: ${url}`))));
  }

  name.addEventListener("keydown", (event) => event.key === "Enter" && create());
  load();
  return modal;
}
