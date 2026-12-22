// The squirrel of the welcome block, as cells of text: the frame it ends its greeting on, printed once into the
// scrollback. In winter (December to the end of February) it is the one in a plaid blanket, on the heist day the one with
// the loot; the frames are made by make_mascot_frames.py. A cell without a background lets the terminal's own
// show through.
import { Box, Text } from "ink"

import { placeholderColor, placeholderRow, transmitForPlaceholders } from "../../../kitty.js"
import { MASCOT_PNGS } from "./mascot-images.js"
import { MASCOT_PNGS as HEIST_PNGS } from "./mascot-heist-images.js"
import { MASCOT_PNGS as WINTER_PNGS } from "./mascot-winter-images.js"

import { MASCOT_OCTANTS, MASCOT_QUADRANTS, MASCOT_SMALL_OCTANTS, type MascotCell, type MascotFrames } from "./mascot-frames.js"
import { MASCOT_OCTANTS as HEIST_OCTANTS, MASCOT_QUADRANTS as HEIST_QUADRANTS, MASCOT_SMALL_OCTANTS as HEIST_SMALL } from "./mascot-heist-frames.js"
import { MASCOT_OCTANTS as WINTER_OCTANTS, MASCOT_QUADRANTS as WINTER_QUADRANTS, MASCOT_SMALL_OCTANTS as WINTER_SMALL } from "./mascot-winter-frames.js"
import { isHeistDay } from "./heist.js"
import { isWinter } from "./winter.js"

export const MASCOT_ROWS = MASCOT_QUADRANTS[0]?.length ?? 0
export const MASCOT_COLUMNS = MASCOT_QUADRANTS[0]?.[0]?.length ?? 0
// The winter frames follow the greeting's, and the first of them is where the greeting ends.
const GREETING_FRAMES = MASCOT_QUADRANTS.length

// The heist day keeps its own squirrel.
const wintry = () => isWinter() && !isHeistDay()

export type Glyphs = "octants" | "quadrants"

// Octants are twice as sharp, but only a font that has Unicode 16's octants draws them, and a
// terminal cannot be asked which glyphs its font has. Windows Terminal ships Cascadia Code, which
// has them since 2404; kitty and Ghostty draw block characters themselves, whatever the font. Anywhere
// else the quadrants that every font draws are used. KVIST_GLYPHS overrides the guess, for a Windows
// Terminal set to another font or a terminal known to do octants.
export function mascotGlyphs(env: NodeJS.ProcessEnv): Glyphs {
  const chosen = (env.KVIST_GLYPHS ?? "").toLowerCase()
  if (chosen === "octants" || chosen === "quadrants") return chosen
  if (env.WT_SESSION || env.TERM === "xterm-kitty" || env.TERM_PROGRAM === "ghostty" || env.TERM === "xterm-ghostty") return "octants"
  return "quadrants"
}

export interface Run {
  text: string
  fg: string | null
  bg: string | null
}

// One row as runs of cells that share both colours, so the blank cells around the squirrel are one Text.
export function runsOf(row: readonly MascotCell[]): Run[] {
  const runs: Run[] = []
  for (const [char, fg, bg] of row) {
    const last = runs.at(-1)
    if (last && last.fg === fg && last.bg === bg) last.text += char
    else runs.push({ text: char, fg, bg })
  }
  return runs
}

function restFrames(): { frames: MascotFrames; index: number } {
  const octants = mascotGlyphs(process.env) === "octants"
  if (isHeistDay()) {
    const frames = octants ? HEIST_OCTANTS : HEIST_QUADRANTS
    return { frames, index: frames.length - 1 }
  }
  if (wintry()) return { frames: octants ? [...MASCOT_OCTANTS, ...WINTER_OCTANTS] : [...MASCOT_QUADRANTS, ...WINTER_QUADRANTS], index: GREETING_FRAMES }
  const frames = octants ? MASCOT_OCTANTS : MASCOT_QUADRANTS
  return { frames, index: frames.length - 1 }
}

// The welcome block's squirrel: four rows of octants beside the three lines of text, like Claude Code's logo.
// Where octants are not drawn it stays the eight rows of quadrants: at four rows quadrants lose the eyes.
export function welcomeFrame(env: NodeJS.ProcessEnv = process.env): readonly (readonly MascotCell[])[] {
  if (mascotGlyphs(env) !== "octants") {
    const { frames, index } = restFrames()
    return frames[index] ?? []
  }
  if (isHeistDay()) return HEIST_SMALL.at(-1) ?? []
  if (wintry()) return WINTER_SMALL[0] ?? []
  return MASCOT_SMALL_OCTANTS.at(-1) ?? []
}

export function MascotFrame({ index, frames = restFrames().frames }: { index: number; frames?: MascotFrames }) {
  const frame = frames[Math.min(index, frames.length - 1)] ?? []
  return (
    <Box flexDirection="column" flexShrink={0}>
      {frame.map((row, y) => (
        <Text key={y}>
          {runsOf(row).map((run, x) => (
            <Text key={x} color={run.fg ?? undefined} backgroundColor={run.bg ?? undefined}>{run.text}</Text>
          ))}
        </Text>
      ))}
    </Box>
  )
}

// The welcome squirrel as a picture, in terminals that speak the kitty graphics protocol: sharp at four rows,
// where the octants are 16 pixels a side. The launcher sends it (`welcomePictureEscape`) before the first frame.
const PICTURE_ID = 0x4b5653
const PICTURE_COLUMNS = 8
const PICTURE_ROWS = 4
let pictureSent = false

function welcomePng(): string {
  if (isHeistDay()) return HEIST_PNGS.at(-1) ?? ""
  if (wintry()) return WINTER_PNGS[0] ?? ""
  return MASCOT_PNGS.at(-1) ?? ""
}

// What the launcher writes to the terminal once; from then on the welcome block draws the picture.
export function welcomePictureEscape(): string {
  pictureSent = true
  return transmitForPlaceholders(welcomePng(), PICTURE_ID, PICTURE_COLUMNS, PICTURE_ROWS)
}

export function welcomeSize(): { columns: number; rows: number } {
  if (pictureSent) return { columns: PICTURE_COLUMNS, rows: PICTURE_ROWS }
  const frame = welcomeFrame()
  return { columns: frame[0]?.length ?? 0, rows: frame.length }
}

export function Mascot() {
  if (!pictureSent) return <MascotFrame index={0} frames={[welcomeFrame()]} />
  return (
    <Box flexDirection="column" flexShrink={0}>
      {Array.from({ length: PICTURE_ROWS }, (_, row) => (
        <Text key={row} color={placeholderColor(PICTURE_ID)}>{placeholderRow(row, PICTURE_COLUMNS)}</Text>
      ))}
    </Box>
  )
}
