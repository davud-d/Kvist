// The `/btw` panel: a question asked beside the work and its answer, standing where the input was. Both skins
// draw it; only the Markdown differs.
import { Box, Text, useBoxMetrics, useInput, type DOMElement } from "ink"
import { useEffect, useRef, useState } from "react"

import { copyToClipboard } from "../clipboard.js"
import { isRussian, type Btw } from "../state.js"
import { Markdown } from "./markdown.js"
import { useOwnsPaging } from "./scroll.js"
import { useNow } from "./skins/claude-code/live.js"
import { markdownRows, RowText } from "./skins/claude-code/markdown.js"
import { color, currentSkin, SPINNER } from "./theme.js"
import { useWindowSize } from "./window-size.js"

// The rule, the question, two blank lines and the keys.
const CHROME_ROWS = 5
const INDENT = 4
const CLAUDE_SPINNER = ["·", "✢", "✳", "✶", "✻", "✽"]

// Rows of the answer shown at once: about half the window, and never so many that the panel passes its height.
function answerRoom(rows: number): number {
  return Math.max(1, Math.min(Math.floor(rows / 2) - 4, rows - CHROME_ROWS - 4))
}

// What the panel takes from the bottom of the window, for the live region above it.
export function btwRows(rows: number): number {
  return answerRoom(rows) + CHROME_ROWS
}

function Thinking({ russian }: { russian: boolean }) {
  const now = useNow(true, 120)
  const glyphs = currentSkin() === "claude" ? CLAUDE_SPINNER : SPINNER
  return (
    <Text>
      <Text color={color.accent}>{glyphs[Math.floor(now / 120) % glyphs.length]} </Text>
      <Text color={color.dim}>{russian ? "думаю…" : "thinking…"}</Text>
    </Text>
  )
}

function Answer({ text, width }: { text: string; width: number }) {
  if (currentSkin() !== "claude") return <Markdown text={text} />
  return (
    <>
      {markdownRows(text, width).map((row, index) => <RowText key={index} row={row} />)}
    </>
  )
}

export function BtwPanel({ btw, copy = copyToClipboard }: { btw: Btw; copy?: (text: string) => unknown }) {
  const { rows, columns } = useWindowSize()
  // The claude skin speaks English only.
  const russian = currentSkin() !== "claude" && isRussian(btw.question)
  const room = answerRoom(rows)
  const content = useRef<DOMElement>(null)
  const { height } = useBoxMetrics(content)
  const [top, setTop] = useState(0)
  const [copied, setCopied] = useState(false)
  const max = Math.max(0, height - room)
  const start = Math.min(top, max)
  // A newer question starts at its own beginning.
  useEffect(() => {
    setTop(0)
    setCopied(false)
  }, [btw.id])
  useOwnsPaging(max > 0)

  useInput((input, key) => {
    // The same key on the Russian layout types a Cyrillic letter.
    if ((input === "c" || input === "с") && !key.ctrl && !key.meta && btw.state === "done") {
      copy(btw.text)
      return setCopied(true)
    }
    const step = key.pageUp || key.pageDown ? Math.max(1, room - 1) : 1
    if (key.upArrow || key.pageUp) setTop(Math.max(0, start - step))
    if (key.downArrow || key.pageDown) setTop(Math.min(max, start + step))
  })

  const keys = [
    copied ? (russian ? "скопировано" : "copied") : btw.state === "done" ? (russian ? "c — скопировать" : "c to copy") : "",
    max > 0 ? (russian ? `↑↓ — прокрутка (ниже строк: ${max - start})` : `↑↓ to scroll (${max - start} below)`) : "",
    russian ? "esc — закрыть" : "esc to close",
  ].filter(Boolean)

  return (
    <Box flexDirection="column">
      <Text color={color.rule}>{"─".repeat(columns)}</Text>
      <Box paddingLeft={2}>
        <Text wrap="truncate-end">
          <Text color={color.accent}>/btw </Text>
          <Text color={color.dim}>{btw.question.replace(/\s+/g, " ")}</Text>
        </Text>
      </Box>
      <Box marginTop={1} paddingLeft={INDENT} flexDirection="column" maxHeight={room} overflow="hidden">
        <Box ref={content} flexDirection="column" flexShrink={0} marginTop={-start}>
          {btw.state === "failed" ? (
            <Text color={color.err}>{btw.text}</Text>
          ) : btw.text ? (
            <Answer text={btw.text} width={Math.max(10, columns - INDENT - 1)} />
          ) : btw.state === "answering" ? (
            <Thinking russian={russian} />
          ) : null}
          {btw.state === "stopped" ? <Text color={color.dim}>{russian ? "остановлено" : "stopped"}</Text> : null}
        </Box>
      </Box>
      <Box marginTop={1} paddingLeft={2}>
        <Text color={color.dim} wrap="truncate-end">{keys.join(" · ")}</Text>
      </Box>
    </Box>
  )
}
