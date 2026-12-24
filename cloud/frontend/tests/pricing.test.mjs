import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { test } from "node:test";
import { counted, RUNS, timesInPlan } from "../src/demo.mjs";
import { renderPricing } from "../src/pricing.mjs";
import { DEFAULT_COEF } from "../src/work.mjs";

const locale = (name) => JSON.parse(readFileSync(new URL(`../src/i18n/${name}.json`, import.meta.url), "utf8"));

test("the pricing header has a way back into the account in both locales", () => {
  for (const [name, label] of [["ru", "Войти"], ["en", "Sign in"]]) {
    const html = renderPricing(locale(name), { plans: [] }, "");
    assert.ok(html.includes(`<a class="chip" href="/auth/choose?next=/workspace/">${label}</a>`));
    assert.ok(html.includes('<a class="chip" href="/workspace/">'));
  }
});

const catalog = JSON.parse(readFileSync(new URL("../src/plans.json", import.meta.url), "utf8"));

test("the work-time coefficient is the default model's, from the server catalog", () => {
  const models = JSON.parse(readFileSync(new URL("../../backend/kvist_cloud/llm_models.json", import.meta.url), "utf8"));
  const found = (models.models || models).find((model) => model.id === "deepseek-flash");
  assert.equal(found.coef, DEFAULT_COEF);
});

test("the landing speaks of work, not of machines, keys or repositories", () => {
  for (const name of ["ru", "en"]) {
    const html = renderPricing(locale(name), catalog, "");
    assert.ok(!/vCPU|\bRAM\b|репозитор|repositor|ключ модел|model key/i.test(html.replace(/<table[\s\S]*<\/table>/, "")));
    assert.ok(["<!--cta-->", "<!--google-->", "<!--gmail-->"].every((mark) => html.includes(mark)));
    assert.ok(html.includes("/auth/github/login"));
  }
  const ru = renderPricing(locale("ru"), catalog, "");
  assert.ok(ru.includes("около 10 ч работы Kvist в месяц"), "Start: 50 wallet hours are 10 hours of work");
  assert.ok(ru.includes("Около 15 минут работы Kvist"), "75 wallet minutes are 15 minutes of work");
  assert.ok(ru.includes("или все 50 ч, если подключить свою модель"));
});

test("trying it leads to the work, paying to the plans: a person already on a trial must not land on a price list", () => {
  const html = renderPricing(locale("en"), catalog, "");
  const offer = html.slice(html.indexOf("hero-words"), html.indexOf("data-demo"));
  assert.ok(offer.includes('href="/auth/choose?next=/workspace/"') && offer.includes('href="/auth/github/login?next=/workspace/"'));
  assert.ok(!offer.includes("next=/start"));
  assert.ok(html.slice(html.indexOf("paid-title")).includes('href="/auth/choose?next=/start"'));
});

test("the page shows real work finished before any script, and each picture of it exists", () => {
  for (const name of ["ru", "en"]) {
    const html = renderPricing(locale(name), catalog, "");
    const pictures = [...html.matchAll(/\/assets\/demo\/([\w-]+\.webp)/g)].map((found) => found[1]);
    assert.ok(pictures.length > 10);
    for (const picture of pictures) assert.ok(existsSync(new URL(`../src/demo/${picture}`, import.meta.url)), picture);
    assert.equal((html.match(/class="demo-run"[^>]*>/g) ?? []).filter((tag) => !tag.includes("hidden")).length, 1);
    assert.ok(!html.includes("undefined") && !/\{[a-z]\}/.test(html));
  }
});

test("what a plan holds is counted from the time the shown work really took", () => {
  const start = catalog.plans.find((plan) => plan.id === "start");
  // 50 wallet hours are 10 hours of work: 36000 s over the 1325 s the presentation took.
  assert.equal(timesInPlan(RUNS.ru[0], start), 27);
  assert.deepEqual([1, 2, 5, 11, 21, 62].map((n) => counted(n, ["отчёт", "отчёта", "отчётов"], "ru")), ["1 отчёт", "2 отчёта", "5 отчётов", "11 отчётов", "21 отчёт", "62 отчёта"]);
});
