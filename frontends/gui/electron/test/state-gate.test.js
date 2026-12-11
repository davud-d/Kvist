"use strict"

const assert = require("node:assert/strict")
const test = require("node:test")

const { createStateGate, StateNotDecided } = require("../src/state-gate")

function gate({ state = "foreign", answers = ["set-aside"] } = {}) {
  const calls = { status: 0, asked: 0, settled: [] }
  const queue = [...answers]
  const made = createStateGate({
    status: async () => { calls.status += 1; return state },
    ask: async () => { calls.asked += 1; return queue.shift() ?? null },
    settle: async (folder, answer) => { calls.settled.push([folder, answer]) },
  })
  return { made, calls }
}

test("an owned or absent folder is never asked about", async () => {
  for (const state of ["owned", "absent"]) {
    const { made, calls } = gate({ state })
    await made.ensure("/p")
    await made.ensure("/p")
    assert.equal(calls.asked, 0)
    assert.equal(calls.status, 1, "decided once, remembered")
  }
})

test("a foreign folder: the question is shown, the answer is carried out, and the folder is remembered as decided", async () => {
  for (const answer of ["trust", "set-aside"]) {
    const { made, calls } = gate({ answers: [answer] })
    await made.ensure("/p")
    await made.ensure("/p")
    assert.equal(calls.asked, 1)
    assert.deepEqual(calls.settled, [["/p", answer]])
  }
})

test("callers that arrive together share one question", async () => {
  const { made, calls } = gate()
  await Promise.all([made.ensure("/p"), made.ensure("/p"), made.ensure("/p")])
  assert.equal(calls.asked, 1)
  assert.equal(calls.settled.length, 1)
})

test("closing the dialog is no answer: nothing is carried out, nothing runs, and the next try asks again", async () => {
  const { made, calls } = gate({ answers: [null, "trust"] })
  await assert.rejects(made.ensure("/p"), StateNotDecided)
  assert.deepEqual(calls.settled, [])
  await made.ensure("/p")
  assert.equal(calls.asked, 2)
  assert.deepEqual(calls.settled, [["/p", "trust"]])
})

test("an unknown answer counts as none", async () => {
  const { made, calls } = gate({ answers: ["yes please"] })
  await assert.rejects(made.ensure("/p"), StateNotDecided)
  assert.deepEqual(calls.settled, [])
})
