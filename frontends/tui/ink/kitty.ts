// The kitty graphics protocol, the part the welcome animation needs: show a PNG over a
// rectangle of cells, and take it away. kitty, Ghostty and Konsole speak it. Whether a
// terminal does is decided from the environment alone (as terminal_image.py does for the
// classic terminal): asking would mean reading its answer from stdin, which Ink owns.
import { promisify } from "node:util"
import { deflate, deflateSync } from "node:zlib"

const deflateAsync = promisify(deflate)

const CHUNK = 4096

export function kittyGraphics(env: NodeJS.ProcessEnv): boolean {
  const term = (env.TERM ?? "").toLowerCase()
  // A multiplexer swallows graphics escapes unless passthrough is set up, and TERM_PROGRAM
  // still names the terminal outside it.
  if (env.TMUX || term.startsWith("screen") || term.startsWith("tmux")) return false
  const program = (env.TERM_PROGRAM ?? "").toLowerCase()
  return term === "xterm-kitty" || Boolean(env.KITTY_WINDOW_ID) || program === "ghostty" || Boolean(env.GHOSTTY_RESOURCES_DIR) || Boolean(env.KONSOLE_VERSION)
}

export interface Placement {
  // The terminal keeps one image per id; showing a new one under the same id replaces it.
  id: number
  // The top-left cell, 0-based, and the size in cells; the picture is scaled to fit them.
  row: number
  col: number
  columns: number
  rows: number
  // A band of the picture to show instead of all of it, in the picture's own pixels, when part of
  // it is out of view: the terminal scales it to `rows`.
  source?: { y: number; height: number }
}

// Shows `png` (base64) at the placement. C=1 leaves the cursor where it was, q=2 keeps the
// terminal from answering into stdin, and the data goes in chunks of at most 4096 bytes.
export function placeImage(png: string, at: Placement): string {
  const chunks = Array.from({ length: Math.ceil(png.length / CHUNK) }, (_, index) => png.slice(index * CHUNK, (index + 1) * CHUNK))
  const parts = chunks.map((chunk, index) => {
    const more = index < chunks.length - 1 ? 1 : 0
    const crop = at.source ? `,y=${at.source.y},h=${at.source.height}` : ""
    const keys = index === 0 ? `a=T,f=100,i=${at.id},p=1,c=${at.columns},r=${at.rows}${crop},C=1,q=2,m=${more}` : `m=${more}`
    return `\x1b_G${keys};${chunk}\x1b\\`
  })
  return `\x1b[${at.row + 1};${at.col + 1}H${parts.join("")}`
}

// Removes the image and frees its data.
export function deleteImage(id: number): string {
  return `\x1b_Ga=d,d=I,i=${id},q=2\x1b\\`
}

export interface RgbPlacement {
  id: number
  columns: number
  rows: number
  z: number
  // The top-left cell, 0-based; the window's corner by default.
  row?: number
  col?: number
}

function rgbSequence(compressed: Buffer, width: number, height: number, at: RgbPlacement): string {
  const data = compressed.toString("base64")
  const chunks = Array.from({ length: Math.ceil(data.length / CHUNK) }, (_, index) => data.slice(index * CHUNK, (index + 1) * CHUNK))
  const parts = chunks.map((chunk, index) => {
    const more = index < chunks.length - 1 ? 1 : 0
    const keys = index === 0 ? `a=T,f=24,s=${width},v=${height},o=z,i=${at.id},p=1,c=${at.columns},r=${at.rows},z=${at.z},C=1,q=2,m=${more}` : `m=${more}`
    return `\x1b_G${keys};${chunk}\x1b\\`
  })
  return `\x1b[${(at.row ?? 0) + 1};${(at.col ?? 0) + 1}H${parts.join("")}`
}

// Shows raw RGB pixels (3 bytes each, zlib-compressed on the wire) behind the text: `z` is below
// the cell backgrounds, so a cell with a colour of its own covers the picture and a cell with
// none lets it through. Sent under an id that already exists, it replaces that image.
export function placeRgb(rgb: Uint8Array, width: number, height: number, at: RgbPlacement): string {
  return rgbSequence(deflateSync(rgb, { level: 1 }), width, height, at)
}

// The same as placeRgb with the compression on the thread pool, for frames at video rate: the main
// thread, which also reads the keyboard, only encodes and writes.
export async function placeRgbAsync(rgb: Uint8Array, width: number, height: number, at: RgbPlacement): Promise<string> {
  return rgbSequence(await deflateAsync(rgb, { level: 1 }), width, height, at)
}

// Unicode placeholders: the picture is sent once and given a virtual placement `columns` x `rows`; it then
// shows wherever text puts the placeholder character U+10EEEE, its foreground colour naming the image and two
// combining marks naming the cell's row and column. Being text, it scrolls with the text around it, so it
// works in the scrollback too, where a picture placed at a screen position would stay behind.
const PLACEHOLDER = "\u{10EEEE}"
// The first entries of kitty's rowcolumn-diacritics table: the mark for row or column n is the n-th.
const DIACRITICS = [0x0305, 0x030d, 0x030e, 0x0310, 0x0312, 0x033d, 0x033e, 0x033f, 0x0346, 0x034a, 0x034b, 0x034c, 0x0350, 0x0351, 0x0352, 0x0357]

export function transmitForPlaceholders(png: string, id: number, columns: number, rows: number): string {
  const chunks = Array.from({ length: Math.ceil(png.length / CHUNK) }, (_, index) => png.slice(index * CHUNK, (index + 1) * CHUNK))
  const sent = chunks.map((chunk, index) => {
    const more = index < chunks.length - 1 ? 1 : 0
    const keys = index === 0 ? `a=t,f=100,i=${id},q=2,m=${more}` : `m=${more}`
    return `\x1b_G${keys};${chunk}\x1b\\`
  })
  return `${sent.join("")}\x1b_Ga=p,U=1,i=${id},c=${columns},r=${rows},q=2\x1b\\`
}

// The foreground colour that names image `id` (ids below 2^24).
export function placeholderColor(id: number): string {
  return `#${id.toString(16).padStart(6, "0")}`
}

// The text of row `row` of the placement: one placeholder per column.
export function placeholderRow(row: number, columns: number): string {
  if (row >= DIACRITICS.length || columns > DIACRITICS.length) throw new RangeError("placement larger than the diacritics table")
  const mark = (n: number) => String.fromCodePoint(DIACRITICS[n]!)
  return Array.from({ length: columns }, (_, column) => PLACEHOLDER + mark(row) + mark(column)).join("")
}
