import assert from "node:assert/strict";
import test from "node:test";

import { isStarterText, paywallReason, starterDetail } from "../js/funnel.js";

test("the window's reason is one of the server's three words", () => {
  const now = Date.parse("2026-12-20T12:00:00Z");
  assert.equal(paywallReason({ status: "trialing", trial_ends_at: "2026-12-30T00:00:00Z", balance_seconds: 0 }, now), "trial_out");
  assert.equal(paywallReason({ status: "trialing", trial_ends_at: "2026-12-10T00:00:00Z", balance_seconds: 600 }, now), "trial_days");
  assert.equal(paywallReason({ status: "active", balance_seconds: 0 }, now), "hours_out");
  assert.equal(paywallReason({ status: "none" }, now), "trial_out");
});

test("a starter line is told as occupation.number from one, and recognised after its brackets were filled", () => {
  assert.equal(starterDetail("accounting", 1), "accounting.2");
  const line = "Найди сроки сдачи отчётности для ИП в [Кыргызстане] на январь";
  assert.equal(isStarterText("Найди сроки сдачи отчётности для ИП в Казахстане на январь", line), true);
  assert.equal(isStarterText("Сделай что-то другое", line), false);
  assert.equal(isStarterText("anything", "[everything is a bracket]"), false);
});
