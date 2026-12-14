import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";

const script = readFileSync(new URL("../../workspace/js/appearance.js", import.meta.url), "utf8");

function load(getItem) {
  const dataset = {};
  const listeners = {};
  runInNewContext(script, {
    DOMException,
    document: { documentElement: { dataset } },
    localStorage: { getItem },
    window: { addEventListener: (name, fn) => { listeners[name] = fn; } },
  });
  return { dataset, listeners };
}

test("the first paint and history restores follow Workspace preferences", () => {
  let prefs = { theme: "dark", speed: 0 };
  const { dataset, listeners } = load((key) => {
    assert.equal(key, "kvist.cloud.prefs");
    return JSON.stringify(prefs);
  });
  assert.deepEqual(dataset, { theme: "dark", motion: "off" });
  prefs = { theme: "light", speed: 1 };
  listeners.pageshow({ persisted: true });
  assert.deepEqual(dataset, { theme: "light", motion: "on" });
});

test("missing, malformed or blocked preferences leave the system in control", () => {
  for (const read of [() => null, () => "{", () => { throw new DOMException("blocked", "SecurityError"); }]) {
    assert.equal(load(read).dataset.theme, "system");
  }
});
