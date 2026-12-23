"use strict"

const assert = require("node:assert/strict")
const { EventEmitter } = require("node:events")
const { PassThrough } = require("node:stream")
const test = require("node:test")

const { SideQuestions } = require("../src/btw")
require("../renderer/js/util.js")
const { sideQuestion, btwState } = require("../renderer/js/btw.js")

// `/btw` (UI_API.md section 7): `kvist-session --btw`, one process per question, and a panel per session.

function asked({ program = { command: "kvist-session", prefixArgs: [] } } = {}) {
  const children = []
  const sent = []
  const side = new SideQuestions({
    program: () => program,
    send: (payload) => sent.push(payload),
    spawnImpl: (command, args) => {
      const child = new EventEmitter()
      Object.assign(child, { command, args, stdout: new PassThrough(), stdin: new PassThrough(), written: "" })
      child.stdin.on("data", (chunk) => { child.written += chunk })
      children.push(child)
      return child
    },
  })
  return { side, sent, children }
}

const tick = () => new Promise((resolve) => setImmediate(resolve))
const line = (event) => JSON.stringify(event) + "\n"
const btw = (btw_id, state, text = "") => ({ type: "btw", btw_id, question: "q", state, text })
const result = (ok, message, btw_id) => ({ type: "command_result", name: "btw", ok, message, effects: btw_id ? { btw_id } : {} })
const ask = (side, extra = {}) => side.ask({ workspace: "/w", session: "s1", question: "how", running: false, ...extra })

test("the program gets the question and what goes on now; its input stays open until a stop", async () => {
  const { side, sent, children } = asked()
  side.watch({ type: "reasoning_start" })
  side.watch({ type: "reasoning_chunk", text: "I should ", append: true })
  side.watch({ type: "reasoning_chunk", text: "read it", append: true })
  ask(side, { running: true })
  const [child] = children
  await tick()
  assert.deepEqual(child.args, ["--btw"])
  assert.deepEqual(JSON.parse(child.written), { workspace: "/w", session: "s1", question: "how", running: true, thinking: "I should read it", earlier: [] })
  child.stdout.write(line(btw("b1", "started")) + line({ type: "btw_spent" }) + line({ type: "btw_access" }) + line(btw("b1", "done", "Fine.")))
  await tick()
  assert.deepEqual(sent.map((payload) => [payload.session, payload.event.state]), [["s1", "started"], ["s1", "done"]])
  assert.equal(child.stdin.writableEnded, false)
  side.stop("b1")
  assert.equal(child.stdin.writableEnded, true)
  child.stdout.write(line(result(true, "Fine.", "b1")))
  await tick()
  child.emit("close", 0)
  assert.equal(sent.length, 3, "the program said how it ended, so nothing is added")
  // The next question of the session knows this one; another session does not.
  ask(side)
  ask(side, { session: "s2" })
  await tick()
  assert.deepEqual(JSON.parse(children[1].written).earlier, [{ question: "how", answer: "Fine." }])
  assert.equal(JSON.parse(children[1].written).thinking, "", "no thought once nothing runs")
  assert.deepEqual(JSON.parse(children[2].written).earlier, [])
})

test("without the program, or with one that says nothing, the question ends with a reason", async () => {
  const missing = asked({ program: null })
  ask(missing.side)
  assert.match(missing.sent[0].event.message, /needs the kvist-session program.*Для \/btw/s)
  const silent = asked()
  ask(silent.side)
  silent.children[0].emit("error", new Error("spawn failed"))
  silent.children[0].emit("close", 1)
  assert.equal(silent.sent.length, 1)
  assert.match(silent.sent[0].event.message, /ended without an answer/)
})

test("leaving ends the input of every answer", () => {
  const { side, children } = asked()
  ask(side)
  ask(side)
  side.close()
  assert.deepEqual(children.map((child) => child.stdin.writableEnded), [true, true])
})

test("the panel: a second question stops the first and ignores its late lines", () => {
  const slot = btwState.createSlot()
  btwState.ask(slot, "first")
  btwState.receive(slot, btw("1", "started"))
  btwState.receive(slot, btw("1", "delta", "a"))
  assert.equal(btwState.ask(slot, "second"), "1")
  btwState.receive(slot, btw("1", "delta", "old"))
  btwState.receive(slot, btw("2", "started"))
  btwState.receive(slot, btw("1", "stopped"))
  btwState.receive(slot, result(false, "", "1"))
  btwState.receive(slot, btw("2", "delta", "b"))
  assert.deepEqual([slot.panel.question, slot.panel.text, slot.panel.status], ["second", "b", "streaming"])
  assert.equal(btwState.close(slot), "2")
  assert.equal(slot.panel, null)
})

test("the panel: closed before the start, the answer is stopped as it starts", () => {
  const slot = btwState.createSlot()
  btwState.ask(slot, "q")
  assert.equal(btwState.close(slot), "")
  assert.deepEqual(btwState.receive(slot, btw("1", "started")), { stop: "1" })
})

test("the panel: a failure before any btw event is a notice, one after it stays in the panel", () => {
  const slot = btwState.createSlot()
  btwState.ask(slot, "q")
  assert.deepEqual(btwState.receive(slot, result(false, "needs the program")), { notice: "needs the program" })
  assert.equal(slot.panel, null)
  btwState.ask(slot, "q")
  btwState.receive(slot, btw("1", "started"))
  btwState.receive(slot, result(false, "broke"))
  assert.deepEqual([slot.panel.status, slot.panel.reason], ["failed", "broke"])
})

test('a "/btw" line is told from other lines', () => {
  assert.equal(sideQuestion("/btw how is it\ngoing "), "how is it\ngoing")
  assert.equal(sideQuestion("/иец как дела"), "как дела")
  assert.equal(sideQuestion("/btw"), "")
  for (const text of ["/btwx", "see /btw", "/new"]) assert.equal(sideQuestion(text), null, text)
})
