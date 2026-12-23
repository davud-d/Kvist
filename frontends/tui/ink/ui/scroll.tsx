// What a dialog asks the person to approve is never cut: its rows wrap to the window, and what does not fit
// above the answers scrolls with PgUp/PgDn.
import { Box, Text, useInput } from "ink"
import { useEffect, useState, type ReactNode } from "react"
import stringWidth from "string-width"

const graphemes = new Intl.Segmenter()

// A window too small for anything else still shows this many rows of the text.
const MIN_ROOM = 3
// A rule to save that is longer than this is listed with the text above instead of inside its answer.
const LABEL_ROWS = 3

function wrapLine(line: string, width: number): string[] {
  const rows: string[] = []
  let row = ""
  let used = 0
  for (const { segment } of graphemes.segment(line)) {
    const cells = stringWidth(segment)
    if (used + cells > width && row) {
      // At a space when one is near the end, else mid-word; nothing is dropped either way.
      const space = row.lastIndexOf(" ")
      const cut = space > row.length / 2 ? space + 1 : row.length
      rows.push(row.slice(0, cut))
      row = row.slice(cut)
      used = stringWidth(row)
    }
    row += segment
    used += cells
  }
  rows.push(row)
  return rows
}

// One entry per screen row.
export function wrapRows(text: string, width: number): string[] {
  return text.replace(/\t/g, "    ").split("\n").flatMap((line) => wrapLine(line, Math.max(2, width)))
}

export function textRows(text: string, width: number, color?: string, lead = ""): ReactNode[] {
  return wrapRows(text, width).map((row, i) => <Text key={i} color={color}>{lead}{row || " "}</Text>)
}

// For text the core did not escape (the model's own note): one line, control and bidi characters spelled out.
export function visibleLine(text: string): string {
  return text.replace(/\s+/g, " ").trim().replace(/[\p{Cc}\p{Bidi_Control}\u200b\u2060]/gu, (char) => `\\u{${char.codePointAt(0)!.toString(16)}}`)
}

export function roomFor(terminalRows: number, taken: number): number {
  return Math.max(MIN_ROOM, terminalRows - taken)
}

export function isLongLabel(label: string, width: number): boolean {
  return wrapRows(label, width).length > LABEL_ROWS
}

let overflowing = 0
// The fullscreen transcript leaves PgUp/PgDn to a dialog that needs them.
export const dialogOwnsPaging = () => overflowing > 0

// While `owns`, PgUp/PgDn are this view's, not the full screen transcript's.
export function useOwnsPaging(owns: boolean): void {
  useEffect(() => {
    if (!owns) return
    overflowing++
    return () => {
      overflowing--
    }
  }, [owns])
}

export function Scroll({ lines, room, russian }: { lines: readonly ReactNode[]; room: number; russian: boolean }) {
  const overflow = lines.length > room
  // The hint takes one of the rows.
  const size = overflow ? room - 1 : lines.length
  const last = lines.length - size
  const [top, setTop] = useState(0)
  const start = Math.min(top, last)
  const below = last - start
  useOwnsPaging(overflow)
  useInput((_, key) => {
    const page = Math.max(1, size - 1)
    if (key.pageDown) setTop(Math.min(last, start + page))
    if (key.pageUp) setTop(Math.max(0, start - page))
  }, { isActive: overflow })
  return (
    <Box flexDirection="column">
      {lines.slice(start, start + size).map((line, i) => <Box key={start + i}>{line}</Box>)}
      {overflow ? (
        <Text dimColor>
          {below
            ? russian ? `… ещё ${below} строк · PgUp/PgDn — прокрутка` : `… ${below} more lines · PgUp/PgDn to scroll`
            : russian ? "… конец · PgUp — назад" : "… end · PgUp to scroll back"}
        </Text>
      ) : null}
    </Box>
  )
}
