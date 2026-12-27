import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";

const script = readFileSync(new URL("../../workspace/js/appearance.js", import.meta.url), "utf8");

function load(getItem, { address = "/settings", search = "", phone = false } = {}) {
  const dataset = {};
  const listeners = {};
  const went = [];
  runInNewContext(script, {
    DOMException,
    document: { documentElement: { dataset } },
    localStorage: { getItem },
    location: { pathname: address, search, replace: (to) => went.push(to) },
    matchMedia: () => ({ matches: phone }),
    window: { addEventListener: (name, fn) => { listeners[name] = fn; } },
  });
  return { dataset, listeners, went };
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

test("a phone is sent from the workspace to its own page, and only from there", () => {
  const goes = (address, options = {}) => load(() => null, { address, phone: true, ...options }).went;
  assert.deepEqual(goes("/workspace/"), ["/m/"]);
  assert.deepEqual(goes("/workspace/s/aB3_x"), ["/m/s/aB3_x"]);
  assert.deepEqual(goes("/workspace/p/7"), ["/m/p/7"]);
  assert.deepEqual(goes("/settings"), []);
  assert.deepEqual(goes("/workspace/", { search: "?settings=model" }), []);
  assert.deepEqual(goes("/workspace/", { phone: false }), []);
});
