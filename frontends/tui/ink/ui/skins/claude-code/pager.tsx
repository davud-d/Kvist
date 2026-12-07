// ctrl+o: the whole session as a transcript, nothing folded, reasoning shown, in the terminal's alternate screen
// so the scrollback is left as it was. ↑/↓ and PgUp/PgDn scroll; ctrl+o, esc or q go back.
import { Box, renderToString, useApp, useInput } from "ink"
import { useEffect, useRef, useState } from "react"
import stringWidth from "string-width"

import type { Item, State } from "../../../state.js"
import { ViewContext, type ViewContextValue } from "../../context.js"
import { ClaudeItemView, WidthContext } from "./items.js"

const ENTER = "\x1b[?1049h\x1b[2J"
const LEAVE = "\x1b[?1049l"
const DIM = "\x1b[2m"
const GRAY = "\x1b[38;2;153;153;153m"
const RESET = "\x1b[0m"

function clock(at: number, russian: boolean): string {
  return new Date(at).toLocaleTimeString(russian ? "ru-RU" : "en-US", { hour: "2-digit", minute: "2-digit" })
}

// An answer is announced by a right-aligned row with the time and the model, as the transcript of Claude Code does.
function stamp(items: readonly Item[], index: number, model: string, width: number, russian: boolean): string {
  const done = items.slice(index).find((item) => item.kind === "done")
  const text = `${clock(done?.kind === "done" ? done.at : Date.now(), russian)} ${model}`
  return `${" ".repeat(Math.max(0, width - stringWidth(text)))}${GRAY}${text}${RESET}`
}

// An answer that comes after the calls of its turn is announced; one that opens the turn is not.
function followsCalls(items: readonly Item[], index: number): boolean {
  for (let at = index - 1; at >= 0; at -= 1) {
    const kind = items[at]!.kind
    if (kind === "tool" || kind === "explored" || kind === "step") return true
    if (kind === "user" || kind === "done") return false
  }
  return false
}

// The session's items drawn at `width`, one string per terminal row.
export function transcriptLines(items: readonly Item[], context: ViewContextValue, state: Pick<State, "info">, width: number, showDebug = false): string[] {
  const lines: string[] = []
  items.forEach((item, index) => {
    const out = renderToString(
      <ViewContext.Provider value={context}>
        <WidthContext.Provider value={width}>
          <Box flexDirection="column">
            <ClaudeItemView item={item} showDebug={showDebug} detailed />
          </Box>
        </WidthContext.Provider>
      </ViewContext.Provider>,
      { columns: width },
    )
    if (!out.trim()) return
    const rows = out.split("\n")
    // The announcement stands where the blank row before the answer would be.
    if ((item.kind === "answer" || item.kind === "say") && state.info.model && followsCalls(items, index)) {
      lines.push(stamp(items, index, state.info.model, width, context.russian === true))
      if (rows[0] === "") rows.shift()
    }
    lines.push(...rows)
  })
  return lines
}

export interface PagerFrame {
  rows: string[]
  top: number
}

// The rows to draw: `view` rows of the transcript from `top` (clamped), the dim rule and the hint.
export function pagerFrame(lines: readonly string[], top: number, view: number, columns: number, russian: boolean): PagerFrame {
  const last = Math.max(0, lines.length - view)
  const first = Math.min(Math.max(0, top), last)
  const hint = russian ? "  Полный журнал · ctrl+o — назад · ↑/↓ — прокрутка" : "  Showing detailed transcript · ctrl+o to toggle · ↑/↓ to scroll"
  const right = "verbose"
  const gap = Math.max(1, columns - stringWidth(hint) - right.length - 1)
  return {
    top: first,
    rows: [...lines.slice(first, first + view), `${DIM}${"─".repeat(columns)}${RESET}`, `${GRAY}${hint}${" ".repeat(gap)}${right}${RESET}`],
  }
}

let inAlternate = false

// Back to the scrollback. It must happen before Ink draws the live region again, or that would be drawn on the
// alternate screen and lost with it.
export function leavePager(): void {
  if (!inAlternate) return
  inAlternate = false
  process.stdout.write(LEAVE)
}

// Mounted while the transcript is open: it draws on the alternate screen itself and renders nothing into Ink's own
// frame, which is why the live region is gone from the screen meanwhile.
// `screen`: in `claude-full` the app is on the alternate screen already, so the transcript is drawn over it in
// place, and on closing the screen is cleared through that stream, which makes the pointer repaint every row.
export function Pager({ lines, russian, columns, rows, onClose, screen = null }: { lines: readonly string[]; russian: boolean; columns: number; rows: number; onClose: () => void; screen?: NodeJS.WriteStream | null }) {
  const { waitUntilRenderFlush } = useApp()
  const view = Math.max(1, rows - 2)
  const [top, setTop] = useState(Math.max(0, lines.length - view))
  const ready = useRef(false)

  useEffect(() => {
    let alive = true
    void waitUntilRenderFlush().then(() => {
      if (!alive) return
      if (screen) process.stdout.write("\x1b[2J")
      else {
        process.stdout.write(ENTER)
        inAlternate = true
      }
      ready.current = true
      setTop((now) => now)
      draw(top)
    })
    return () => {
      alive = false
      if (!screen) leavePager()
    }
    // Opened once: the transcript is a snapshot of the moment it was asked for.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  function draw(at: number) {
    if (!ready.current) return
    const frame = pagerFrame(lines, at, view, columns - 1, russian)
    process.stdout.write(frame.rows.map((row, index) => `\x1b[${index + 1};1H\x1b[2K${row}`).join(""))
  }

  useEffect(() => draw(top))

  useInput((input, key) => {
    if ((key.ctrl && input === "o") || key.escape || input === "q") {
      // Cleared before the app draws again: what the pointer last painted is gone, so it repaints every row.
      if (screen) screen.write("\x1b[2J")
      else leavePager()
      return onClose()
    }
    const page = Math.max(1, view - 1)
    if (key.upArrow || input === "k") return setTop((now) => Math.max(0, now - 1))
    if (key.downArrow || input === "j") return setTop((now) => Math.min(Math.max(0, lines.length - view), now + 1))
    if (key.pageUp) return setTop((now) => Math.max(0, now - page))
    if (key.pageDown || input === " ") return setTop((now) => Math.min(Math.max(0, lines.length - view), now + page))
    if (input === "g" || key.home) return setTop(0)
    if (input === "G" || key.end) return setTop(Math.max(0, lines.length - view))
  })
  return null
}
