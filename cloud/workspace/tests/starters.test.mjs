import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { test } from "node:test";

import { AFTER_UPLOAD, bracketSpan, STARTERS } from "../js/starters.js";

// The phone page speaks the same lines from the same file. Until the phone's file exists in this tree (the two
// streams are merged by the orchestrator, who copies it over) the comparison has nothing to compare with.
test("the starting lines are the phone page's file, unchanged", { skip: !existsSync(new URL("../../mobile/js/starters.js", import.meta.url)) }, () => {
  const here = readFileSync(new URL("../js/starters.js", import.meta.url), "utf8");
  const phone = readFileSync(new URL("../../mobile/js/starters.js", import.meta.url), "utf8");
  assert.equal(here, phone, "copy cloud/mobile/js/starters.js to cloud/workspace/js/starters.js");
});

test("every occupation has three lines and a fourth for a file, in both languages", () => {
  assert.deepEqual(STARTERS.map((starter) => starter.id), ["accounting", "clinic", "shop", "study", "business", "home"]);
  for (const starter of STARTERS) {
    assert.equal(starter.lines.length, 3);
    assert.ok(starter.label.ru && starter.label.en);
    for (const line of starter.lines) assert.ok(line.ru && line.en && typeof line.photo === "boolean");
    assert.ok(AFTER_UPLOAD[starter.id].ru && AFTER_UPLOAD[starter.id].en);
  }
});

test("the first square brackets of a line are what gets selected for typing over", () => {
  assert.deepEqual(bracketSpan("в [Кыргызстане] на [январь]"), [2, 15]);
  assert.deepEqual(bracketSpan("no brackets"), [11, 11]);
  assert.deepEqual(bracketSpan("open [only"), [10, 10]);
});

for (const name of ["js/season.js", "css/season.css", "js/model-groups.js", "js/effort-ends.js", "js/effort-track.js", "css/effort-ends.css"]) {
  test(`${name} is the phone page's file, unchanged`, { skip: !existsSync(new URL(`../../mobile/${name}`, import.meta.url)) }, () => {
    const [here, phone] = ["..", "../../mobile"].map((root) => readFileSync(new URL(`${root}/${name}`, import.meta.url), "utf8"));
    assert.equal(here, phone, `copy cloud/mobile/${name} to cloud/workspace/${name}`);
  });
}
