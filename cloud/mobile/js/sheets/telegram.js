// The person's own chat with Kvist in Telegram: joined by a link that opens the bot, left here or with /stop there.

import { api, post } from "../api.js";
import { fill, h } from "../dom.js";
import { t } from "../i18n.js";
import * as native from "../native.js";
import { openSheet, toast } from "../sheet.js";

export function telegramSheet() {
  const box = h("div", { class: "stack" });
  openSheet({
    title: "Telegram",
    build: (close) => {
      const failed = (error) => toast(error.localized ?? String(error), "error");
      const connect = async (button) => {
        button.disabled = true;
        try {
          const { url } = await post("/api/telegram/link");
          // A plain link, not a window opened after a wait: a phone's browser blocks those.
          fill(box, h("a", { class: "btn primary wide", href: url, target: "_blank", rel: "noopener", onclick: (event) => {
            if (native.inApp()) {
              event.preventDefault();
              native.open(url);
            }
            close();
          } }, t("telegram open")));
        } catch (error) {
          button.disabled = false;
          failed(error);
        }
      };
      const leave = async (button) => {
        button.disabled = true;
        try {
          await api("/api/telegram", { method: "DELETE" });
          draw({ available: true, connected: false });
        } catch (error) {
          button.disabled = false;
          failed(error);
        }
      };
      const draw = ({ available, connected }) => fill(box,
        !available ? h("p", { class: "dim" }, t("telegram off"))
          : connected ? [h("p", { class: "dim" }, t("telegram joined")),
            h("button", { class: "btn wide", type: "button", onclick: (event) => leave(event.currentTarget) }, t("disconnect"))]
            : h("button", { class: "btn primary wide", type: "button", onclick: (event) => connect(event.currentTarget) }, t("connect")));
      api("/api/telegram").then(draw).catch((error) => {
        close();
        failed(error);
      });
      return [h("p", { class: "lead" }, t("telegram lead")), box];
    },
  });
}
