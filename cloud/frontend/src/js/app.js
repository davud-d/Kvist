// The app shell: header, router, footer. Each screen is a function (root, ctx) → cleanup.
import { accountNav } from "./account-nav.js";
import { api, signOut } from "./api.js";
import { letItSnow } from "../../../mobile/js/season.js";
import { readBoot } from "./boot.js";
import { append, h, replace } from "./dom.js";
import { nextPath } from "./format.js";
import { detectLocale, locale, rememberLocale, setLocale, t } from "./i18n.js";
import { banScreen, bellButton } from "./notifications.js";
import { termsScreen } from "./screens/terms.js";
import { errorBox } from "./ui.js";
import { routes } from "./routes.js";

const state = { me: null, cleanup: null };

function match(path) {
  for (const route of routes) {
    const found = route.pattern.exec(path);
    if (found) return { route, params: found.slice(1) };
  }
  return null;
}

export function navigate(path, { replace: swap = false } = {}) {
  if (swap) history.replaceState(null, "", path);
  else history.pushState(null, "", path);
  if (matchMedia("(min-width: 900px)").matches) window.scrollTo(0, 0);
  render();
}

function header(active, funnel) {
  // Inside the funnel there is one way forward; the app's navigation would only be a way out.
  const items = state.me && !funnel
    ? [["/workspace/", "nav.pixel"], ["/dashboard", "nav.dashboard"], ["/settings", "nav.settings"],
       ...(state.me.is_admin ? [["/admin", "nav.admin"]] : [])]
    : [];
  return h("header.top", {},
    h("div.wrap.top-row", {},
      // The way home is the workspace, its own page: a full load.
      h("a.mark", { href: state.me ? "/workspace/" : "/" },
        h("span.dot", { "aria-hidden": "true" }), t("common.brand"), h("span.sub", { text: t("common.cloud") })),
      items.length && !state.me.ban ? accountNav(state.me) : null,
      h("nav.nav", { "aria-label": "main" },
        // Workspace is its own page, not a screen of this app: a plain link, a full load.
        items.map(([href, key]) => h("a", { href, "data-link": href.startsWith("/workspace") ? null : "", "aria-current": active === href ? "page" : null,
          text: t(key) })),
        state.me && !state.me.ban && !funnel ? bellButton() : null,
        h("button.chip", { type: "button", lang: locale() === "ru" ? "en" : "ru", "aria-label": t("common.otherLangName"),
          onclick: switchLanguage, text: t("common.otherLang") }))));
}

function footer() {
  return h("footer.foot", {},
    h("div.wrap.row", {},
      h("a", { href: "/terms", text: t("common.terms") }),
      h("a", { href: "/privacy", text: t("common.privacy") }),
      h("a", { href: "mailto:support@kvist.site", text: "support@kvist.site" }),
      h("a", { href: "https://t.me/brmalov", text: "@brmalov" }),
      h("a", { href: "https://kvist.site", text: t("common.site") }),
      h("a", { href: "https://github.com/davud-d/Kvist/tree/main/cloud", text: t("common.source") })));
}

async function switchLanguage() {
  const next = locale() === "ru" ? "en" : "ru";
  setLocale(next);
  rememberLocale(next);
  if (state.me) {
    api("/api/me", { method: "PATCH", body: { locale: next } }).catch(() => {});
  }
  render();
}

async function render() {
  if (state.cleanup) state.cleanup();
  state.cleanup = null;
  const path = location.pathname;
  const found = match(path);
  const app = document.getElementById("app");
  const main = h("main.wrap", { id: "main", tabindex: "-1" });
  // Before the terms are accepted there is one way forward, as in the funnel: no navigation, no bell.
  const needTerms = Boolean(state.me && !state.me.terms_accepted);
  replace(app, header(found ? found.route.nav : null, needTerms || (found ? found.route.funnel : false)), main, footer());
  if (state.me && state.me.ban) {
    // A blocked account sees why and nothing else: every call would answer "banned" anyway.
    banScreen(main, state.me.ban, signOut);
    return;
  }
  if (needTerms) {
    // A new account has nothing but the two boxes until they are ticked; the server refuses everything else too.
    termsScreen(main, async (answer) => {
      await refreshMe();
      // The trial has started and the machine is being made: straight to the first task, a page of its own. Accepted
      // in another tab, or the first answer lost on a bad network: the plan is there all the same.
      const started = answer?.trial_started || (await api("/api/billing/subscription")).status !== "none";
      if (started) { location.replace(nextPath(location.search)); return; }
      navigate("/start" + location.search, { replace: true });
    });
    return;
  }
  if (!found) {
    append(main, [errorBox({ code: "not_found" })]);
    return;
  }
  document.title = `${t(found.route.title)} · Kvist Cloud`;
  // The way in has the New Year's snow; the pages people come back to read do not.
  if (found.route.funnel) letItSnow(document.body);
  else document.querySelector("body > .snow")?.remove();
  try {
    state.cleanup = (await found.route.screen(main, { me: state.me, params: found.params, navigate, refreshMe })) || null;
  } catch (error) {
    replace(main, errorBox(error, render));
  }
}

async function refreshMe() {
  try {
    state.me = await api("/api/me");
  } catch {
    state.me = null;
  }
  return state.me;
}

async function boot() {
  setLocale(detectLocale());
  document.addEventListener("click", (event) => {
    const link = event.target.closest("a[data-link]");
    if (!link || event.metaKey || event.ctrlKey || event.shiftKey || link.origin !== location.origin) return;
    event.preventDefault();
    navigate(link.pathname + link.search + link.hash);
  });
  window.addEventListener("popstate", render);
  // The server puts the signed-in person into the page; one round trip less on a slow phone.
  const boot = readBoot();
  if (boot && boot.me) state.me = boot.me;
  else await refreshMe();
  if (state.me && state.me.locale && !/kc_lang=/.test(document.cookie)) setLocale(state.me.locale);
  await render();
}

boot();
