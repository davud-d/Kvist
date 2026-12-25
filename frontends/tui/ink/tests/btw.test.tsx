import assert from "node:assert/strict"
import { mkdtempSync, readFileSync, rmSync } from "node:fs"
import { tmpdir } from "node:os"
import path from "node:path"
import { setTimeout as sleep } from "node:timers/promises"
import { test } from "node:test"
import { fileURLToPath } from "node:url"

import { render } from "ink-testing-library"
import { createElement } from "react"

import { ARM_MS } from "../approval.js"
import { resolveEnter, routeOf, sideQuestion, suggest } from "../commands.js"
import { KvistCore } from "../core.js"
import type { CoreEvent } from "../protocol.js"
import { initialState, reduce, type State } from "../state.js"
import { App } from "../ui/app.js"
import { BtwPanel, btwRows } from "../ui/btw.js"
import { applySkin, type Skin } from "../ui/theme.js"

const fake = path.join(path.dirname(fileURLToPath(import.meta.url)), "fixtures", "fake-core.mjs")
const plain = (text: string | undefined) => (text ?? "").replace(/\x1b\]8;[^\x07\x1b]*(?:\x07|\x1b\\)/g, "").replace(/\x1b\[[0-9;?]*[A-Za-z]/g, "")

const run = (state: State, ...events: CoreEvent[]) => events.reduce((next, event) => reduce(next, { type: "event", event }), state)
const btw = (state: "started" | "delta" | "done" | "failed" | "stopped", text = "", id = "b1"): CoreEvent => ({ type: "btw", btw_id: id, question: "how is it", state, text })
const result = (id: string, ok: boolean, message: string): CoreEvent => ({ type: "command_result", name: "btw", ok, message, effects: { btw_id: id } })

// --- the reducer -------------------------------------------------------------------------------------

test("an answer grows in the panel and never enters the feed", () => {
  const state = run(initialState(), btw("started"), btw("delta", "half "), btw("delta", "way"))
  assert.deepEqual(state.btw, { id: "b1", question: "how is it", text: "half way", state: "answering" })
  const done = run(state, btw("done", "Half way."), result("b1", true, "Half way."))
  assert.equal(done.btw?.text, "Half way.")
  assert.equal(done.btw?.state, "done")
  assert.deepEqual(done.items, [])
})

test("the result of a drawn question unlocks and ends nothing", () => {
  const busy = { ...reduce(initialState(), { type: "command_start", name: "memory" }), running: true, turnCommand: "council" }
  const state = run(busy, btw("started"), btw("failed", "No answer. / Нет ответа."), result("b1", false, "No answer."))
  assert.equal(state.btw?.text, "No answer.")
  assert.equal(state.command, "memory")
  assert.equal(state.turnCommand, "council")
  assert.equal(state.running, true)
  assert.deepEqual(state.items, [])
})

test("a question that got no btw event says why as a notice", () => {
  const busy = reduce(initialState(), { type: "command_start", name: "memory" })
  const state = run(busy, result("b9", false, "Usage: /btw <question> / Использование: /btw <вопрос>"))
  assert.equal(state.btw, null)
  assert.equal(state.command, "memory")
  assert.deepEqual(state.items.map((item) => item.kind === "note" && [item.tone, item.text]), [["error", "Usage: /btw <question>"]])
})

test("late events of a replaced or closed question are ignored", () => {
  const replaced = run(initialState(), btw("started"), btw("started", "", "b2"), btw("delta", "old"), btw("done", "old"), result("b1", false, ""))
  assert.deepEqual(replaced.btw, { id: "b2", question: "how is it", text: "", state: "answering" })
  const closed = reduce(replaced, { type: "btw_close" })
  const after = run(closed, btw("delta", "late", "b2"), btw("done", "late", "b2"), result("b2", true, "late"))
  assert.equal(after.btw, null)
  assert.deepEqual(after.items, [])
})

test("a btw event between a thought and its step does not print the thought twice", () => {
  const state = run(initialState(), { type: "reasoning_start", stream_id: "s" }, { type: "reasoning_chunk", stream_id: "s", text: "why" }, { type: "reasoning_commit", stream_id: "s", duration_seconds: 2 }, btw("started"))
  assert.equal(state.justReasoned, true)
})

test("a core that ended takes its panel with it", () => {
  const state = reduce(run(initialState(), btw("started")), { type: "core_exit", expected: true, code: 0 })
  assert.equal(state.btw, null)
})

// --- the command -------------------------------------------------------------------------------------

test("/btw is in the slash menu, is completed when bare and keeps its question whole", () => {
  assert.equal(routeOf("btw"), "side")
  assert.ok(suggest("/bt").some((command) => command.name === "btw"))
  assert.deepEqual(resolveEnter("/btw", 0), { kind: "fill", text: "/btw " })
  assert.equal(sideQuestion("/btw how is it\ngoing  "), "how is it\ngoing")
  assert.equal(sideQuestion("/btw"), "")
})

// --- the whole interface against the scripted core ----------------------------------------------------

interface Screen {
  frame: () => string
  waitFor: (text: string | RegExp) => Promise<void>
  type: (line: string) => Promise<void>
  press: (key: string) => Promise<void>
  sent: () => Record<string, unknown>[]
}

async function withApp(skin: Skin, scenario: (screen: Screen) => Promise<void>) {
  const folder = mkdtempSync(path.join(tmpdir(), "kvist-btw-"))
  const log = path.join(folder, "stdin.log")
  process.env.FAKE_STDIN_LOG = log
  applySkin(skin)
  const app = render(createElement(App, { command: { command: process.execPath, prefixArgs: [fake] }, workspace: folder, role: "auto", approvalMode: "ask", skin }))
  const frame = () => plain(app.lastFrame())
  const waitFor = async (text: string | RegExp) => {
    for (let waited = 0; waited < 8000; waited += 40) {
      if (typeof text === "string" ? frame().includes(text) : text.test(frame())) return
      await sleep(40)
    }
    assert.fail(`not on screen: ${text}\n${frame()}`)
  }
  const press = async (key: string) => {
    app.stdin.write(key)
    // A lone Escape is held back until it is clear that no sequence follows.
    await sleep(150)
  }
  const type = async (line: string) => {
    for (const char of line) {
      app.stdin.write(char)
      await sleep(5)
    }
    await sleep(60)
    app.stdin.write("\r")
  }
  const sent = () => readFileSync(log, "utf8").split("\n").filter((line) => line.startsWith("{")).map((line) => JSON.parse(line) as Record<string, unknown>)
  try {
    await waitFor(skin === "claude" ? "manual mode" : "fake-fast")
    await scenario({ frame, waitFor, type, press, sent })
  } finally {
    app.unmount()
    applySkin("ink")
    delete process.env.FAKE_STDIN_LOG
    await sleep(100)
    rmSync(folder, { recursive: true, force: true })
  }
}

const ESC = "\x1b"
const DOWN = "\x1b[B"

for (const skin of ["ink", "claude"] as const) {
  test(`${skin}: /btw during a turn opens the panel, and Escape closes it without touching the turn`, () =>
    withApp(skin, async ({ frame, waitFor, type, press, sent }) => {
      await type("hold")
      await sleep(200)
      await type("/btw how is it going")
      // The keys line changes with `done`, which may be drawn a frame after the words.
      await waitFor("c to copy")
      assert.match(frame(), /─{20,}\n {2}\/btw how is it going\n\n {4}I am halfway through: how is it going\n\n {2}c to copy · esc to close/)
      assert.doesNotMatch(frame(), /Wait for the current run/)
      await press(ESC)
      assert.doesNotMatch(frame(), /I am halfway|esc to close/)
      assert.deepEqual(sent().map((message) => message.type), ["goal", "command"])
      assert.deepEqual(sent()[1], { type: "command", name: "btw", args: ["how is it going"] })
    }))

  test(`${skin}: /btw at rest answers, and nothing of it stays in the feed`, () =>
    withApp(skin, async ({ frame, waitFor, type, press }) => {
      await type("/btw how is it going")
      await waitFor("c to copy")
      await press(ESC)
      assert.doesNotMatch(frame(), /how is it going|I am halfway/)
      await type("hello again")
      await waitFor("done: hello again")
    }))

  test(`${skin}: closing an unfinished answer stops it, not the turn`, () =>
    withApp(skin, async ({ frame, waitFor, type, press, sent }) => {
      await type("hold")
      await sleep(200)
      await type("/btw hold")
      await waitFor("So far")
      assert.doesNotMatch(frame(), /c to copy/)
      await press(ESC)
      assert.deepEqual(sent().slice(2), [{ type: "btw_stop", btw_id: "btw_1" }])
    }))

  test(`${skin}: an approval of the running turn takes the panel's place, then the panel is back`, () =>
    withApp(skin, async ({ frame, waitFor, type, press }) => {
      // The turn asks once the side question is answered, so the panel is open by then.
      await type("ask-later")
      await type("/btw still there")
      await waitFor("Run command?")
      assert.doesNotMatch(frame(), /esc to close/)
      // A question ignores keys for a moment, so one typed ahead does not answer it.
      await sleep(ARM_MS + 100)
      await press("y")
      await waitFor("I am halfway through: still there")
      assert.match(frame(), /esc to close/)
    }))

  test(`${skin}: a long answer scrolls inside the panel`, () =>
    withApp(skin, async ({ frame, waitFor, type, press }) => {
      await type("/btw long")
      await waitFor("esc to close")
      await waitFor("to scroll")
      // The test terminal is 24 rows high.
      const panel = frame().slice(frame().lastIndexOf("─".repeat(100))).split("\n")
      assert.ok(panel.length <= btwRows(24), panel.join("\n"))
      assert.doesNotMatch(frame(), /point 30/)
      for (let i = 0; i < 6; i++) await press(DOWN)
      assert.doesNotMatch(frame(), /point 6\n/)
      assert.match(frame(), /point 7\n/)
    }))

  test(`${skin}: a bare /btw completes the line; sent empty, the core says how to use it`, () =>
    withApp(skin, async ({ frame, waitFor, type, press }) => {
      await type("/btw")
      await sleep(200)
      assert.match(frame(), /❯ +\/btw/)
      await press("\r")
      await waitFor("Usage: /btw <question>")
      assert.doesNotMatch(frame(), /esc to close/)
    }))
}

test("a newer question stops the one still being answered", async () => {
  const folder = mkdtempSync(path.join(tmpdir(), "kvist-btw-"))
  const log = path.join(folder, "stdin.log")
  const core = new KvistCore({ command: process.execPath, prefixArgs: [fake] })
  const events: CoreEvent[] = []
  core.on("event", (event: CoreEvent) => events.push(event))
  core.start({ workspace: folder, role: "auto", approvalMode: "ask", env: { FAKE_STDIN_LOG: log } })
  const said = async (btw_id: string) => {
    for (let waited = 0; waited < 8000 && !events.some((event) => event.type === "btw" && event.btw_id === btw_id); waited += 40) await sleep(40)
  }
  core.sendCommand("btw", ["hold"])
  await said("btw_1")
  core.sendCommand("btw", ["hold"])
  await said("btw_2")
  await sleep(200)
  await core.stop()
  assert.ok(readFileSync(log, "utf8").includes('{"type":"btw_stop","btw_id":"btw_1"}'))
  assert.ok(!readFileSync(log, "utf8").includes('"btw_id":"btw_2"'))
  rmSync(folder, { recursive: true, force: true })
})

test("c copies the whole answer and says so", async () => {
  const copied: string[] = []
  const app = render(createElement(BtwPanel, { btw: { id: "b1", question: "как дела", text: "**Половина**.", state: "done" }, copy: (text: string) => copied.push(text) }))
  await sleep(50)
  assert.match(plain(app.lastFrame()), /c — скопировать · esc — закрыть/)
  app.stdin.write("c")
  await sleep(50)
  assert.deepEqual(copied, ["**Половина**."])
  assert.match(plain(app.lastFrame()), /скопировано · esc — закрыть/)
  app.unmount()
})
