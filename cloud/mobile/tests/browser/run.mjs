// The phone app in a real browser, against a real cloud server (tests/server.py: a real runner, the scripted Kvist, a
// fake Stripe). Chromium with an Android phone's profile always; WebKit (the engine of every iPhone browser) with an
// iPhone's when WEBKIT=1. The phone apps' own bridge is a small stand-in the page cannot tell from the real one.
//
//   PLAYWRIGHT_MODULE=<path to playwright/index.mjs>  CHROMIUM_EXECUTABLE=<chrome>  PYTHON=<python>  node run.mjs
//   KVIST_ONLY='<regex over scenario names>'   runs a subset;   SHOTS=<dir>   keeps a screenshot per scenario
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

import { freePort, patient } from "./common.mjs";

const pw = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const here = fileURLToPath(new URL(".", import.meta.url));
const SERVER = join(here, "..", "server.py");
const ONLY = process.env.KVIST_ONLY ? new RegExp(process.env.KVIST_ONLY) : null;
const SHOTS = process.env.SHOTS;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });

// -- the server --------------------------------------------------------------------------------------------------

async function startServer(extra = []) {
  const data = mkdtempSync(join(tmpdir(), "kvist-mobile-"));
  const port = await freePort();
  const child = spawn(process.env.PYTHON || "python3", ["-u", SERVER, "--port", String(port), "--data", data, ...extra], { stdio: ["ignore", "pipe", "pipe"] });
  let log = "";
  child.stderr.on("data", (chunk) => (log += chunk));
  const url = await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`server did not start:\n${log}`)), 30000);
    child.stdout.on("data", (chunk) => {
      const match = /READY (\S+)/.exec(String(chunk));
      if (match) {
        clearTimeout(timer);
        resolve(match[1]);
      }
    });
    child.on("exit", (code) => reject(new Error(`server exited ${code}:\n${log}`)));
  });
  return {
    url,
    log: () => log,
    async stop() {
      child.removeAllListeners("exit");
      child.kill("SIGTERM");
      await new Promise((resolve) => child.once("exit", resolve));
      rmSync(data, { recursive: true, force: true });
    },
  };
}

// -- the browsers ---------------------------------------------------------------------------------------------------

const PROFILES = [
  { name: "android", browser: "chromium", device: "Pixel 7", platform: "android", wallet: "google_pay" },
  ...(process.env.WEBKIT === "1" ? [{ name: "iphone", browser: "webkit", device: "iPhone 14", platform: "ios", wallet: "apple_pay" }] : []),
];

const launched = new Map();
async function browserFor(profile) {
  if (!launched.has(profile.browser)) {
    const options = profile.browser === "chromium" && process.env.CHROMIUM_EXECUTABLE ? { executablePath: process.env.CHROMIUM_EXECUTABLE } : {};
    launched.set(profile.browser, await pw[profile.browser].launch(options));
  }
  return launched.get(profile.browser);
}

/**
 * The phone app's side of the bridge. `pay` says what the operating system's sheet does: "ok" hands back a wallet's
 * token, "cancel" is the person closing the sheet, "none" means this phone has no wallet.
 */
const bridge = ({ platform, wallet, pay, signin, store }) => {
  window.__host = [];
  const google = JSON.stringify({ id: "tok_goodGooglePayToken01", object: "token", type: "card" });
  const apple = JSON.stringify({ paymentData: '{"version":"EC_v1","data":"x"}', transactionIdentifier: "tx-1", network: "Visa", displayName: "Visa 4242" });
  window.KvistHost = {
    platform,
    store,
    call(id, name, json) {
      const args = JSON.parse(json);
      window.__host.push({ name, args });
      let answer = null;
      if (name === "wallets") answer = pay === "none" ? [] : [wallet];
      if (name === "payDone") answer = null;
      if (name === "signIn") {
        answer = signin === "none" ? null : { started: true };
        // The app's real round trip (system browser, code, exchange) ends with the web view signed in: with a dev server
        // that is the dev sign-in. "hold" stays where it is, to see what the page asked for.
        if (signin === "app") setTimeout(() => location.assign("/auth/github/login?next=%2Fm%2F"), 30);
      }
      if (name === "pay") answer = pay === "cancel" ? { cancelled: true } : { token: wallet === "apple_pay" ? apple : google };
      if (name === "appleSignIn") {
        // Apple's sheet: the test server signs a token for this nonce the way Apple would.
        fetch(`/__test/apple-token?nonce=${encodeURIComponent(args.nonce)}`).then((r) => r.text())
          .then((text) => window.__kvistReply(id, text));
        return;
      }
      setTimeout(() => window.__kvistReply(id, JSON.stringify(answer)), 10);
    },
  };
};

const MODELS = [
  { id: "deepseek-flash", label: "DeepSeek V4.1 Flash", vendor: "deepseek", vendor_label: "DeepSeek", coef: 5, default: true, vision: false, locked: false, lock: null, work_seconds_left: 5400, sdk_open: true },
  { id: "sonnet-5.5", label: "Claude Sonnet 5.5", vendor: "anthropic", vendor_label: "Anthropic", coef: 40, default: false, vision: true, locked: true, lock: { reason: "region", vendor_label: "Anthropic", country: "RU", country_name: { ru: "Россия", en: "Russia" } }, work_seconds_left: 675, sdk_open: false },
];

const OLD_TASK = { id: 900, public_id: "oldtask900", status: "done", goal: "an old one", title: "an old one", project_id: null, created_at: "2026-12-01T10:00:00Z",
  finished_at: "2026-12-01T10:05:00Z", used_seconds: 60, human_estimate: "10m" };

async function openPage(profile, server, { host = true, pay = "ok", signin = "app", locale = "en-US", viewport, store = false, platform } = {}) {
  const browser = await browserFor(profile);
  const context = await browser.newContext({ ...pw.devices[profile.device], locale, ...(viewport ? { viewport } : {}) });
  if (host) await context.addInitScript(bridge, { platform: platform ?? profile.platform, wallet: profile.wallet, pay, signin, store });
  const page = await context.newPage();
  await patient(page);
  const problems = [];
  page.on("pageerror", (error) => {
    // WebKit reports a request that a reload cut off in these words, though it went to the page's own server.
    if (error.message.includes(new URL(server.url).host) && /due to access control checks/.test(error.message)) return;
    problems.push(`pageerror: ${error.message}`);
  });
  page.on("console", (message) => {
    // The 401 before signing in is how the page learns it has to; anything else at error level is a bug.
    if (message.type() === "error" && !/401 \(Unauthorized\)|net::ERR_FAILED|Viewport argument key/.test(message.text())) problems.push(`console: ${message.text()}`);
  });
  // Google's button script is the one thing fetched from outside; tests must not depend on the network.
  await page.route("https://pay.google.com/**", (route) => route.abort());
  await page.route("https://www.gstatic.com/**", (route) => route.abort());
  // The built-in models: this stand's server has none of its own yet (the model streams land separately), so the page is given the contract's answer.
  await page.route("**/api/models", (route) => route.fulfill({ json: MODELS }));
  page.problems = problems;
  page.base = server.url;
  return page;
}

const visible = (page, selector) => page.locator(selector).first().waitFor({ state: "visible", timeout: 15000 });
const shot = async (page, name) => SHOTS && (await page.waitForTimeout(250), page.screenshot({ path: join(SHOTS, `${name}.png`) }));

/** A new account is shown its next setup step at once; scenarios about something else put it away. */
async function dismissSetup(page) {
  // The first path opens nothing by itself now; a sheet that does come up is put away.
  await page.waitForTimeout(400);
  if (!(await page.locator(".sheet.in:not(.leaving)").count())) return;
  await closeSheets(page);
}

async function closeSheets(page) {
  for (let i = 0; i < 4 && (await page.locator(".sheet").count()); i += 1) {
    await page.keyboard.press("Escape");
    await page.waitForTimeout(350);
  }
  await page.waitForFunction(() => !document.querySelector(".sheet"));
}

/** Account, then Advanced, then the row that opens the model key. */
async function openKeySheet(page) {
  await page.getByLabel("Chats").first().click();
  await page.locator(".drawer-account").click();
  await page.getByText("Advanced", { exact: true }).click();
  await page.locator(".sheet .row", { hasText: "Model key" }).click();
}

/** Sign in as the dev user and accept the terms; leaves the page on the start screen. */
async function signIn(page, { keepSetup = false } = {}) {
  await page.goto(`${page.base}/m/`);
  await page.getByText("Sign in with GitHub").click();
  await visible(page, "#t1");
  await page.check("#t1");
  await page.check("#t2");
  await page.locator(".gate .btn.primary").click();
  await visible(page, ".home");
  if (!keepSetup) await dismissSetup(page);
}

async function startTrial(page) {
  // What is missing is said once, above the field, with the button that fixes it; after the trial, the key.
  await page.locator(".banner-action").click();
  await page.locator(".plan-card", { hasText: "Trial" }).click();
  await page.waitForFunction(() => !document.querySelector(".sheet"));
  await openKeySheet(page);
  await page.locator(".picker").waitFor();
}

async function addKeyAndProject(page) {
  await page.locator(".picker").click();
  await page.locator("input[type=search]").fill("other");
  await page.locator(".sheet .choice", { hasText: "Other" }).click();
  await page.locator("input[type=url]").fill("http://127.0.0.1:8799/v1");
  await page.locator("input[placeholder='Model name']").fill("fake-model");
  await page.locator("input[type=password]").fill("sk-test-12345678");
  await page.locator(".sheet .btn.primary").click();
  await page.waitForFunction(() => !document.querySelector(".sheet.in:not(.under) input[type=password]"));
  await closeSheets(page);
  // Projects live under Account, Advanced: the first one is made there, and its address opens.
  await page.getByLabel("Chats").first().click();
  await page.locator(".drawer-account").click();
  await page.getByText("Advanced", { exact: true }).click();
  await page.locator(".sheet .row", { hasText: "Projects" }).click();
  await page.locator("input[placeholder='Project name']").fill("demo");
  await page.locator(".sheet .btn.primary").click();
  await page.waitForURL(/\/m\/p\//);
  await page.waitForFunction(() => !document.querySelector(".sheet.in"));
}

async function sendTask(page, text) {
  await page.locator(".composer-input").fill(text);
  await page.locator(".composer .round").click();
  await page.waitForURL(/\/m\/s\//);
}

const hostCalls = (page, name) => page.evaluate((n) => window.__host.filter((c) => c.name === n), name);
const charges = async (page) => (await (await fetch(`${page.base}/__test/charges`)).json()).charges;
const hoursLeft = (page) => page.evaluate(async () => (await (await fetch("/api/billing/subscription")).json()).balance_seconds / 3600);

// -- scenarios ---------------------------------------------------------------------------------------------------------

const scenarios = [];
const scenario = (name, fn) => scenarios.push({ name, fn });

scenario("first run: sign in, terms, trial, key, project, first task", async (page, profile) => {
  await page.goto(`${page.base}/m/`);
  await visible(page, ".gate h1");
  await shot(page, "gate");
  await page.getByText("Sign in with GitHub").click();
  await visible(page, "#t1");
  assert.equal(await page.locator(".gate .btn.primary").isDisabled(), true, "the button waits for both boxes");
  await page.check("#t1");
  assert.equal(await page.locator(".gate .btn.primary").isDisabled(), true, "one box is not enough");
  await page.check("#t2");
  await page.locator(".gate .btn.primary").click();
  await visible(page, ".home");
  // The first path opens nothing by itself: one plain question, the occupations, three first tasks, no sheet.
  // On the New Year days a greeting stands before it (js/season.js).
  assert.match((await page.locator(".home h1").innerText()).trim(), /What can I do for you\?$/);
  assert.equal(await page.locator(".sheet").count(), 0, "no sheet opens on its own");
  assert.equal(await page.locator(".roles .role").count(), 6);
  assert.ok([3, 4].includes(await page.locator(".starter").count())); // four with the holiday line of the New Year days
  assert.equal(await page.locator(".title-btn").isDisabled(), true, "no folders to pick from yet");
  await shot(page, "home-first");
  // A line puts its words in the box and selects what stands in brackets, ready to be typed over. Where the plan's banner
  // leaves too little room for the lines (an iPhone with Safari's bars), only the question is shown (css/app.css, .starters).
  const room = await page.locator(".home-wrap").evaluate((el) => el.clientHeight);
  assert.equal(await page.locator(".roles").isVisible(), room > 420, `the lines at ${room} px`);
  if (room > 420) {
    await page.locator(".roles .role", { hasText: "Business" }).click();
    await page.locator(".starter", { hasText: "Compare 5 CRMs" }).first().click();
    const box = await page.locator(".composer-input").evaluate((el) => ({ value: el.value, picked: el.value.slice(el.selectionStart, el.selectionEnd) }));
    assert.match(box.value, /^Compare 5 CRMs/);
    assert.equal(box.picked, "[your country]");
    await page.locator(".composer-input").fill("");
  }
  assert.match(await page.locator(".banner").innerText(), /plan/i, "what is missing is said above the field");
  await shot(page, "home-setup");
  // This server starts no trial with the terms, so the plan is picked here; the model key is asked for next.
  await startTrial(page);
  await addKeyAndProject(page);
  assert.equal(await page.locator(".banner").count(), 0, "nothing left to say");
  await shot(page, "home-ready");
  await sendTask(page, "quick");
  await page.getByText("Done: wrote hello.txt.").waitFor({ timeout: 30000 });
  // The finished turn is one line over the answer; it opens into what was done.
  assert.match(await page.locator(".item-turn > .work-head").innerText(), /^Worked for \d+ s$/);
  await page.locator(".item-turn > .work-head").click();
  // One call stands on its own, with no group head, as on the web.
  // The turn is still unfolding: until the label is uncovered WebKit reports its innerText as empty.
  await page.waitForFunction(() => document.querySelector(".item-call .call-label")?.innerText === "writes hello.txt");
  assert.equal(await page.locator(".item-work > .work-head").first().isVisible(), false);
  await shot(page, "chat");
  assert.equal((await page.locator(".bar-title .t1").innerText()).trim(), "quick", "with one folder the bar names the chat");
  assert.equal(await page.locator(".glass-pill").isVisible(), true, "a session has its new-session and more buttons");
  // The address is the session: a reload comes back to it with its history.
  await page.reload();
  await page.getByText("Done: wrote hello.txt.").waitFor({ timeout: 15000 });
  assert.ok(await page.locator(".item-user").count() === 1);
  // The drawer lists it and the hours left show at its foot.
  await page.getByLabel("Chats").first().click();
  await visible(page, ".session.on");
  assert.match(await page.locator(".drawer-account").innerText(), /work/);
  await shot(page, "drawer");
  assert.deepEqual(page.problems, []);
});

scenario("a Google preview starts by itself and nothing is asked", async (page) => {
  await page.route("**/api/me", async (route) => {
    const response = await route.fetch();
    const me = await response.json();
    await route.fulfill({ response, json: response.ok() ? { ...me, google: true, preview: true } : me });
  });
  // The local server has no Google accounts, so its development path stands in for the preview's checkout.
  await page.route("**/api/billing/checkout", async (route) => {
    await route.fulfill({ response: await route.fetch({ url: route.request().url().replace("/checkout", "/dev/skip-checkout") }) });
  });
  await signIn(page, { keepSetup: true });
  await page.getByText(/Your trial has started/).waitFor();
  assert.equal(await page.locator(".sheet").count(), 0, "nothing is asked: not a plan, not a key");
  // (This stand has no built-in model yet, so the banner may still ask for a key; it never asks for a plan.)
  assert.doesNotMatch(await page.locator(".banner").allInnerTexts().then((all) => all.join(" ")), /plan/i);
});

const BUILTIN_KEY = { set: true, builtin: true, builtin_default: true, provider: "kvist", model_id: "deepseek-flash", label: "DeepSeek V4.1 Flash", last4: "", saved: [], model: "", effort: "" };

scenario("built-in model: the box names the model at once; the list says what the time buys and why a model is locked", async (page) => {
  let chosen = null;
  await page.route("**/api/model-key", (route) => route.fulfill({ json: chosen ? { ...BUILTIN_KEY, ...chosen, builtin_default: false } : BUILTIN_KEY }));
  await page.route("**/api/model", async (route) => {
    chosen = { model_id: "deepseek-flash" };
    await route.fulfill({ json: { ok: true, code: "", key: { ...BUILTIN_KEY, builtin_default: false } } });
    assert.deepEqual(JSON.parse(route.request().postData()), { builtin: "deepseek-flash" });
  });
  await signIn(page);
  assert.match(await page.locator(".chips .chip").innerText(), /DeepSeek V4\.1 Flash\s+Medium/);
  await page.getByLabel("Chats").first().click();
  await page.locator(".drawer-account").click();
  await page.getByText("Advanced", { exact: true }).click();
  await page.locator(".sheet .row", { hasText: /^Model/ }).first().click();
  const menu = page.locator(".pick");
  await menu.waitFor();
  assert.match(await menu.innerText(), /DeepSeek V4\.1 Flash\s+1\.5 h/);
  // What the country closes is one row for the vendor.
  await menu.getByText("Claude", { exact: true }).click();
  assert.match(await menu.innerText(), /Anthropic does not allow its models to be used in Russia/);
  assert.match(await menu.innerText(), /If you have moved, write to support\./, "the link stands inside its sentence");
  assert.equal(chosen, null, "tapping a locked model chooses nothing");
  await menu.getByText("DeepSeek V4.1 Flash").click();
  await page.waitForFunction(() => !document.querySelector(".pick"));
  await closeSheets(page);
  await visible(page, ".chips .chip");
  assert.match(await page.locator(".chips .model-label").innerText(), /DeepSeek V4\.1 Flash/);
  assert.deepEqual(page.problems, []);
});

scenario("a document is sent into the project at once and named in the message; a refused one says why", async (page) => {
  await signIn(page);
  await startTrial(page);
  await addKeyAndProject(page);
  const uploads = [];
  await page.route("**/api/projects/*/files", async (route) => {
    const body = route.request().postData() ?? "";
    uploads.push(body.includes("bad.xlsx") ? "bad" : "ok");
    if (body.includes("bad.xlsx")) return route.fulfill({ status: 415, json: { error: { code: "unsupported_type", message: "No. / Нет." } } });
    return route.fulfill({ json: { path: "Incoming/statement.xlsx", size: 2048 } });
  });
  let task = null;
  await page.route("**/api/tasks", async (route) => {
    if (route.request().method() !== "POST") return route.continue();
    task = JSON.parse(route.request().postData());
    // This stand's server does not know the field yet (the upload stream lands separately).
    const { files, ...rest } = task;
    return route.continue({ postData: JSON.stringify(rest) });
  });
  await page.locator(".plus").click();
  await page.locator(".pop-item", { hasText: "File" }).click();
  const input = page.locator("input[data-kind=document]");
  await input.setInputFiles({ name: "bad.xlsx", mimeType: "application/octet-stream", buffer: Buffer.from("x") });
  await page.locator(".toast.error", { hasText: /bad\.xlsx: .*Excel, Word, PDF/ }).waitFor();
  assert.equal(await page.locator(".filechip").count(), 0, "a refused file leaves no chip");
  await input.setInputFiles({ name: "statement.xlsx", mimeType: "application/octet-stream", buffer: Buffer.from("PK\x03\x04 fake") });
  await page.locator(".filechip", { hasText: "statement.xlsx" }).waitFor();
  await page.locator(".filechip small", { hasText: /KB/ }).waitFor();
  await page.locator(".composer-input").fill("check this");
  await page.locator(".composer .round").click();
  await page.waitForURL(/\/m\/s\//);
  assert.deepEqual(task.files, ["Incoming/statement.xlsx"]);
  assert.equal(await page.locator(".filechip").count(), 0, "the tray is empty once it is sent");
  assert.deepEqual(page.problems.filter((p) => !/415/.test(p)), []);
});

scenario("the time ran out: one sheet with the work done, the plan to take and a way to pay", async (page) => {
  await page.route("**/api/billing/subscription", async (route) => {
    const response = await route.fetch();
    const sub = await response.json();
    await route.fulfill({ response, json: { ...sub, status: "trialing", plan: "trial", balance_seconds: 0, plan_seconds: 4500, coef: 5,
      trial_summary: { tasks_done: 3, files_made: 4, work_seconds: 900 } } });
  });
  await signIn(page);
  await page.locator(".composer-input").fill("one more thing");
  await page.locator(".composer .round").click();
  const sheet = page.locator(".sheet.in");
  await sheet.waitFor();
  assert.match(await sheet.innerText(), /Your trial time is up/);
  assert.match(await sheet.innerText(), /Kvist did 3 tasks and made 4 files/);
  assert.match(await sheet.innerText(), /Nothing renews by itself/);
  assert.equal(await page.locator(".composer-input").inputValue(), "one more thing", "the words are still in the box");
  await shot(page, "time-up");
});

scenario("on a small phone a sheet scrolls instead of squashing its rows, and send is always on the right", async (page) => {
  await page.setViewportSize({ width: 360, height: 740 });
  let out = false;
  await page.route("**/api/search/usage", (route) => route.fulfill({ json: { enabled: true, day: 0, per_day: 10, week: 0, per_week: 40, bought: 0 } }));
  await page.route("**/api/me", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: response.ok() ? { ...(await response.json()), estimated_saved_seconds: 10_800 } : await response.json() });
  });
  await page.route("**/api/billing/subscription", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), status: "trialing", plan: "trial", plan_seconds: 4500, coef: 5, purchased_seconds: 0,
      balance_seconds: out ? 0 : 4500, trial_summary: { tasks_done: 3, files_made: 4, work_seconds: 900 } } });
  });
  await page.route("**/api/model-key", (route) => route.fulfill({ json: BUILTIN_KEY }));
  await page.route("**/api/sessions/pausedtask1", (route) => route.fulfill({ json: { ...OLD_TASK, id: 901, public_id: "pausedtask1", status: "paused",
    reason: "hours_exhausted", paused_at: "2026-12-20T10:00:00Z", finished_at: null, title: "A register of bills to pay: supplier, amount, due date and status, overdue ones in red" } }));
  await signIn(page);
  const [box, send] = [await page.locator(".composer").boundingBox(), await page.locator(".composer .round").boundingBox()];
  assert.ok(box.x + box.width - (send.x + send.width) < 24, `send stands on the right: ${send.x} in ${box.width}`);
  const squashed = () => page.locator(".sheet.in").evaluate((sheet) => [...sheet.querySelectorAll(".group")]
    .filter((group) => group.scrollHeight > group.clientHeight + 2).map((group) => group.innerText.replace(/\s+/g, " ")));
  await page.getByLabel("Chats").first().click();
  await page.locator(".drawer-account").click();
  await page.locator(".sheet.in").waitFor();
  assert.deepEqual(await squashed(), [], "the account");
  await shot(page, "account-small");
  out = true;
  await page.goto(`${page.base}/m/s/pausedtask1`);
  await page.locator(".sheet.in").waitFor();
  assert.deepEqual(await squashed(), [], "the time-up sheet");
  assert.ok((await page.locator(".sheet .group", { hasText: "Start" }).boundingBox()).height >= 44, "the plan and its price are there to read");
  await shot(page, "time-up-small");
  // What a finished task did and the one question under it: four answers, none of them past the edge.
  out = false;
  const finished = { ...OLD_TASK, used_seconds: 900, human_estimate: "" };
  await page.route("**/api/tasks", (route) => route.fulfill({ json: [1, 2, 3].map((n) => ({ ...finished, id: 900 + n, public_id: `donetask${n}` })) }));
  await page.route("**/api/sessions/donetask1", (route) => route.fulfill({ json: { ...finished, id: 901, public_id: "donetask1" } }));
  await page.routeWebSocket(/tasks\/901\/stream/, (socket) => setTimeout(() => socket.send(JSON.stringify({ type: "history_end" })), 100));
  await page.goto(`${page.base}/m/s/donetask1`);
  await page.locator(".estimate-row button").first().waitFor();
  const edges = await page.locator(".done-line, .estimate-row button").evaluateAll((nodes) => nodes.map((node) => Math.round(node.getBoundingClientRect().right)));
  assert.equal(edges.length, 5);
  assert.ok(edges.every((edge) => edge <= 360), `right edges: ${edges}`);
  await shot(page, "done-small");
});

scenario("before the first task the question stands still, even on a later visit", async (page) => {
  await page.addInitScript(() => localStorage.setItem("kvist.hints.seen", String(Date.now() - 3 * 86_400_000)));
  await signIn(page);
  const seen = await page.evaluate(() => new Promise((resolve) => {
    const texts = [document.querySelector(".home h1").textContent];
    const timer = setInterval(() => {
      const now = document.querySelector(".home h1")?.textContent;
      if (now !== texts.at(-1)) texts.push(now);
    }, 5);
    setTimeout(() => (clearInterval(timer), resolve(texts)), 7000);
  }));
  assert.equal(seen.length, 1, seen.join(" | "));
  assert.match(seen[0], /What can I do for you\?$/);
});

scenario("the time runs out under a running task: the sheet opens by itself, before any reload", async (page) => {
  let reads = 0;
  // The task says "paused for time" before the page's balance has caught up: the first reading still has time in it.
  await page.route("**/api/billing/subscription", async (route) => {
    const response = await route.fetch();
    const sub = await response.json();
    reads += 1;
    await route.fulfill({ response, json: { ...sub, status: "active", plan: "start", coef: 5, plan_seconds: 180000, balance_seconds: reads === 1 ? 600 : 0 } });
  });
  await page.route("**/api/sessions/pausedtask1", (route) => route.fulfill({ json: { ...OLD_TASK, id: 901, public_id: "pausedtask1", status: "paused",
    reason: "hours_exhausted", paused_at: "2026-12-20T10:00:00Z", finished_at: null } }));
  await signIn(page);
  await page.goto(`${page.base}/m/s/pausedtask1`);
  await page.locator(".sheet.in").waitFor({ timeout: 8000 });
  assert.match(await page.locator(".sheet.in").innerText(), /time is up|ran out|Your time/i);
  await shot(page, "time-up-by-itself");
});

scenario("the server moved the model to the default one: said once, with a button, and not again", async (page) => {
  const key = { ...BUILTIN_KEY, switched_from: { model_id: "sonnet-5.5", label: "Claude", reason: "region" } };
  let told = 0;
  await page.route("**/api/billing/subscription", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), status: "active", plan: "start", coef: 5, plan_seconds: 180000, balance_seconds: 90000 } });
  });
  await page.route("**/api/model-key", (route) => route.fulfill({ json: key }));
  await page.route("**/api/model/switch-seen", (route) => (told += 1, route.fulfill({ json: BUILTIN_KEY })));
  await signIn(page);
  const banner = page.locator(".banner");
  await banner.waitFor();
  assert.match(await banner.innerText(), /Claude is not available in your region\. Kvist switched to DeepSeek V4\.1 Flash/);
  await banner.getByRole("button", { name: "Got it" }).click();
  // What may stand there next is the plan's own welcome.
  const region = page.locator(".banner", { hasText: "not available in your region" });
  await region.waitFor({ state: "detached" });
  await page.reload();
  await visible(page, ".home");
  await page.waitForTimeout(500);
  assert.equal(await region.count(), 0, "told once");
  assert.equal(told, 1, "the server was told it was seen");
});

scenario("a file sent while Kvist's computer is still being made says so", async (page) => {
  await page.route("**/api/projects/*/files", (route) => route.fulfill({ status: 409, json: { error: { code: "machine_waking", message: "Waking. / Просыпается." } } }));
  await signIn(page);
  await page.locator(".plus").click();
  await page.locator(".pop-item", { hasText: "File" }).click();
  await page.locator("input[data-kind=document]").setInputFiles({ name: "statement.xlsx", mimeType: "application/octet-stream", buffer: Buffer.from("PK\x03\x04 x") });
  const toast = page.locator(".toast.error");
  await toast.waitFor();
  assert.match(await toast.innerText(), /statement\.xlsx: Kvist's computer is starting up\. Try again in a minute\./);
  assert.deepEqual(page.problems.filter((p) => !/409/.test(p)), []);
});

scenario("the sign-in screen: Google first on Android, Apple first on an iPhone's browser", async (page, profile) => {
  await page.goto(`${page.base}/m/`);
  await page.locator(".btn.google").waitFor();
  const order = await page.locator(".gate .btn.google, .gate .btn.apple").evaluateAll((nodes) => nodes.map((n) => n.classList.contains("apple") ? "apple" : "google"));
  assert.equal(order[0], profile.name === "iphone" ? "apple" : "google");
});

scenario("in the app, signing in is handed to the app (GitHub's page will not run in a web view)", async (page) => {
  await page.goto(`${page.base}/m/`);
  await page.getByText("Sign in with GitHub").click();
  await page.waitForTimeout(800);
  await page.getByText("Try it free with Google").click();
  await page.waitForTimeout(100);
  assert.deepEqual((await hostCalls(page, "signIn")).map((c) => c.args.provider), ["github", "google"], "each button names its provider");
  assert.match(page.url(), /\/m\/$/, "the web view itself did not go to GitHub");
  assert.deepEqual(page.problems, []);
});

scenario("a host that cannot sign in falls back to the ordinary redirect", async (page) => {
  await page.goto(`${page.base}/m/`);
  await page.getByText("Sign in with GitHub").click();
  // The host answered "cannot": the page went the ordinary way, and signing in worked (the terms follow).
  await visible(page, "#t1");
});

scenario("a photo is shrunk in the browser, sent with the task, and shown in the message", async (page) => {
  await signIn(page);
  await startTrial(page);
  await addKeyAndProject(page);
  // A large picture: the page must send a small JPEG, not this.
  const big = await page.evaluate(async () => {
    const canvas = document.createElement("canvas");
    canvas.width = 3000; canvas.height = 2000;
    const context = canvas.getContext("2d");
    context.fillStyle = "#c33"; context.fillRect(0, 0, 3000, 2000);
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
    return Array.from(new Uint8Array(await blob.arrayBuffer()));
  });
  const sentBodies = [];
  page.on("request", (request) => request.url().endsWith("/api/tasks") && request.method() === "POST" && sentBodies.push(request.postData()));
  await page.locator("input[type=file]").first().setInputFiles({ name: "IMG_0001.PNG", mimeType: "image/png", buffer: Buffer.from(big) });
  await visible(page, ".thumb img");
  await page.locator(".composer-input").fill("what is this");
  await page.locator(".composer .round").click();
  await page.waitForURL(/\/m\/s\//);
  await visible(page, ".item-user .user-image");
  const goal = JSON.parse(JSON.parse(sentBodies[0]).goal);
  assert.equal(goal.type, "kvist-image-goal");
  assert.match(goal.images[0].data_url, /^data:image\/jpeg;base64,/);
  assert.match(goal.images[0].name, /^photo-[a-z0-9]+-\d+\.jpg$/, "the file's own name is not sent");
  const bytes = Buffer.from(goal.images[0].data_url.split(",")[1], "base64");
  assert.ok(bytes.length < 300_000, `a small JPEG, not ${bytes.length} bytes`);
  assert.equal(bytes[0], 0xff);
  // The words are hidden while their letter is in the air.
  await visible(page, ".item-user .user-text");
  assert.match(await page.locator(".item-user").first().innerText(), /what is this/);
  await page.getByText("Done: wrote hello.txt.").waitFor({ timeout: 30000 });
  assert.deepEqual(page.problems, []);
});

scenario("the box shows the saved reasoning level, and its slider stands under the models", async (page) => {
  await signIn(page);
  await startTrial(page);
  await addKeyAndProject(page);
  await page.locator(".chips .chip").click();
  await visible(page, ".dial-track");
  assert.equal(await page.locator(".dial-word").innerText(), "Medium");
  await page.locator(".sheet.in").waitFor();
  await page.waitForFunction(() => document.querySelector(".sheet").getAnimations().length === 0);
  assert.equal(await page.locator(".toast").count(), 0, "a previous confirmation must not cover the slider");
  await shot(page, "dial");
  const box = await page.locator(".dial-track").boundingBox();
  // A tap near the far end goes to the last stop; the choice is saved when the finger lets go.
  await page.mouse.click(box.x + box.width - 6, box.y + box.height / 2);
  assert.equal(await page.locator(".dial-word").innerText(), "Max");
  await page.waitForFunction(async () => (await (await fetch("/api/model-key")).json()).effort === "max");
  await page.locator(".chips .chip", { hasText: "Max" }).waitFor();
  await page.mouse.click(box.x + 18 + (box.width - 36) * 0.25, box.y + box.height / 2);
  assert.equal(await page.locator(".dial-word").innerText(), "Medium");
  await page.waitForFunction(async () => (await (await fetch("/api/model-key")).json()).effort === "medium");
  assert.deepEqual(page.problems, []);
});

scenario("past the ends of the effort track: reasoning off with its costs, and Persistent Mode", async (page) => {
  await signIn(page);
  await startTrial(page);
  await addKeyAndProject(page);
  const saved = (level) => page.waitForFunction(async (want) => (await (await fetch("/api/model-key")).json()).effort === want, level);
  await page.locator(".chips .chip").click();
  const track = page.locator(".dial-track");
  await track.press("ArrowLeft");
  await page.locator(".ef-arrow.left.shown").click();
  await page.locator(".ef-off").click();
  await saved("false");
  assert.match(await page.locator(".ef-note").innerText(), /mix up its tool calls/);
  await page.locator(".ef-off").click();
  await saved("low");
  assert.equal(await page.locator(".ef").getAttribute("data-side"), "", "the track is back in its place");
  for (let i = 0; i < 4; i += 1) await track.press("ArrowRight");
  await page.locator(".ef-arrow.right.shown").click();
  await shot(page, "persistent-off");
  await page.locator(".pm").click();
  await saved("persistent");
  assert.equal(await page.locator(".ef").getAttribute("data-on"), "persistent");
  await shot(page, "persistent-on");
  await page.locator(".pm").click();
  await saved("max");
  assert.deepEqual(page.problems, []);
});

scenario("pulled past Max by a finger, the effort track names the level above it and lets the round button out", async (page) => {
  await signIn(page);
  await startTrial(page);
  await addKeyAndProject(page);
  await page.locator(".chips .chip").click();
  await page.waitForFunction(() => document.querySelector(".sheet")?.getAnimations().length === 0);
  const box = await page.locator(".dial-track").boundingBox();
  const y = box.y + box.height / 2;
  const at = (stop) => box.x + box.height / 2 + ((box.width - box.height) * stop) / 4;
  // Playwright has no finger that drags: the page is given the pointer events one makes.
  const finger = (type, x) => page.locator(".dial-track").dispatchEvent(type, { pointerId: 7, pointerType: "touch", isPrimary: true, button: 0, clientX: x, clientY: y, bubbles: true });
  await page.evaluate(() => (Element.prototype.setPointerCapture = () => {}));
  await finger("pointerdown", at(1));
  await visible(page, ".et-tip.shown");
  await finger("pointermove", at(3));
  assert.equal(await page.locator(".et-tip").innerText(), "Extra high");
  await finger("pointermove", at(4) + 20);
  assert.equal(await page.locator(".ef").getAttribute("data-side"), "", "a little past the end it only gives");
  await finger("pointermove", at(4) + 36);
  assert.equal(await page.locator(".ef").getAttribute("data-side"), "right");
  await finger("pointerup", at(4) + 36);
  assert.equal(await page.locator(".ef").getAttribute("data-side"), "right", "letting go does not put it back");
  await page.waitForFunction(async () => (await (await fetch("/api/model-key")).json()).effort === "max");
  assert.equal(await page.locator(".et-tip.shown").count(), 0);
  assert.deepEqual(page.problems, []);
});

scenario("the start screen's heading types out a line letter by letter and stands still when the box is touched; the box keeps its words", async (page) => {
  // The lines change only for a person who has tasks (before the first one the question stands still): this one has a task.
  await page.route("**/api/tasks", (route) => (route.request().method() === "GET"
    ? route.fulfill({ json: [OLD_TASK] }) : route.continue()));
  await signIn(page);
  await startTrial(page);
  await addKeyAndProject(page);
  // Every text the heading (or, with `box`, the box's placeholder) shows over a few seconds, in order; `back` is the
  // person coming back to the tab.
  const watch = (ms, back = false, box = false) => page.evaluate(([span, returning, inBox]) => new Promise((resolve) => {
    const read = () => (inBox ? document.querySelector(".composer-input").placeholder : document.querySelector(".home h1")?.textContent ?? null);
    const texts = [read()];
    const times = [performance.now()];
    const timer = setInterval(() => {
      if (read() === texts.at(-1)) return;
      texts.push(read());
      times.push(performance.now());
    }, 2);
    if (returning) document.dispatchEvent(new Event("visibilitychange"));
    setTimeout(() => (clearInterval(timer), resolve({ texts, times })), span);
  }), [ms, back, box]);
  // A new project opens a new start screen, whose own words are erased and a line typed; it then stays for minutes,
  // and back on the tab a new one comes.
  await page.waitForFunction(() => {
    const text = document.querySelector(".home h1")?.textContent ?? "";
    return text && !text.endsWith("▏") && text !== "Give the agent a task";
  });
  const first = (await watch(200)).texts;
  assert.equal(first.length, 1);
  assert.ok(!first[0].endsWith("▏") && first[0] !== "Give the agent a task", `a whole line stands: ${first[0]}`);
  const heading = async () => (await page.locator(".home h1").boundingBox()).y;
  const top = await heading();
  const [{ texts: typing, times }, { texts: boxWords }] = await Promise.all([watch(5000, true), watch(5000, false, true)]);
  assert.deepEqual(boxWords, ["Describe the task in your own words"], "the box at the bottom keeps its own words");
  assert.equal(await heading(), top, "the heading does not move while lines change");
  const cut = typing.findIndex((text) => text === "");
  assert.ok(cut > 0, `the old line is erased first: ${JSON.stringify(typing)}`);
  const lengths = typing.slice(0, cut + 1).map((text) => [...text.replace("▏", "")].length);
  for (let i = 1; i < lengths.length; i += 1) assert.ok(lengths[i] < lengths[i - 1], "erasing only takes letters away");
  // Quick inside a burst, a stop between bursts: like Backspace held and let go.
  const gaps = times.slice(1, cut + 1).map((time, i) => time - times[i]);
  // The line is picked at random: a burst takes 2-4 letters, so a short one may hold a single stop.
  const letters = [...first[0]].length;
  const quick = Math.min(3, Math.floor(letters / 2));
  const stops = Math.min(2, Math.ceil(letters / 4) - 1);
  assert.ok(gaps.filter((gap) => gap < 40).length >= quick && gaps.filter((gap) => gap >= 55).length >= stops, `erase gaps: ${gaps.map(Math.round)}`);
  const growing = typing.slice(cut + 1).filter((text) => text.endsWith("▏"));
  assert.ok(growing.length >= 5, `typed out: ${JSON.stringify(typing)}`);
  for (let i = 1; i < growing.length; i += 1) assert.equal([...growing[i]].length, [...growing[i - 1]].length + 1, "typed one letter at a time");
  const line = typing.at(-1);
  assert.ok(line && !line.endsWith("▏") && line !== first[0], `a new whole line stands: ${line}`);
  await shot(page, "hint");
  await page.locator(".composer-input").click();
  assert.deepEqual((await watch(1500)).texts, [line], "touched, the line stands still and whole");
  assert.deepEqual(page.problems, []);
});

scenario("home stays still on focus, only a long draft scrolls and model search fits above the keyboard", async (page, profile) => {
  await signIn(page);
  await startTrial(page);
  await addKeyAndProject(page);
  await page.locator(".toast").waitFor({ state: "detached" });
  assert.equal(await page.title(), "Kvist Cloud");
  assert.match(new URL(page.url()).pathname, /^\/m\//);
  const field = page.locator(".composer-input");
  const model = page.locator(".chip.small");
  const greeting = page.locator(".home h1");
  const resting = await field.boundingBox();
  const top = (await greeting.boundingBox()).y;
  const sky = await page.locator("#stars").getAttribute("height");
  const { width, height } = page.viewportSize();
  await field.tap();
  assert.deepEqual(await field.boundingBox(), resting);
  assert.equal((await greeting.boundingBox()).y, top);
  await page.setViewportSize({ width, height: 350 });
  await page.waitForFunction(() => document.querySelector("#app").offsetHeight === 350);
  await field.fill("a few words");
  // Playwright has no wheel in mobile WebKit.
  if (profile.browser === "chromium") {
    await page.mouse.move(width / 2, 120);
    await page.mouse.wheel(0, 600);
  }
  await page.waitForFunction(() => document.querySelector(".home").getAnimations().length === 0);
  await shot(page, "typing");
  assert.equal(await page.locator("#stars").getAttribute("height"), sky);
  assert.equal(await page.evaluate(() => window.scrollY), 0);
  assert.equal(await page.locator(".feed").isVisible(), false);
  const heading = await greeting.boundingBox();
  assert.ok(heading.y >= 56 && heading.y + heading.height < (await field.boundingBox()).y);
  assert.match(await model.innerText(), /Fake Model/);
  await field.fill("a long draft\n".repeat(30));
  assert.ok(await field.evaluate(el => el.scrollHeight > el.clientHeight && el.clientHeight <= 106));
  await field.fill("a few words");
  await page.setViewportSize({ width, height });
  await page.waitForFunction(h => document.querySelector("#app").offsetHeight === h, height);
  await field.blur();
  await shot(page, "draft");
  await model.tap();
  await page.getByText("Your own model", { exact: true }).tap();
  await visible(page, ".sheet.models.in");
  await page.waitForFunction(() => document.querySelector(".models").getAnimations().length === 0);
  await shot(page, "model-menu");
  await page.locator(".model-search").fill("fake");
  // iOS shrinks and pans the visual viewport without resizing the layout viewport.
  await page.evaluate(() => {
    const viewport = window.visualViewport;
    Object.defineProperty(viewport, "height", { configurable: true, value: 340 });
    Object.defineProperty(viewport, "offsetTop", { configurable: true, value: 32 });
    viewport.dispatchEvent(new Event("resize"));
  });
  await page.waitForFunction(() => document.querySelector(".models").getBoundingClientRect().bottom === 372);
  await visible(page, ".model-row.on");
  assert.ok((await page.locator(".model-search").boundingBox()).y >= 32);
  await page.evaluate(() => {
    delete window.visualViewport.height;
    delete window.visualViewport.offsetTop;
    window.visualViewport.dispatchEvent(new Event("resize"));
  });
  await page.evaluate(() => window.kvistBack());
  await page.locator(".sheet").waitFor({ state: "detached" });
  assert.equal(await field.inputValue(), "a few words");
  await page.setViewportSize({ width: 260, height: 480 });
  await model.tap();
  await page.getByText("Your own model", { exact: true }).tap();
  await visible(page, ".models.in");
  await page.waitForFunction(() => document.querySelector(".models").getAnimations().length === 0);
  await shot(page, "narrow");
  const menu = await page.locator(".model-menu").boundingBox();
  assert.ok(menu.x >= 0 && menu.x + menu.width <= 260, `menu on screen: ${menu.x}..${menu.x + menu.width}`);
  assert.deepEqual(page.problems, []);
});

scenario("the conversation is the web's: a thought on its own, a run of calls in a group that folds, the orb at the end of the words", async (page) => {
  await signIn(page);
  await startTrial(page);
  await addKeyAndProject(page);
  await sendTask(page, "steps");
  await visible(page, ".item-thought");
  await visible(page, ".item-work .work-head");
  // While the answer is being written the orb stands at the end of its words, and there is no caret.
  await page.locator(".item-reply .md .orb").waitFor({ timeout: 15000 });
  await shot(page, "streaming");
  assert.equal(await page.locator(".item-thought .item-call, .item-work .item-thought").count(), 0, "the thought is not inside the calls");
  assert.equal(await page.locator(".item-work .item-call").count(), 3);
  await page.locator(".item-final, .item-reply:not(.live)").last().waitFor({ timeout: 15000 });
  // The finished turn folds into one line, which opens into all of it: the thought and the group, unfolded.
  await page.locator(".item-turn > .work-head").waitFor();
  assert.equal(await page.locator(".item-work").isVisible(), false);
  await shot(page, "folded");
  await page.locator(".item-turn > .work-head").click();
  await visible(page, ".item-turn .item-thought");
  await visible(page, ".item-turn .item-work .item-call");
  await page.locator(".item-work .work-head").click();
  await page.waitForFunction(() => document.querySelector(".item-work .work-body")?.hidden === true);
  // Nothing on the page is wider than the screen: it scrolls up and down only.
  assert.equal(await page.evaluate(() => document.querySelector(".feed").scrollWidth <= document.querySelector(".feed").clientWidth), true);
  assert.deepEqual(page.problems, []);
});

scenario("HTML preview streams on mobile and reopens on desktop with scripts opt-in", async (page) => {
  await signIn(page);
  await startTrial(page);
  await addKeyAndProject(page);
  let requests = 0;
  await page.route("**/preview-probe", route => {
    requests++;
    return route.abort();
  });
  await sendTask(page, "html-preview");
  const card = page.locator(".html-preview").first();
  const frame = card.frameLocator("iframe");
  await frame.getByText("Kvist Cloud").waitFor({ timeout: 8000 });
  assert.equal(await card.getByLabel("Run JavaScript").isVisible(), false);
  await page.getByText("End of example.").waitFor({ timeout: 8000 });
  const publicId = new URL(page.url()).pathname.split("/").at(-1);
  for (const mode of ["phone", "desktop"]) {
    if (mode === "desktop") {
      await page.setViewportSize({ width: 1280, height: 800 });
      await page.goto(`${page.base}/workspace/s/${publicId}`);
    }
    await frame.getByText("Ready").waitFor({ timeout: 5000 });
    await shot(page, mode + "-html");
    await card.getByLabel("Code", { exact: true }).click();
    assert.match(await card.locator("pre").innerText(), /<script>/);
    await card.getByLabel("Wrap lines").click();
    await shot(page, mode + "-code");
    assert.ok(await card.locator("pre .tk-fn").count() > 0);
    if (mode === "desktop") {
      const download = page.waitForEvent("download");
      await card.getByLabel("Download code").click();
      assert.equal((await download).suggestedFilename(), "preview.html");
    } else {
      await card.getByLabel("Copy", { exact: true }).click();
      assert.ok(await page.evaluate(() => window.__host.some(c => c.name === "copy" && c.args.text.includes("<script>"))));
    }
    await card.getByLabel("Run JavaScript").click();
    await frame.getByText("Isolated").waitFor({ timeout: 5000 });
    await card.getByLabel("Stop").click();
    await frame.getByText("Ready").waitFor({ timeout: 5000 });
    assert.ok(await card.evaluate(el => el.scrollWidth <= el.clientWidth));
  }
  assert.equal(requests, 0);
  assert.deepEqual(page.problems.filter(p => !/Blocked script execution|preview-probe/.test(p)), []);
});

scenario("a late chat title reaches the phone drawer and the web workspace", async (page) => {
  await signIn(page);
  await startTrial(page);
  await addKeyAndProject(page);
  await sendTask(page, "title");
  await page.getByText("A bright galactic nucleus.").waitFor();
  await page.getByLabel("Chats").first().click();
  await page.locator(".session.on .session-title", { hasText: "About quasars" }).waitFor({ timeout: 6000 });

  const publicId = new URL(page.url()).pathname.split("/").at(-1);
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto(`${page.base}/workspace/s/${publicId}`);
  await page.locator("h1.session-title", { hasText: "About quasars" }).waitFor();
  await page.locator(".home-nav .rail-btn").focus();
  await page.locator(".drawer-sessions .task-row-title", { hasText: "About quasars" }).waitFor();
  assert.deepEqual(page.problems, []);
});

scenario("the agent asks, the person answers", async (page) => {
  await signIn(page);
  await startTrial(page);
  await addKeyAndProject(page);
  await sendTask(page, "ask");
  await visible(page, ".dialog");
  assert.match(await page.locator(".dialog-title").innerText(), /rm -rf build/);
  assert.equal(await page.locator(".composer").isHidden(), true, "the question stands where the composer was");
  await shot(page, "dialog");
  await page.locator(".dialog .btn.primary").click();
  await page.locator(".dialog").waitFor({ state: "detached" });
  await visible(page, ".composer");
  assert.deepEqual(page.problems, []);
});

scenario("a question left unanswered does not block a new session; quick back and forth leaves one stream open", async (page) => {
  const streams = new Map();
  page.on("websocket", (socket) => {
    if (!socket.url().includes("/stream")) return;
    streams.set(socket, socket.url());
    socket.on("close", () => streams.delete(socket));
  });
  await signIn(page);
  await startTrial(page);
  await addKeyAndProject(page);
  // The trial has one slot; the question holds the session, not the slot.
  await sendTask(page, "ask");
  await visible(page, ".dialog");
  const asking = new URL(page.url()).pathname.split("/").at(-1);
  await page.locator(".glass-pill button").first().click();
  await visible(page, ".home");
  await sendTask(page, "quick");
  await page.getByText("Done: wrote hello.txt").waitFor({ timeout: 20_000 });
  // The first load of the asking session answers late: by then the person has been there, away and back again.
  let late = true;
  await page.route(`**/api/sessions/${asking}`, async (route) => {
    if (late) {
      late = false;
      await new Promise((resolve) => setTimeout(resolve, 1500));
    }
    await route.continue();
  });
  await page.goBack();
  await page.goForward();
  await page.getByText("Done: wrote hello.txt").waitFor();
  await page.goBack();
  await visible(page, ".dialog");
  await page.waitForTimeout(2000);
  await page.goForward();
  await page.getByText("Done: wrote hello.txt").waitFor();
  await page.waitForTimeout(500);
  const open = [...streams.values()];
  assert.equal(open.length, 1, `one stream on screen, not ${JSON.stringify(open)}`);
  assert.equal(await page.locator(".dialog").count(), 0, "the asking session's question stays in its own session");
  assert.deepEqual(page.problems, []);
});

scenario("a message flies from the box to its place with the press, in one movement, and lies exactly over the real one", async (page) => {
  await signIn(page);
  await startTrial(page);
  await addKeyAndProject(page);
  // The server takes its time: the letter does not wait for it.
  await page.route("**/api/tasks", async (route) => {
    if (route.request().method() === "POST") await new Promise((resolve) => setTimeout(resolve, 4000));
    await route.continue();
  });
  for (const words of ["a letter", "another one"]) {
    await page.locator(".composer-input").fill(words);
    await page.locator(".composer .round").click();
    const letter = page.locator(".user-text.flight");
    await letter.waitFor({ state: "attached", timeout: 3000 });
    assert.equal(await page.locator(".composer-input").inputValue(), "", "the words have left the box");
    const flight = await letter.evaluate((el) => {
      const bubble = [...document.querySelectorAll(".item-user .user-text")].at(-1);
      const [a, b] = [el.getAnimations()[0], bubble.getBoundingClientRect()];
      // Where the browser itself puts it at 60 moments of the flight, whatever way it writes a transform.
      a.pause();
      const way = Array.from({ length: 61 }, (_, i) => {
        a.currentTime = (a.effect.getComputedTiming().endTime * i) / 60.001;
        const at = new DOMMatrix(getComputedStyle(el).transform);
        return [at.e, at.f];
      });
      a.finish();
      const landed = el.getBoundingClientRect();
      return { way, off: [landed.left - b.left, landed.top - b.top, landed.width - b.width, landed.height - b.height], touches: getComputedStyle(el).pointerEvents };
    });
    const steps = flight.way.slice(1).map(([x, y], i) => Math.hypot(x - flight.way[i][0], y - flight.way[i][1]));
    const top = steps.indexOf(Math.max(...steps));
    // It gathers speed once and loses it once: no stop on the way.
    assert.ok(steps.slice(1, top + 1).every((step, i) => step >= steps[i] - 0.3) && steps.slice(top + 1).every((step, i) => step <= steps[top + i] + 0.3), `steps: ${steps.map((x) => x.toFixed(1))}`);
    assert.ok(flight.off.every((d) => Math.abs(d) < 0.6), `the letter lands off by ${flight.off}`);
    assert.equal(flight.touches, "none");
    await letter.waitFor({ state: "detached" });
    assert.equal(await page.locator(".item-user .user-text").last().evaluate((el) => getComputedStyle(el).visibility), "visible");
    await page.waitForURL(/\/m\/s\//);
    await page.waitForFunction(async () => (await (await fetch("/api/tasks")).json())[0]?.status === "done");
    await page.waitForTimeout(300);
  }
  assert.deepEqual(await page.locator(".item-user .user-text").allInnerTexts(), ["a letter", "another one"], "each message stands once");
  assert.deepEqual(page.problems, []);
});

scenario("the round button is send, then pause while it works", async (page) => {
  await signIn(page);
  await startTrial(page);
  await addKeyAndProject(page);
  await sendTask(page, "hang");
  await visible(page, ".round.stop");
  await visible(page, ".tail .orb");
  await shot(page, "working");
  await page.locator(".round.stop").click();
  await visible(page, ".banner");
  assert.match(await page.locator(".banner").innerText(), /Paused/);
  assert.equal(await page.locator(".round.stop").count(), 0);
  assert.deepEqual(page.problems, []);
});

for (const kind of ["google_pay", "apple_pay"]) {
  scenario(`${kind}: the OS sheet gets the server's price, the plan is bought`, async (page, profile) => {
    if (profile.wallet !== kind) return "skipped";
    await signIn(page);
    await startTrial(page);
    await dismissSetup(page);
    await page.getByLabel("Chats").first().click();
    await page.locator(".drawer-account").click();
    await page.getByText("Plans", { exact: true }).first().click();
    await page.locator(".plan-card", { hasText: "Start" }).click();
    await visible(page, ".pay-price");
    assert.equal(await page.locator(".pay-price").innerText(), "$15");
    const button = kind === "apple_pay" ? ".apple-pay-button" : ".google-pay-slot button";
    await visible(page, button);
    await shot(page, `pay-${kind}`);
    await page.locator(button).first().click();
    await page.getByText("Paid. Thank you.").waitFor({ timeout: 15000 });
    const [pay] = await hostCalls(page, "pay");
    assert.deepEqual((await hostCalls(page, "payDone")).map((c) => c.args.ok), [true], "the sheet is told the charge went through");
    assert.equal(pay.args.wallet, kind);
    if (kind === "google_pay") {
      assert.equal(pay.args.request.transactionInfo.totalPrice, "15.00");
      assert.equal(pay.args.request.allowedPaymentMethods[0].tokenizationSpecification.parameters.gateway, "stripe");
    } else {
      assert.equal(pay.args.request.summaryItems.at(-1).amount, "15.00");
      assert.equal(pay.args.request.merchantIdentifier, "merchant.site.kvist.cloud");
    }
    const [charge] = await charges(page);
    assert.equal(charge.amount, "1500");
    assert.equal(charge.currency, "usd");
    assert.equal(await hoursLeft(page), 50);
    assert.deepEqual(page.problems, []);
  });
}

scenario("a declined card says so and charges nothing; closing the sheet is not an error", async (page, profile) => {
  await signIn(page);
  await startTrial(page);
  await dismissSetup(page);
  await page.getByLabel("Chats").first().click();
  await page.locator(".drawer-account").click();
  await page.getByText("Plans", { exact: true }).first().click();
  await page.locator(".plan-card", { hasText: "Pro" }).click();
  const button = profile.wallet === "apple_pay" ? ".apple-pay-button" : ".google-pay-slot button";
  await visible(page, button);
  assert.equal((await fetch(`${page.base}/__test/card/declined`, { method: "POST" })).status, 200);
  await page.locator(button).first().click();
  await visible(page, ".pay-status");
  assert.match(await page.locator(".pay-status").innerText(), /declined/i);
  assert.deepEqual((await hostCalls(page, "payDone")).map((c) => c.args.ok), [false], "the sheet is told it failed");
  assert.equal(await hoursLeft(page), 5, "still on the trial");
  await shot(page, "pay-declined");
  // The person closes the sheet instead: nothing is said, nothing is charged.
  await page.reload();
  await page.getByLabel("Chats").first().click();
  await page.locator(".drawer-account").click();
  await page.getByText("Plans", { exact: true }).first().click();
  await page.locator(".plan-card", { hasText: "Pro" }).click();
  await visible(page, button);
  const before = (await charges(page)).length;
  await page.evaluate(() => {
    const call = window.KvistHost.call;
    window.KvistHost.call = (id, name, json) => (name === "pay" ? setTimeout(() => window.__kvistReply(id, JSON.stringify({ cancelled: true })), 10) : call(id, name, json));
  });
  await page.locator(button).first().click();
  await page.waitForTimeout(600);
  assert.equal((await page.locator(".pay-status").innerText()).trim(), "");
  assert.equal((await charges(page)).length, before, "no new charge was asked for");
});

scenario("a plain browser has no wallet and says nothing false about it", async (page) => {
  await signIn(page);
  await startTrial(page);
  await dismissSetup(page);
  await page.getByLabel("Chats").first().click();
  await page.locator(".drawer-account").click();
  await page.getByText("Plans", { exact: true }).first().click();
  await page.locator(".plan-card", { hasText: "Start" }).click();
  await visible(page, ".pay-price");
  assert.equal(await page.locator(".apple-pay-button, .google-pay-slot").count(), 0);
  assert.equal(await page.locator(".row.dev").count(), 1, "only the development path to pay on a local run");
});

scenario("deleting the account asks twice, signs out, and signing in again cancels it", async (page) => {
  await signIn(page);
  await page.getByLabel("Chats").first().click();
  await page.locator(".drawer-account").click();
  await page.locator(".link-danger").click();
  await visible(page, ".sheet .btn.danger");
  await shot(page, "delete-ask");
  await page.locator(".sheet .btn.danger").click();
  await page.getByText(/will be erased on/).waitFor();
  assert.equal(await page.evaluate(async () => (await fetch("/api/me")).status), 401);
  await page.locator(".sheet .btn.primary.wide").click();
  // Back on the sign-in screen; signing in brings the account back and says so.
  await page.getByText("Sign in with GitHub").click();
  await visible(page, ".home");
  await page.getByText("Deletion cancelled").waitFor();
});

scenario("the iOS app signs in with Apple's sheet; without GitHub the trial waits and a plan can be bought at once", async (page) => {
  await page.goto(`${page.base}/m/`);
  // Both ways in, the same size: Apple's rules for its button.
  const [apple, github] = [page.locator(".btn.apple"), page.locator(".btn.google")];
  await apple.waitFor();
  assert.equal((await apple.boundingBox()).height, (await github.boundingBox()).height);
  await shot(page, "sign-in-ios");
  await apple.click();
  await visible(page, "#t1");
  assert.equal((await hostCalls(page, "appleSignIn")).length, 1);
  await page.check("#t1");
  await page.check("#t2");
  await page.locator(".gate .btn.primary").click();
  await visible(page, ".home");
  // An Apple account gets the preview at the consent boxes, as a Google one does: the trial does not wait for GitHub.
  await page.locator(".toast", { hasText: "Your trial has started" }).waitFor();
  await dismissSetup(page);
  await page.getByLabel("Chats").first().click();
  await page.locator(".drawer-account").click();
  await page.getByText("Ada Lovelace").first().waitFor();
  assert.match(await page.locator(".card.hours").innerText(), /Trial/);
  await page.getByText("Advanced", { exact: true }).click();
  assert.match(await page.locator(".sheet.in:not(.under)").innerText(), /Not connected/);
  await page.keyboard.press("Escape");
  await page.waitForTimeout(350);
  await page.locator(".card.hours .btn", { hasText: "Plans" }).click();
  // A plan can be bought without GitHub, in the middle of the trial or after it.
  assert.equal(await page.locator(".plan-card.static").count(), 0, "no card that waits for GitHub");
  const start = page.locator("button.plan-card", { hasText: "Start" });
  assert.equal(await start.isDisabled(), false);
  await start.click();
  await visible(page, ".pay-price");
  await shot(page, "apple-no-github-plans");
});

scenario("a plain browser offers Apple's own page for signing in", async (page) => {
  await page.goto(`${page.base}/m/`);
  const apple = page.locator(".btn.apple");
  await apple.waitFor();
  const asked = page.waitForRequest((request) => request.url().startsWith("https://appleid.apple.com/auth/authorize"));
  await page.route("https://appleid.apple.com/**", (route) => route.fulfill({ status: 200, body: "apple" }));
  await apple.click();
  const url = new URL((await asked).url());
  assert.equal(url.searchParams.get("response_mode"), "form_post");
  assert.equal(url.searchParams.get("client_id"), "site.kvist.cloud.web");
});

scenario("the store app sells nothing and points nowhere to buy, but shows the hours bought elsewhere", async (page) => {
  await signIn(page);
  await page.getByText("This account has no plan yet.").waitFor();
  assert.equal(await page.locator(".banner-action").count(), 0);
  await page.getByLabel("Chats").first().click();
  await page.locator(".drawer-account").click();
  await visible(page, ".card.hours");
  const noPlan = await page.locator(".sheet").innerText();
  assert.doesNotMatch(noPlan, /Choose a plan|Plans|Buy|\$/);
  await page.locator(".sheet-head .icon-btn").last().click();
  // A plan bought on the site (here the dev path) shows up with its hours and nothing to buy next to it.
  await page.evaluate(() => fetch("/api/billing/dev/skip-checkout", { method: "POST", headers: { "X-Kvist-Client": "1" } }));
  await page.reload();
  await visible(page, ".home");
  await page.getByLabel("Chats").first().click();
  await page.locator(".drawer-account").click();
  await page.locator(".card.hours .hours-big").waitFor();
  const withPlan = await page.locator(".sheet").innerText();
  assert.match(withPlan, /work/);
  assert.doesNotMatch(withPlan, /Plans|Buy|\$/);
  assert.equal(await page.locator(".plan-card").count(), 0);
  await shot(page, "store-account");
});

scenario("Russian: every word is Russian and nothing is left unfilled", async (page) => {
  await signIn(page);
  await startTrial(page);
  await addKeyAndProject(page);
  await page.getByLabel("Chats").first().click();
  await page.locator(".drawer-account").click();
  await page.getByText("RU", { exact: true }).click();
  // The page reloads itself in the new language; WebKit is slower to get there than Chromium.
  // The heading speaks its own lines, so the box's words say the language has changed.
  await page.locator(".composer-input[placeholder='Опишите задачу своими словами']").waitFor({ timeout: 15000 });
  const text = await page.locator("body").innerText();
  assert.match(text, /Новый чат/);
  assert.doesNotMatch(text, /undefined|\{\w+\}|\[object/);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator(".chips .chip", { hasText: "Среднее" }).waitFor();
  await shot(page, "home-ru");
  await page.setViewportSize({ width: 320, height: 568 });
  await page.getByLabel("Глубина рассуждения, Среднее").tap();
  await visible(page, ".dial");
  await page.locator(".dial-track").press("ArrowRight");
  assert.equal(await page.locator(".dial-word").innerText(), "Высокое");
  await shot(page, "dial-ru");
  assert.deepEqual(page.problems, []);
});

scenario("large text on a short phone: the first screen scrolls to its button and back to its top", async (page) => {
  await page.setViewportSize({ width: 320, height: 480 });
  await page.goto(`${page.base}/m/`);
  await visible(page, ".gate h1");
  await page.addStyleTag({ content: ".gate h1 { font-size: 56px } .gate p, .gate .btn { font-size: 30px }" });
  const inside = async (locator) => {
    const box = await locator.boundingBox();
    return box.y >= 0 && box.y + box.height <= 480;
  };
  const button = page.getByText("Sign in with GitHub");
  await button.scrollIntoViewIfNeeded();
  await shot(page, "gate-large");
  // scrollIntoView also moves a clipped box, so ask that a finger could have done it.
  assert.equal(await page.locator(".gate").evaluate((el) => getComputedStyle(el).overflowY), "auto");
  assert.ok(await inside(button), "the whole sign-in button can be brought on screen");
  await page.locator(".gate").evaluate((el) => el.scrollTo(0, 0));
  assert.ok((await page.locator(".gate > :first-child").boundingBox()).y >= 0, "the top is not cut off");
  assert.deepEqual(page.problems, []);
});

scenario("it fits every phone: no sideways scroll, nothing wider than the screen", async (page, profile) => {
  await signIn(page);
  await startTrial(page);
  await dismissSetup(page);
  const sizes = [[320, 568], [360, 640], [390, 844], [430, 932]];
  for (const [width, height] of sizes) {
    await page.setViewportSize({ width, height });
    for (const view of ["home", "plans", "account"]) {
      if (view === "plans") {
        await page.getByLabel("Chats").first().click();
        await page.locator(".drawer-account").click();
        await page.getByText("Plans", { exact: true }).first().click();
      }
      if (view === "account") await page.locator(".sheet-head .icon-btn").last().click();
      await page.waitForTimeout(350);
      const wide = await page.evaluate(() => {
        const limit = window.innerWidth;
        const over = [...document.querySelectorAll("body *")].filter((el) => {
          const box = el.getBoundingClientRect();
          return box.width > 0 && (box.right > limit + 1 || box.left < -1) && !el.closest(".drawer, .drawer-root:not(.open), .sheet:not(.in), .scrim:not(.in), #toasts, .snow");
        });
        return { scroll: document.documentElement.scrollWidth - limit, over: over.slice(0, 3).map((el) => `${el.tagName}.${el.className}`) };
      });
      assert.ok(wide.scroll <= 0, `${view} at ${width}: page scrolls sideways by ${wide.scroll}`);
      assert.deepEqual(wide.over, [], `${view} at ${width}: wider than the screen`);
    }
    await page.evaluate(() => document.querySelectorAll(".sheet").forEach((s) => s.remove()));
    await page.evaluate(() => document.querySelectorAll(".scrim").forEach((s) => s.remove()));
  }
  assert.deepEqual(page.problems, []);
});

// -- running them ---------------------------------------------------------------------------------------------------------

let failed = 0;
for (const profile of PROFILES) {
  for (const { name, fn } of scenarios) {
    const label = `${profile.name}: ${name}`;
    if (ONLY && !ONLY.test(label)) continue;
    const server = await startServer();
    const page = await openPage(profile, server, { host: !/plain browser/.test(name), signin: /cannot sign in/.test(name) ? "none" : /handed to the app/.test(name) ? "hold" : "app", store: /^the store app/.test(name),
      platform: /^the iOS app/.test(name) ? "ios" : undefined });
    const started = Date.now();
    try {
      page.on("response", (r) => r.url().includes("/api/wallet") && console.log(`     ${r.status()} ${r.url().replace(page.base, "")}`));
      const result = await fn(page, profile);
      console.log(`${result === "skipped" ? "skip" : "ok  "} ${label} (${Date.now() - started} ms)`);
    } catch (error) {
      failed++;
      console.log(`FAIL ${label}\n     ${String(error.stack ?? error).split("\n").slice(0, 6).join("\n     ")}`);
      if (SHOTS) await page.screenshot({ path: join(SHOTS, `FAIL-${profile.name}-${name.slice(0, 30).replace(/\W+/g, "-")}.png`) }).catch(() => {});
      if (server.log()) console.log(`     server log: ${server.log().slice(-600)}`);
      console.log(`     page: ${(await page.locator("body").innerText().catch(() => "")).replace(/\s+/g, " ").slice(0, 500)}`);
      console.log(`     problems: ${JSON.stringify(page.problems)}`);
    } finally {
      await page.context().close();
      await server.stop();
    }
  }
}
for (const browser of launched.values()) await browser.close();
console.log(failed ? `${failed} failed` : "all passed");
process.exit(failed ? 1 : 0);
