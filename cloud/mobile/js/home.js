// The start of a new session: one plain question, then (while the person has no task yet) a row of occupations and
// three first tasks as plain lines. A line puts its words in the box; it never sends them. The project, the model and
// the effort are not here: they come into view only when the person has a reason to look for them (shell.js).

import { h, icon } from "./dom.js";
import { lang, t } from "./i18n.js";
import { visibleStarters } from "./rules.js";
import { greeted, holidayLine, holidayLines } from "./season.js";
import { AFTER_UPLOAD, STARTERS } from "./starters.js";

const ROLE_KEY = "kvist.role";
const DEFAULT_ROLE = "business";
const LINES = [...STARTERS.flatMap((group) => group.lines), ...Object.values(AFTER_UPLOAD), ...holidayLines].flatMap((line) => [line.ru, line.en]);

/** What the person typed themselves: the box without the starter line at its end. */
export function ownWords(value) {
  const line = LINES.find((text) => value === text || value.endsWith(`\n\n${text}`));
  return line ? value.slice(0, value.length - line.length).trimEnd() : value;
}

export const chosenRole = () => {
  const stored = localStorage.getItem(ROLE_KEY);
  return STARTERS.some((s) => s.id === stored) ? stored : DEFAULT_ROLE;
};

/**
 * `starters` false (the person has done tasks before) leaves only the question. `onPick(line, roleId, index)` is called
 * with the line the person tapped; the occupation chosen is remembered in this browser.
 */
export function homeView({ starters = false, files = false, vision = false, onPick = () => {} } = {}) {
  const title = h("h1", {}, greeted(t("home title"), lang.current));
  if (!starters) return h("section", { class: "home" }, title);
  let role = chosenRole();
  const roles = h("div", { class: "roles", role: "group", "aria-label": t("role") });
  const lines = h("div", { class: "starters" });
  const paint = () => {
    roles.replaceChildren(...STARTERS.map((group) => h("button", { class: "role", type: "button",
      "aria-pressed": String(group.id === role), onclick: () => {
        if (group.id === role) return;
        role = group.id;
        localStorage.setItem(ROLE_KEY, role);
        paint();
      } }, group.label[lang.current] ?? group.label.en)));
    const group = STARTERS.find((s) => s.id === role);
    if (files) {
      // A document is attached: the line about it replaces the three.
      lines.replaceChildren(h("div", { class: "starters-label" }, t("with file")),
        h("button", { class: "starter", type: "button", onclick: () => onPick({ ...AFTER_UPLOAD[role], photo: false }, role, "file") },
          h("span", {}, AFTER_UPLOAD[role][lang.current] ?? AFTER_UPLOAD[role].en), icon("chevron-right", 16)));
      return;
    }
    const holiday = holidayLine(role);
    // Shown first, counted as the fifth: the fourth is the line about a file (funnel.js).
    const all = [...(holiday ? [{ ...holiday, index: 4 }] : []), ...group.lines.map((line, index) => ({ ...line, index }))];
    lines.replaceChildren(h("div", { class: "starters-label" }, t("try this")),
      ...visibleStarters(all, { vision }).map((line) => h("button", { class: "starter", type: "button", onclick: () => onPick(line, role, line.index) },
        h("span", {}, line[lang.current] ?? line.en), icon("chevron-right", 16))));
  };
  paint();
  return h("section", { class: "home" }, title, roles, lines);
}
