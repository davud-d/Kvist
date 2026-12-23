import test from "node:test"
import assert from "node:assert/strict"

import { pairRows, parseUnifiedDiff, renderRequestSubject } from "../renderer/overwrite-diff.js"

test("an overwrite diff is paired with removed lines left and added lines right", () => {
  const rows = parseUnifiedDiff("--- a/x\n+++ b/x\n@@ -2,3 +2,3 @@\n import os\n-DEBUG = False\n+DEBUG = True\n PORT = 1")
  assert.deepEqual(rows.map((r) => [r.kind, r.oldNo, r.newNo]), [["ctx", 2, 2], ["del", 3, null], ["add", null, 3], ["ctx", 4, 4]])
  const [, changed] = pairRows(rows)
  assert.equal(changed.left.text, "DEBUG = False")
  assert.equal(changed.right.text, "DEBUG = True")
})

test("the mark of a cut patch is a row the person sees", () => {
  const diff = "@@ -1 +1 @@\n-a\n+b\n\\ patch truncated"
  assert.match(parseUnifiedDiff(diff).at(-1).text, /patch truncated/)
  assert.equal(parseUnifiedDiff(diff.replace("patch truncated", "No newline at end of file")).at(-1).text, "b")
})

function createElement(tag, className, text) {
  const node = { tag, className, text, children: [], listeners: {} }
  node.append = (...children) => { for (const child of children) node.children.push(Object.assign(child, { parent: node })) }
  node.remove = () => node.parent.children.splice(node.parent.children.indexOf(node), 1)
  node.addEventListener = (name, listener) => { node.listeners[name] = listener }
  return node
}

test("a long change is shown from its start, and one press shows all of it", () => {
  const diff = ["--- a/x", "+++ b/x", "@@ -0,0 +1,100 @@", ...Array.from({ length: 100 }, (_, i) => `+row ${i}`)].join("\n")
  const [title, grid] = renderRequestSubject({ subject: { kind: "overwrite", path: "x", diff }, body: "" }, createElement)
  const added = () => grid.children.filter((cell) => cell.className === "diff-cell add").map((cell) => cell.children[1].text)
  assert.equal(title.text, "Overwrite x")
  assert.equal(added().length, 30)
  const more = grid.children.at(-1)
  assert.deepEqual([more.tag, more.text], ["button", "Show 70 more lines"])
  more.listeners.click()
  assert.deepEqual(added(), Array.from({ length: 100 }, (_, i) => `row ${i}`))
  assert.equal(grid.children.some((node) => node.className === "diff-more"), false)
})

test("a command to approve is shown with its reason, a request without a subject by its body", () => {
  const texts = (request) => renderRequestSubject(request, createElement).map((node) => node.text)
  // The core leaves the body of a command question empty (kernel/protocol/event_session.py).
  assert.deepEqual(texts({ subject: { kind: "command", command: "rm -rf build", reason: "removes files" }, body: "" }), ["rm -rf build", "removes files"])
  assert.deepEqual(texts({ body: "mail.send" }), ["mail.send"])
  assert.deepEqual(texts({ subject: { kind: "overwrite", path: "x", diff: "" }, body: "" }), ["Overwrite x"])
})
