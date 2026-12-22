import assert from "node:assert/strict"
import { test } from "node:test"

import { render } from "ink-testing-library"
import { createElement } from "react"

import { initialState, reduce } from "../state.js"
import { MASCOT_OCTANTS, MASCOT_QUADRANTS } from "../ui/skins/claude-code/mascot-frames.js"
const MASCOT_FRAMES = MASCOT_QUADRANTS
import { MASCOT_COLUMNS, MASCOT_ROWS, Mascot, MascotFrame, mascotGlyphs, runsOf, welcomeFrame } from "../ui/skins/claude-code/mascot.js"

// These tests are about the greeting, which from December to February goes on into the winter loop.
process.env.KVIST_WINTER = "0"

const plain = (text: string | undefined) => (text ?? "").replace(/\x1b\[[0-9;]*m/g, "")

test("the animation has six frames of the same size, a square picture of cells", () => {
  assert.equal(MASCOT_FRAMES.length, 6)
  assert.equal(MASCOT_COLUMNS, 2 * MASCOT_ROWS)
  assert.ok(MASCOT_ROWS >= 6, "big enough to read")
  for (const frame of MASCOT_FRAMES) {
    assert.equal(frame.length, MASCOT_ROWS)
    for (const row of frame) assert.equal(row.length, MASCOT_COLUMNS)
  }
})

test("no frame paints a background of its own around the squirrel", () => {
  const corners = MASCOT_FRAMES.flatMap((frame) => [frame[0]![0]!, frame[0]!.at(-1)!, frame.at(-1)![0]!, frame.at(-1)!.at(-1)!])
  // Every frame leaves at least one corner to the terminal, and no cell is painted with the dark backdrop.
  assert.ok(corners.some(([, fg, bg]) => fg === null && bg === null))
  const dark = (hex: string | null) => hex !== null && [1, 3, 5].every((at) => Number.parseInt(hex.slice(at, at + 2), 16) < 60)
  for (const frame of MASCOT_FRAMES) for (const row of frame) for (const [, fg, bg] of row) assert.ok(!(dark(bg) && dark(fg)), `${fg} on ${bg}`)
})

test("cells that share both colours are one run, so blank space is a single node", () => {
  const runs = runsOf([[" ", null, null], [" ", null, null], ["▟", "#e08645", null], ["▟", "#e08645", null], ["▚", "#e08645", "#c2541e"]])
  assert.deepEqual(runs, [
    { text: "  ", fg: null, bg: null },
    { text: "▟▟", fg: "#e08645", bg: null },
    { text: "▚", fg: "#e08645", bg: "#c2541e" },
  ])
})

// Mascot() asks the environment which glyphs the terminal draws; a test names them itself.
function withGlyphs<T>(glyphs: string, run: () => T): T {
  const before = { glyphs: process.env.KVIST_GLYPHS, winter: process.env.KVIST_WINTER, heist: process.env.KVIST_HEIST }
  process.env.KVIST_GLYPHS = glyphs
  process.env.KVIST_WINTER = "0"
  process.env.KVIST_HEIST = "0"
  try {
    return run()
  } finally {
    for (const [name, value] of [["KVIST_GLYPHS", before.glyphs], ["KVIST_WINTER", before.winter], ["KVIST_HEIST", before.heist]] as const) {
      if (value === undefined) delete process.env[name]
      else process.env[name] = value
    }
  }
}

test("the welcome block prints the frame the greeting ends on, and it does not move", () => {
  const shown = withGlyphs("quadrants", () => {
    const app = render(createElement(Mascot))
    const frame = plain(app.lastFrame())
    app.unmount()
    return frame
  })
  const last = render(createElement(MascotFrame, { index: MASCOT_FRAMES.length - 1, frames: MASCOT_FRAMES }))
  const final = plain(last.lastFrame())
  last.unmount()
  assert.equal(shown, final)
})

test("where octants are drawn the welcome squirrel is four rows tall, beside three lines of text", () => {
  const frame = withGlyphs("octants", () => welcomeFrame())
  assert.equal(frame.length, 4)
  assert.equal(frame[0]?.length, 8)
  assert.ok(frame.flat().some(([char]) => isOctant(char) && char !== " "))
})

const QUADRANT_CHARS = new Set([..." ▘▝▀▖▌▞▛▗▚▐▜▄▙▟█"])
// What an octant cell may be: the 230 characters of Unicode 16's octant block, or the older ones that draw the other patterns.
const OCTANT_OTHERS = new Set([..." ▘▝▀▖▌▞▛▗▚▐▜▄▙▟█▂▆\u{1fb82}\u{1fb85}\u{1fbe6}\u{1fbe7}"])
const isOctant = (char: string) => OCTANT_OTHERS.has(char) || ((char.codePointAt(0) ?? 0) >= 0x1cd00 && (char.codePointAt(0) ?? 0) <= 0x1cde5)

test("both cell sets are the same size and use only characters of their own kind", () => {
  for (const [frames, allowed] of [[MASCOT_QUADRANTS, (char: string) => QUADRANT_CHARS.has(char)], [MASCOT_OCTANTS, isOctant]] as const) {
    assert.equal(frames.length, 6)
    for (const frame of frames) {
      assert.equal(frame.length, MASCOT_ROWS)
      for (const row of frame) {
        assert.equal(row.length, MASCOT_COLUMNS)
        for (const [char, fg, bg] of row) {
          assert.ok(allowed(char), `U+${char.codePointAt(0)?.toString(16)} is not allowed`)
          assert.ok(char !== " " || (fg === null && bg === null), "a blank cell has no colours")
        }
      }
    }
  }
  assert.ok(MASCOT_OCTANTS.flat(2).some(([char]) => (char.codePointAt(0) ?? 0) >= 0x1cd00), "the octant set really uses octants")
})

test("octants are chosen for Windows Terminal, quadrants elsewhere, and KVIST_GLYPHS decides when it is set", () => {
  assert.equal(mascotGlyphs({ WT_SESSION: "abc" }), "octants")
  assert.equal(mascotGlyphs({}), "quadrants")
  assert.equal(mascotGlyphs({ TERM: "xterm-256color" }), "quadrants")
  assert.equal(mascotGlyphs({ TERM: "xterm-kitty" }), "octants")
  assert.equal(mascotGlyphs({ TERM_PROGRAM: "ghostty" }), "octants")
  assert.equal(mascotGlyphs({ WT_SESSION: "abc", KVIST_GLYPHS: "quadrants" }), "quadrants")
  assert.equal(mascotGlyphs({ KVIST_GLYPHS: "OCTANTS" }), "octants")
  assert.equal(mascotGlyphs({ KVIST_GLYPHS: "sextants" }), "quadrants")
})

test("a frame is drawn from whichever set it is given", () => {
  const drawn = (frames: typeof MASCOT_OCTANTS) => {
    const app = render(createElement(MascotFrame, { index: 5, frames }))
    const out = plain(app.lastFrame())
    app.unmount()
    return out
  }
  assert.ok([...drawn(MASCOT_OCTANTS)].some((char) => (char.codePointAt(0) ?? 0) >= 0x1cd00))
  assert.ok(![...drawn(MASCOT_QUADRANTS)].some((char) => (char.codePointAt(0) ?? 0) >= 0x1cd00))
})

test("the claude welcome block is present before hello and is not duplicated by it", () => {
  const state = initialState("", true)
  assert.deepEqual(state.items.map((item) => item.kind), ["banner"], "the first frame must not wait for the core")
  const ready = reduce(state, { type: "event", event: { type: "hello", protocol_version: 1, provider: "p", models: { fast: "m" }, role: "coder", session: "s" } })
  assert.deepEqual(ready.items, state.items, "hello updates details without restarting the welcome block")
  assert.equal(ready.info.model, "m")
})
