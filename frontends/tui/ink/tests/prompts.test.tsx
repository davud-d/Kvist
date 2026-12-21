import assert from "node:assert/strict"
import { test } from "node:test"

import { render } from "ink-testing-library"
import { createElement } from "react"

import { countdown } from "../dialog.js"
import type { InputOption, InputRequest } from "../protocol.js"
import { Prompt } from "../ui/prompts.js"

const plain = (text: string | undefined) => (text ?? "").replace(/\x1b\[[0-9;]*m/g, "")
const tick = () => new Promise((resolve) => setTimeout(resolve, 30))

const roles: InputOption[] = [
  { value: "auto", label: "Auto", description: "Pick per request" },
  { value: "coder", label: "Coder", description: "Edits code" },
  { value: "chat", label: "Chat", description: "No tools" },
]

const many: InputOption[] = Array.from({ length: 45 }, (_, i) => {
  const n = String(i + 1).padStart(2, "0")
  return { value: `m${n}`, label: `fake-model-${n}`, description: i % 5 === 0 ? `flagship ${n}` : `standard ${n}` }
})

function request(fields: Partial<InputRequest>): InputRequest {
  return { request_id: "r", kind: "choice", title: "Title", body: "", options: null, current_value: "", help_text: "", ...fields }
}

function mount(fields: Partial<InputRequest>) {
  const answers: unknown[] = []
  const app = render(createElement(Prompt, { request: request(fields), onAnswer: (value) => answers.push(value) }))
  return { app, answers, frame: () => plain(app.lastFrame()) }
}

test("a question with a deadline shows the clock under the dialog; one without shows none", () => {
  const language = process.env.KVIST_LANG
  process.env.KVIST_LANG = "en"
  try {
    const timed = mount({ kind: "confirm", title: "Allow?", timeout_seconds: 120 })
    assert.ok(timed.frame().includes("2:00 · no answer counts as no"))
    assert.ok(!mount({ kind: "confirm", title: "Allow?" }).frame().includes("⏱"))
  } finally {
    if (language === undefined) delete process.env.KVIST_LANG
    else process.env.KVIST_LANG = language
  }
})

test("the last three seconds are urgent, the rest are not", () => {
  assert.deepEqual(countdown(120, 0, false), { text: "2:00 · no answer counts as no", urgent: false })
  assert.equal(countdown(120, 116_000, false).urgent, false)
  assert.equal(countdown(120, 117_000, false).urgent, true)
  assert.deepEqual(countdown(120, 130_000, true), { text: "0:00 · без ответа будет «нет»", urgent: true })
})

test("an overwrite approval shows removed and added lines, not the raw unified diff", () => {
  const { app, frame } = mount({
    kind: "confirm", title: "File overwrite", remember_pattern: null,
    subject: { kind: "overwrite", path: "config.py", diff: "--- a/config.py\n+++ b/config.py\n@@ -1,3 +1,3 @@\n import os\n-DEBUG = False\n+DEBUG = True\n PORT = 8080" },
  })
  const out = frame()
  assert.ok(out.includes("Overwrite config.py"))
  assert.match(out, /−.*DEBUG = False/)
  assert.match(out, /\+.*DEBUG = True/)
  assert.doesNotMatch(out, /@@|\+\+\+ b\//)
  app.unmount()
})

test("a huge overwrite diff is clipped so every answer stays on screen", () => {
  const body = Array.from({ length: 80 }, (_, i) => `-old ${i}\n+new ${i}`).join("\n")
  const { app, frame } = mount({
    kind: "confirm", title: "File overwrite", remember_pattern: null,
    subject: { kind: "overwrite", path: "big.py", diff: `--- a/big.py\n+++ b/big.py\n@@ -1,80 +1,80 @@\n${body}` },
  })
  const out = frame()
  assert.match(out, /more lines/)
  assert.match(out, /1\. Yes/)
  assert.match(out, /No/)
  assert.ok(out.split("\n").length <= 24, `dialog is ${out.split("\n").length} rows`)
  app.unmount()
})

test("host and network confirmations show the command and never offer remembering", async () => {
  for (const title of ["Host execution", "Network access"]) {
    const { app, answers, frame } = mount({
      kind: "confirm", title, remember_pattern: null,
      body: 'Argv: ["python", "build.py"]\nDirectory: project\nReason: build',
    })
    assert.ok(frame().includes(title))
    assert.match(frame(), /build.py/)
    assert.match(frame(), /Directory: project/)
    assert.doesNotMatch(frame(), /don't ask again/)
    app.stdin.write("\x1b")
    await tick()
    assert.deepEqual(answers, [false])
    app.unmount()
  }
})

test("a choice dialog has a rounded frame, title, esc, search, counter and hints", () => {
  const { frame } = mount({ title: "Select Agent Role", options: roles, current_value: "coder" })
  const out = frame()
  assert.match(out, /^╭/)
  assert.match(out, /╰.*╯\s*$/)
  assert.match(out, /Select Agent Role\s+esc/)
  assert.match(out, /type to filter/)
  assert.match(out, /2\/3/)
  assert.match(out, /↑↓ move · enter select · esc cancel/)
  assert.match(out, /Coder\s+Edits code/)
})

test("the current value is marked and starts selected", async () => {
  const { app, answers, frame } = mount({ options: roles, current_value: "coder" })
  assert.match(frame(), /● Coder/)
  assert.doesNotMatch(frame(), /● Auto/)
  app.stdin.write("\r")
  await tick()
  assert.deepEqual(answers, ["coder"])
})

test("typing filters by label and description, Enter picks the match", async () => {
  const { app, answers, frame } = mount({ options: roles })
  app.stdin.write("no tools")
  await tick()
  const out = frame()
  assert.match(out, /Chat/)
  assert.doesNotMatch(out, /Coder/)
  assert.match(out, /1\/1/)
  app.stdin.write("\r")
  await tick()
  assert.deepEqual(answers, ["chat"])
})

test("no match shows a line and Enter does nothing", async () => {
  const { app, answers, frame } = mount({ options: roles })
  app.stdin.write("zzzz")
  await tick()
  assert.match(frame(), /No matches/)
  app.stdin.write("\r")
  await tick()
  assert.deepEqual(answers, [])
})

test("Esc cancels with null", async () => {
  const { app, answers } = mount({ options: roles })
  app.stdin.write("\x1b")
  await tick()
  assert.deepEqual(answers, [null])
})

test("a long list scrolls in a window and the selection is always drawn", async () => {
  const { app, frame } = mount({ options: many, current_value: "m01" })
  const rows = () => frame().split("\n").filter((line) => /fake-model-\d\d/.test(line))
  assert.equal(rows().length, 12)
  assert.match(frame(), /1\/45/)
  for (let i = 0; i < 44; i++) app.stdin.write("\x1b[B")
  await tick()
  assert.match(frame(), /45\/45/)
  assert.match(frame(), /fake-model-45/)
  assert.doesNotMatch(frame(), /fake-model-01\b/)
  assert.equal(rows().length, 12)
  app.stdin.write("\x1b[B")
  await tick()
  assert.match(frame(), /1\/45/)
  assert.match(frame(), /fake-model-01/)
})

test("several keys in one chunk are all handled", async () => {
  const { app, answers } = mount({ options: many })
  app.stdin.write("flagship 21\r")
  await tick()
  assert.deepEqual(answers, ["m21"])
})

test("the answer is sent once even when Enter is pressed twice", async () => {
  const { app, answers } = mount({ options: roles })
  app.stdin.write("\r")
  app.stdin.write("\r")
  await tick()
  assert.equal(answers.length, 1)
})

test("a secret dialog masks what is typed and answers with the real value", async () => {
  const { app, answers, frame } = mount({ kind: "secret", title: "API key", help_text: "Stored locally" })
  app.stdin.write("sk-abc123")
  await tick()
  const out = frame()
  assert.doesNotMatch(out, /sk-abc123|abc/)
  assert.match(out, /•{9}/)
  assert.match(out, /API key\s+esc/)
  app.stdin.write("\r")
  await tick()
  assert.deepEqual(answers, ["sk-abc123"])
  // Nothing about the value remains in what is drawn afterwards.
  assert.doesNotMatch(frame(), /sk-abc123/)
})

test("a text dialog shows its default and takes it on an empty Enter", async () => {
  const { app, answers, frame } = mount({ kind: "text", title: "Name", current_value: "chat-default" })
  assert.match(frame(), /chat-default/)
  app.stdin.write("\r")
  await tick()
  assert.deepEqual(answers, ["chat-default"])
})

test("a text dialog does not turn a leading slash into command suggestions", async () => {
  const { app, frame } = mount({ kind: "text", title: "Path" })
  app.stdin.write("/")
  await tick()
  assert.doesNotMatch(frame(), /\/help|Show commands/)
})

test("confirm denies by default: Enter and Esc deny, y approves", async () => {
  for (const [key, expected] of [["\r", false], ["\x1b", false], ["n", false], ["y", true]] as const) {
    const { app, answers, frame } = mount({ kind: "confirm", title: "Run command?", body: "rm -rf build" })
    assert.match(frame(), /Run command\?\s+esc/)
    assert.match(frame(), /rm -rf build/)
    app.stdin.write(key)
    await tick()
    assert.deepEqual(answers, [expected], `key ${JSON.stringify(key)}`)
  }
})

test("a long choice title wraps onto more lines instead of being cut", () => {
  const reason = "This change touches the session format and three frontends, so it is safer to agree on the approach before any file is edited."
  const { frame } = mount({
    title: reason,
    options: [
      { value: "plan", label: "Plan first (safer)", description: "" },
      { value: "start", label: "Start right away (faster, riskier)", description: "" },
    ],
  })
  const out = frame().replace(/\s+/g, " ")
  assert.match(out, /approach before any file is edited\./)
  assert.match(out, /Plan first \(safer\)/)
  assert.match(out, /Start right away/)
})

const joined = (text: string) => text.split("\n").map((row) => row.replace(/^│ /, "").replace(/ *│$/, "")).join("")

test("a command and a body longer than a row are shown whole", () => {
  const command = `echo ${"a".repeat(150)} && touch MARKER_TAIL`
  const approval = mount({ kind: "confirm", body: "", remember_pattern: null, subject: { kind: "command", command, reason: "risk" } })
  assert.match(joined(approval.frame()), /MARKER_TAIL/)
  approval.app.unmount()
  const confirm = mount({ kind: "confirm", title: "Run on the host?", body: `Argv: ${"y".repeat(150)}END` })
  assert.match(joined(confirm.frame()), /y{150}END/)
  confirm.app.unmount()
})

test("a body taller than the window scrolls with PgDn and PgUp", async () => {
  const body = Array.from({ length: 60 }, (_, i) => `line-${i}.`).join("\n")
  const { app, frame, answers } = mount({ kind: "confirm", title: "Send?", body })
  assert.match(frame(), /… \d+ more lines · PgUp\/PgDn to scroll/)
  assert.ok(frame().split("\n").length <= 24, frame())
  assert.doesNotMatch(frame(), /line-59\./)
  for (let i = 0; i < 8; i++) {
    app.stdin.write("\x1b[6~")
    await tick()
  }
  assert.match(frame(), /line-59\./)
  app.stdin.write("\x1b[5~")
  await tick()
  assert.doesNotMatch(frame(), /line-59\./)
  assert.deepEqual(answers, [])
  app.unmount()
})

test("a long line of an overwrite wraps in both layouts", () => {
  const diff = `--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x\n+timeout = 30${" ".repeat(150)}; MARKER_CODE()\n`
  const { app, frame } = mount({ kind: "confirm", title: "File overwrite", remember_pattern: null, subject: { kind: "overwrite", path: "a.py", diff } })
  assert.match(frame(), /MARKER_CODE\(\)/)
  app.unmount()
})
