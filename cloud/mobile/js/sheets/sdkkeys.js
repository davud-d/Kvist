// Keys for the person's own programs (kvk_…): made here, shown once, revoked here. The server keeps only a hash of a key, so
// the whole key exists on screen exactly once, right after it is made, with a button that copies it.

import { api, post } from "../api.js";
import { fill, h, icon } from "../dom.js";
import { t } from "../i18n.js";
import * as native from "../native.js";
import { openSheet, toast } from "../sheet.js";

const dayOf = (iso) => (iso ? new Date(iso).toLocaleDateString(document.documentElement.lang, { day: "numeric", month: "short" }) : "");

/** Why it did not work, in the page's language: the server's words for these two are English only. */
function problem(error) {
  if (error.code === "sdk_not_on_plan") return t("sdk paid only");
  if (error.code === "too_many_keys") return t("sdk too many");
  return error.localized;
}

/** A value to copy: its words, and a button that puts it on the clipboard. */
function copyRow(label, value) {
  return h("div", { class: "row static" },
    h("span", { class: "row-main" }, h("small", { class: "dim" }, label), h("code", { class: "wrap" }, value)),
    h("button", { class: "icon-btn", type: "button", aria: { label: `${t("copy")} ${label}` }, onclick: async () => {
      await native.copy(value);
      toast(t("copied"));
    } }, icon("copy", 20)));
}

export function sdkKeysSheet() {
  openSheet({
    title: t("sdk keys"),
    variant: "tall",
    build: (close, body) => {
      const list = h("div", { class: "group" });
      const fresh = h("div", { class: "stack" });
      const name = h("input", { class: "field", maxlength: "60", placeholder: t("sdk key name"), enterkeyhint: "done" });
      const make = h("button", { class: "btn primary", type: "button" }, t("sdk key make"));
      const intro = h("p", { class: "dim" }, t("sdk keys intro"));
      let info = null;

      const paint = () => {
        const keys = info.keys.filter((key) => !key.revoked);
        fill(list, keys.map((key) => h("div", { class: "row static" },
          h("span", { class: "row-main" }, h("span", {}, key.name),
            h("small", { class: "dim whole" }, `${key.prefix}… · ${key.last_used_at ? t("sdk used", { date: dayOf(key.last_used_at) }) : t("sdk unused")}${key.frozen ? ` · ${t("sdk frozen")}` : ""}`)),
          h("button", { class: "btn small", type: "button", onclick: async ({ currentTarget: button }) => {
            button.disabled = true;
            try {
              await api(`/api/sdk-keys/${key.id}`, { method: "DELETE" });
              await load();
            } catch (error) {
              toast(problem(error), "error");
              button.disabled = false;
            }
          } }, t("sdk revoke")))));
        list.hidden = keys.length === 0;
        make.disabled = !info.plan_allows_sdk || keys.length >= info.max_active_keys;
        name.disabled = make.disabled;
        intro.textContent = info.plan_allows_sdk ? t("sdk keys intro") : t("sdk paid only");
      };

      async function load() {
        info = await api("/api/sdk-keys");
        paint();
      }

      make.addEventListener("click", async () => {
        const label = name.value.trim();
        if (!label) {
          name.focus();
          return;
        }
        make.disabled = true;
        try {
          const made = await post("/api/sdk-keys", { name: label });
          name.value = "";
          fill(fresh,
            h("p", { class: "lead" }, t("sdk key once")),
            h("div", { class: "group" }, copyRow(made.name, made.key)));
          await load();
        } catch (error) {
          toast(problem(error), "error");
          make.disabled = false;
        }
      });

      load().then(() => body.append(h("div", { class: "group" }, copyRow("OpenAI", info.base_urls.openai), copyRow("Anthropic", info.base_urls.anthropic))))
        .catch((error) => toast(problem(error), "error"));
      return [intro, fresh, list, h("div", { class: "field-group" }, name), make];
    },
  });
}
