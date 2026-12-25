// "Food and shopping": where Kvist may order for the person, and taking that back. The sign-in opens in a session, over the
// conversation (js/beside.js).

import { api, post } from "../api.js";
import { expectWindow } from "../beside.js";
import { fill, h } from "../dom.js";
import { lang, t } from "../i18n.js";
import { openSheet, toast } from "../sheet.js";

const NAMES = { eda: () => t("yandex eda"), wb: () => "Wildberries" };

export function servicesSheet({ go, leave }) {
  const list = h("div", { class: "group services" }, h("div", { class: "row static dim" }, t("loading")));
  openSheet({
    title: t("food and shopping"),
    build: (close) => {
      const connect = async (service, button) => {
        button.disabled = true;
        try {
          const task = await post(`/api/services/${service}/connect`, { language: lang.current });
          close();
          leave();
          expectWindow(service);
          go(`/m/s/${task.public_id}`);
        } catch (error) {
          button.disabled = false;
          toast(error.localized, "error");
        }
      };
      const forget = async (service, button) => {
        button.disabled = true;
        button.textContent = t("disconnecting");
        try {
          draw(await api(`/api/services/${service}`, { method: "DELETE" }));
        } catch (error) {
          button.disabled = false;
          button.textContent = t("disconnect");
          toast(error.localized, "error");
        }
      };
      const row = ({ service, connected, country }) => {
        const place = country ? t(`country ${country}`) : "";
        return h("div", { class: "row static service" },
          h("span", { class: "row-main" }, NAMES[service](), h("small", { class: "whole" }, connected ? [t("service connected"), place].filter(Boolean).join(", ") : t(`about ${service}`))),
          h("button", { class: `btn small${connected ? "" : " primary"}`, type: "button",
            onclick: (event) => (connected ? forget : connect)(service, event.currentTarget) }, t(connected ? "disconnect" : "connect")));
      };
      const draw = (services) => fill(list, services.map(row),
        h("div", { class: "row static service" }, h("span", { class: "row-main" }, "Ozon", h("small", { class: "whole" }, t("about ozon")))));
      api("/api/services").then(draw).catch((error) => {
        close();
        toast(error.localized, "error");
      });
      return [h("p", { class: "lead" }, t("services lead")), list];
    },
  });
}
