import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import test from "node:test";
import { createAgent, reduce } from "../js/reducer.js";
import { doing } from "../js/panels/screen.js";
import { lang } from "../js/i18n.js";
import { callLabel, inToolWords } from "../js/tool-words.js";

const phone = new URL("../../mobile/js/tool-words.js", import.meta.url);
test("both pages read the core's calls with the same file", { skip: !existsSync(phone) }, () => {
  assert.equal(readFileSync(new URL("../js/tool-words.js", import.meta.url), "utf8"), readFileSync(phone, "utf8"));
});

// As the core sends them now (kernel/protocol/tool_view.py).
const food = { kind: "skill", name: { en: "Search for food", ru: "Поиск еды" }, target: "лагман", skill: { en: "Food order", ru: "Заказ еды" }, input: {} };
const step = (id, tool, more = {}) => ({ type: "step", step: 1, call_id: id, user_message: "", tool, ...more });

test("a call is named in the person's language, and its result says nothing of ids and seconds", () => {
  lang.current = "ru";
  const agent = createAgent("a", "");
  reduce(agent, step("1", food));
  reduce(agent, { type: "action_result", call_id: "1", step: 1, ok: true, summary: "skill.search: done in 0 s", output: "null", tool: { kind: "skill", name: { en: "", ru: "" } } });
  reduce(agent, { type: "skill", skill: "food", name: "Заказ еды", state: "attached" });
  assert.equal(agent.items.length, 1, "attaching a skill is a step of its own, not a note as well");
  const [call] = agent.items;
  assert.deepEqual([call.label, call.phase, call.summary, call.output], ["Поиск еды: лагман", "ok", "", ""]);
  reduce(agent, { type: "action_result", call_id: "1", step: 1, ok: false, summary: "Yandex Eda did not answer", tool: { kind: "skill" } });
  assert.equal(call.summary, "Yandex Eda did not answer", "a failure keeps its reason");
  assert.equal(callLabel(food, "en"), "Search for food: лагман");
});

test("files Kvist makes and commands she runs are still told apart", () => {
  lang.current = "ru";
  const agent = createAgent("a", "");
  reduce(agent, step("w", { kind: "write", name: { en: "Create file", ru: "Создание файла" }, target: "a.md", input: { path: "a.md", content: "x\n" } }));
  reduce(agent, { type: "action_result", call_id: "w", step: 1, ok: true, summary: "", path: "a.md", lines_added: 1, file_delta: { created: true, changed: true }, tool: { kind: "write" } });
  assert.deepEqual([...agent.made.keys()], ["a.md"]);
  assert.equal(agent.items[0].args.content, "x\n");
  const run = inToolWords(step("t", { kind: "terminal", name: { ru: "Терминал" }, target: "npm test", purpose: "Проверяю сборку", input: { command: "npm test" } }), "ru");
  assert.deepEqual([run.action_type, run.action_description, run.action_args.command], ["run_shell", "Проверяю сборку", "npm test"]);
  const added = inToolWords(step("e", { kind: "edit", name: { ru: "Изменения" }, target: "a.md", input: { path: "a.md", new_text: "y" } }), "ru");
  assert.deepEqual([added.action_type, added.action_args.content], ["append_file", "y"]);
});

test("words without a call draw no card, a question is asked in its own words, an old event is left alone", () => {
  const agent = createAgent("a", "");
  reduce(agent, { type: "step", step: 1, call_id: "x", user_message: "Смотрю меню." });
  assert.deepEqual(agent.items.map((item) => [item.kind, item.text]), [["reply", "Смотрю меню."]]);
  reduce(agent, step("q", { kind: "question", name: { ru: "Вопрос вам" }, target: "Острый или нет?", input: {} }));
  assert.deepEqual([agent.items[1].kind, agent.items[1].args.question], ["question", "Острый или нет?"]);
  const old = { type: "step", action_type: "read_file", action_args: { path: "a" }, action_description: "Read a" };
  assert.equal(inToolWords(old, "ru"), old);
});

test("the head of the browser says what is done in it", () => {
  lang.current = "ru";
  const agent = createAgent("a", "");
  const view = { screen_id: "browser", skill: "browser", title: "Браузер" };
  assert.equal(doing(agent, view), "");
  reduce(agent, step("1", { kind: "skill", name: { en: "Open page", ru: "Открытие страницы" }, target: "https://ozon.ru", skill: { en: "Browser", ru: "Браузер" }, input: {} }));
  reduce(agent, step("2", food));
  assert.equal(doing(agent, view), "Открытие страницы: https://ozon.ru");
});
