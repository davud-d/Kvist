// The wide account layout links to the same screens and settings as the compact header.
import { h } from "./dom.js";
import { t } from "./i18n.js";

const paths = {
  back: "M20 12H4m7-7-7 7 7 7",
  search: "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0Zm-2 5 6 6",
  user: "M16 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0ZM4 21a8 7 0 0 1 16 0",
  usage: "M4 19a10 10 0 1 1 16 0M12 14l5-6M14 15a2 2 0 1 1-4 0 2 2 0 1 1 4 0Z",
  plan: "M4 5h16q2 0 2 2v10q0 2-2 2H4q-2 0-2-2V7q0-2 2-2ZM2 10h20M6 15h3",
  key: "M14 12a6 6 0 1 0-2-2L3 19v2h4v-3h3v-2ZM17 7h.1",
  links: "M10 13a5 5 0 0 1 0-7l2-2a5 5 0 0 1 7 7l-1 1m-8 1 4-4m0 2a5 5 0 0 1 0 7l-2 2a5 5 0 0 1-7-7l1-1",
  language: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0ZM2 12h20M12 2c-6 5-6 15 0 20 6-5 6-15 0-20Z",
  settings: "M3 7h4m4 0h10M3 17h10m4 0h4M11 7a2 2 0 1 1-4 0 2 2 0 1 1 4 0Zm6 10a2 2 0 1 1-4 0 2 2 0 1 1 4 0Z",
  machine: "M2 4h20v12H2ZM8 20h8m-4-4v4",
  admin: "M12 2 3 6v5q0 7 9 11 9-4 9-11V6Z",
};

function glyph(name) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(ns, "path");
  path.setAttribute("d", paths[name]);
  svg.append(path);
  return svg;
}

export function accountNav(me) {
  const route = location.pathname.replace(/\/$/, "");
  const current = route === "/settings" && location.hash !== "#gmail" ? route + location.hash : route;
  const link = (name, href, label) => h("a", { href, "data-link": "",
    "aria-current": current === href ? "page" : null }, glyph(name), label);
  const group = (title, ...children) => h("div.nav-group", {}, h("p", {}, title), children);
  const groups = [
    group(t("accountNav.profile"),
      link("user", "/settings#account", me.name || me.login || t("settings.accountTitle"))),
    group(t("settings.accountTitle"),
      link("usage", "/dashboard", t("nav.dashboard")),
      link("plan", "/settings#plan", t("settings.planTitle")),
      link("links", "/connections", t("accountNav.connections"))),
    group("Kvist Cloud",
      link("settings", "/settings", t("nav.settings")),
      link("key", "/settings#model", t("settings.keyTitle")),
      link("machine", "/settings#machine", t("settings.machineTitle")),
      link("language", "/settings#language", t("settings.langTitle")),
      me.is_admin ? link("admin", "/admin", t("nav.admin")) : null),
  ];
  const empty = h("p.small", { hidden: true }, t("accountNav.empty"));
  const input = h("input", { type: "search", placeholder: t("accountNav.search"), "aria-label": t("accountNav.search") });
  input.oninput = () => {
    const query = input.value.trim().toLowerCase();
    for (const section of groups) {
      for (const item of section.querySelectorAll("a")) item.hidden = !item.textContent.toLowerCase().includes(query);
      section.hidden = !section.querySelector("a:not([hidden])");
    }
    empty.hidden = groups.some((section) => !section.hidden);
  };
  return h("nav.account-nav", { "aria-label": t("nav.settings") },
    h("a.back", { href: "/workspace/" }, glyph("back"), t("accountNav.back")),
    h("label.nav-search", {}, glyph("search"), input), groups, empty);
}
