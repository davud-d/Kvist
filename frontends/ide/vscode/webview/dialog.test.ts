import assert from "node:assert/strict"
import { test } from "node:test"
import { build } from "esbuild"

// As much of a DOM as Preact needs to draw a dialog and to hear a click.
class FakeNode {
  childNodes: FakeNode[] = []
  parentNode: FakeNode | null = null
  attributes: Record<string, unknown> = {}
  listeners: Record<string, (event: object) => void> = {}
  onclick = null // Preact takes the event's name in lower case only when the node has it.
  style = { setProperty() {} }
  namespaceURI = "http://www.w3.org/1999/xhtml"
  nodeType: number
  constructor(readonly localName: string, public data = "") { this.nodeType = localName === "#text" ? 3 : 1 }
  get firstChild() { return this.childNodes[0] ?? null }
  get nextSibling() { return this.parentNode?.childNodes[this.parentNode.childNodes.indexOf(this) + 1] ?? null }
  get text(): string { return this.data + this.childNodes.map((child) => child.text).join("") }
  contains() { return true }
  remove() { this.parentNode?.removeChild(this) }
  removeChild(child: FakeNode) { this.childNodes.splice(this.childNodes.indexOf(child), 1); child.parentNode = null }
  insertBefore(child: FakeNode, before: FakeNode | null) {
    child.remove()
    this.childNodes.splice(before ? this.childNodes.indexOf(before) : this.childNodes.length, 0, child)
    child.parentNode = this
  }
  setAttribute(name: string, value: unknown) { this.attributes[name] = value }
  removeAttribute(name: string) { delete this.attributes[name] }
  addEventListener(type: string, listener: (event: object) => void) { this.listeners[type] = listener }
  click() { this.listeners.click!.call(this, { type: "click" }) }
  all(className: string): FakeNode[] {
    const own = String(this.attributes.class ?? "").split(" ").includes(className) ? [this] : []
    return [...own, ...this.childNodes.flatMap((child) => child.all(className))]
  }
}

async function drawDialog(request: object): Promise<FakeNode> {
  const bundle = await build({
    stdin: { contents: 'export { Dialog } from "./dialog"; export { h, render } from "preact"', resolveDir: import.meta.dirname },
    bundle: true, write: false, format: "cjs", loader: { ".svg": "empty" }, jsx: "automatic", jsxImportSource: "preact",
  })
  const root = new FakeNode("div")
  const page = { createElement: (tag: string) => new FakeNode(tag), createElementNS: (_: string, tag: string) => new FakeNode(tag), createTextNode: (data: string) => new FakeNode("#text", data), documentElement: root }
  const module = { exports: {} as Record<string, (...args: unknown[]) => unknown> }
  const window = { addEventListener() {}, kvistHost: { postMessage() {} }, matchMedia: () => ({ matches: false, addEventListener() {} }) }
  new Function("module", "exports", "window", "document", bundle.outputFiles[0]!.text)(module, module.exports, window, page)
  const { h, render, Dialog } = module.exports
  render!(h!(Dialog, { request: { type: "input_request", request_id: "r", body: "", options: null, current_value: "", help_text: "", ...request }, answer() {} }), root)
  return root
}

test("a long change is shown from its start, and one press shows all of it", async () => {
  const rows = Array.from({ length: 100 }, (_, i) => `row ${i}`)
  const diff = ["--- a/x", "+++ b/x", "@@ -0,0 +1,100 @@", ...rows.map((row) => `+${row}`)].join("\n")
  const root = await drawDialog({ kind: "confirm", title: "File overwrite", subject: { kind: "overwrite", path: "x", diff } })
  const shown = () => root.all("code-text").map((node) => node.text)
  assert.deepEqual(shown(), rows.slice(0, 30))
  const more = root.all("code-more")[0]!
  assert.deepEqual([more.localName, more.text], ["button", "Show 70 more lines"])
  more.click()
  await new Promise((resolve) => setTimeout(resolve, 20))
  assert.deepEqual(shown(), rows)
  assert.equal(root.all("code-more").length, 0)
})
