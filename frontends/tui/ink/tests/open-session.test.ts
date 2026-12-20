import assert from "node:assert/strict"
import { test } from "node:test"

import type { CoreCommand } from "../core.js"
import { openSession, type SessionStatus } from "../session.js"

const command = { command: "kvist", prefixArgs: [] } as unknown as CoreCommand

function recorder(failing: string[] = []) {
  const calls: string[] = []
  const op = async (_command: CoreCommand, _workspace: string, name: string, session?: string): Promise<SessionStatus> => {
    calls.push(session ? `${name} ${session}` : name)
    return failing.includes(name) ? { ok: false, error: "gone" } : { ok: true }
  }
  return { calls, op: op as Parameters<typeof openSession>[4] }
}

test("--session takes that session as it is: a switch, no launch", async () => {
  const { calls, op } = recorder()
  const opened = await openSession(command, "/w", undefined, "chat-1", op)

  assert.deepEqual(calls, ["switch chat-1"])
  assert.equal(opened.ok, true)
  assert.equal(opened.restored, "chat-1")
})

test("--session whose session is gone falls back to a fresh launch", async () => {
  const { calls, op } = recorder(["switch"])
  const opened = await openSession(command, "/w", undefined, "chat-1", op)

  assert.deepEqual(calls, ["switch chat-1", "launch"])
  assert.equal(opened.ok, true)
  assert.equal(opened.restored, null)
})

test("no argument launches, --resume switches and restores nothing (its turn is the caller's)", async () => {
  const fresh = recorder()
  assert.equal((await openSession(command, "/w", undefined, undefined, fresh.op)).restored, null)
  assert.deepEqual(fresh.calls, ["launch"])

  const resumed = recorder()
  const opened = await openSession(command, "/w", "chat-2", "chat-1", resumed.op)
  assert.deepEqual(resumed.calls, ["switch chat-2"])
  assert.equal(opened.restored, null)

  const bare = recorder()
  assert.deepEqual(await openSession(command, "/w", "", undefined, bare.op), { ok: true, restored: null })
  assert.deepEqual(bare.calls, [])
})
