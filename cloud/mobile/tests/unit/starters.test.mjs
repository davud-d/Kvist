import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { AFTER_UPLOAD, STARTERS } from "../../js/starters.js";

test("six occupations, three lines each, both languages, the right ones about a picture", () => {
  assert.deepEqual(STARTERS.map((s) => s.id), ["accounting", "clinic", "shop", "study", "business", "home"]);
  for (const group of STARTERS) {
    assert.ok(group.label.ru && group.label.en);
    assert.equal(group.lines.length, 3, group.id);
    for (const line of group.lines) assert.ok(line.ru.trim() && line.en.trim() && typeof line.photo === "boolean");
  }
  assert.deepEqual(STARTERS.map((s) => s.lines.map((l) => l.photo)),
    [[true, false, false], [false, false, true], [true, false, false], [false, false, false], [false, false, false], [false, false, false]]);
});

test("brackets pair up in both languages, so there is always one part to replace", () => {
  for (const line of STARTERS.flatMap((s) => s.lines)) {
    for (const text of [line.ru, line.en]) {
      assert.equal((text.match(/\[/g) ?? []).length, (text.match(/\]/g) ?? []).length, text);
    }
  }
});

test("each occupation has its line for a file", () => {
  for (const group of STARTERS) assert.ok(AFTER_UPLOAD[group.id].ru && AFTER_UPLOAD[group.id].en, group.id);
});

test("the starters are the same file on the phone and the workspace (when the workspace has its copy)", () => {
  let other;
  try {
    other = readFileSync(new URL("../../../workspace/js/starters.js", import.meta.url), "utf8");
  } catch {
    return;
  }
  assert.equal(other, readFileSync(new URL("../../js/starters.js", import.meta.url), "utf8"));
});
