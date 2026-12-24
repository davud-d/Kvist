import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { renderPricing } from "../src/pricing.mjs";
import { DEFAULT_COEF } from "../src/work.mjs";

const locale = (name) => JSON.parse(readFileSync(new URL(`../src/i18n/${name}.json`, import.meta.url), "utf8"));

test("the pricing header has a way back into the account in both locales", () => {
  for (const [name, label] of [["ru", "Войти"], ["en", "Sign in"]]) {
    const html = renderPricing(locale(name), { plans: [] }, "");
    assert.ok(html.includes(`<a class="chip" href="/auth/choose?next=/dashboard">${label}</a>`));
    assert.ok(html.includes('<a class="chip" href="/dashboard">'));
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
    assert.ok(!/vCPU|RAM|репозитор|repositor|ключ модел|model key/i.test(html.replace(/<table[\s\S]*<\/table>/, "")));
    assert.ok(html.includes("<!--cta-->") && html.includes("<!--google-->"));
    assert.ok(html.includes("/auth/github/login"));
  }
  const ru = renderPricing(locale("ru"), catalog, "");
  assert.ok(ru.includes("около 10 ч работы Kvist в месяц"), "Start: 50 wallet hours are 10 hours of work");
  assert.ok(ru.includes("Около 15 минут работы Kvist"), "75 wallet minutes are 15 minutes of work");
  assert.ok(ru.includes("или все 50 ч, если подключить свою модель"));
});

test("trying it leads to the work, paying to the plans: a person already on a trial must not land on a price list", () => {
  const html = renderPricing(locale("en"), catalog, "");
  const offer = html.slice(html.indexOf("trial-title"), html.indexOf("paid-title"));
  assert.ok(offer.includes('href="/auth/choose?next=/workspace/"') && offer.includes('href="/auth/github/login?next=/workspace/"'));
  assert.ok(!offer.includes("next=/start"));
  assert.ok(html.slice(html.indexOf("paid-title")).includes('href="/auth/choose?next=/start"'));
});
