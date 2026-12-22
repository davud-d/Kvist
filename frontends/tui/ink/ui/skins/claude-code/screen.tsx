// `claude-full`: Claude Code's fullscreen layout. The transcript fills the window from the top (the welcome block
// first, the live calls, answer and spinner last) and the input with its footer stays pinned to the bottom. The
// alternate screen has no scrollback, so the transcript scrolls here: the wheel and PageUp/PageDown move it,
// Ctrl+Home/End jump to either end, and new output keeps the bottom in view unless the person scrolled away.
import { Box, Text, useBoxMetrics, useInput, type DOMElement } from "ink"
import { useEffect, useRef, useState, type ReactNode } from "react"

import type { Pointer } from "../../../pointer.js"
import { dialogOwnsPaging } from "../../scroll.js"
import { useWindowSize } from "../../window-size.js"
import { cc } from "./palette.js"

export interface ScreenProps {
  pointer: Pointer | null
  // Changes when the person sends something: the view goes back to the bottom.
  followKey: number
  russian: boolean
  // The transcript, live part included.
  children: ReactNode
  // Lies under the transcript, filling the same window.
  behind?: ReactNode
  // Pinned under the transcript: the input box or a dialog, with the footer.
  bottom: ReactNode
}

export function ClaudeScreen({ pointer, followKey, russian, children, behind, bottom }: ScreenProps) {
  const { rows } = useWindowSize()
  const viewport = useRef<DOMElement>(null)
  const content = useRef<DOMElement>(null)
  const view = useBoxMetrics(viewport)
  const body = useBoxMetrics(content)
  const [scroll, setScroll] = useState(0)
  const previous = useRef(body.height)
  const max = Math.max(0, body.height - view.height)
  const shown = Math.min(scroll, max)
  const page = Math.max(1, Math.floor(view.height / 2))

  // The wheel reports "toward newer" as a positive number of lines.
  const scrollBy = useRef((_lines: number) => {})
  scrollBy.current = (lines) => setScroll(Math.max(0, Math.min(max, shown - lines)))
  useEffect(() => pointer?.onWheel((lines) => scrollBy.current(lines)), [pointer])

  useEffect(() => {
    // Content that grows under a scrolled view must not move what is being read.
    if (scroll > 0 && body.height > previous.current) setScroll(scroll + body.height - previous.current)
    previous.current = body.height
  }, [body.height, scroll])
  useEffect(() => setScroll(0), [followKey])

  useInput((_, key) => {
    if (key.pageUp && !dialogOwnsPaging()) setScroll(Math.min(max, shown + page))
    if (key.pageDown && !dialogOwnsPaging()) setScroll(Math.max(0, shown - page))
    if (key.ctrl && key.home) setScroll(max)
    if (key.ctrl && key.end) setScroll(0)
  })

  return (
    <Box flexDirection="column" height={rows}>
      {/* Stacked from the bottom: a short transcript sits at the top above the spacer, a tall one ends at the
          bottom edge and overflows upward, so following the newest row needs no measurement. */}
      <Box ref={viewport} flexGrow={1} flexDirection="column-reverse" overflow="hidden">
        {behind}
        <Box flexGrow={1} />
        <Box ref={content} flexDirection="column" flexShrink={0} marginBottom={-shown}>
          {children}
        </Box>
      </Box>
      <Box flexDirection="column" flexShrink={0}>
        {shown > 0 ? (
          <Box justifyContent="flex-end" paddingRight={2}>
            <Text color={cc.dim}>{russian ? `↓ ещё ${shown} строк ниже · ctrl+end — вниз` : `↓ ${shown} more lines below · ctrl+end to follow`}</Text>
          </Box>
        ) : null}
        {bottom}
      </Box>
    </Box>
  )
}
