// Start-up and addresses. /m/ is a new session, /m/s/<id> a session, /m/p/<id> a new session in a project.
// Before any of them: who is this (sign in), have they accepted the terms, and what does their account hold.

import { account, load } from "./account.js";
import { api, post } from "./api.js";
import { h, icon } from "./dom.js";
import { lang, t } from "./i18n.js";
import * as native from "./native.js";
import { closePopover } from "./popover.js";
import { closeTop, toast } from "./sheet.js";
import { endPayment, pathBeforePayment } from "./paying.js";
import { claimDrafts } from "/workspace/js/drafts.js";
import { grantTrial, settlePayment } from "./sheets/billing.js";
import { workSeconds, workTime } from "./format.js";
import { appleFirst } from "./rules.js";
import { letItSnow } from "./season.js";
import { startShell } from "./shell.js";
import { showSky, startStars } from "./stars.js";
import { watchViewport } from "./viewport.js";

const screen = document.getElementById("screen");
let shell = null;

/** The address a page address means: {kind: "session", id} | {kind: "project", id} | {kind: "new"}. */
export function parsePath(pathname) {
  const session = pathname.match(/^\/m\/s\/([A-Za-z0-9_-]{6,40})\/?$/);
  if (session) return { kind: "session", id: session[1] };
  const project = pathname.match(/^\/m\/p\/(\d+)\/?$/);
  if (project) return { kind: "project", id: project[1] };
  return { kind: "new", id: "" };
}

function go(path, replace = false) {
  if (location.pathname !== path) history[replace ? "replaceState" : "pushState"](null, "", path);
  route();
}

function route() {
  const where = parsePath(location.pathname);
  if (where.kind === "session") shell.showSession(where.id);
  else shell.showNew(where.kind === "project" ? where.id : "");
}

// -- screens before the app -------------------------------------------------------------------------------------

function centered(...children) {
  // These screens are read, so the sky is not behind them.
  showSky(false);
  screen.replaceChildren(h("div", { class: "gate" }, ...children));
}

// The Apple mark for its sign-in button (filled, unlike the page's stroked icons).
const APPLE_MARK = "M16.37 12.6c-.03-2.7 2.2-4 2.3-4.07-1.25-1.83-3.2-2.08-3.9-2.1-1.66-.17-3.24.97-4.08.97-.85 0-2.15-.95-3.53-.92-1.8.03-3.48 1.06-4.4 2.68-1.9 3.27-.48 8.1 1.35 10.76.9 1.3 1.96 2.75 3.36 2.7 1.35-.06 1.86-.87 3.49-.87 1.62 0 2.08.87 3.5.84 1.45-.02 2.37-1.32 3.25-2.63 1.03-1.5 1.45-2.97 1.47-3.05-.03-.01-2.82-1.08-2.85-4.3zM13.7 4.67c.74-.9 1.24-2.15 1.1-3.4-1.07.05-2.37.72-3.13 1.61-.68.79-1.28 2.06-1.12 3.28 1.19.09 2.41-.6 3.15-1.5z";

function appleMark() {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", "20");
  svg.setAttribute("height", "20");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", APPLE_MARK);
  path.setAttribute("fill", "currentColor");
  svg.append(path);
  return svg;
}

/** Apple's sheet in the iOS app, Apple's page in a browser; none in the Android app or when the server has it off. */
function appleWay(config) {
  if (native.platform() === "ios") return config?.apple_app ? "sheet" : "";
  return !native.inApp() && config?.apple_web ? "page" : "";
}

async function signInWithApple(way, button) {
  if (way === "page") return location.assign(`/auth/apple/login?next=${encodeURIComponent("/m/")}`);
  button.disabled = true;
  try {
    const { nonce } = await post("/api/auth/apple/nonce");
    const result = await native.appleSignIn(nonce);
    if (!result || result.cancelled) return undefined;
    if (result.error) throw Object.assign(new Error(result.error), { localized: t("apple failed") });
    await post("/api/auth/apple", { identity_token: result.identityToken, authorization_code: result.authorizationCode ?? "",
      nonce, name: result.name ?? "" });
    return boot();
  } catch (error) {
    toast(error.localized ?? t("apple failed"), "error");
    return undefined;
  } finally {
    button.disabled = false;
  }
}

// Google's mark for its sign-in button, in the four colours its branding guidelines ask for.
const GOOGLE_MARK = [
  ["#EA4335", "M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z"],
  ["#4285F4", "M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z"],
  ["#FBBC05", "M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z"],
  ["#34A853", "M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z"],
];

function googleMark() {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 48 48");
  svg.setAttribute("width", "20");
  svg.setAttribute("height", "20");
  svg.setAttribute("aria-hidden", "true");
  for (const [fill, d] of GOOGLE_MARK) {
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", d);
    path.setAttribute("fill", fill);
    svg.append(path);
  }
  return svg;
}

/** Where a provider's button leads. In the apps the system browser signs in (the providers' pages will not run in a web view)
 * and the app reloads this page signed in; anywhere else it is the ordinary redirect. */
function signInWay(provider) {
  const href = `/auth/${provider}/login?next=${encodeURIComponent("/m/")}`;
  return { href, onclick: async (event) => {
    event.preventDefault();
    if (native.inApp() && (await native.signIn(provider))) return;
    location.assign(href);
  } };
}

async function signIn() {
  let config;
  try {
    config = await api("/api/auth/config");
  } catch {
    // Without it the page would offer only GitHub, which the people this is for do not have.
    return problem("offline title", "offline body", signIn);
  }
  const way = appleWay(config);
  // Apple's rules for its button: the Apple mark and "Continue with Apple", as large as the other ways in.
  const apple = way ? h("button", { class: "btn apple wide", type: "button", onclick: (event) => signInWithApple(way, event.currentTarget) },
    appleMark(), t("continue apple")) : null;
  const google = config?.google ? h("a", { class: "btn google wide", ...signInWay("google") }, googleMark(), t("continue google")) : null;
  centered(
    h("img", { class: "mark", src: "/m/icon.svg", width: "56", height: "56", alt: "" }),
    h("div", { class: "wordmark big" }, "Kvist Cloud"),
    h("h1", {}, t("gate title")),
    h("p", { class: "lead" }, t("gate lead")),
    ...(appleFirst(native.platform(), navigator.userAgent) ? [apple, google] : [google, apple]),
    config?.google ? h("p", { class: "fine" }, t(Number.isFinite(config.trial_work_minutes) ? "google note n" : "google note",
      { n: config.trial_work_minutes })) : null,
    h("p", { class: "fine" }, t("gate fine")),
    // The people this is for rarely have a GitHub account, so it is a quiet link under the main way in.
    h("a", { class: config?.google ? "link github-link" : "btn wide primary", ...signInWay("github") }, config?.google ? null : icon("github", 20),
      t("continue github")));
  return undefined;
}

function terms(then) {
  const a = h("input", { type: "checkbox", id: "t1" });
  const b = h("input", { type: "checkbox", id: "t2" });
  const accept = h("button", { class: "btn primary wide", type: "button", disabled: true }, t("begin"));
  const sync = () => (accept.disabled = !(a.checked && b.checked));
  a.addEventListener("change", sync);
  b.addEventListener("change", sync);
  accept.addEventListener("click", async () => {
    accept.disabled = true;
    accept.textContent = t("one moment");
    try {
      const reply = await post("/api/me/terms", { terms: true, privacy: true });
      then(Boolean(reply?.trial_started));
    } catch (error) {
      toast(error.localized, "error");
      accept.textContent = t("begin");
      sync();
    }
  });
  const legal = (path, label) => h("a", { href: path, onclick: (event) => {
    event.preventDefault();
    native.open(`${location.origin}${path}`);
  } }, label);
  centered(
    h("div", { class: "wordmark big" }, "Kvist Cloud"),
    h("h1", {}, t("terms title")),
    h("label", { class: "check" }, a, h("span", {}, t("i accept"), " ", legal("/terms", t("terms")))),
    h("label", { class: "check" }, b, h("span", {}, t("i accept"), " ", legal("/privacy", t("privacy")))),
    accept);
}

function problem(titleKey, bodyKey, retry) {
  centered(
    h("h1", {}, t(titleKey)),
    h("p", { class: "lead" }, t(bodyKey)),
    h("button", { class: "btn primary wide", type: "button", onclick: () => {
      // The press is answered at once: the screen goes, and on a slow network says that it is loading.
      screen.replaceChildren();
      retry();
    } }, t("try again")));
}

// -- boot ---------------------------------------------------------------------------------------------------------------

const QUIET_LOAD_MS = 800;

/** Reads the account and shows the page; on a slow network an empty screen says that it is loading. */
async function boot(options) {
  const slow = setTimeout(() => screen.childElementCount || centered(h("p", { class: "lead" }, t("loading"))), QUIET_LOAD_MS);
  try {
    await start(options);
  } finally {
    clearTimeout(slow);
  }
}

async function start({ trialStarted = false } = {}) {
  let me;
  try {
    me = await api("/api/me");
  } catch (error) {
    if (error.status === 401) return signIn();
    return problem("offline title", "offline body", boot);
  }
  // Another person signed in on the page that is open: a new load, so that nothing of the last one is left in its memory.
  if (account.me && account.me.id !== me.id) return location.reload();
  account.me = me;
  claimDrafts(me.id);
  lang.adopt(me.locale);
  if (me.ban) return problem("banned title", "banned body", boot);
  if (!me.terms_accepted) return terms((started) => boot({ trialStarted: started }));
  try {
    await load();
    // An account that accepted the terms before the trial started with them still gets what sign-in promised.
    if (me.preview && account.sub?.status === "none") await grantTrial();
  } catch (error) {
    if (error.status === 401) return signIn();
    return problem("offline title", "offline body", boot);
  }
  screen.replaceChildren();
  shell = startShell(screen, { go, onAuth: signIn });
  comeFromPaying();
  sayIfDeletionCancelled();
  // The trial began with the terms: nothing is asked of the person now, only said once what they have.
  if (trialStarted && account.sub?.status === "trialing") toast(t("trial begun", { time: workTime(workSeconds(account.sub)) }));
  return undefined;
}

/** Opens the page; after a payment page, where the person was before it, saying what became of the payment. */
function comeFromPaying() {
  const failed = new URLSearchParams(location.search).get("payment") === "failed";
  const path = pathBeforePayment();
  if (failed || path) history.replaceState(null, "", parsePath(location.pathname).kind === "new" && path ? path : location.pathname);
  route();
  if (failed) {
    endPayment();
    toast(t("pay back failed"), "error");
  } else {
    settlePayment().catch((error) => (error.status === 401 ? signIn() : console.warn("payment", error.message)));
  }
}

// Signing in again during the grace period cancels a deletion (the server leaves a notice); say so once, here.
const SEEN_NOTICE = "kc_seen_deletion_notice";

async function sayIfDeletionCancelled() {
  const list = await api("/api/notifications").catch(() => null);
  const notice = list?.items.find((item) => item.kind === "deletion_cancelled" && !item.read);
  if (!notice || localStorage.getItem(SEEN_NOTICE) === String(notice.id)) return;
  localStorage.setItem(SEEN_NOTICE, String(notice.id));
  toast(t("deletion cancelled"));
}

/** Back closes what lies over the page first: a menu, a sheet, the drawer. */
const closeOverlay = () => closePopover() || closeTop() || Boolean(shell?.back());

// The browser's back has already changed the address when the page hears of it; what is on screen gets its own again.
window.addEventListener("popstate", () => {
  if (!shell) return;
  if (closeOverlay()) history.pushState(null, "", shell.path());
  else route();
});

// The phone's back key (the app calls this): what lies over the page closes first, then a session goes home.
window.kvistBack = () => {
  if (closeOverlay()) return true;
  if (shell && parsePath(location.pathname).kind !== "new") {
    go("/m/");
    return true;
  }
  return false;
};

watchViewport();
letItSnow(document.body);
startStars();
boot();
