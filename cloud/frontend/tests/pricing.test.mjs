import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { renderPricing } from "../src/pricing.mjs";

const locale = (name) => JSON.parse(readFileSync(new URL(`../src/i18n/${name}.json`, import.meta.url), "utf8"));

test("the pricing header has a way back into the account in both locales", () => {
  for (const [name, label] of [["ru", "Войти"], ["en", "Sign in"]]) {
    const html = renderPricing(locale(name), { plans: [] }, "");
    assert.ok(html.includes(`<a class="chip" href="/auth/choose?next=/dashboard">${label}</a>`));
    assert.ok(html.includes('<a class="chip" href="/dashboard">'));
  }
});
