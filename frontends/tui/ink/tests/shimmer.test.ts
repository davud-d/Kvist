import assert from "node:assert/strict"
import { test } from "node:test"

import { cc } from "../ui/skins/claude-code/palette.js"
import { sweepColor, sweepStart } from "../ui/skins/claude-code/shimmer.js"

const painted = (length: number, nowMs: number) => Array.from({ length }, (_, i) => sweepColor(length, nowMs, i))

test("three letters are lighter, the rest of the word is the brand colour", () => {
  for (let t = 0; t < 4000; t += 80) {
    const lit = painted(12, t).filter((tone) => tone === cc.shimmer).length
    assert.ok(lit <= 3, `at ${t} ms`)
    assert.ok(painted(12, t).every((tone) => tone === cc.shimmer || tone === cc.brand))
  }
})

test("the highlight moves left to right and then rests off the end of the word", () => {
  const starts = Array.from({ length: 40 }, (_, step) => sweepStart(10, step * 84))
  assert.ok(starts.slice(0, 10).every((start, i, all) => i === 0 || start >= all[i - 1]!), "it only moves right")
  assert.ok(starts.some((start) => start >= 10), "it leaves the word")
  assert.ok(starts.some((start) => start < 0), "it comes in from the left")
  assert.ok(Array.from({ length: 80 }, (_, step) => painted(10, step * 84)).some((row) => row.every((tone) => tone === cc.brand)), "a rest with no highlight")
})
