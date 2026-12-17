// An impatient person on a bad network, against the real cloud server with the scripted Kvist.
// Both pages are driven: the phone's (/m) and the web workspace (/workspace). They press twice, type while a message is on
// its way, lose the link in the middle of an answer, go back with a sheet open. Each probe has a server and a browser
// context of its own, so several run at once (JOBS, 4 by default).
//
//   PLAYWRIGHT_MODULE=<...>  CHROMIUM_EXECUTABLE=<chrome>  PYTHON=<python>  node impatient.mjs
//   ENGINE=webkit                     the engine of Safari and of every iPhone browser instead of Chromium
//   ONLY='<regex over probe names>'   runs a subset;   OUT=<dir>   keeps screenshots
import { spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const pw = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const SERVER = fileURLToPath(new URL("../server.py", import.meta.url));
const OUT = process.env.OUT;
const ONLY = process.env.ONLY ? new RegExp(process.env.ONLY) : null;
if (OUT) mkdirSync(OUT, { recursive: true });
const shot = (page, name) => OUT && page.screenshot({ path: join(OUT, name) });
/** A port nobody holds right now, as the system gives it. */
const freePort = () => new Promise((resolve, reject) => {
  const probe = createServer().once("error", reject).listen(0, "127.0.0.1", () => {
    const { port } = probe.address();
    probe.close(() => resolve(port));
  });
});

async function startServer() {
  const data = mkdtempSync(join(tmpdir(), "kvist-probe-"));
  const port = await freePort();
  const child = spawn(process.env.PYTHON || "python3", ["-u", SERVER, "--port", String(port), "--data", data], { stdio: ["ignore", "pipe", "pipe"] });
  let log = "";
  child.stderr.on("data", (c) => (log += c));
  const url = await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`no server: ${log.slice(-400)}`)), 30000);
    child.stdout.on("data", (c) => {
      const m = /READY (\S+)/.exec(String(c));
      if (m) { clearTimeout(timer); resolve(m[1]); }
    });
  });
  return { url, stop: async () => {
    const gone = new Promise((r) => child.once("exit", r));
    child.kill("SIGTERM");
    await Promise.race([gone, new Promise((r) => setTimeout(r, 5000))]);
    if (child.exitCode === null && child.signalCode === null) child.kill("SIGKILL");
    rmSync(data, { recursive: true, force: true });
  } };
}

// The page's sockets, so a probe can drop the link the way a phone losing its network does.
const holdSockets = () => {
  const Real = window.WebSocket;
  window.__sockets = [];
  window.WebSocket = class extends Real {
    constructor(...args) { super(...args); window.__sockets.push(this); }
  };
  window.__loads = Number(sessionStorage.getItem("loads") ?? 0) + 1;
  sessionStorage.setItem("loads", String(window.__loads));
};

const call = (page, path, method = "GET", body) => page.evaluate(async ([p, m, b]) => {
  const r = await fetch(p, { method: m, headers: { "X-Kvist-Client": "1", ...(b ? { "Content-Type": "application/json" } : {}) }, body: b ? JSON.stringify(b) : undefined });
  const text = await r.text();
  if (!r.ok) throw new Error(`${m} ${p}: ${r.status} ${text.slice(0, 200)}`);
  return text ? JSON.parse(text) : null;
}, [path, method, body]);

async function prepare(page, base) {
  await page.goto(`${base}/auth/github/login?next=%2Fm%2F`);
  await call(page, "/api/me/terms", "POST", { terms: true, privacy: true });
  await call(page, "/api/billing/dev/skip-checkout", "POST", { plan: "trial" });
  const other = (await call(page, "/api/model-providers")).find((p) => /other/i.test(JSON.stringify(p.label ?? p.name ?? p.id)));
  await call(page, "/api/model-key", "POST", { provider: other.id, key: "sk-test-12345678", base_url: "http://127.0.0.1:8799/v1", model: "fake-model", headers: {}, stream: true });
  return call(page, "/api/projects", "POST", { name: "demo", repo_url: "" });
}

const settled = async (page, id, want = ["done", "paused", "cancelled", "failed"]) => {
  for (let i = 0; i < 100; i++) {
    const task = await call(page, `/api/tasks/${id}`);
    if (want.includes(task.status)) return task;
    await page.waitForTimeout(150);
  }
  throw new Error(`task ${id} never became ${want}`);
};
const make = async (page, goal, want) => {
  const projects = await call(page, "/api/projects");
  const task = await call(page, "/api/tasks", "POST", { goal, project_id: projects[0].id });
  return want === null ? task : settled(page, task.id, want);
};
const UI = {
  m: { home: "/m/", session: (id) => `/m/s/${id}`, field: ".composer-input", send: ".composer .round", composer: ".composer" },
  w: { home: "/workspace/", session: (id) => `/workspace/s/${id}`, homeField: "#home .composer-input", homeSend: "#home .send", field: "#pane .composer-input", send: "#pane .send", composer: "#pane .composer" },
};
const open = async (page, ui, task) => {
  await page.goto(page.base + ui.session(task.public_id));
  await page.locator(ui.field).waitFor({ timeout: 10000 });
  await page.waitForTimeout(700);
};
const slowly = (page, glob, method, ms) => page.route(glob, async (route) => {
  if (route.request().method() === method) await new Promise((r) => setTimeout(r, ms));
  await route.continue().catch(() => {});
});
const refuse = (page, glob, method, status) => page.route(glob, (route) => route.request().method() === method
  ? route.fulfill({ status, contentType: "application/json", body: JSON.stringify({ error: { code: "internal", message: "Broken. / Сломалось." } }) }) : route.continue());

// -- probes: return {bug: boolean, saw: string} ------------------------------------------------------------------
const probes = [];
const both = (name, fn) => { probes.push({ name: `mobile: ${name}`, kind: "m", fn }); probes.push({ name: `web: ${name}`, kind: "w", fn }); };
const only = (kind, name, fn) => probes.push({ name: `${kind === "m" ? "mobile" : "web"}: ${name}`, kind, fn });

both("a double press on send on a slow network", async (page, ui) => {
  await page.goto(page.base + ui.home);
  const field = ui.homeField ?? ui.field, send = ui.homeSend ?? ui.send;
  await page.locator(field).fill("quick");
  await slowly(page, "**/api/tasks", "POST", 900);
  await page.locator(send).click();
  await page.locator(send).click({ timeout: 500, force: true }).catch(() => {});
  await page.waitForTimeout(3500);
  const n = (await call(page, "/api/tasks")).length;
  return { bug: n !== 1, saw: `${n} tasks created` };
});

only("m", "two messages one after another when the server makes no session", async (page, ui) => {
  await page.goto(page.base + ui.home);
  await page.route("**/api/tasks", async (route) => {
    if (route.request().method() !== "POST") return route.continue();
    await new Promise((r) => setTimeout(r, 900));
    return route.fulfill({ status: 500, contentType: "application/json", body: "{}" });
  });
  for (const text of ["first words", "second words"]) {
    await page.locator(ui.field).fill(text);
    await page.locator(ui.send).click();
    await page.waitForTimeout(100);
  }
  await page.waitForTimeout(1800);
  const now = await page.locator(ui.field).inputValue();
  return { bug: !now.includes("first words") || !now.includes("second words"), saw: `field holds ${JSON.stringify(now)}` };
});

both("words typed while the last message is being sent", async (page, ui) => {
  const task = await make(page, "quick");
  await open(page, ui, task);
  await slowly(page, "**/messages", "POST", 1200);
  await page.locator(ui.field).fill("quick");
  await page.locator(ui.send).click();
  await page.waitForTimeout(200);
  await page.locator(ui.field).fill("my next thought");
  await page.waitForTimeout(2500);
  const now = await page.locator(ui.field).inputValue();
  return { bug: now !== "my next thought", saw: `field holds ${JSON.stringify(now)}` };
});

both("a draft typed in one session, then another is opened", async (page, ui) => {
  const a = await make(page, "quick"), b = await make(page, "say");
  await open(page, ui, a);
  await page.locator(ui.field).fill("only for session A");
  if (ui === UI.m) {
    await page.getByLabel("Sessions").first().click();
    await page.locator(".drawer .session").filter({ hasText: "say" }).first().click();
  } else {
    await page.locator(".home-nav .rail-btn").focus();
    await page.locator(".drawer-sessions .task-row-title", { hasText: "say" }).first().click();
  }
  await page.waitForURL(new RegExp(b.public_id), { timeout: 5000 });
  await page.waitForTimeout(800);
  const now = await page.locator(ui.field).inputValue();
  return { bug: now !== "", saw: `session B's field holds ${JSON.stringify(now)}` };
});

both("a draft survives a reload", async (page, ui) => {
  const a = await make(page, "quick");
  await open(page, ui, a);
  await page.locator(ui.field).fill("a long half-written message");
  await page.reload();
  await page.locator(ui.field).waitFor();
  await page.waitForTimeout(800);
  const now = await page.locator(ui.field).inputValue();
  return { bug: now === "", saw: `field holds ${JSON.stringify(now)}` };
});

both("an answer to the agent's question that the server refuses", async (page, ui) => {
  const task = await make(page, "ask", ["waiting_for_user"]);
  await page.goto(page.base + ui.session(task.public_id));
  await page.locator(".dialog .btn.primary").waitFor({ timeout: 10000 });
  await refuse(page, "**/input", "POST", 503);
  await page.locator(".dialog .btn.primary").click();
  await page.waitForTimeout(1500);
  const n = await page.locator(".dialog").count();
  const status = (await call(page, `/api/tasks/${task.id}`)).status;
  return { bug: n === 0 && status === "waiting_for_user", saw: `${n} questions on screen, the task is ${status}` };
});

both("the first message when the server answers 500", async (page, ui) => {
  await page.goto(page.base + ui.home);
  const field = ui.homeField ?? ui.field;
  await page.locator(field).fill("an important long task");
  await refuse(page, "**/api/tasks", "POST", 500);
  await page.locator(ui.homeSend ?? ui.send).click();
  await page.waitForTimeout(1500);
  const values = await page.locator(".composer-input:visible").evaluateAll((els) => els.map((e) => e.value));
  return { bug: !values.includes("an important long task"), saw: `visible fields hold ${JSON.stringify(values)} at ${new URL(page.url()).pathname}` };
});

both("one failed background request", async (page, ui) => {
  const task = await make(page, "quick");
  await open(page, ui, task);
  await page.locator(ui.field).fill("half-written");
  let failed = false;
  await page.route("**/api/{tasks,machines,ledger}", (route) => {
    if (failed) return route.continue();
    failed = true;
    return route.abort("internetdisconnected");
  });
  // The phone page polls every 30 s, so coming back to the tab is what asks there.
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  for (let i = 0; i < 80 && !failed; i++) await page.waitForTimeout(250);
  await page.waitForTimeout(4000);
  const loads = await page.evaluate(() => window.__loads);
  const now = await page.locator(ui.field).inputValue().catch(() => "(no field)");
  return { bug: now !== "half-written", saw: `request failed: ${failed}; page loads ${loads}; field holds ${JSON.stringify(now)}` };
});

both("the link drops for a moment while typing", async (page, ui) => {
  const task = await make(page, "quick");
  await open(page, ui, task);
  await page.locator(ui.field).click();
  await page.keyboard.type("hello ");
  await page.evaluate(() => window.__sockets.forEach((s) => s.close()));
  await page.waitForTimeout(250);
  const hidden = !(await page.locator(ui.field).isVisible());
  await page.keyboard.type("world");
  await shot(page, `link-${ui === UI.m ? "mobile" : "web"}.png`);
  await page.waitForTimeout(2500);
  const now = await page.locator(ui.field).inputValue();
  return { bug: hidden || now !== "hello world", saw: `field hidden: ${hidden}; holds ${JSON.stringify(now)}` };
});

both("the link drops while the answer is being written", async (page, ui) => {
  const task = await make(page, "quick");
  await open(page, ui, task);
  await page.locator(ui.field).fill("steps");
  await page.locator(ui.send).click();
  await page.waitForFunction(() => [...document.querySelectorAll(".item-reply")].some((e) => e.innerText.includes("I read both")), null, { timeout: 12000 });
  await page.evaluate(() => {
    window.__seen = [];
    const look = () => { const e = [...document.querySelectorAll(".item-reply")].at(-1); if (e) window.__seen.push(e.innerText); };
    window.__timer = setInterval(look, 40);
    window.__sockets.forEach((s) => s.close());
  });
  await page.waitForTimeout(3500);
  const seen = [...new Set(await page.evaluate(() => window.__seen))];
  const torn = seen.filter((s) => s.trim() && !"I read both files and wrote hello.txt with one line.".startsWith(s.trim()));
  return { bug: torn.length > 0, saw: torn.length ? `torn text on screen: ${JSON.stringify(torn[0])}` : `whole text only (${seen.length} states)` };
});

both("a second message right after the first", async (page, ui) => {
  await page.goto(page.base + ui.home);
  await page.locator(ui.homeField ?? ui.field).fill("slow 2");
  await page.locator(ui.homeSend ?? ui.send).click();
  await page.waitForURL(/\/s\//, { timeout: 8000 });
  await page.locator(ui.field).fill("say");
  await page.locator(ui.send).click();
  await page.waitForTimeout(500);
  const toast = await page.locator("#toasts, .toasts, .toast").allInnerTexts();
  await page.waitForTimeout(800);
  const id = (await call(page, "/api/tasks"))[0].id;
  const users = (await call(page, `/api/tasks/${id}/events`)).events.filter((e) => e.event.type === "user").length;
  return { bug: users < 2, saw: `${users} of 2 messages reached the server; toast ${JSON.stringify(toast.join(" ").trim())}` };
});

only("m", "sending before the session has loaded", async (page, ui) => {
  const task = await make(page, "quick");
  await slowly(page, "**/api/sessions/*", "GET", 2500);
  await page.goto(page.base + ui.session(task.public_id));
  await page.locator(ui.field).fill("say");
  await page.locator(ui.send).click();
  await page.waitForTimeout(400);
  const toast = await page.locator("#toasts").innerText();
  return { bug: toast.trim() !== "", saw: `toast ${JSON.stringify(toast)}` };
});

only("m", "the browser's back with a sheet open", async (page, ui) => {
  const task = await make(page, "quick");
  await page.goto(page.base + ui.home);
  await page.getByLabel("Sessions").first().click();
  await page.locator(".drawer .session").first().click();
  await page.waitForURL(new RegExp(task.public_id));
  await page.getByLabel("More").click();
  await page.locator(".sheet.in").waitFor();
  await page.goBack();
  await page.waitForTimeout(700);
  const n = await page.locator(".sheet").count();
  return { bug: n > 0 || !page.url().includes(task.public_id), saw: `${n} sheets open, address ${new URL(page.url()).pathname}` };
});

both("the files the agent made can be fetched", async (page, ui) => {
  const task = await make(page, "files");
  await open(page, ui, task);
  const n = await page.locator(".file-card").count();
  await shot(page, `files-${ui === UI.m ? "mobile" : "web"}.png`);
  const download = page.waitForEvent("download");
  await page.locator(".file-card button").first().click();
  const name = (await download).suggestedFilename();
  return { bug: n !== 3 || name !== "notes2.txt", saw: `${n} file cards for 3 files; the first saved as ${name}` };
});

only("w", "Escape in an open menu while the agent works", async (page, ui) => {
  const task = await make(page, "hang", ["running"]);
  await open(page, ui, task);
  await page.locator(ui.field).click();
  await page.keyboard.type("/me");
  await page.waitForTimeout(300);
  await page.keyboard.press("Escape");
  await page.waitForTimeout(1500);
  const status = (await call(page, `/api/tasks/${task.id}`)).status;
  return { bug: status !== "running", saw: `the task is ${status}` };
});

only("w", "Ctrl+C on words selected in the field while the agent works", async (page, ui) => {
  const task = await make(page, "hang", ["running"]);
  await open(page, ui, task);
  await page.locator(ui.field).fill("copy me");
  await page.locator(ui.field).selectText();
  await page.keyboard.press("Control+c");
  await page.waitForTimeout(1500);
  const status = (await call(page, `/api/tasks/${task.id}`)).status;
  return { bug: status !== "running", saw: `the task is ${status}` };
});

only("w", "sending before the account has loaded", async (page, ui) => {
  await slowly(page, "**/api/ledger", "GET", 1500);
  await page.goto(page.base + ui.home);
  await page.locator(ui.homeField).fill("quick");
  await page.locator(ui.homeSend).click();
  await page.locator(ui.homeSend).click();
  await page.waitForTimeout(4000);
  const n = (await call(page, "/api/tasks")).length;
  return { bug: n !== 1, saw: `${n} tasks created, at ${new URL(page.url()).pathname}` };
});

both("Kvist's own question, answered in the person's words", async (page, ui) => {
  const task = await make(page, "question", ["waiting_for_user"]);
  await open(page, ui, task);
  const card = page.locator(".q-card, .ask");
  await card.waitFor();
  const described = await card.locator("small").count();
  await shot(page, `question-${ui === UI.m ? "mobile" : "web"}.png`);
  await page.locator(ui.field).fill("none of these");
  await page.locator(ui.send).click();
  await page.getByText("I heard: none of these.").waitFor();
  const kept = async () => (await page.locator(".item-question").innerText()).replace(/\s+/g, " ").trim();
  const first = await kept();
  await page.reload();
  await page.locator(".item-question").waitFor();
  await page.waitForTimeout(500);
  await shot(page, `answered-${ui === UI.m ? "mobile" : "web"}.png`);
  const right = "Which bug would you fix last? none of these";
  return { bug: described !== 2 || first !== right || await kept() !== right || await card.count() > 0, saw: `${described} descriptions; kept ${JSON.stringify(await kept())}` };
});

both("an answer picked in the question's card", async (page, ui) => {
  const task = await make(page, "question", ["waiting_for_user"]);
  await open(page, ui, task);
  await page.locator(".q-option, .ask-row", { hasText: "nobody can repeat" }).click();
  await page.getByText("I heard: The one nobody can repeat.").waitFor();
  // The card sinks away in a fifth of a second.
  await page.waitForTimeout(400);
  return { bug: await page.locator(".q-card, .ask").count() > 0, saw: "answered with one press" };
});

both("an approval nobody answered: it leaves the session and waits in a notice", async (page, ui) => {
  const task = await make(page, "danger 6", ["waiting_for_user"]);
  // Not open(): that waits for the field, and an approval stands in its place.
  await page.goto(page.base + ui.session(task.public_id));
  await page.locator(".dialog").waitFor({ timeout: 4000 }).catch(() => {});
  await page.waitForTimeout(400);
  const asked = await page.locator(".dialog").count();
  await shot(page, `approval-${ui === UI.m ? "mobile" : "web"}.png`);
  await settled(page, task.id);
  await page.waitForTimeout(400);
  const stayed = await page.locator(".dialog").count();
  await page.goto(page.base + ui.home);
  const notice = page.locator(".left-card, .notice");
  await notice.waitFor();
  await page.waitForTimeout(400);
  await shot(page, `left-${ui === UI.m ? "mobile" : "web"}.png`);
  // On the phone the notice opens into a sheet with the command and the two answers.
  if (ui === UI.m) await notice.click();
  const asks = ui === UI.m ? page.locator(".sheet .approve") : notice;
  await asks.waitFor();
  await page.waitForTimeout(400);
  const words = (await asks.innerText()).replace(/\s+/g, " ");
  if (ui === UI.m) await shot(page, "sheet-mobile.png");
  await asks.getByText(ui === UI.m ? "Run" : "Allow", { exact: true }).click();
  await notice.waitFor({ state: "detached" });
  await page.goto(page.base + ui.session(task.public_id));
  await page.getByText("Ran rm -rf build as allowed.").waitFor();
  const after = await page.locator(".left-card, .notice, .dialog").count();
  return { bug: asked !== 1 || stayed !== 0 || !/rm -rf build/.test(words) || after !== 0, saw: `asked ${asked}, after its time ${stayed}; the notice says ${JSON.stringify(words)}; then ${after} left` };
});

both("a session that finishes elsewhere says so", async (page, ui) => {
  await page.goto(page.base + ui.home);
  await page.locator(ui.homeField ?? ui.field).waitFor();
  const task = await make(page, "slow 4", null);
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  const notice = page.locator(".left-card, .notice");
  await notice.waitFor({ timeout: 20000 });
  await page.waitForTimeout(400);
  await shot(page, `ready-${ui === UI.m ? "mobile" : "web"}.png`);
  await (ui === UI.m ? notice : notice.locator(".left-title")).click();
  await page.getByText("Done: wrote hello.txt.").waitFor();
  return { bug: !page.url().includes(task.public_id) || await notice.count() > 0, saw: `opened ${new URL(page.url()).pathname}` };
});

only("w", "narrow windows", async (page, ui) => {
  const task = await make(page, "steps");
  await open(page, ui, task);
  const wide = [];
  for (const width of [1024, 768, 600, 390]) {
    await page.setViewportSize({ width, height: 800 });
    await page.waitForTimeout(350);
    const over = await page.evaluate(() => {
      const w = document.documentElement.clientWidth;
      return [...document.querySelectorAll("body *")].filter((e) => e.checkVisibility?.({ opacityProperty: true }) && e.getBoundingClientRect().width && (e.getBoundingClientRect().right > w + 1))
        .slice(0, 3).map((e) => `${e.tagName.toLowerCase()}.${e.getAttribute("class") ?? ""}`);
    });
    await shot(page, `web-${width}.png`);
    if (over.length) wide.push(`${width}: ${over.join(", ")}`);
  }
  return { bug: wide.length > 0, saw: wide.join("; ") || "everything fits" };
});

both("the question's card survives a background refresh", async (page, ui) => {
  const task = await make(page, "ask", ["waiting_for_user"]);
  await page.goto(page.base + ui.session(task.public_id));
  await page.locator(".dialog .btn.primary").waitFor({ timeout: 10000 });
  await page.evaluate(() => { document.querySelector(".dialog").dataset.mark = "same"; document.dispatchEvent(new Event("visibilitychange")); });
  await page.waitForTimeout(3500);
  const same = await page.locator('.dialog[data-mark="same"]').count();
  return { bug: same !== 1, saw: same ? "the same card" : "the card was made again: typed words are gone" };
});

both("the page is opened in the middle of an answer", async (page, ui) => {
  const task = await make(page, "quick");
  await page.addInitScript(() => {
    window.__seen = [];
    setInterval(() => document.querySelectorAll(".item-reply").forEach((e) => window.__seen.push(e.innerText.trim())), 30);
  });
  await page.goto(page.base + ui.home);
  await call(page, `/api/tasks/${task.id}/messages`, "POST", { text: "steps" });
  for (let i = 0; i < 200; i++) {
    const { events } = await call(page, `/api/tasks/${task.id}/events`);
    if (events.filter((e) => e.event.type === "action_result").length >= 4) break;
    await page.waitForTimeout(30);
  }
  await page.waitForTimeout(350);
  await page.goto(page.base + ui.session(task.public_id));
  await page.waitForTimeout(3000);
  const seen = [...new Set(await page.evaluate(() => window.__seen))].filter((s) => s && !s.startsWith("Done"));
  const torn = seen.filter((s) => !"I read both files and wrote hello.txt with one line.".startsWith(s));
  return { bug: torn.length > 0, saw: `states: ${JSON.stringify(seen.slice(0, 4))}` };
});

// -- run ------------------------------------------------------------------------------------------------------------
const ENGINE = process.env.ENGINE || "chromium";
const browser = await pw[ENGINE].launch(ENGINE === "chromium" && process.env.CHROMIUM_EXECUTABLE ? { executablePath: process.env.CHROMIUM_EXECUTABLE } : {});
const results = [];
async function run(probe) {
  let server, context;
  const started = Date.now();
  const row = { name: probe.name };
  try {
    server = await startServer();
    context = await browser.newContext(probe.kind === "m" ? { ...pw.devices[ENGINE === "webkit" ? "iPhone 14" : "Pixel 7"], locale: "en-US" } : { viewport: { width: 1280, height: 800 }, locale: "en-US" });
    await context.addInitScript(holdSockets);
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", (e) => errors.push(e.message));
    page.setDefaultTimeout(12000);
    page.base = server.url;
    await prepare(page, server.url);
    Object.assign(row, await probe.fn(page, UI[probe.kind]));
    if (errors.length) row.errors = [...new Set(errors)];
  } catch (error) {
    row.broken = String(error.message).split("\n").slice(0, 3).join(" | ");
  } finally {
    await context?.close().catch(() => {});
    await server?.stop();
  }
  row.ms = Date.now() - started;
  results.push(row);
}
const queue = probes.filter((p) => !ONLY || ONLY.test(p.name));
await Promise.all(Array.from({ length: Number(process.env.JOBS ?? 4) }, async () => { while (queue.length) await run(queue.shift()); }));
await browser.close();
for (const r of results.sort((a, b) => a.name.localeCompare(b.name))) {
  console.log(`${r.broken ? "PROBE?" : r.bug ? "BUG   " : "ok    "} ${r.name} (${r.ms} ms)\n         ${r.broken ?? r.saw}${r.errors ? `\n         page errors: ${r.errors.join("; ")}` : ""}`);
}
process.exit(results.some((r) => r.bug || r.broken || r.errors) ? 1 : 0);
