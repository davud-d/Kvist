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
  // The keys just made ({name, key}): each is shown until the window is closed by its button, and never again.
  let fresh = [];
  const modal = openModal({ title: t("sdk title"), holds: () => fresh.length > 0, content: [body, h("div", { class: "dialog-buttons" }, h("button", { class: "btn", type: "button", onclick: () => modal.close() }, t("close")))] });
  let data = null;
  let sure = 0;
  let busy = false;
  const name = h("input", { class: "field", type: "text", maxlength: 60, spellcheck: "false", placeholder: t("sdk name"), "aria-label": t("sdk name") });

  async function load() {
    try {
      [data] = await Promise.all([api("/api/sdk-keys"), refreshModels()]);
    } catch (error) {
      // A list that did not refresh must not take away a new key, which is shown only this once.
      if (data) toast(said(error), "error");
      else fill(body, h("p", { role: "alert" }, said(error)), h("button", { class: "btn", type: "button", onclick: load }, t("retry machine")));
    }
    if (data) paint();
  }

  /** One change at a time: a second press while the first is on its way would make a second key and hide the first. */
  async function change(run) {
    if (busy) return;
    busy = true;
    paint();
    try {
      await run();
    } catch (error) {
      toast(said(error), "error");
    }
    busy = false;
    await load();
  }

  function create() {
    const label = name.value.trim();
    if (!label) return name.focus();
    return change(async () => {
      const made = await api("/api/sdk-keys", { method: "POST", body: { name: label } });
      fresh = [made, ...fresh];
      name.value = "";
      data.keys = [made, ...data.keys];
    });
  }

  function revoke(key) {
    // Pressed twice: the first press asks, the second does it (a browser's confirm box is not used).
    if (sure !== key.id) {
      sure = key.id;
      paint();
      return undefined;
    }
    return change(async () => {
      await api(`/api/sdk-keys/${key.id}`, { method: "DELETE" });
      sure = 0;
    });
  }

  const copy = (text) => navigator.clipboard.writeText(text).then(() => toast(t("copied")), () => toast(t("copy failed"), "error"));

  function row(key) {
    const state = key.revoked ? t("sdk revoked") : key.frozen ? t("sdk frozen") : key.last_used_at ? `${t("sdk used")} ${day(key.last_used_at)}` : t("sdk unused");
    return h("div", { class: `setting${key.revoked ? " locked" : ""}` },
      h("span", { class: "row-label" }, h("b", {}, key.name), " ", h("span", { class: "dim" }, `${key.prefix}… · ${state}`)),
      key.revoked ? null : h("button", { class: "btn", type: "button", disabled: busy, onclick: () => revoke(key) }, sure === key.id ? t("sdk revoke sure") : t("sdk revoke")));
  }

  function paint() {
    const open = account.models.filter((model) => model.sdk_open).map((model) => model.label);
    const active = data.keys.filter((key) => !key.revoked).length;
    fill(body,
      h("p", {}, t("sdk about")),
      open.length ? h("p", { class: "dim" }, `${t("sdk models")}: ${open.join(", ")}.`) : null,
      data.plan_allows_sdk ? null : h("p", {}, t("sdk paid only")),
      fresh.length ? h("p", {}, t("sdk once")) : null,
      ...fresh.map((made) => h("div", { class: "field-stack" },
        h("span", { class: "dim" }, made.name),
        h("input", { class: "field", type: "text", readonly: true, value: made.key, "aria-label": made.name, onfocus: (event) => event.target.select() }),
        h("button", { class: "btn primary", type: "button", onclick: () => copy(made.key) }, icon("copy", 16), h("span", {}, t("copy"))))),
      data.plan_allows_sdk ? h("div", { class: "field-stack" }, name,
        h("button", { class: "btn", type: "button", disabled: busy || active >= data.max_active_keys, onclick: create }, t(busy ? "loading" : "sdk create")),
        active >= data.max_active_keys ? h("p", { class: "dim" }, t("sdk too many").replace("{n}", data.max_active_keys)) : null) : null,
      ...data.keys.map(row),
      h("p", { class: "dim" }, t("sdk addresses")),
      ...Object.entries(data.base_urls).map(([vendor, url]) => h("button", { class: "btn flat", type: "button", title: t("copy"), onclick: () => copy(url) }, h("span", {}, `${vendor}: ${url}`))));
  }

  name.addEventListener("keydown", (event) => event.key === "Enter" && create());
  load();
  return modal;
}
