import assert from "node:assert/strict"
import { test } from "node:test"

import { farewellFor, farewellText } from "../farewell.js"

const plain = (text: string) => text.replace(/\x1b\[[0-9;]*m/g, "")

test("the farewell is only how to come back, as two dim lines", () => {
  const out = farewellText("chat-1")
  assert.equal(plain(out), "Resume this session with:\nkvist --resume chat-1\n")
  assert.match(out, /^\x1b\[2m/)
})

test("a session with nothing to resume leaves nothing behind", () => {
  assert.equal(farewellText(null), "")
})

test("the farewell speaks Russian after a Russian session", () => {
  assert.equal(plain(farewellText("chat-1", true)), "Продолжить эту сессию:\nkvist --resume chat-1\n")
})

test("a switch or restart exit (code 64) prints no farewell, any other exit does", () => {
  assert.equal(farewellFor(64, "chat-1"), "")
  assert.equal(farewellFor("64", "chat-1"), "")
  assert.equal(farewellFor(undefined, "chat-1"), farewellText("chat-1"))
  assert.equal(farewellFor(0, "chat-1", true), farewellText("chat-1", true))
})
