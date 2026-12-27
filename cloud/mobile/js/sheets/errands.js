// Errands: what Kvist does by itself on a schedule. They are made by asking in a chat; here one sees them, opens the
// reports, runs one now, pauses and deletes.

import { api, post } from "../api.js";
import { fill, h } from "../dom.js";
import { monthWords, repeatWords, stateWords } from "../errand-words.js";
import { workTime } from "../format.js";
import { lang, t } from "../i18n.js";
import { openSheet, toast } from "../sheet.js";

export function errandsSheet({ go, leave }) {
  const list = h("div", { class: "group" }, h("div", { class: "row static dim" }, t("loading")));
  openSheet({
    title: t("errands"),
    build: (close) => {
      const load = async () => draw(await api("/api/errands"));
      const failed = (error) => toast(error.localized ?? String(error), "error");
      const open = (errand) => errandSheet(errand, { reload: () => load().catch(failed), openChat: (session) => {
        close();
        leave();
        go(`/m/s/${session}`);
      } });
      const draw = (errands) => {
        list.hidden = !errands.length;
        fill(list, errands.map((errand) => h("button", { class: "row", type: "button", onclick: () => open(errand) },
          h("span", { class: "row-main" }, errand.title,
            h("small", { class: "whole" }, repeatWords(errand.repeat, lang.current)),
            h("small", { class: "whole" }, stateWords(errand, lang.current))))));
      };
      load().catch((error) => {
        close();
        failed(error);
      });
      return [h("p", { class: "lead" }, t("errands lead")), list];
    },
  });
}

function errandSheet(errand, { reload, openChat }) {
  openSheet({
    title: errand.title,
    build: (close) => {
      const act = (label, run, kind = "") => h("button", { class: `btn wide ${kind}`, type: "button", onclick: async (event) => {
        const button = event.currentTarget;
        button.disabled = true;
        try {
          await run();
          close();
          reload();
        } catch (error) {
          button.disabled = false;
          toast(error.localized ?? String(error), "error");
        }
      } }, label);
      const path = `/api/errands/${errand.id}`;
      return [
        h("p", { class: "lead" }, [`${repeatWords(errand.repeat, lang.current)}.`, stateWords(errand, lang.current),
          monthWords(errand, workTime, lang.current)].filter(Boolean).join(" ")),
        h("p", { class: "errand-words" }, errand.instruction),
        h("div", { class: "stack" },
          errand.session ? h("button", { class: "btn primary wide", type: "button", onclick: () => {
            close();
            openChat(errand.session);
          } }, t("errand reports")) : null,
          errand.active ? null : act(t("errand now"), () => post(`${path}/run`)),
          errand.paused || errand.next_run ? act(t(errand.paused ? "errand resume" : "errand pause"),
            () => api(path, { method: "PATCH", body: { paused: !errand.paused } })) : null,
          act(t("errand delete"), () => api(path, { method: "DELETE" }), "danger")),
      ];
    },
  });
}
