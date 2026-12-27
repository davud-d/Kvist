import assert from "node:assert/strict";
import test from "node:test";
import { everyModel, markOf, modelGroups, shortTime } from "../../js/model-groups.js";

const model = (label, coef, extra = {}) => ({ id: label.toLowerCase().replace(/[ .]/g, "-"), label, coef, vendor: label.startsWith("Claude") ? "anthropic" : "deepseek", ...extra });
const MODELS = [model("Claude Sonnet 4.6", 75), model("Claude Sonnet 5", 50), model("Claude Sonnet 5.5", 40), model("DeepSeek V4 Pro", 20), model("DeepSeek V4.1 Flash", 5), model("Claude Haiku 5.5", 2)];
const labels = (list) => list.map((item) => item.label);

test("each kind of model has one row, its newest version, the longest-lasting first; the rest wait behind More", () => {
  const { main, older, closed } = modelGroups(MODELS);
  assert.deepEqual(labels(main), ["Claude Haiku 5.5", "DeepSeek V4.1 Flash", "DeepSeek V4 Pro", "Claude Sonnet 5.5"]);
  assert.deepEqual(labels(older), ["Claude Sonnet 5", "Claude Sonnet 4.6"]);
  assert.deepEqual(closed, []);
});

test("the model in use is always in sight, an old version too", () => {
  const { main, older } = modelGroups(MODELS, "claude-sonnet-4-6");
  assert.ok(labels(main).includes("Claude Sonnet 4.6") && labels(main).includes("Claude Sonnet 5.5"));
  assert.deepEqual(labels(older), ["Claude Sonnet 5"]);
});

test("a vendor the country closes is one row, and no model is lost", () => {
  const lock = { reason: "region", vendor_label: "Anthropic" };
  const { main, closed } = modelGroups(MODELS.map((item) => (item.vendor === "anthropic" ? { ...item, locked: true, lock } : item)));
  assert.deepEqual(labels(main), ["DeepSeek V4.1 Flash", "DeepSeek V4 Pro"]);
  assert.deepEqual(closed.map(({ vendor, name, models }) => [vendor, name, models.length]), [["anthropic", "Claude", 4]]);
  assert.equal(closed[0].lock, lock);
});

test("time in the column is short and never promises more than there is", () => {
  assert.deepEqual([36000, 35989, 180000, 1199, 0].map((s) => shortTime(s, "ru")), ["10 ч", "9,5 ч", "50 ч", "19 мин", "0 мин"]);
  assert.equal(shortTime(9000, "en"), "2.5 h");
});

test("Claude and GPT are known by their own marks, not their makers'", () => {
  assert.deepEqual(["anthropic", "chatgpt", "openai", "deepseek"].map(markOf), ["claude", "openai", "openai", "deepseek"]);
});

test("the short list holds only what Kvist recommends and the model in use; the whole list has everything, by maker", () => {
  const all = [...MODELS, model("GPT-6.2 Sol", 40, { id: "openai/gpt-6.2-sol", vendor: "openai", vendor_label: "OpenAI", featured: false }),
    model("Gemini 3.1 Pro", 50, { id: "google/gemini-3.1-pro", vendor: "google", vendor_label: "Google", featured: false, locked: true })];
  assert.equal(labels(modelGroups(all).main).includes("GPT-6.2 Sol"), false);
  assert.deepEqual(modelGroups(all).closed, []);
  assert.ok(labels(modelGroups(all, "openai/gpt-6.2-sol").main).includes("GPT-6.2 Sol"));
  assert.deepEqual(everyModel(all, "").map((maker) => maker.vendor).sort(), ["anthropic", "deepseek", "openai"]);
  for (const query of ["gpt 6.2", "OpenAI sol", "openai/gpt-6.2"]) assert.deepEqual(everyModel(all, query).flatMap((maker) => labels(maker.models)), ["GPT-6.2 Sol"]);
  assert.deepEqual(everyModel(all, "no such thing"), []);
});
