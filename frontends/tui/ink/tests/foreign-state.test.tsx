import assert from "node:assert/strict"
import path from "node:path"
import { setTimeout as sleep } from "node:timers/promises"
import { test } from "node:test"
import { fileURLToPath } from "node:url"

import { render } from "ink-testing-library"
import { createElement } from "react"

import { App } from "../ui/app.js"

// A folder whose .kvist Kvist did not make here (UI_API.md, `state_pending`): the early hello with an empty
// session, one confirm, then the real session as a `session` event.

const fake = path.join(path.dirname(fileURLToPath(import.meta.url)), "fixtures", "fake-core.mjs")
const plain = (text: string | undefined) => (text ?? "").replace(/\x1b\[[0-9;?]*[A-Za-z]/g, "")

async function mounted(answer: string, resume?: string) {
  process.env.FAKE_FOREIGN = "1"
  const sessions: string[] = []
  const app = render(
    createElement(App, {
      command: { command: process.execPath, prefixArgs: [fake] },
      workspace: process.cwd(),
      role: "auto",
      approvalMode: "ask",
      skin: "ink",
      resume,
      onSession: (name: string) => sessions.push(name),
    }),
  )
  const frame = () => plain(app.lastFrame())
  const waitFor = async (text: string) => {
    for (let waited = 0; waited < 8000; waited += 40) {
      if (frame().includes(text)) return
      await sleep(40)
    }
    assert.fail(`not on screen: ${text}\n${frame()}`)
  }
  try {
    await waitFor("Trust the Kvist history")
    assert.deepEqual(sessions, [], "an empty session is not reported")
    // The dialog draws before its key handler is attached.
    await sleep(150)
    app.stdin.write(answer)
    for (let waited = 0; waited < 8000 && sessions.length === 0; waited += 40) await sleep(40)
    return { sessions, frame }
  } finally {
    app.unmount()
    delete process.env.FAKE_FOREIGN
  }
}

test("a foreign .kvist: the confirm is shown, yes keeps it, and the session event names the real session", async () => {
  const { sessions, frame } = await mounted("y")
  assert.equal(sessions[0], "chat-kept")
  assert.doesNotMatch(frame(), /Trust the Kvist history/)
})

test("a foreign .kvist: no sets it aside and the session event names the fresh session", async () => {
  const { sessions } = await mounted("n")
  assert.equal(sessions[0], "chat-fresh")
})

test("a foreign .kvist with --resume: the dialog is not hidden behind a running turn", async () => {
  const { sessions } = await mounted("y", "")
  assert.equal(sessions[0], "chat-kept")
})
