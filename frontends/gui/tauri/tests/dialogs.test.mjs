// The dialogs of the core's questions, drawn into a DOM just large enough for `h` and `makeDialog`.
// Run: node --test frontends/gui/tauri/tests
import assert from "node:assert/strict";
import test from "node:test";

class Element {
  constructor(tag) {
    Object.assign(this, { tag, className: "", style: {}, dataset: {}, children: [], attributes: {} });
  }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; }
  setAttribute(name, value) { this.attributes[name] = value; }
  addEventListener() {}
  scrollIntoView() {}
  // The selectors of `spec.focus`: a tag or classes.
  querySelector(selector) {
    const [tag, ...classes] = selector.split(".");
    for (const child of this.children.filter((node) => node instanceof Element)) {
      const own = child.className.split(" ");
      if ((!tag || child.tag === tag) && classes.every((name) => own.includes(name))) return child;
      const found = child.querySelector(selector);
      if (found) return found;
    }
    return null;
  }
  matches(selector) { return selector.split(", ").includes(this.tag); }
  focus() { document.activeElement = this; }
  get textContent() { return this.children.map((child) => child.textContent ?? String(child)).join("\n"); }
  find(className) {
    if (this.className.split(" ").includes(className)) return this;
    for (const child of this.children) {
      const found = child instanceof Element ? child.find(className) : null;
      if (found) return found;
    }
    return null;
  }
}
globalThis.document = { createElement: (tag) => new Element(tag), documentElement: new Element("html") };

const { makeDialog } = await import("../ui/js/views/dialogs.js");
const { lang, localized } = await import("../ui/js/i18n.js");
const { createAgent, reduce } = await import("../ui/js/reducer.js");

// The fields as `InputRequestEvent.to_dict` sends them (kernel/protocol/frontend_protocol.py).
function shown(request) {
  const agent = createAgent("a", "/w");
  reduce(agent, { type: "input_request", request_id: "r", body: "", options: null, current_value: "", help_text: "", ...request });
  return makeDialog(agent);
}

test("a command to approve is shown whole with its reason", () => {
  const dialog = shown({ kind: "confirm", title: "Dangerous command", subject: { kind: "command", command: "rm -rf build / tmp", reason: "removes files" }, remember_pattern: "rm *" });
  assert.equal(dialog.find("call-output").textContent, "rm -rf build / tmp");
  assert.match(dialog.textContent, /removes files/);
  assert.match(dialog.textContent, /allow always: rm \*/);
});

test("an overwrite shows every changed line, those that look like a file header too", () => {
  const added = Array.from({ length: 300 }, (_, i) => `+row ${i}`);
  const diff = ["--- a/q.sql", "+++ b/q.sql", "@@ -1,2 +1,301 @@", "--- keep the backup", "+++ counter", ...added, "\\ patch truncated"].join("\n");
  const dialog = shown({ kind: "confirm", title: "File overwrite", subject: { kind: "overwrite", path: "q.sql", diff } });
  const lines = dialog.find("diff").children.map((line) => line.textContent);
  assert.deepEqual(lines, diff.split("\n").slice(2));
  assert.equal(dialog.find("dialog-path").textContent, "q.sql");
});

test("a plain question and a choice show the body as it came", () => {
  const body = "mail.send\nto: a / b\nкому: всем";
  assert.equal(shown({ kind: "confirm", title: "Allow this send?", body }).find("call-output").textContent, body);
  const fetch = shown({ kind: "choice", title: "Fetch a page from a.example?", body: "https://a.example/?q=secret", options: [{ value: "once", label: "Yes" }, { value: "deny", label: "No" }] });
  assert.equal(fetch.find("call-output").textContent, "https://a.example/?q=secret");
});

test("the refusal gets the focus, and a message being typed keeps it", async () => {
  const command = { kind: "confirm", title: "Dangerous command", subject: { kind: "command", command: "rm -rf build", reason: "" }, remember_pattern: "rm *" };
  const focusedAfter = async (request, before) => {
    document.activeElement = before;
    shown(request);
    await Promise.resolve();
    return document.activeElement;
  };
  const composer = Object.assign(new Element("textarea"), { value: "" });
  assert.equal((await focusedAfter(command, composer)).textContent, "deny");
  assert.equal((await focusedAfter({ ...command, subject: { kind: "overwrite", path: "a", diff: "" } }, composer)).textContent, "deny");
  assert.equal((await focusedAfter({ kind: "confirm", title: "Allow this send?" }, composer)).textContent, "no");
  composer.value = "and then";
  assert.equal(await focusedAfter(command, composer), composer);
  assert.equal(await focusedAfter({ kind: "confirm", title: "Allow this send?" }, composer), composer);
});

test("a message in two languages gives one of them, a slash of its own cuts nothing", () => {
  const both = "Read 1 / 2 pages? / Прочитать 1 / 2 страниц?";
  assert.equal(localized(both), "Read 1 / 2 pages?");
  assert.equal(localized("Mail: delete a / b?"), "Mail: delete a / b?");
  assert.equal(localized("Почта: удалить a / b?"), "Почта: удалить a / b?");
  lang.current = "ru";
  assert.equal(localized(both), "Прочитать 1 / 2 страниц?");
  assert.equal(localized("Mail: delete a / b?"), "Mail: delete a / b?");
  lang.current = "en";
});
