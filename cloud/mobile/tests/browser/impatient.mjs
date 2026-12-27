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
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

import { freePort, patient } from "./common.mjs";

const pw = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const SERVER = fileURLToPath(new URL("../server.py", import.meta.url));
const OUT = process.env.OUT;
const ONLY = process.env.ONLY ? new RegExp(process.env.ONLY) : null;
if (OUT) mkdirSync(OUT, { recursive: true });
const shot = (page, name) => OUT && page.screenshot({ path: join(OUT, name) });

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
// `fresh`: the account is not signed in yet; `init`: [script, argument] put into the page before its own code;
// `onDisk`: an ordinary profile. The usual one here is a private window, where WebKit stores no files at all.
const only = (kind, name, fn, options = {}) => probes.push({ name: `${kind === "m" ? "mobile" : "web"}: ${name}`, kind, fn, ...options });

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
    await page.getByLabel("Chats").first().click();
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
  await page.getByLabel("Chats").first().click();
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

// -- the first path on the phone: consent, files, starters, the time running out, paying ------------------------------

const changing = (page, glob, change) => page.route(glob, async (route) => {
  const response = await route.fetch();
  await route.fulfill({ response, json: change(await response.json()) });
});
const outOfTime = (sub) => ({ ...sub, status: "trialing", plan: "trial", balance_seconds: 0, work_seconds_left: 0, plan_seconds: 4500, coef: 5,
  trial_summary: { tasks_done: 3, files_made: 4, work_seconds: 900 } });
const openSheets = (page) => page.locator(".sheet:not(.leaving)").count();
const said = (page) => page.locator("#toasts").innerText();
const comeBack = (page) => page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
const documents = (page) => page.locator("input[type=file][accept*='.xlsx'], input[type=file][data-kind=document]");
const csv = (name) => ({ name, mimeType: "text/csv", buffer: Buffer.from("a;b\n1;2\n") });
const isUpload = (request) => /\/api\/projects\/[^/]+\/files$/.test(request.url()) && request.method() === "POST";

/** The phone app around the page: `pay` hands back a wallet's token after `payMs`, everything else is written down. */
const phoneApp = (payMs) => {
  window.__host = [];
  window.KvistHost = { platform: "android", call(id, name, json) {
    window.__host.push({ name, args: JSON.parse(json) });
    const answer = name === "wallets" ? ["google_pay"] : name === "pay" ? { token: JSON.stringify({ id: "tok_goodGooglePayToken01", object: "token", type: "card" }) } : null;
    setTimeout(() => window.__kvistReply(id, JSON.stringify(answer)), name === "pay" ? payMs : 10);
  } };
};
const hostCalls = (page, name) => page.evaluate((n) => window.__host.filter((c) => c.name === n).length, name);

/** Ways to pay as the live server has them: this stand sells through the wallet and the development path only. */
const PAY_PAGE = "https://pay.test/";
async function sellByCard(page) {
  await changing(page, "**/api/billing/config", (config) => ({ ...config, enabled: true, dev: false, suggested_country: "RU",
    charge: { currency: "RUB", methods: [2, 11, 12, 13], prices: { start: "1290", pro: "3390", max: "8490", hours: "390" } } }));
  await page.context().route(`${PAY_PAGE}**`, (route) => route.fulfill({ contentType: "text/html", body: "<h1>Bank</h1>" }));
  const asked = [];
  await page.route("**/api/billing/checkout", async (route) => {
    asked.push(route.request().postDataJSON());
    await new Promise((r) => setTimeout(r, 900));
    await route.fulfill({ json: { redirect: `${PAY_PAGE}1` } });
  });
  return asked;
}

only("m", "the consent boxes: a slow answer, two presses, an answer lost on the way", async (page, ui) => {
  await page.goto(`${page.base}/auth/github/login?next=%2Fm%2F`);
  await page.locator("#t1").check();
  await page.locator("#t2").check();
  let posts = 0;
  await page.route("**/api/me/terms", async (route) => {
    posts += 1;
    const response = await route.fetch();
    await new Promise((r) => setTimeout(r, 900));
    return posts === 1 ? route.abort("internetdisconnected") : route.fulfill({ response });
  });
  const start = page.locator(".gate .btn.primary");
  await start.dblclick();
  await page.waitForTimeout(400);
  const waiting = await start.innerText();
  await page.waitForTimeout(1200);
  const problem = await said(page);
  await start.click();
  await page.locator(ui.field).waitFor();
  return { bug: posts !== 2 || waiting === "Start" || !/connection/i.test(problem), saw: `${posts} requests for 2 tries; while waiting the button says ${JSON.stringify(waiting)}; then ${JSON.stringify(problem)}` };
}, { fresh: true });

only("m", "the sign-in screen when the network drops in the middle", async (page) => {
  let lost = false;
  await page.route("**/api/auth/config", (route) => {
    if (lost) return route.continue();
    lost = true;
    return route.abort("internetdisconnected");
  });
  await page.goto(`${page.base}/m/`);
  await page.waitForTimeout(1200);
  const first = (await page.locator("#screen").innerText()).replace(/\s+/g, " ");
  const again = page.getByText("Try again", { exact: true });
  if (await again.count()) await again.click();
  await page.getByText("Try it free with Google").waitFor({ timeout: 4000 }).catch(() => {});
  const google = await page.getByText("Try it free with Google").count();
  return { bug: /GitHub/.test(first) || google !== 1, saw: `${JSON.stringify(first.slice(0, 120))}; Google offered after a second try: ${google}` };
}, { fresh: true });

only("m", "a slow first load says that it is loading", async (page, ui) => {
  await slowly(page, "**/api/me", "GET", 3000);
  await page.goto(page.base + ui.home);
  await page.waitForTimeout(1500);
  const words = (await page.locator("body").innerText()).trim();
  await page.locator(ui.field).waitFor();
  return { bug: !words, saw: `after 1.5 s the screen says ${JSON.stringify(words)}` };
});

only("m", "the plan could not be read while loading", async (page, ui) => {
  let lost = false;
  await page.route("**/api/billing/subscription", (route) => {
    if (lost) return route.continue();
    lost = true;
    return route.abort("internetdisconnected");
  });
  await page.goto(page.base + ui.home);
  await page.waitForTimeout(1500);
  const first = (await page.locator("#screen").innerText()).replace(/\s+/g, " ");
  const again = page.getByText("Try again", { exact: true });
  if (await again.count()) await again.click();
  await page.locator(ui.field).waitFor();
  return { bug: /plan/i.test(first), saw: JSON.stringify(first.slice(0, 160)) };
});

only("m", "a double press on the banner that opens the time-up sheet", async (page, ui) => {
  await changing(page, "**/api/billing/subscription", outOfTime);
  await page.goto(page.base + ui.home);
  await page.locator(".banner-action").dblclick();
  await page.waitForTimeout(900);
  const n = await openSheets(page);
  const title = n ? await page.locator(".sheet:not(.leaving) .sheet-title").last().innerText() : "";
  await shot(page, "time-up.png");
  return { bug: n !== 1 || !/trial time is up/.test(title), saw: `${n} sheets open, ${JSON.stringify(title)}` };
});

only("m", "a Remote customer works without hours and can buy a pack for Kvist's own models", async (page, ui) => {
  await changing(page, "**/api/billing/subscription", (sub) => ({ ...sub, status: "active", plan: "remote", unmetered: true, own_machine: true, balance_seconds: 0, work_seconds_left: 0, plan_seconds: 0 }));
  await page.goto(page.base + ui.home);
  await page.getByLabel("Chats").first().click();
  await page.locator(".drawer-account").click();
  await page.locator(".sheet .card.hours .btn", { hasText: "Buy hours" }).click({ timeout: 3000 }).catch(() => {});
  const pack = await page.locator(".sheet-title", { hasText: "Buy hours" }).count();
  for (let i = 0; i < 3 && await openSheets(page); i += 1) {
    await page.keyboard.press("Escape");
    await page.waitForTimeout(400);
  }
  await page.locator(ui.field).fill("quick");
  await page.locator(ui.send).click();
  await page.waitForTimeout(1500);
  const n = (await call(page, "/api/tasks")).length;
  return { bug: pack !== 1 || n !== 1, saw: `the pack is on sale: ${pack}; ${n} tasks started, ${await openSheets(page)} sheets open` };
});

only("m", "the time-up sheet names one price, whichever country is chosen", async (page, ui) => {
  await changing(page, "**/api/billing/subscription", outOfTime);
  await changing(page, "**/api/billing/config", (config) => ({ ...config, enabled: true, dev: false, suggested_country: "RU",
    charge: { currency: "RUB", methods: [2], prices: { start: "1290" } }, finik: { currency: "KGS", prices: { start: "1390" } } }));
  await page.goto(page.base + ui.home);
  await page.locator(".banner-action").click();
  await page.locator(".sheet.in").waitFor();
  const words = async () => (await page.locator(".sheet.in").innerText()).replace(/\s+/g, " ");
  const russia = await words();
  await page.locator(".pay-countries button").first().click();
  const kyrgyzstan = await words();
  return { bug: !/1 290 ₽/.test(russia) || /сом/.test(russia) || !/1 390 сом/.test(kyrgyzstan) || /₽/.test(kyrgyzstan), saw: JSON.stringify([russia.slice(-120), kyrgyzstan.slice(-120)]) };
});

only("m", "the time-up sheet over a task that is finished", async (page, ui) => {
  const task = await make(page, "quick");
  await changing(page, "**/api/billing/subscription", (sub) => ({ ...outOfTime(sub), trial_summary: { tasks_done: 0, files_made: 0, work_seconds: 0 } }));
  await open(page, ui, task);
  await page.locator(ui.field).fill("and one more thing");
  await page.locator(ui.send).click();
  await page.locator(".sheet.in").waitFor();
  const words = (await page.locator(".sheet.in").innerText()).replace(/\s+/g, " ");
  const kept = await page.locator(ui.field).inputValue();
  return { bug: /is paused|did 0 tasks/.test(words) || kept !== "and one more thing", saw: `${JSON.stringify(words.slice(0, 200))}; the box holds ${JSON.stringify(kept)}` };
});

only("m", "the time-up sheet closed by Back does not come again with a reload, and the way to pay stays", async (page, ui) => {
  const task = await make(page, "quick");
  await changing(page, "**/api/billing/subscription", outOfTime);
  await changing(page, `**/api/sessions/${task.public_id}`, (one) => ({ ...one, status: "paused", reason: "hours_exhausted", paused_at: "2026-12-20T10:00:00Z" }));
  await page.goto(page.base + ui.home);
  await page.getByLabel("Chats").first().click();
  await page.locator(".drawer .session").first().click();
  await page.locator(".sheet.in").waitFor();
  await page.goBack();
  await page.waitForTimeout(500);
  const closed = await openSheets(page);
  await page.reload();
  await page.locator(".banner-action").waitFor();
  await page.waitForTimeout(1200);
  const again = await openSheets(page);
  return { bug: closed !== 0 || again !== 0 || !page.url().includes(task.public_id), saw: `after Back ${closed} sheets, after a reload ${again}, at ${new URL(page.url()).pathname}` };
});

only("m", "six files picked at once for a sleeping computer all arrive, and the message with them stands once", async (page, ui) => {
  await make(page, "quick");
  const [machine] = await call(page, "/api/machines");
  await call(page, `/api/machines/${machine.id}/sleep`, "POST");
  for (let i = 0; i < 40 && (await call(page, "/api/machines"))[0].display_status !== "asleep"; i += 1) await page.waitForTimeout(250);
  await page.goto(page.base + ui.home);
  // They all wait for the computer to wake, and the server holds four of one person at a time.
  await documents(page).setInputFiles([1, 2, 3, 4, 5, 6].map((n) => csv(`list${n}.csv`)));
  await page.waitForFunction(() => !document.querySelector(".filechip.busy"), null, { timeout: 30000 });
  const chips = await page.locator(".filechip").allInnerTexts();
  const problem = await said(page);
  await page.locator(ui.field).fill("say");
  await page.locator(ui.send).click();
  await page.waitForURL(/\/s\//);
  await page.waitForTimeout(1500);
  const bubbles = await page.locator(".item-user").allInnerTexts();
  await shot(page, "files-sent.png");
  return { bug: chips.length !== 6 || chips.some((c) => !/KB/.test(c)) || problem !== "" || bubbles.length !== 1 || !/list6\.csv/.test(bubbles[0]),
    saw: `${chips.length} chips, ${JSON.stringify(problem)}; bubbles ${JSON.stringify(bubbles)}` };
});

only("m", "the network is gone for a while, then the phone is back on it", async (page, ui) => {
  const task = await make(page, "quick");
  let down = false;
  await page.routeWebSocket(/\/stream/, (socket) => (down ? socket.close() : socket.connectToServer()));
  await open(page, ui, task);
  down = true;
  await page.evaluate(() => window.__sockets.forEach((s) => s.close()));
  await page.waitForTimeout(8000);
  const said = await page.locator(".banner").innerText();
  down = false;
  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  await page.waitForTimeout(1500);
  const left = await page.locator(".banner").count();
  return { bug: !/reconnecting/i.test(said) || left !== 0, saw: `${JSON.stringify(said)}; 1.5 s after the network is back ${left} banners` };
});

only("m", "a file taken back while it is being sent", async (page, ui) => {
  const ended = [];
  page.on("requestfailed", (request) => isUpload(request) && ended.push("stopped"));
  await slowly(page, "**/api/projects/*/files", "POST", 2500);
  await page.goto(page.base + ui.home);
  await documents(page).setInputFiles(csv("wrong.csv"));
  await page.locator(".filechip.busy").waitFor();
  await shot(page, "file-sending.png");
  await page.locator(ui.field).fill("quick");
  const early = await page.locator(ui.send).isEnabled();
  await page.locator(".filechip-x").click();
  await page.waitForTimeout(400);
  const now = await page.locator(ui.send).isEnabled();
  return { bug: early || !now || ended.length !== 1 || await page.locator(".filechip").count() !== 0, saw: `send before ${early}, after ${now}; the request ${ended[0] ?? "went on"}` };
});

only("m", "a file too large, a file of another kind and a name the server refuses each say why", async (page, ui) => {
  await page.goto(page.base + ui.home);
  await documents(page).setInputFiles({ name: "big.pdf", mimeType: "application/pdf", buffer: Buffer.alloc(20 * 1024 * 1024 + 1, 32) });
  const large = await said(page);
  await page.evaluate(() => document.getElementById("toasts").replaceChildren());
  await documents(page).setInputFiles({ name: "contract.exe", mimeType: "application/octet-stream", buffer: Buffer.from("x") });
  const other = await said(page);
  await page.evaluate(() => document.getElementById("toasts").replaceChildren());
  await documents(page).setInputFiles(csv(`${"x".repeat(130)}.csv`));
  await page.locator(".toast.error").waitFor();
  const name = await said(page);
  return { bug: !/20 MB/.test(large) || !/contract\.exe: .*another kind/.test(other) || !/name/i.test(name) || await page.locator(".filechip").count() !== 0,
    saw: JSON.stringify([large, other, name]) };
});

only("m", "the link is lost while a file is being sent", async (page, ui) => {
  await page.goto(page.base + ui.home);
  let tries = 0;
  await page.route("**/api/projects/*/files", (route) => (tries += 1) === 1 ? route.abort("internetdisconnected") : route.continue());
  await documents(page).setInputFiles(csv("report.csv"));
  await page.locator(".toast.error").waitFor();
  const kept = await page.locator(".filechip").count();
  const words = await said(page);
  await shot(page, "file-not-sent.png");
  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  await page.locator(".filechip small", { hasText: "KB" }).waitFor({ timeout: 5000 }).catch(() => {});
  const done = await page.locator(".filechip small", { hasText: "KB" }).count();
  return { bug: kept !== 1 || done !== 1, saw: `the chip stays: ${kept}, ${JSON.stringify(words)}; arrived when the link was back: ${done}` };
});

only("m", "send pressed over and over while a file is on its way", async (page, ui) => {
  let uploads = 0;
  page.on("request", (request) => (uploads += isUpload(request) ? 1 : 0));
  await slowly(page, "**/api/projects/*/files", "POST", 1500);
  await page.goto(page.base + ui.home);
  await documents(page).setInputFiles(csv("report.csv"));
  await page.locator(ui.field).fill("quick");
  for (let i = 0; i < 12; i += 1) {
    await page.locator(ui.send).click({ force: true, timeout: 500 }).catch(() => {});
    await page.waitForTimeout(200);
  }
  await page.waitForTimeout(1500);
  const n = (await call(page, "/api/tasks")).length;
  return { bug: n !== 1 || uploads !== 1, saw: `${n} tasks, ${uploads} uploads` };
});

only("m", "a photo, a file and words, and then the page is loaded again", async (page, ui) => {
  await page.goto(page.base + ui.home);
  const dot = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==", "base64");
  await page.locator("input[type=file]").first().setInputFiles({ name: "receipt.png", mimeType: "image/png", buffer: dot });
  await documents(page).setInputFiles(csv("report.csv"));
  await page.locator(ui.field).fill("put these together");
  await page.locator(".thumb").waitFor();
  await page.locator(".filechip small", { hasText: "KB" }).waitFor();
  await page.waitForTimeout(700);
  await page.reload();
  await page.locator(ui.field).waitFor();
  await page.waitForTimeout(700);
  const [photos, files, words] = [await page.locator(".thumb").count(), await page.locator(".filechip").count(), await page.locator(ui.field).inputValue()];
  return { bug: photos !== 1 || files !== 1 || words !== "put these together", saw: `${photos} photos, ${files} files, ${JSON.stringify(words)}` };
}, { onDisk: true });

only("m", "a file that fails while another chat is open does not lock the box", async (page, ui) => {
  const task = await make(page, "quick");
  await page.goto(page.base + ui.home);
  await page.route("**/api/projects/*/files", async (route) => {
    await new Promise((r) => setTimeout(r, 1800));
    await route.fulfill({ status: 502, json: { error: { code: "upload_failed", message: "No. / Нет." } } }).catch(() => {});
  });
  await documents(page).setInputFiles(csv("report.csv"));
  await page.locator(ui.field).fill("quick");
  await page.getByLabel("Chats").first().click();
  await page.locator(".drawer .session").first().click();
  await page.waitForURL(new RegExp(task.public_id));
  await page.waitForTimeout(2200);
  await page.goBack();
  await page.waitForTimeout(700);
  const busy = await page.locator(".filechip.busy").count();
  const can = await page.locator(ui.send).isEnabled();
  return { bug: busy > 0 || !can, saw: `chips still sending: ${busy}; send works: ${can}` };
});

only("m", "a starter line never eats the person's own words", async (page, ui) => {
  // The whole screen of an installed app: with Safari's bars a second line in the field already hides the starters.
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(page.base + ui.home);
  await page.locator(ui.field).fill("my own long words");
  await page.locator(".starter").first().dblclick();
  const first = await page.locator(ui.field).inputValue();
  await page.locator(".starter").nth(1).click();
  const second = await page.locator(ui.field).inputValue();
  const line = await page.locator(".starter").nth(1).innerText();
  await page.locator(ui.field).fill("");
  await page.locator(".starter").nth(1).click();
  await page.locator(".starter").first().click();
  const plain = await page.locator(ui.field).inputValue();
  const only1 = (await page.locator(".starter").first().innerText()).trim();
  return { bug: !first.startsWith("my own long words") || second !== `my own long words\n\n${line.trim()}` || plain !== only1, saw: JSON.stringify([first, second, plain]) };
});

only("m", "a built-in model that is refused, then one that is taken, seen from Advanced", async (page, ui) => {
  await page.goto(page.base + ui.home);
  await page.getByLabel("Chats").first().click();
  await page.locator(".drawer-account").click();
  await page.getByText("Advanced", { exact: true }).click();
  const row = page.locator(".sheet .row", { hasText: /^Model/ }).first();
  const before = await row.innerText();
  await row.click();
  let refusing = true;
  await page.route("**/api/model", (route) => refusing ? route.fulfill({ status: 403, json: { error: { code: "region_locked", message: "Not here. / Не здесь." } } }) : route.continue());
  const pick = page.locator(".pick-row[aria-pressed=false]").first();
  const name = await pick.locator(".pick-name").innerText();
  await pick.dblclick();
  await page.locator(".toast.error").waitFor();
  const stays = await page.locator(".pick").count();
  refusing = false;
  await pick.click();
  await page.locator(".pick").waitFor({ state: "detached" });
  const after = await row.innerText();
  return { bug: stays !== 1 || !after.includes(name), saw: `${JSON.stringify(before)} -> ${JSON.stringify(after)} after picking ${name}` };
});

only("m", "the machine's button in Advanced after the server refused it", async (page, ui) => {
  await page.goto(page.base + ui.home);
  await make(page, "quick");
  await page.reload();
  await page.getByLabel("Chats").first().click();
  await page.locator(".drawer-account").click();
  await page.getByText("Advanced", { exact: true }).click();
  const button = page.locator(".sheet .row.static .btn", { hasText: /sleep|wake/i });
  await button.waitFor();
  await refuse(page, "**/api/machines/*/sleep", "POST", 503);
  await button.click();
  await page.locator(".toast.error").waitFor();
  const alive = await button.isEnabled();
  return { bug: !alive, saw: `the button can be pressed again: ${alive}` };
});

only("m", "SDK keys: a key made once, a revoke that is refused, a new release while the key is on screen", async (page, ui) => {
  await changing(page, "**/api/billing/subscription", (sub) => ({ ...sub, status: "active", plan: "start" }));
  let keys = [{ id: 1, name: "old", prefix: "kvk_aaaaaaaa", last_used_at: null, revoked: false, frozen: false }];
  let posts = 0;
  let refusals = 0;
  await page.route("**/api/sdk-keys**", async (route) => {
    const method = route.request().method();
    if (method === "POST") {
      posts += 1;
      await new Promise((r) => setTimeout(r, 500));
      keys = [{ ...keys[0], id: 2, name: "script", prefix: "kvk_bbbbbbbb" }, ...keys];
      return route.fulfill({ json: { ...keys[0], key: "kvk_bbbbbbbb-the-whole-key" } });
    }
    if (method === "DELETE") return route.fulfill((refusals += 1) === 1 ? { status: 503, json: {} } : { json: {} });
    return route.fulfill({ json: { keys, base_urls: { openai: "https://x/openai", anthropic: "https://x/anthropic" }, plan_allows_sdk: true, max_active_keys: 5 } });
  });
  await page.goto(page.base + ui.home);
  await page.getByLabel("Chats").first().click();
  await page.locator(".drawer-account").click();
  await page.getByText("Advanced", { exact: true }).click();
  await page.locator(".sheet .row", { hasText: "Keys for your programs" }).click();
  await page.locator(".sheet input[maxlength='60']").fill("script");
  await page.getByText("Make a key", { exact: true }).dblclick();
  await page.getByText("kvk_bbbbbbbb-the-whole-key").waitFor();
  await shot(page, "sdk-keys.png");
  const revoke = page.getByText("Revoke", { exact: true }).last();
  await revoke.click();
  await page.waitForTimeout(600);
  const alive = await revoke.isEnabled();
  await page.route("**/m/build", (route) => route.fulfill({ contentType: "text/plain", body: "another-release" }));
  await comeBack(page);
  await page.waitForTimeout(1500);
  const shown = await page.getByText("kvk_bbbbbbbb-the-whole-key").count();
  return { bug: posts !== 1 || !alive || shown !== 1, saw: `${posts} keys made; revoke can be pressed again: ${alive}; the key is still on screen: ${shown}` };
});

only("m", "paying on a page: two presses, the way there and back, the money a little late", async (page, ui) => {
  let paid = false;
  await changing(page, "**/api/billing/subscription", (sub) => (paid ? { ...sub, status: "active", plan: "start", balance_seconds: 180000, plan_seconds: 180000, work_seconds_left: 36000 } : outOfTime(sub)));
  const asked = await sellByCard(page);
  const task = await make(page, "quick");
  await open(page, ui, task);
  await page.locator(ui.field).fill("a draft of mine");
  await page.locator(".banner-action").click();
  await page.locator(".sheet .btn.primary", { hasText: "Pay" }).dblclick();
  await page.waitForURL(`${PAY_PAGE}**`, { timeout: 4000 }).catch(() => {});
  const there = page.url().startsWith(PAY_PAGE);
  // Platega sends the person back to the address the page named; Finik and Freedom Pay to the start screen.
  const named = asked[0]?.next ?? "/workspace/";
  await page.goto(page.base + ui.home);
  await page.waitForTimeout(1500);
  const early = (await page.locator("body").innerText()).replace(/\s+/g, " ");
  await shot(page, "pay-checking.png");
  paid = true;
  await page.getByText(/^Paid\./).waitFor({ timeout: 9000 }).catch(() => {});
  const late = await said(page);
  const words = await page.locator(ui.field).inputValue().catch(() => "(no box)");
  const at = new URL(page.url()).pathname;
  return { bug: asked.length !== 1 || !there || named !== ui.session(task.public_id) || at !== named || /Paid\./.test(early) || !/checking/i.test(early) || !/^Paid\./.test(late) || words !== "a draft of mine",
    saw: `${asked.length} checkouts ${JSON.stringify(asked[0])}; opened here: ${there}; back: ${JSON.stringify(early.slice(0, 120))}; then ${JSON.stringify(late)}; ${JSON.stringify(words)} at ${at}` };
});

only("m", "back from the payment page of the app without paying", async (page, ui) => {
  await sellByCard(page);
  await page.goto(page.base + ui.home);
  await page.getByLabel("Chats").first().click();
  await page.locator(".drawer-account").click();
  await page.locator(".sheet .btn", { hasText: "Buy hours" }).click();
  await page.locator(".plan-card.pack").click();
  await page.locator(".sheet .btn.primary", { hasText: "Pay" }).click();
  await page.waitForFunction(() => window.__host.some((c) => c.name === "open"));
  await page.waitForTimeout(300);
  await comeBack(page);
  await page.waitForTimeout(2500);
  const words = await said(page);
  const n = await openSheets(page);
  return { bug: /Paid/.test(words) || n === 0, saw: `the page says ${JSON.stringify(words)}, ${n} sheets open` };
}, { init: [phoneApp, 10] });

only("m", "the bank refused: the page it sends back to says so", async (page, ui) => {
  await page.goto(`${page.base}/m/?payment=failed`);
  await page.locator(ui.field).waitFor();
  await page.waitForTimeout(400);
  const words = await said(page);
  await page.reload();
  await page.locator(ui.field).waitFor();
  await page.waitForTimeout(400);
  const again = await said(page);
  return { bug: !/did not go through/.test(words) || again !== "", saw: `${JSON.stringify(words)}, after a reload ${JSON.stringify(again)}` };
});

only("m", "the phone's wallet: two presses, the answer about the charge lost on the way", async (page, ui) => {
  await page.route("https://pay.google.com/**", (route) => route.abort());
  let answers = 0;
  await page.route("**/api/wallet/pay", async (route) => {
    const response = await route.fetch();
    return (answers += 1) === 1 ? route.abort("internetdisconnected") : route.fulfill({ response });
  });
  await page.goto(page.base + ui.home);
  await page.getByLabel("Chats").first().click();
  await page.locator(".drawer-account").click();
  await page.locator(".sheet .btn", { hasText: "Plans" }).click();
  await page.locator(".plan-card", { hasText: "Start" }).click();
  await page.locator(".wallet-fallback").dblclick();
  await page.getByText(/^Paid\./).waitFor({ timeout: 9000 }).catch(() => {});
  const words = await page.locator("#layer").innerText();
  const says = await said(page);
  await page.waitForTimeout(500);
  const card = (await page.locator(".card.hours").innerText().catch(() => "")).replace(/\s+/g, " ");
  const { charges } = await (await fetch(`${page.base}/__test/charges`)).json();
  const opened = await hostCalls(page, "pay");
  return { bug: charges.length !== 1 || opened !== 1 || !/^Paid\./.test(says) || !/Start/.test(card),
    saw: `${charges.length} charges, the system's sheet opened ${opened} times; ${JSON.stringify(says)}; ${/did not go/.test(words) ? "said the payment failed" : ""}; the account shows ${JSON.stringify(card.slice(0, 80))}` };
}, { init: [phoneApp, 300] });

/** Keeps the page's database connections, so a probe can close them the way a phone does behind a page it put away. */
const holdDatabase = () => {
  const real = IDBFactory.prototype.open;
  IDBFactory.prototype.open = function (...args) {
    const request = real.apply(this, args);
    request.addEventListener("success", () => (window.__database = request.result));
    return request;
  };
};
const DOT = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==", "base64");
const photo = (page) => page.locator("input[type=file]").first();
const arrivedFile = (page) => page.locator(".filechip small", { hasText: "KB" }).waitFor();

only("m", "the wallet charged, the network stayed away past the look, and Pay is pressed again", async (page, ui) => {
  await page.route("https://pay.google.com/**", (route) => route.abort());
  let offline = false;
  let pays = 0;
  await page.route("**/api/**", async (route) => {
    if (offline) return route.abort("internetdisconnected");
    if (!route.request().url().endsWith("/api/wallet/pay") || (pays += 1) > 1) return route.continue();
    offline = true;
    await route.fetch();
    return route.abort("internetdisconnected");
  });
  await page.goto(page.base + ui.home);
  await page.getByLabel("Chats").first().click();
  await page.locator(".drawer-account").click();
  await page.locator(".sheet .btn", { hasText: "Buy hours" }).click();
  await page.locator(".plan-card.pack").click();
  await page.locator(".wallet-fallback").click();
  const status = page.locator(".pay-status").last();
  await page.waitForTimeout(6000);
  const looking = await status.innerText();
  // The look takes a minute; then the page says what it knows, and stops saying that it is checking.
  await status.getByText(/has not come in yet/).waitFor({ timeout: 90_000 });
  // A banner takes a fifth of a second to sink away.
  await page.waitForTimeout(500);
  const checking = await page.locator(".banner", { hasText: "Checking" }).count();
  await page.locator(".wallet-fallback").click();
  await page.waitForTimeout(800);
  const again = await status.innerText();
  offline = false;
  await page.locator(".wallet-fallback").click();
  await page.getByText(/^Paid\./).waitFor({ timeout: 6000 }).catch(() => {});
  const says = await said(page);
  const { charges } = await (await fetch(`${page.base}/__test/charges`)).json();
  const bought = (await call(page, "/api/billing/subscription")).purchased_seconds;
  return { bug: charges.length !== 1 || bought !== 36_000 || !/Checking/.test(looking) || checking !== 0 || !/not come in yet/.test(again) || !/^Paid\./.test(says),
    saw: `${charges.length} charges, ${bought} s bought; ${JSON.stringify([looking, again, says])}; still "checking" after the look: ${checking}` };
}, { init: [phoneApp, 10] });

only("m", "the session ended by itself and another person signs in in the same tab", async (page, ui) => {
  await page.goto(page.base + ui.home);
  await photo(page).setInputFiles({ name: "passport.png", mimeType: "image/png", buffer: DOT });
  await documents(page).setInputFiles(csv("salary.csv"));
  await page.locator(ui.field).fill("private words");
  await page.locator(".thumb").waitFor();
  await arrivedFile(page);
  await page.waitForTimeout(700);
  await page.evaluate(() => localStorage.setItem("kvist.paying", JSON.stringify({ kind: "start", resumes: false, path: "", told: true, at: Date.now(), owner: -1,
    before: { plan: "", start: "", renew: false, hours: 0, searches: 0 } })));
  await page.context().clearCookies();
  await changing(page, "**/api/billing/subscription", (sub) => ({ ...sub, status: "active", plan: "start", period_start: "z" }));
  await page.goto(page.base + ui.home);
  await page.locator(".gate h1").waitFor();
  await page.evaluate(async () => {
    const send = async (path, body = {}) => (await fetch(path, { method: "POST", headers: { "X-Kvist-Client": "1", "Content-Type": "application/json" }, body: JSON.stringify(body) })).json();
    const { nonce } = await send("/api/auth/apple/nonce");
    const token = await (await fetch(`/__test/apple-token?nonce=${encodeURIComponent(nonce)}`)).json();
    await send("/api/auth/apple", { identity_token: token.identityToken, authorization_code: token.authorizationCode, nonce, name: token.name });
    await send("/api/me/terms", { terms: true, privacy: true });
  });
  await page.goto(page.base + ui.home);
  await page.locator(ui.field).waitFor();
  await page.waitForTimeout(1500);
  const seen = [await page.locator(".thumb").count(), await page.locator(".filechip").count(), await page.locator(ui.field).inputValue(), await said(page)];
  const name = (await call(page, "/api/me")).name;
  return { bug: name !== "Ada Lovelace" || seen[0] !== 0 || seen[1] !== 0 || seen[2] !== "" || /Paid/.test(seen[3]), saw: `${name} sees ${JSON.stringify(seen)}` };
});

only("m", "signing out after the phone closed the page's database", async (page, ui) => {
  await page.goto(page.base + ui.home);
  await documents(page).setInputFiles(csv("salary.csv"));
  await arrivedFile(page);
  await page.waitForTimeout(700);
  await page.evaluate(() => window.__database.close());
  await page.getByLabel("Chats").first().click();
  await page.locator(".drawer-account").click();
  await page.getByText("Sign out", { exact: true }).click();
  await page.locator(".gate h1").waitFor();
  const rows = await page.evaluate(() => new Promise((resolve) => {
    const request = indexedDB.open("kvist-held", 1);
    request.onsuccess = () => {
      const all = request.result.transaction("places").objectStore("places").getAll();
      all.onsuccess = () => resolve(all.result.flatMap((row) => row.files.map((file) => file.name)));
    };
  }));
  return { bug: rows.length > 0, saw: `left in the browser: ${JSON.stringify(rows)}` };
}, { init: [holdDatabase] });

only("m", "a file sent after the phone closed the page's database does not come back", async (page, ui) => {
  await page.goto(page.base + ui.home);
  await documents(page).setInputFiles(csv("report.csv"));
  await arrivedFile(page);
  await page.waitForTimeout(700);
  await page.evaluate(() => window.__database.close());
  await page.locator(ui.field).fill("quick");
  await page.locator(ui.send).click();
  await page.waitForURL(/\/s\//);
  await page.waitForTimeout(700);
  await page.goto(page.base + ui.home);
  await page.locator(ui.field).waitFor();
  await page.waitForTimeout(800);
  const n = await page.locator(".filechip").count();
  return { bug: n !== 0, saw: `${n} files in the box of a new chat` };
}, { init: [holdDatabase] });

only("m", "a search pack whose money comes after the look, with the page left open", async (page, ui) => {
  let bought = 0;
  await page.route("**/api/search/usage", (route) => route.fulfill({ json: { enabled: true, day: 0, per_day: 10, week: 0, per_week: 40, bought } }));
  await page.goto(page.base + ui.home);
  const { id } = await call(page, "/api/me");
  // The person was already told that it has not come: from here on nobody presses anything.
  await page.evaluate((owner) => localStorage.setItem("kvist.paying", JSON.stringify({ kind: "searches", resumes: false, path: "", told: true, at: Date.now(), owner,
    before: { plan: "trial", start: "", renew: false, hours: 0, searches: 0 } })), id);
  await page.reload();
  await page.locator(ui.field).waitFor();
  await page.waitForTimeout(1500);
  const early = await said(page);
  bought = 100;
  await page.getByText(/^Paid\./).waitFor({ timeout: 45_000 }).catch(() => {});
  const late = await said(page);
  return { bug: early !== "" || !/^Paid\./.test(late), saw: JSON.stringify([early, late]) };
});

only("m", "a photo added while a file goes again with the message", async (page, ui) => {
  await page.goto(page.base + ui.home);
  let tries = 0;
  await page.route("**/api/projects/*/files", async (route) => {
    if ((tries += 1) === 1) return route.fulfill({ status: 502, json: { error: { code: "upload_failed", message: "No. / Нет." } } });
    await new Promise((resolve) => setTimeout(resolve, 2500));
    return route.continue();
  });
  await documents(page).setInputFiles(csv("report.csv"));
  await page.locator(".filechip.failed").waitFor();
  await page.locator(ui.field).fill("quick");
  await page.locator(ui.send).click();
  await page.waitForTimeout(400);
  await photo(page).setInputFiles({ name: "receipt.png", mimeType: "image/png", buffer: DOT });
  await page.waitForURL(/\/s\//);
  await page.waitForTimeout(700);
  const left = [await page.locator(".composer .thumb").count(), await page.locator(".composer .filechip").count(), await page.locator(ui.field).inputValue()];
  const bubble = (await page.locator(".item-user").first().innerText()).replace(/\s+/g, " ");
  return { bug: left[0] !== 1 || left[1] !== 0 || left[2] !== "" || !/report\.csv/.test(bubble), saw: `in the box ${JSON.stringify(left)}; sent ${JSON.stringify(bubble)}` };
});

only("m", "a file refused for want of time is not sent again until there is more", async (page, ui) => {
  let paid = false;
  let tries = 0;
  await changing(page, "**/api/billing/subscription", (sub) => ({ ...sub, balance_seconds: sub.balance_seconds + (paid ? 36_000 : 0) }));
  await page.route("**/api/projects/*/files", (route) => (tries += 1, paid ? route.continue() : route.fulfill({ status: 402, json: { error: { code: "no_hours", message: "No. / Нет." } } })));
  await page.goto(page.base + ui.home);
  await documents(page).setInputFiles(csv("report.csv"));
  await page.locator(".filechip.failed").waitFor();
  for (let i = 0; i < 4; i += 1) {
    await comeBack(page);
    await page.waitForTimeout(400);
  }
  const before = tries;
  paid = true;
  await comeBack(page);
  await arrivedFile(page).catch(() => {});
  return { bug: before !== 1 || tries !== 2, saw: `${before} uploads over 4 returns to the page, ${tries} once there was time` };
});

// -- food and shopping: the window to sign in, the order, the payment ---------------------------------------------------

const WINDOW = { m: ".sheet.window-sheet", w: ".window" };
const picture = (page, ui) => page.locator(`${ui === UI.m ? WINDOW.m : WINDOW.w} .live-picture:not([hidden])`);
const closeWindow = (page, ui) => page.locator(ui === UI.m ? `${WINDOW.m} .sheet-head .icon-btn` : ".sheet-head > .icon-only:last-of-type").click();
/** "Connect" where the person finds it: the settings page, or the account's sheet on the phone. */
async function pressConnect(page, ui, times = 1) {
  if (ui === UI.m) {
    await page.goto(page.base + ui.home);
    await page.locator(".bar .glass-btn").first().click();
    await page.locator(".drawer button").last().click();
    await page.getByRole("button", { name: "Food and shopping" }).click();
    const button = page.locator(".service .btn").first();
    for (let i = 0; i < times; i += 1) await button.click({ force: i > 0, timeout: 900 }).catch(() => {});
    return;
  }
  await page.goto(`${page.base}/settings`);
  await page.locator("#services a.btn").first().click();
}

both("Connect answers at once, takes the sign-in and leaves the person where the first order is written", async (page, ui) => {
  await pressConnect(page, ui, 2);
  const pressed = Date.now();
  await page.locator(ui === UI.m ? WINDOW.m : WINDOW.w).waitFor();
  const panel = Date.now() - pressed;
  await picture(page, ui).waitFor();
  // Whose page it is comes with the page itself.
  const address = await page.getByText("passport.yandex.kg").waitFor({ timeout: 4000 }).then(() => 1, () => 0);
  await page.waitForTimeout(400);
  await shot(page, `connect-${ui === UI.m ? "m" : "w"}.png`);
  await closeWindow(page, ui);
  const said = await page.getByText(/connected|signing in|Яндекс/i).last().innerText().catch(() => "");
  await page.locator(ui === UI.m ? WINDOW.m : WINDOW.w).waitFor({ state: "detached" }).catch(() => {});
  const left = await page.locator(ui === UI.m ? WINDOW.m : "#app.has-sheet").count();
  const tasks = (await call(page, "/api/tasks")).length;
  const canWrite = await page.locator(ui.field).isVisible();
  return { bug: panel > 4000 || !address || left > 0 || tasks !== 1 || !canWrite, saw: `panel after ${panel} ms, address shown ${address}, left open ${left}, ${tasks} task, can write ${canWrite}, said ${JSON.stringify(said.slice(0, 80))}` };
});

both("an order is paid from the button that is always on the screen, and nothing of it is left over the conversation", async (page, ui) => {
  const task = await make(page, "order 40", null);
  await open(page, ui, task);
  const order = page.frameLocator(".order-frame");
  const pay = async () => {
    await order.locator(".till[data-state=ready] #go").click();
    await page.waitForTimeout(800); // the guard against a double press
    await order.locator(".till[data-state=asking] #go").click();
  };
  const shown = await order.locator("#go").isVisible().catch(() => false) || await order.locator("#go").waitFor().then(() => true);
  const box = await order.locator("#go").boundingBox();
  const onScreen = box && box.y + box.height <= page.viewportSize().height + 1;
  await pay();
  await picture(page, ui).waitFor();
  await order.locator(".till[data-state=paid]").waitFor({ state: "attached" });
  await page.locator(ui === UI.m ? ".sheet.order-sheet" : ".order-frame").waitFor({ state: "detached", timeout: 15000 });
  const left = await page.locator(ui === UI.m ? ".sheet" : "#app.has-sheet").count();
  return { bug: !shown || !onScreen || left > 0, saw: `the button on the screen: ${onScreen}, left open ${left}` };
});

both("a window that closed while the link was down is not left on the screen", async (page, ui) => {
  const task = await make(page, "signin 6", null);
  await open(page, ui, task);
  await picture(page, ui).waitFor();
  // The phone goes to the messages for the code: every link drops, and none comes up for a while.
  await page.evaluate(() => {
    const Real = window.WebSocket;
    window.WebSocket = class extends Real { constructor(url, ...rest) { super(url.replace("/api/", "/nowhere/"), ...rest); } };
    window.__back = () => { window.WebSocket = Real; };
    window.__sockets.forEach((socket) => socket.close());
  });
  await page.waitForTimeout(7000);
  const during = await page.locator(ui === UI.m ? WINDOW.m : WINDOW.w).count();
  await page.evaluate(() => { window.__back(); window.dispatchEvent(new Event("online")); });
  await page.locator(ui === UI.m ? WINDOW.m : "#app.has-sheet").waitFor({ state: "detached", timeout: 12000 }).catch(() => {});
  const left = await page.locator(ui === UI.m ? WINDOW.m : "#app.has-sheet").count();
  return { bug: left > 0, saw: `on the screen while offline ${during}, after ${left}` };
});

both("a cross that did not reach the machine does not lose the window", async (page, ui) => {
  const task = await make(page, "signin 40", null);
  await open(page, ui, task);
  await picture(page, ui).waitFor();
  await page.route("**/done", (route) => route.abort());
  await closeWindow(page, ui);
  await page.waitForTimeout(900);
  // On the phone a line over the message box brings it back; the web keeps it where it is.
  if (ui === UI.m) await page.locator(".banner-action", { hasText: "Show" }).click();
  await picture(page, ui).waitFor();
  await page.unroute("**/done");
  await page.waitForTimeout(500);
  await closeWindow(page, ui);
  const said = await page.getByText(/Done was pressed/).first().innerText();
  return { bug: !said, saw: said };
});

only("w", "Kvist's browser is alive again after a look at the start screen", async (page, ui) => {
  const task = await make(page, "screen 40", null);
  await open(page, ui, task);
  const seen = page.locator(".viewer .live-picture:not([hidden])");
  await seen.waitFor();
  await page.keyboard.press("Control+\\");
  await page.waitForTimeout(2600);
  await page.keyboard.press("Control+\\");
  await seen.waitFor();
  const first = await seen.getAttribute("src");
  await page.waitForTimeout(2200);
  const second = await seen.getAttribute("src");
  return { bug: first === second, saw: `the picture ${first === second ? "stands still" : "moves"}` };
});

only("m", "a finger on a field of the page brings the keyboard for it, and the letters arrive", async (page, ui) => {
  const task = await make(page, "signin 40", null);
  await open(page, ui, task);
  await picture(page, ui).waitFor();
  const box = await picture(page, ui).boundingBox();
  const keyboard = () => page.evaluate(() => [document.activeElement.className, document.activeElement.inputMode, document.activeElement.autocomplete].join(" "));
  await page.touchscreen.tap(box.x + box.width * 0.5, box.y + box.height * 0.46);
  await page.waitForTimeout(250);
  const phone = await keyboard();
  await page.keyboard.type("7012", { delay: 30 });
  await page.keyboard.press("Backspace");
  await page.touchscreen.tap(box.x + box.width * 0.5, box.y + box.height * 0.59);
  await page.waitForTimeout(250);
  const code = await keyboard();
  await page.waitForTimeout(500);
  await closeWindow(page, ui);
  const said = await page.getByText(/input events/).first().innerText();
  return { bug: phone !== "live-keys tel off" || code !== "live-keys numeric one-time-code" || !said.includes("7012"), saw: `${phone}; ${code}; ${said}` };
});

only("w", "typing into the window goes on while the conversation moves", async (page, ui) => {
  const task = await make(page, "signin 40", null);
  await open(page, ui, task);
  await picture(page, ui).waitFor();
  const box = await picture(page, ui).boundingBox();
  await page.mouse.click(box.x + box.width * 0.5, box.y + box.height * 0.46);
  for (const letter of "70123456") {
    await page.keyboard.type(letter);
    await page.evaluate(async () => {
      const { announce, store } = await import("/workspace/js/store.js");
      announce({ kind: "agent", id: store.activeId });
    });
    await page.waitForTimeout(60);
  }
  await page.waitForTimeout(400);
  await closeWindow(page, ui);
  const said = await page.getByText(/input events/).first().innerText();
  return { bug: !said.includes("70123456"), saw: said };
});

// -- run ------------------------------------------------------------------------------------------------------------
const ENGINE = process.env.ENGINE || "chromium";
const LAUNCH = ENGINE === "chromium" && process.env.CHROMIUM_EXECUTABLE ? { executablePath: process.env.CHROMIUM_EXECUTABLE } : {};
const browser = await pw[ENGINE].launch(LAUNCH);
const results = [];
async function run(probe) {
  let server, context, profile;
  const started = Date.now();
  const row = { name: probe.name };
  try {
    server = await startServer();
    const options = probe.kind === "m" ? { ...pw.devices[ENGINE === "webkit" ? "iPhone 14" : "Pixel 7"], locale: "en-US" } : { viewport: { width: 1280, height: 800 }, locale: "en-US" };
    if (probe.onDisk) profile = mkdtempSync(join(tmpdir(), "kvist-profile-"));
    context = profile ? await pw[ENGINE].launchPersistentContext(profile, { ...LAUNCH, ...options }) : await browser.newContext(options);
    await context.addInitScript(holdSockets);
    if (probe.init) await context.addInitScript(...probe.init);
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", (e) => errors.push(e.message));
    page.setDefaultTimeout(12000);
    await patient(page);
    page.base = server.url;
    if (!probe.fresh) await prepare(page, server.url);
    Object.assign(row, await probe.fn(page, UI[probe.kind]));
    if (errors.length) row.errors = [...new Set(errors)];
  } catch (error) {
    row.broken = String(error.message).split("\n").slice(0, 3).join(" | ");
  } finally {
    await context?.close().catch(() => {});
    await server?.stop();
    if (profile) rmSync(profile, { recursive: true, force: true });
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
