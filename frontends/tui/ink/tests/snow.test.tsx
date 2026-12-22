import assert from "node:assert/strict"
import { existsSync, mkdtempSync, rmSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { test } from "node:test"

import { Box, Text } from "ink"
import { render } from "ink-testing-library"
import { createElement } from "react"

import { saveSnow, snowFile, snowWanted } from "../snow-choice.js"
import { Snow, flakesAt, snowRows } from "../ui/snow.js"

test("every flake stays inside the sky at any moment, and the sky moves", () => {
  for (const seconds of [0, 0.125, 7.3, 3600]) {
    const flakes = flakesAt(seconds, 80, 20)
    assert.ok(flakes.length > 10)
    for (const { x, y } of flakes) assert.ok(x >= 0 && x < 80 && y >= 0 && y < 20, `${x},${y} at ${seconds}`)
  }
  assert.notDeepEqual(flakesAt(0, 80, 20), flakesAt(1, 80, 20))
  assert.deepEqual(flakesAt(1, 0, 20), [])
})

test("a row holds one flake a cell, left to right, the nearer one on top", () => {
  const far = { x: 5, y: 0, char: "far", color: "" }
  const near = { x: 5, y: 0, char: "near", color: "" }
  const left = { x: 1, y: 0, char: "left", color: "" }
  assert.deepEqual(snowRows([far, near, left], 2), [[left, near], []])
})

test("the snow lies under the text drawn over it and says how to turn it off", async () => {
  const app = render(
    createElement(
      Box,
      { width: 60, height: 16, flexDirection: "column" },
      createElement(Snow, { hint: "/snow to turn off" }),
      createElement(Text, null, "x".repeat(60)),
    ),
  )
  await new Promise((resolve) => setTimeout(resolve, 300))
  const lines = (app.lastFrame() ?? "").replace(/\x1b\[[0-9;]*m/g, "").split("\n")
  app.unmount()
  assert.equal(lines[0], "x".repeat(60))
  assert.match(lines.slice(1).join("\n"), /[*✻\u2800-\u28ff]/)
  assert.match(lines[15]!, /\/snow to turn off$/)
})

test("without a choice the season decides, and the season's own answer is not kept as a choice", () => {
  const dir = mkdtempSync(join(tmpdir(), "kvist-snow-"))
  const file = snowFile({ KVIST_CONFIG_DIR: join(dir, "config") })
  try {
    assert.equal(snowWanted(file, true), true)
    assert.equal(snowWanted(file, false), false)
    saveSnow(false, file, true)
    assert.equal(snowWanted(file, true), false)
    saveSnow(true, file, true)
    assert.equal(existsSync(file), false)
    saveSnow(true, file, false)
    assert.equal(snowWanted(file, false), true)
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})
