// The wide account layout links to the same screens and settings as the compact header.
import { h } from "./dom.js";
import { t } from "./i18n.js";

const paths = {
  back: "M20 12H4m7-7-7 7 7 7",
  search: "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0Zm-2 5 6 6",
  user: "M16 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0ZM4 21a8 7 0 0 1 16 0",
  usage: "M4 19a10 10 0 1 1 16 0M12 14l5-6M14 15a2 2 0 1 1-4 0 2 2 0 1 1 4 0Z",
  links: "M10 13a5 5 0 0 1 0-7l2-2a5 5 0 0 1 7 7l-1 1m-8 1 4-4m0 2a5 5 0 0 1 0 7l-2 2a5 5 0 0 1-7-7l1-1",
  settings: "M3 7h4m4 0h10M3 17h10m4 0h4M11 7a2 2 0 1 1-4 0 2 2 0 1 1 4 0Zm6 10a2 2 0 1 1-4 0 2 2 0 1 1 4 0Z",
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

/** The task the person came to the settings from (workspace/js/views/rail.js leaves its address), else the start. */
function workPlace() {
  const from = sessionStorage.getItem("kvist.back") ?? "";
  return from.startsWith("/workspace/") ? from : "/workspace/";
}

export function accountNav(me) {
  const route = location.pathname.replace(/\/$/, "");
  const link = (name, href, label) => h("a", { href, "data-link": "",
    "aria-current": route === href ? "page" : null }, glyph(name), label);
  const group = (title, ...children) => h("div.nav-group", {}, h("p", {}, title), children);
  const pages = group("Kvist Cloud",
    link("usage", "/dashboard", t("nav.dashboard")),
    link("settings", "/settings", t("nav.settings")),
    link("links", "/connections", t("accountNav.connections")),
    me.is_admin ? link("admin", "/admin", t("nav.admin")) : null);
  const empty = h("p.small", { hidden: true }, t("accountNav.empty"));
  const input = h("input", { type: "search", placeholder: t("accountNav.search"), "aria-label": t("accountNav.search") });
  input.oninput = () => {
    const query = input.value.trim().toLowerCase();
    for (const item of pages.querySelectorAll("a")) item.hidden = !item.textContent.toLowerCase().includes(query);
    pages.hidden = !pages.querySelector("a:not([hidden])");
    empty.hidden = !pages.hidden;
  };
  return h("nav.account-nav", { "aria-label": t("nav.settings") },
    h("a.back", { href: workPlace() }, glyph("back"), t("accountNav.back")),
    h("label.nav-search", {}, glyph("search"), input),
    me.name || me.login ? group(t("accountNav.profile"), h("div.identity", {}, glyph("user"), me.name || me.login)) : null,
    pages, empty);
}
