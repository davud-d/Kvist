import assert from "node:assert/strict"
import { test } from "node:test"

import type { CoreEvent } from "../../../tui/ink/protocol"
import { initialState, reduce } from "../../../tui/ink/state"

// A folder whose .kvist Kvist did not make here: early hello with no session, one confirm, then a `session` event.
const hello: CoreEvent = { type: "hello", protocol_version: 1, provider: "p", models: { fast: "m" }, session: "", has_checkpoint: false, state_pending: true }
const question: CoreEvent = { type: "input_request", request_id: "fs", kind: "confirm", title: "Trust?", body: "b", options: null, current_value: "", help_text: "", purpose: "foreign_state" }
const real: CoreEvent = { type: "session", session: "chat-real", has_checkpoint: false }

test("the foreign-state confirm is the panel's ordinary dialog, and the session event names the real session", () => {
  let state = [hello, question].reduce((s, event) => reduce(s, { type: "event", event, now: 1 }), initialState())
  assert.equal(state.info.session, "")
  assert.equal(state.pending?.request_id, "fs")
  assert.equal(state.pending?.kind, "confirm")
  // The panel answers with `respond` and clears the dialog itself.
  state = reduce(state, { type: "answered" })
  assert.equal(state.pending, null)
  state = reduce(state, { type: "event", event: real, now: 2 })
  assert.equal(state.info.session, "chat-real")
})
