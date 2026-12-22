import assert from "node:assert/strict"
import { test } from "node:test"

import { render } from "ink-testing-library"
import { createElement } from "react"

import { MASCOT_OCTANTS as WINTER_OCTANTS, MASCOT_QUADRANTS as WINTER_QUADRANTS } from "../ui/skins/claude-code/mascot-winter-frames.js"
import { MASCOT_PNGS as WINTER_PNGS } from "../ui/skins/claude-code/mascot-winter-images.js"
import { MASCOT_COLUMNS, MASCOT_ROWS, Mascot } from "../ui/skins/claude-code/mascot.js"
import { isWinter } from "../ui/skins/claude-code/winter.js"

const plain = (text: string | undefined) => (text ?? "").replace(/\x1b\[[0-9;]*m/g, "")

test("it is winter from December to the end of February, in any year, and in no other month", () => {
  assert.equal(isWinter(new Date(2027, 0, 1), {}), true)
  assert.equal(isWinter(new Date(2028, 1, 29, 23, 59), {}), true)
  assert.equal(isWinter(new Date(2026, 11, 1), {}), true)
  assert.equal(isWinter(new Date(2027, 2, 1), {}), false)
  assert.equal(isWinter(new Date(2026, 10, 30), {}), false)
})

test("KVIST_WINTER=1 shows it in any month", () => {
  assert.equal(isWinter(new Date(2026, 6, 1), { KVIST_WINTER: "1" }), true)
  assert.equal(isWinter(new Date(2026, 6, 1), { KVIST_WINTER: "0" }), false)
  assert.equal(isWinter(new Date(2027, 0, 15), { KVIST_WINTER: "0" }), false)
})

test("the winter frames are the animation's nine, the size of the greeting's", () => {
  assert.equal(WINTER_QUADRANTS.length, 9)
  assert.equal(WINTER_OCTANTS.length, 9)
  assert.equal(WINTER_PNGS.length, 9)
  for (const frame of [...WINTER_QUADRANTS, ...WINTER_OCTANTS]) {
    assert.equal(frame.length, MASCOT_ROWS)
    for (const row of frame) assert.equal(row.length, MASCOT_COLUMNS)
  }
})

test("the welcome block holds one still squirrel: the blanket one in winter, the greeting's last frame otherwise", () => {
  const before = { winter: process.env.KVIST_WINTER, heist: process.env.KVIST_HEIST, glyphs: process.env.KVIST_GLYPHS }
  try {
    process.env.KVIST_HEIST = "0"
    process.env.KVIST_GLYPHS = "quadrants"
    const drawn = (winter: string) => {
      process.env.KVIST_WINTER = winter
      const app = render(createElement(Mascot))
      const frame = plain(app.lastFrame())
      app.unmount()
      return frame
    }
    const plainDay = drawn("0")
    const winterDay = drawn("1")
    assert.notEqual(plainDay, winterDay)
    assert.equal(plainDay.split("\n").length, MASCOT_ROWS)
  } finally {
    for (const [name, value] of [["KVIST_WINTER", before.winter], ["KVIST_HEIST", before.heist], ["KVIST_GLYPHS", before.glyphs]] as const) {
      if (value === undefined) delete process.env[name]
      else process.env[name] = value
    }
  }
})
