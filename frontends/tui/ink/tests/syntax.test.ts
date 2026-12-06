import assert from "node:assert/strict"
import { test } from "node:test"

import { monokai } from "../ui/skins/claude-code/palette.js"
import { ansiSyntaxColor, syntaxColor } from "../ui/skins/claude-code/syntax.js"

test("scopes get Monokai colours, and plain text keeps the terminal's own", () => {
  assert.equal(syntaxColor(null), undefined)
  assert.equal(syntaxColor("keyword", "return"), monokai.keyword)
  assert.equal(syntaxColor("keyword", "def"), monokai.definition)
  assert.equal(syntaxColor("title.function_"), monokai.function)
  assert.equal(syntaxColor("params"), monokai.params)
  assert.equal(syntaxColor("string"), monokai.string)
  assert.equal(syntaxColor("number"), monokai.number)
  assert.equal(syntaxColor("comment"), monokai.comment)
  assert.equal(syntaxColor("variable"), undefined)
})

test("an answer's code blocks use the terminal's own 16 colours", () => {
  assert.equal(ansiSyntaxColor("comment"), "green")
  assert.equal(ansiSyntaxColor("number"), "green")
  assert.equal(ansiSyntaxColor("built_in"), "cyan")
  assert.equal(ansiSyntaxColor("variable"), undefined)
  assert.equal(ansiSyntaxColor(null), undefined)
})
