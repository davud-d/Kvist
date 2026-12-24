// The first path of a person who has never programmed, in a hurry and on a bad network, against the real cloud server with
// the scripted Kvist (cloud/mobile/tests/server.py): the consent boxes, files, "time is up", paying, keys. Each probe
// has a server and a browser context of its own. The general suite for both pages is cloud/mobile/tests/browser/impatient.mjs.
//
//   PLAYWRIGHT_MODULE=<...>  CHROMIUM_EXECUTABLE=<chrome>  PYTHON=<python>  node first-path.mjs
//   ONLY='<regex over probe names>'   runs a subset;   OUT=<dir>   keeps screenshots;   JOBS=<n>, 2 by default
//
// The server serves cloud/frontend/dist: build it first.
import { spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const pw = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const SERVER = fileURLToPath(new URL("../../../mobile/tests/server.py", import.meta.url));
const OUT = process.env.OUT;
const ONLY = process.env.ONLY ? new RegExp(process.env.ONLY) : null;
if (OUT) mkdirSync(OUT, { recursive: true });
const shot = async (page, name) => OUT && (await page.waitForTimeout(350), page.screenshot({ path: join(OUT, `${name}.png`) }));

const freePort = () => new Promise((resolve, reject) => {
  const probe = createServer().once("error", reject).listen(0, "127.0.0.1", () => {
    const { port } = probe.address();
    probe.close(() => resolve(port));
  });
});

async function startServer() {
  const data = mkdtempSync(join(tmpdir(), "kvist-first-"));
  const child = spawn(process.env.PYTHON || "python3", ["-u", SERVER, "--port", String(await freePort()), "--data", data], { stdio: ["ignore", "pipe", "pipe"] });
  let log = "";
  child.stderr.on("data", (chunk) => (log += chunk));
  const url = await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`no server: ${log.slice(-400)}`)), 40000);
    child.stdout.on("data", (chunk) => {
      const ready = /READY (\S+)/.exec(String(chunk));
      if (ready) { clearTimeout(timer); resolve(ready[1]); }
    });
  });
  return { url, stop: async () => {
    const gone = new Promise((resolve) => child.once("exit", resolve));
    child.kill("SIGTERM");
    await Promise.race([gone, new Promise((resolve) => setTimeout(resolve, 5000))]);
    if (child.exitCode === null && child.signalCode === null) child.kill("SIGKILL");
    rmSync(data, { recursive: true, force: true });
  } };
}

const call = (page, path, method = "GET", body) => page.evaluate(async ([p, m, b]) => {
  const r = await fetch(p, { method: m, headers: { "X-Kvist-Client": "1", ...(b ? { "Content-Type": "application/json" } : {}) }, body: b ? JSON.stringify(b) : undefined });
  const text = await r.text();
  if (!r.ok) throw new Error(`${m} ${p}: ${r.status} ${text.slice(0, 200)}`);
  return text ? JSON.parse(text) : null;
}, [path, method, body]);

const signIn = (page, next = "/workspace/") => page.goto(`${page.base}/auth/github/login?next=${encodeURIComponent(next)}`);

/** An account past the boxes, on a trial, with a model of its own and a machine that is up. */
async function prepare(page) {
  await signIn(page);
  await call(page, "/api/me/terms", "POST", { terms: true, privacy: true });
  await call(page, "/api/billing/dev/skip-checkout", "POST", { plan: "trial" });
  const other = (await call(page, "/api/model-providers")).find((p) => p.id === "other");
  await call(page, "/api/model-key", "POST", { provider: other.id, key: "sk-test-12345678", base_url: "http://127.0.0.1:8799/v1", model: "fake-model", headers: {}, stream: true });
}

const HOME = "#home .composer-input";
const TASK = "#pane .composer-input";
const file = (name, text = "a;b\n1;2\n") => ({ name, mimeType: "text/csv", buffer: Buffer.from(text) });
const attach = (page, where, ...files) => page.locator(`${where} input[type=file]:not([webkitdirectory])`).setInputFiles(files);
const json = (route, status, body) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
const refusal = (code, message = "No. / Нет.") => ({ error: { code, message } });
const home = async (page) => {
  await page.goto(`${page.base}/workspace/`);
  await page.locator(HOME).waitFor();
  await page.waitForFunction(() => !document.querySelector(".notice.offline"));
  await page.waitForTimeout(600);
};
/** The upload endpoint played by the test: how many files came, each answered after `ms` by `answer(n)`. */
async function uploads(page, { ms = 0, answer = (n) => [200, { path: `Incoming/f${n}.csv`, size: 8 }] } = {}) {
  const seen = { count: 0 };
  await page.route("**/api/projects/*/files", async (route) => {
    const n = ++seen.count;
    if (ms) await page.waitForTimeout(ms).catch(() => {});
    await json(route, ...answer(n)).catch(() => {});
  });
  return seen;
}
/** The tasks the page asked for, answered by `answer`, or by the server when it gives nothing. */
async function starts(page, answer) {
  const bodies = [];
  await page.route("**/api/tasks", (route) => {
    if (route.request().method() !== "POST") return route.continue();
    bodies.push(route.request().postDataJSON());
    const reply = answer?.(bodies.length);
    return reply ? json(route, ...reply) : route.continue();
  });
  return bodies;
}
/** The account's plan as the page reads it, changed by the test. */
const plan = (page, change) => page.route("**/api/ledger", async (route) => {
  const real = await (await route.fetch()).json();
  await route.fulfill({ json: { ...real, subscription: { ...real.subscription, ...change } } });
});
const make = async (page, goal) => {
  const task = await call(page, "/api/tasks", "POST", { goal, project_id: "default" });
  for (let i = 0; i < 150; i++) {
    const now = await call(page, `/api/tasks/${task.id}`);
    if (["done", "paused", "failed"].includes(now.status)) return now;
    await page.waitForTimeout(150);
  }
  throw new Error("the task never ended");
};

// -- probes: return {bug: boolean, saw: string} ----------------------------------------------------------------------
const probes = [];
const probe = (name, fn, { ready = true } = {}) => probes.push({ name, fn, ready });

probe("a press and Enter while files are on their way send one task", async (page) => {
  const sent = await uploads(page, { ms: 900 });
  const bodies = await starts(page, () => [402, refusal("no_hours")]);
  await home(page);
  await attach(page, "#home", file("a.csv"));
  await page.locator(HOME).fill("quick");
  await page.locator("#home .send").click();
  await page.waitForTimeout(150);
  await shot(page, "uploading");
  await page.locator(HOME).press("Enter");
  await page.locator(HOME).press("Enter");
  await page.waitForTimeout(3500);
  return { bug: sent.count !== 1 || bodies.length !== 1, saw: `${sent.count} uploads, ${bodies.length} tasks` };
});

probe("a refused task gives the files back, and they are not uploaded twice", async (page) => {
  const sent = await uploads(page);
  const bodies = await starts(page, (n) => (n === 1 ? [500, refusal("internal", "Broken. / Сломалось.")] : null));
  await home(page);
  await attach(page, "#home", file("a.csv"));
  await page.locator(HOME).fill("quick");
  await page.locator(HOME).press("Enter");
  await page.waitForTimeout(1200);
  const chips = await page.locator("#home .thumb.doc").count();
  const words = await page.locator(HOME).inputValue();
  await page.locator(HOME).press("Enter");
  await page.waitForTimeout(1200);
  const named = bodies.at(-1)?.files;
  return { bug: chips !== 1 || words !== "quick" || sent.count !== 1 || named?.length !== 1, saw: `${chips} chips and ${JSON.stringify(words)} back; ${sent.count} uploads; the second try names ${JSON.stringify(named)}` };
});

probe("with the time out no file travels, and all stays where it was", async (page) => {
  const sent = await uploads(page);
  await plan(page, { balance_seconds: 0, work_seconds_left: 0 });
  await home(page);
  await attach(page, "#home", file("a.csv"));
  await page.locator(HOME).fill("read it");
  await page.locator(HOME).press("Enter");
  await page.locator("#modals .dialog").waitFor();
  await shot(page, "time-is-up");
  const chips = await page.locator("#home .thumb.doc").count();
  await page.keyboard.press("Tab");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Tab");
  const inside = await page.evaluate(() => Boolean(document.activeElement.closest(".dialog")));
  await page.keyboard.press("Escape");
  await page.locator("#modals .dialog").waitFor({ state: "detached" });
  const back = await page.evaluate(() => document.activeElement.className);
  return { bug: sent.count !== 0 || chips !== 1 || !inside || !back.includes("composer-input"), saw: `${sent.count} uploads, ${chips} chips; focus inside: ${inside}, after closing on ${back}` };
});

probe("a refusal the page has not heard of yet does not end in 'Paid'; the time coming back does", async (page) => {
  let balance = 3600;
  await page.route("**/api/ledger", async (route) => {
    const real = await (await route.fetch()).json();
    await route.fulfill({ json: { ...real, subscription: { ...real.subscription, balance_seconds: balance, work_seconds_left: balance } } });
  });
  await starts(page, () => [402, refusal("no_hours")]);
  await home(page);
  await page.locator(HOME).fill("quick");
  await page.locator(HOME).press("Enter");
  const sheet = page.locator("#modals .dialog");
  await sheet.waitFor();
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await page.waitForTimeout(900);
  const early = [await sheet.count(), await page.locator(".toast").getByText("Paid").count()];
  const look = async (left) => {
    balance = left;
    await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
    await page.waitForTimeout(900);
  };
  await look(0);
  await look(3600);
  const late = [await sheet.count(), await page.locator(".toast").getByText("Paid").count()];
  return { bug: early.join() !== "1,0" || late.join() !== "0,1", saw: `windows and "Paid" while the page is behind: ${early}, once the time is back: ${late}` };
});

probe("a reload keeps the words and says which files to attach again", async (page) => {
  await home(page);
  await attach(page, "#home", file("contract.csv"));
  await page.locator(HOME).fill("Read this contract");
  await page.reload();
  await page.waitForTimeout(900);
  const words = await page.locator(HOME).inputValue();
  const tray = await page.locator("#home .attach-tray").innerText();
  await shot(page, "after-reload");
  await attach(page, "#home", file("contract.csv"));
  await page.waitForTimeout(200);
  const after = await page.locator("#home .attach-tray").innerText();
  const task = await make(page, "quick");
  await page.goto(`${page.base}/workspace/s/${task.public_id}`);
  await page.locator(TASK).waitFor();
  await page.waitForTimeout(600);
  await attach(page, "#pane", file("more.csv"));
  await page.reload();
  await page.waitForTimeout(1200);
  const chat = await page.locator("#pane .attach-tray").innerText();
  return { bug: words !== "Read this contract" || !/contract\.csv/.test(tray) || /once more/.test(after) || !/more\.csv/.test(chat), saw: `${JSON.stringify(words)} and ${JSON.stringify(tray)}; attached again: ${JSON.stringify(after)}; in a chat ${JSON.stringify(chat)}` };
});

probe("a file refused because the time has just run out opens the way to more, and stays", async (page) => {
  let balance = 3600;
  await page.route("**/api/ledger", async (route) => {
    const real = await (await route.fetch()).json();
    await route.fulfill({ json: { ...real, subscription: { ...real.subscription, balance_seconds: balance, work_seconds_left: balance } } });
  });
  await uploads(page, { answer: () => { balance = 0; return [402, refusal("no_hours")]; } });
  const bodies = await starts(page);
  await home(page);
  await attach(page, "#home", file("a.csv"), file("b.csv"));
  await page.locator(HOME).fill("quick");
  await page.locator(HOME).press("Enter");
  const opened = await page.locator("#modals .dialog").waitFor({ timeout: 4000 }).then(() => true, () => false);
  const tray = (await page.locator("#home .attach-tray").innerText()).replace(/\s+/g, " ");
  return { bug: !opened || bodies.length !== 0 || /connection/.test(tray) || !tray.includes("b.csv"), saw: `${opened ? "the window" : "no window"}, ${bodies.length} tasks; the tray says ${JSON.stringify(tray)}` };
});

probe("a file chosen in one chat does not go along to another", async (page) => {
  const [first, second] = [await make(page, "quick one"), await make(page, "quick two")];
  await page.goto(`${page.base}/workspace/s/${first.public_id}`);
  await page.locator(TASK).waitFor();
  await page.waitForTimeout(600);
  await attach(page, "#pane", file("private.csv"));
  await page.evaluate((url) => { history.pushState(null, "", url); dispatchEvent(new PopStateEvent("popstate")); }, `/workspace/s/${second.public_id}`);
  await page.waitForTimeout(900);
  const there = await page.locator("#pane .thumb.doc").count();
  await page.evaluate((url) => { history.pushState(null, "", url); dispatchEvent(new PopStateEvent("popstate")); }, `/workspace/s/${first.public_id}`);
  await page.waitForTimeout(900);
  const here = await page.locator("#pane .thumb.doc").count();
  return { bug: there !== 0 || here !== 1, saw: `${there} chips in the other chat, ${here} back in its own` };
});

probe("a message whose files arrive after the person moved on goes to its own chat", async (page) => {
  const [first, second] = [await make(page, "quick one"), await make(page, "quick two")];
  await uploads(page, { ms: 1500 });
  const sent = [];
  await page.route("**/api/tasks/*/messages", (route) => {
    sent.push(`${new URL(route.request().url()).pathname}`);
    return json(route, 500, refusal("internal"));
  });
  await page.goto(`${page.base}/workspace/s/${first.public_id}`);
  await page.locator(TASK).waitFor();
  await page.waitForTimeout(600);
  await attach(page, "#pane", file("a.csv"));
  await page.locator(TASK).fill("for the first");
  await page.locator(TASK).press("Enter");
  await page.waitForTimeout(100);
  await page.evaluate((url) => { history.pushState(null, "", url); dispatchEvent(new PopStateEvent("popstate")); }, `/workspace/s/${second.public_id}`);
  await page.waitForTimeout(500);
  await page.locator(TASK).fill("a draft in the second", { timeout: 1500 }).catch(() => {});
  await page.waitForTimeout(2200);
  const draft = await page.locator(TASK).inputValue();
  return { bug: sent.join() !== `/api/tasks/${first.id}/messages` || draft !== "a draft in the second", saw: `sent to ${sent.join() || "nobody"}, the other chat's field holds ${JSON.stringify(draft)}` };
});

probe("a task whose files arrive after the person left home starts without taking the screen", async (page) => {
  const first = await make(page, "quick one");
  await uploads(page, { ms: 1500 });
  const bodies = await starts(page, () => [402, refusal("no_hours")]);
  await page.route("**/api/tasks/*/messages", (route) => json(route, 500, refusal("internal")));
  await home(page);
  await attach(page, "#home", file("a.csv"));
  await page.locator(HOME).fill("quick");
  await page.locator(HOME).press("Enter");
  await page.waitForTimeout(100);
  await page.evaluate((url) => { history.pushState(null, "", url); dispatchEvent(new PopStateEvent("popstate")); }, `/workspace/s/${first.public_id}`);
  await page.locator(TASK).waitFor();
  await page.waitForTimeout(500);
  await page.locator(TASK).fill("but keep the new one");
  await page.waitForTimeout(2000);
  const field = await page.locator(TASK).inputValue();
  const at = new URL(page.url()).pathname;
  return { bug: bodies.length !== 1 || at !== `/workspace/s/${first.public_id}` || field !== "but keep the new one", saw: `${bodies.length} tasks asked for; still at ${at}; the field holds ${JSON.stringify(field)}` };
});

probe("a photo that is ready only during the upload goes with the message", async (page) => {
  await uploads(page, { ms: 2500 });
  const bodies = await starts(page, () => [402, refusal("no_hours")]);
  // The photo is read slowly, as a big one is on a weak computer.
  await page.addInitScript(() => {
    const real = window.createImageBitmap.bind(window);
    window.createImageBitmap = async (...args) => { await new Promise((resolve) => setTimeout(resolve, 900)); return real(...args); };
  });
  await home(page);
  const png = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==", "base64");
  await attach(page, "#home", file("a.csv"), { name: "receipt.png", mimeType: "image/png", buffer: png });
  await page.locator(HOME).fill("quick");
  await page.locator(HOME).press("Enter");
  await page.waitForTimeout(3600);
  const goal = bodies[0]?.goal ?? "";
  return { bug: bodies.length !== 1 || !goal.includes('"images":[{'), saw: `${bodies.length} tasks, the message ${goal.includes('"images":[{') ? "carries" : "is without"} the photo` };
});

probe("the next account in this tab finds nothing of the previous one; the same person finds all", async (page) => {
  let id = null;
  await page.route("**/api/me", async (route) => {
    const real = await (await route.fetch()).json();
    await route.fulfill({ json: { ...real, id: id ?? real.id } });
  });
  const look = async () => {
    await home(page);
    return `${await page.locator(HOME).inputValue()}|${await page.locator("#home .attach-tray").innerText()}`;
  };
  await home(page);
  await attach(page, "#home", file("salary.csv"));
  await page.locator(HOME).fill("my secret words");
  const same = await look();
  id = 77;
  const other = await look();
  await page.locator(HOME).fill("words of the second");
  // Signed out in the account app, and then in the workspace.
  await page.route("**/auth/logout", (route) => route.fulfill({ status: 204 }));
  await page.goto(`${page.base}/settings`);
  await page.getByRole("button", { name: "Sign out" }).click();
  await page.waitForTimeout(700);
  // The test's sign-out leaves the session alive, so the front page opens the workspace again: it must open empty.
  const drafts = () => page.evaluate(() => sessionStorage.getItem("kvist.drafts") ?? "");
  const kept = [await drafts()];
  await home(page);
  await page.locator(HOME).fill("words of the second");
  await page.locator("#rail").getByRole("button", { name: "Settings" }).click();
  await page.getByRole("button", { name: "Sign out" }).click();
  await page.waitForTimeout(700);
  kept.push(await drafts());
  return { bug: !same.includes("my secret words") || !same.includes("salary.csv") || other !== "|" || kept.some((one) => one.includes("second")), saw: `the same person: ${JSON.stringify(same)}; another: ${JSON.stringify(other)}; kept after signing out: ${JSON.stringify(kept)}` };
});

probe("a file Kvist cannot read holds the message back and says why", async (page) => {
  await uploads(page, { answer: () => [415, refusal("unsupported_file")] });
  const bodies = await starts(page);
  await home(page);
  await attach(page, "#home", file("contract.csv", "\u0000"));
  const alone = await page.locator("#home .attach-tray").innerText();
  await page.locator(HOME).fill("quick");
  await page.locator(HOME).press("Enter");
  await page.waitForTimeout(1200);
  await shot(page, "refused-file");
  const tray = (await page.locator("#home .attach-tray").innerText()).replace(/\s+/g, " ");
  return { bug: bodies.length !== 0 || !/cannot read/.test(tray) || !/Write what to do/.test(alone), saw: `${bodies.length} tasks; the tray says ${JSON.stringify(tray)}; before the words ${JSON.stringify(alone)}` };
});

probe("files wait for a machine that is still being made, and can be cancelled", async (page) => {
  let state = "creating";
  await page.route("**/api/machines", async (route) => {
    const real = await (await route.fetch()).json();
    await route.fulfill({ json: [{ ...(real[0] ?? { id: 1 }), display_status: state }] });
  });
  const sent = await uploads(page);
  const bodies = await starts(page, () => [402, refusal("no_hours")]);
  await home(page);
  await attach(page, "#home", file("a.csv"));
  await page.locator(HOME).fill("quick");
  await page.locator(HOME).press("Enter");
  await page.waitForTimeout(700);
  await shot(page, "machine-made");
  const early = sent.count;
  const cancel = page.locator("#home .attach-tray").getByRole("button", { name: "Cancel", exact: true });
  await cancel.click({ timeout: 2000 });
  await page.waitForTimeout(200);
  const kept = await page.locator("#home .thumb.doc").count();
  await page.locator(HOME).press("Enter");
  state = "ready";
  await page.waitForTimeout(4500);
  return { bug: early !== 0 || kept !== 1 || sent.count !== 1 || bodies.length !== 1, saw: `${early} uploads while it is made, ${kept} chips after cancel, then ${sent.count} uploads and ${bodies.length} tasks` };
});

probe("a real file reaches the machine and the task names it", async (page) => {
  await make(page, "quick");
  await home(page);
  await attach(page, "#home", file("<img src=x onerror=window.__hacked=1>.csv"));
  await page.locator(HOME).fill("quick");
  await page.locator(HOME).press("Enter");
  await page.locator("#pane .feed").getByText("Files:").waitFor();
  await page.locator(".result-line:not([hidden])").waitFor();
  await shot(page, "result-line");
  const said = await page.locator(".result-line").innerText();
  const hacked = await page.evaluate(() => window.__hacked ?? 0);
  return { bug: hacked !== 0 || /undefined|\{/.test(said), saw: `hacked: ${hacked}; ${JSON.stringify(said)}` };
});

probe("continuing a paused task with the time out opens the way to more time", async (page) => {
  const task = await call(page, "/api/tasks", "POST", { goal: "hang", project_id: "default" });
  const until = async (status) => {
    for (let i = 0; i < 100 && (await call(page, `/api/tasks/${task.id}`)).status !== status; i++) await page.waitForTimeout(150);
  };
  await until("running");
  await call(page, `/api/tasks/${task.id}/pause`, "POST");
  await until("paused");
  await plan(page, { balance_seconds: 0, work_seconds_left: 0 });
  let asked = 0;
  await page.route("**/api/tasks/*/resume", (route) => { asked += 1; return json(route, 402, refusal("no_hours")); });
  await page.goto(`${page.base}/workspace/s/${task.public_id}`);
  await page.locator(".session-controls .btn.primary").click();
  const opened = await page.locator("#modals .dialog").waitFor({ timeout: 2000 }).then(() => true, () => false);
  return { bug: !opened || asked !== 0, saw: `${opened ? "the window" : "no window"}, ${asked} refused requests` };
});

probe("a paid plan with its time out is led to where time is sold, not back", async (page) => {
  await plan(page, { status: "active", plan: "start", balance_seconds: 0, work_seconds_left: 0 });
  await page.route("**/api/billing/subscription", (route) => json(route, 200, { status: "active", plan: "start", balance_seconds: 0 }));
  await home(page);
  await page.locator(HOME).fill("quick");
  await page.locator(HOME).press("Enter");
  const button = page.locator("#modals .dialog .btn.primary");
  await button.waitFor();
  await shot(page, "paid-time-is-up");
  const wanted = await button.innerText();
  await button.click();
  await page.waitForTimeout(1500);
  const at = new URL(page.url()).pathname;
  const buys = await page.getByRole("button", { name: /Buy about/ }).count();
  return { bug: at !== "/dashboard" || buys !== 1, saw: `"${wanted}" leads to ${at}, ${buys} buttons that sell time` };
});

probe("the consent boxes give way to the address that was asked for", async (page) => {
  await signIn(page);
  await page.goto(`${page.base}/workspace/p/77`);
  await page.locator("#accept-terms").waitFor();
  // The first answer is lost on the way back: the server has accepted, the page has not heard.
  let lost = false;
  await page.route("**/api/me/terms", async (route) => {
    if (lost) return route.continue();
    lost = true;
    await route.fetch();
    return route.abort();
  });
  await page.locator("#accept-terms").check();
  await page.locator("#accept-privacy").check();
  const start = page.getByRole("button", { name: "Start", exact: true });
  await start.click();
  await page.locator(".banner.err").waitFor();
  await call(page, "/api/billing/dev/skip-checkout", "POST", { plan: "trial" });
  await start.click();
  await page.waitForURL(/\/workspace\//, { timeout: 5000 }).catch(() => {});
  return { bug: !page.url().endsWith("/workspace/p/77"), saw: `landed on ${new URL(page.url()).pathname}${new URL(page.url()).search}` };
}, { ready: false });

probe("a payment page left open does not hide the plans, and a trial has a way back", async (page) => {
  const config = await call(page, "/api/billing/config");
  const prices = { start: "390.00", pro: "1190.00", max: "2990.00", hours: "390.00" };
  await page.route("**/api/billing/config", (route) => json(route, 200, { ...config, enabled: true, dev: false, charge: { currency: "RUB", methods: [2], prices } }));
  await page.route("**/api/billing/eligibility", (route) => json(route, 200, { trial_eligible: false, trial_used: true, payment_pending: true, github_linked: true }));
  await page.route("**/api/billing/sync", async (route) => json(route, 200, await call(page, "/api/billing/subscription")));
  // The first screen uses what came inside the page; the next ones ask the server, which is where the test speaks.
  await page.goto(`${page.base}/start`);
  await page.getByText("Skip (dev)").waitFor();
  await page.evaluate(() => { history.pushState(null, "", "/start?next=/workspace/p/1"); dispatchEvent(new PopStateEvent("popstate")); });
  await page.getByText("Waiting for the payment").waitFor();
  await shot(page, "payment-pending");
  const way = page.getByRole("button", { name: /not paid/ });
  if (!(await way.count())) return { bug: true, saw: "only the waiting line" };
  await way.click();
  await page.waitForTimeout(300);
  await shot(page, "plans-on-trial");
  const plans = await page.getByRole("button", { name: /^Pay: (Start|Pro|Max)/ }).count();
  const warned = await page.getByText("do not pay twice").count();
  const back = await page.getByRole("link", { name: "Back to workspace" }).getAttribute("href");
  return { bug: plans !== 3 || warned !== 1 || back !== "/workspace/p/1", saw: `${plans} plans, "do not pay twice" ${warned ? "beside them" : "missing"}, the way back is ${back}` };
});

probe("the settings page, where the trial's texts send the person, has a way to the plans", async (page) => {
  await page.goto(`${page.base}/settings#plan`);
  const way = page.locator("#plan").getByRole("link", { name: "Choose a plan" });
  await page.locator("#plan p").first().waitFor();
  await shot(page, "settings-plan");
  const href = (await way.count()) ? await way.getAttribute("href") : "nothing";
  return { bug: href !== "/start", saw: `leads to ${href}` };
});

probe("a payment that failed is said once", async (page) => {
  await page.goto(`${page.base}/workspace/?payment=failed`);
  const said = await page.locator(".toast").getByText("did not go through").waitFor({ timeout: 6000 }).then(() => true, () => false);
  return { bug: !said || page.url().includes("payment"), saw: `${said ? "said" : "nothing said"}, the address is ${page.url().replace(page.base, "")}` };
});

probe("a double press makes one key, and a list that fails does not take it away", async (page) => {
  let made = 0;
  await page.route("**/api/sdk-keys", async (route) => {
    if (route.request().method() === "POST") {
      const n = ++made;
      await page.waitForTimeout(500);
      return json(route, 200, { id: n, name: "laptop", prefix: "kvk_abc", key: `kvk_secret_${n}`, revoked: false, frozen: false, last_used_at: null });
    }
    if (made) return json(route, 500, refusal("internal"));
    return json(route, 200, { keys: [], base_urls: { openai: "https://x/openai" }, plan_allows_sdk: true, max_active_keys: 5 });
  });
  await home(page);
  await page.locator("#rail").getByRole("button", { name: "Settings" }).click();
  await page.waitForURL("**/settings");
  await page.getByRole("link", { name: "Keys for your own programs" }).click();
  const name = page.locator("#modals input.field").last();
  await name.fill("laptop");
  await name.press("Enter");
  await name.press("Enter").catch(() => {});
  await page.waitForTimeout(1800);
  await shot(page, "sdk-key");
  const shown = () => page.locator("#modals input[readonly]").evaluateAll((all) => all.map((one) => one.value).join());
  const one = [made, await shown()];
  await page.keyboard.press("Escape");
  await page.mouse.click(5, 5);
  await page.waitForTimeout(500);
  await name.fill("second").catch(() => {});
  await name.press("Enter").catch(() => {});
  await page.waitForTimeout(1200);
  const both = await shown();
  await page.locator("#modals").getByRole("button", { name: "Close", exact: true }).click();
  await page.waitForTimeout(500);
  const left = await page.locator("#modals .dialog").count();
  return { bug: one.join() !== "1,kvk_secret_1" || both !== "kvk_secret_2,kvk_secret_1" || left !== 0, saw: `${one[0]} keys after two presses, shown: ${one[1] || "none"}; after Esc, a press beside it and a second key: ${both || "none"}; ${left} windows after Close` };
});

probe("a refresh of the account does not take the button from under the finger", async (page) => {
  await page.goto(`${page.base}/workspace/`);
  const line = page.locator(".starter").first();
  await line.waitFor();
  await line.evaluate((el) => { el.dataset.mark = "same"; el.focus(); });
  await page.waitForTimeout(500);
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await page.waitForTimeout(1200);
  await shot(page, "first-screen");
  const same = await page.locator('.starter[data-mark="same"]').count();
  const focus = await page.evaluate(() => document.activeElement.dataset.mark ?? document.activeElement.tagName);
  return { bug: same !== 1 || focus !== "same", saw: `${same ? "the same line" : "a line made again"}, focus on ${focus}` };
});

probe("one failure of the server on the first load does not leave a page that swallows the message", async (page) => {
  let broken = true;
  await page.route("**/api/me", (route) => (broken ? json(route, 500, refusal("internal")) : route.continue()));
  await page.goto(`${page.base}/workspace/`);
  await page.locator(HOME).fill("quick");
  await page.locator(HOME).press("Enter");
  await page.waitForTimeout(600);
  const said = await page.locator("#home .notice").innerText({ timeout: 1500 }).catch(() => "");
  broken = false;
  await page.waitForTimeout(5000);
  const n = (await call(page, "/api/tasks")).length;
  return { bug: !said || n !== 1, saw: `said ${JSON.stringify(said)}, then ${n} tasks` };
});

probe("the first task stands in the project the cloud chose, and opens once", async (page) => {
  await page.addInitScript(() => {
    const Real = window.WebSocket;
    window.__streams = 0;
    window.WebSocket = class extends Real { constructor(...args) { super(...args); window.__streams += 1; } };
  });
  await home(page);
  await page.locator(HOME).fill("quick");
  await page.locator(HOME).press("Enter");
  await page.locator(".result-line:not([hidden])").waitFor();
  const meta = await page.locator("#pane .session-meta").innerText();
  await page.locator(".rail-home").click();
  await page.locator(".rail-home").focus();
  await page.locator(".drawer-sessions button").first().click();
  await page.waitForTimeout(800);
  const streams = await page.evaluate(() => window.__streams);
  return { bug: !meta.startsWith("My files") || streams !== 1, saw: `the header says ${JSON.stringify(meta)}, ${streams} streams for one task` };
});

probe("the first load on a dead link goes on by itself", async (page) => {
  let down = true;
  await page.route("**/api/me", (route) => (down ? route.abort() : route.continue()));
  await page.goto(`${page.base}/workspace/`);
  await page.locator(HOME).fill("quick");
  await page.locator(HOME).press("Enter");
  await page.waitForTimeout(500);
  const said = await page.locator("#home .notice").innerText({ timeout: 1500 }).catch(() => "");
  down = false;
  await page.waitForTimeout(5500);
  const n = (await call(page, "/api/tasks")).length;
  return { bug: !said || n !== 1, saw: `said ${JSON.stringify(said)}, then ${n} tasks` };
});

// -- run --------------------------------------------------------------------------------------------------------------
const browser = await pw.chromium.launch(process.env.CHROMIUM_EXECUTABLE ? { executablePath: process.env.CHROMIUM_EXECUTABLE } : {});
const results = [];
async function run(one) {
  let server, context;
  const row = { name: one.name };
  try {
    server = await startServer();
    context = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: "en-US" });
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    page.setDefaultTimeout(12000);
    page.base = server.url;
    if (one.ready) await prepare(page);
    Object.assign(row, await one.fn(page));
    if (errors.length) row.errors = [...new Set(errors)];
  } catch (error) {
    row.broken = String(error.message).split("\n").slice(0, 3).join(" | ");
  } finally {
    await context?.close().catch(() => {});
    await server?.stop();
  }
  results.push(row);
}
const queue = probes.filter((one) => !ONLY || ONLY.test(one.name));
await Promise.all(Array.from({ length: Number(process.env.JOBS ?? 2) }, async () => { while (queue.length) await run(queue.shift()); }));
await browser.close();
for (const row of results) {
  console.log(`${row.broken ? "PROBE?" : row.bug ? "BUG   " : "ok    "} ${row.name}\n         ${row.broken ?? row.saw}${row.errors ? `\n         page errors: ${row.errors.join("; ")}` : ""}`);
}
process.exit(results.some((row) => row.bug || row.broken || row.errors) ? 1 : 0);
