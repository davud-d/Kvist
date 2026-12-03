import assert from "node:assert/strict"
import { test } from "node:test"

import { configOp } from "../setup/ops.js"

const node = (script: string) => ({ command: process.execPath, prefixArgs: ["-e", script, "--"] })
const says = (reply: object, code = 0) => node(`console.log(${JSON.stringify(JSON.stringify(reply))});process.exitCode=${code}`)
const core = says({ ok: true, from: "core" })

async function ask(session?: ReturnType<typeof node>): Promise<unknown> {
  const reply = await configOp<{ from: string }>({ ...core, ...(session ? { session } : {}) }, "get-config")
  return reply.ok ? reply.from : reply.error
}

test("a config request goes to the program first and to the core for what it cannot answer", async () => {
  assert.equal(await ask(says({ ok: true, from: "program" })), "program")
  assert.equal(await ask(says({ ok: false, error: "Bad key." }, 1)), "Bad key.")
  assert.equal(await ask(node("process.exitCode=3")), "core")
  assert.equal(await ask(says({ ok: false, error: "unrecognized arguments: --config-op" }, 1)), "core")
  assert.equal(await ask({ command: "/no/such/kvist-session", prefixArgs: [] }), "core")
  assert.equal(await ask(), "core")
})
