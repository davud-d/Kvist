// Markdown as Claude Code draws it: an answer is rows of coloured spans that are wrapped here, to the width
// given, so a row's width is known and a table's columns line up. Headings are bold, a bullet is "- ", inline
// code is the accent colour without backticks, a table has box-drawing borders, a code block has no fence.
import { Text } from "ink"
import stringWidth from "string-width"

import { highlightLines } from "../../../highlight.js"
import { replaceMath } from "../../../math.js"
import { cc } from "./palette.js"
import { ansiSyntaxColor } from "./syntax.js"

export interface Span {
  text: string
  bold?: boolean
  italic?: boolean
  underline?: boolean
  color?: string
  dim?: boolean
}

export type Row = Span[]

const INLINE = /(`[^`\n]+`)|(\*\*[^*\n]+\*\*)|(__[^_\n]+__)|(\[[^\]\n]+\]\([^)\s]+\))|(\*[^*\s][^*\n]*\*)|(~~[^~\n]+~~)/g

// A line of Markdown as spans; `base` is what the line already is (a heading's bold).
export function inlineSpans(text: string, base: Omit<Span, "text"> = {}): Span[] {
  const spans: Span[] = []
  let last = 0
  for (const match of text.matchAll(INLINE)) {
    const index = match.index ?? 0
    if (index > last) spans.push({ ...base, text: text.slice(last, index) })
    const token = match[0]
    if (match[1]) spans.push({ ...base, text: token.slice(1, -1), color: cc.accent })
    else if (match[2] || match[3]) spans.push({ ...base, text: token.slice(2, -2), bold: true })
    else if (match[4]) {
      const label = /\[([^\]]+)\]/.exec(token)?.[1] ?? token
      spans.push({ ...base, text: label, color: cc.accent, underline: true })
    } else if (match[6]) spans.push({ ...base, text: token.slice(2, -2), dim: true })
    else spans.push({ ...base, text: token.slice(1, -1), italic: true })
    last = index + token.length
  }
  if (last < text.length) spans.push({ ...base, text: text.slice(last) })
  return spans.filter((span) => span.text !== "")
}

const same = (a: Span, b: Span) => a.bold === b.bold && a.italic === b.italic && a.underline === b.underline && a.color === b.color && a.dim === b.dim

function push(row: Row, span: Span): void {
  const last = row.at(-1)
  if (last && same(last, span)) last.text += span.text
  else row.push({ ...span })
}

// Words and the spaces between them keep their style; a row breaks at a space, and a word longer than the
// width is cut where it must be. Trailing spaces are dropped, like a terminal's own wrap.
export function wrapSpans(spans: readonly Span[], width: number): Row[] {
  const cells = Math.max(1, width)
  const rows: Row[] = [[]]
  let used = 0
  const tokens: Span[] = []
  for (const span of spans) for (const part of span.text.split(/(\s+)/)) if (part) tokens.push({ ...span, text: part })
  for (const token of tokens) {
    const isSpace = /^\s+$/.test(token.text)
    const size = stringWidth(token.text)
    if (isSpace) {
      if (used > 0 && used + size <= cells) {
        push(rows.at(-1)!, token)
        used += size
      } else if (used > 0) {
        // The space would end the row: the next word starts a new one.
        rows.push([])
        used = 0
      }
      continue
    }
    if (used + size > cells && used > 0) {
      trimEnd(rows.at(-1)!)
      rows.push([])
      used = 0
    }
    if (size <= cells) {
      push(rows.at(-1)!, token)
      used += size
      continue
    }
    for (const char of [...token.text]) {
      const w = stringWidth(char)
      if (used + w > cells) {
        rows.push([])
        used = 0
      }
      push(rows.at(-1)!, { ...token, text: char })
      used += w
    }
  }
  for (const row of rows) trimEnd(row)
  return rows
}

// Spaces at the end of a row are dropped, also from the end of a span they were merged into.
function trimEnd(row: Row): void {
  while (row.length) {
    const last = row.at(-1)!
    last.text = last.text.trimEnd()
    if (last.text) return
    row.pop()
  }
}

export const rowWidth = (row: Row): number => row.reduce((sum, span) => sum + stringWidth(span.text), 0)

type Block =
  | { kind: "code"; lang: string; lines: string[] }
  | { kind: "heading"; level: number; text: string }
  | { kind: "item"; marker: string; indent: number; text: string }
  | { kind: "quote"; text: string }
  | { kind: "rule" }
  | { kind: "para"; text: string }
  | { kind: "table"; header: string[]; body: string[][] }

const cells = (line: string): string[] => line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((cell) => cell.trim())
const isDivider = (line: string): boolean => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(line) && line.includes("-")

export function parseMarkdown(source: string): Block[] {
  const blocks: Block[] = []
  const lines = replaceMath(source.replace(/\r\n/g, "\n")).split("\n")
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i] ?? ""
    const fence = /^\s*```(\S*)/.exec(line)
    if (fence) {
      const code: string[] = []
      for (i++; i < lines.length && !/^\s*```/.test(lines[i] ?? ""); i++) code.push(lines[i] ?? "")
      blocks.push({ kind: "code", lang: fence[1] ?? "", lines: code })
      continue
    }
    if (line.includes("|") && isDivider(lines[i + 1] ?? "")) {
      const header = cells(line)
      const body: string[][] = []
      for (i += 2; i < lines.length && (lines[i] ?? "").includes("|") && (lines[i] ?? "").trim() !== ""; i++) body.push(cells(lines[i] ?? ""))
      i--
      blocks.push({ kind: "table", header, body })
      continue
    }
    const heading = /^(#{1,6})\s+(.*)$/.exec(line)
    if (heading) {
      blocks.push({ kind: "heading", level: (heading[1] ?? "#").length, text: heading[2] ?? "" })
      continue
    }
    const item = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/.exec(line)
    if (item) {
      const marker = /\d/.test(item[2] ?? "") ? (item[2] ?? "") : "-"
      blocks.push({ kind: "item", marker, indent: Math.floor((item[1] ?? "").length / 2), text: item[3] ?? "" })
      continue
    }
    if (/^>\s?/.test(line)) {
      blocks.push({ kind: "quote", text: line.replace(/^>\s?/, "") })
      continue
    }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) {
      blocks.push({ kind: "rule" })
      continue
    }
    if (!line.trim()) continue
    const previous = blocks.at(-1)
    // A line under a paragraph or an item continues it; the blank line between blocks is added at render time.
    // In a paragraph the line break stays, as Claude Code keeps it: a model's line-per-entry answer is not
    // prose to reflow. An item's next line is the item's text wrapped by hand.
    const continues = (previous?.kind === "para" || previous?.kind === "item") && (lines[i - 1] ?? "").trim() !== ""
    if (continues && previous?.kind === "para") previous.text += `\n${line.trim()}`
    else if (continues && previous?.kind === "item") previous.text += ` ${line.trim()}`
    else blocks.push({ kind: "para", text: line.trim() })
  }
  return blocks
}

function tableRows(block: Extract<Block, { kind: "table" }>, width: number): Row[] {
  const columns = block.header.length
  const grid = [block.header, ...block.body].map((row) => Array.from({ length: columns }, (_, c) => row[c] ?? ""))
  const natural = Array.from({ length: columns }, (_, c) => Math.max(1, ...grid.map((row) => rowWidth(inlineSpans(row[c] ?? "")))))
  // "│ " before every cell, " │" after the last, " " between.
  const chrome = 1 + columns * 3
  const room = Math.max(columns * 3, width - chrome)
  const sizes = [...natural]
  while (sizes.reduce((a, b) => a + b, 0) > room) {
    const widest = sizes.indexOf(Math.max(...sizes))
    if (sizes[widest]! <= 3) break
    sizes[widest]! -= 1
  }
  const border = (left: string, mid: string, right: string): Row => [{ text: left + sizes.map((size) => "─".repeat(size + 2)).join(mid) + right }]
  const out: Row[] = [border("┌", "┬", "┐")]
  grid.forEach((cellsOfRow, rowIndex) => {
    const wrapped = cellsOfRow.map((cell, c) => wrapSpans(inlineSpans(cell, rowIndex === 0 ? { bold: true } : {}), sizes[c]!))
    const height = Math.max(...wrapped.map((lines) => lines.length))
    for (let line = 0; line < height; line++) {
      const row: Row = [{ text: "│" }]
      wrapped.forEach((lines, c) => {
        const content = lines[line] ?? []
        const gap = sizes[c]! - rowWidth(content)
        // The header is centred, the body starts at the left.
        const left = rowIndex === 0 ? Math.floor(gap / 2) : 0
        row.push({ text: " ".repeat(1 + left) }, ...content, { text: " ".repeat(gap - left + 1) }, { text: "│" })
      })
      out.push(row)
    }
    out.push(border(rowIndex === grid.length - 1 ? "└" : "├", rowIndex === grid.length - 1 ? "┴" : "┼", rowIndex === grid.length - 1 ? "┘" : "┤"))
  })
  return out
}

function codeRows(block: Extract<Block, { kind: "code" }>, width: number): Row[] {
  const rows: Row[] = []
  const highlighted = highlightLines(block.lines.join("\n"), block.lang || null)
  highlighted.forEach((segments, index) => {
    const row: Row = segments.map((segment) => ({ text: segment.text.replace(/\t/g, "    "), color: ansiSyntaxColor(segment.scope) }))
    if (row.length === 0) row.push({ text: " " })
    // A long line is cut into rows of the width, not left to the terminal's own wrap.
    const flat = wrapSpansHard(row, width)
    rows.push(...(block.lines[index] === undefined && flat.length === 0 ? [] : flat))
  })
  return rows
}

// Like wrapSpans, but spaces are kept: code is not reflowed.
function wrapSpansHard(row: Row, width: number): Row[] {
  const rows: Row[] = [[]]
  let used = 0
  for (const span of row) {
    for (const char of [...span.text]) {
      const w = stringWidth(char)
      if (used + w > width) {
        rows.push([])
        used = 0
      }
      push(rows.at(-1)!, { ...span, text: char })
      used += w
    }
  }
  return rows
}

// The rows of a Markdown text for a column `width` cells wide, a blank row between blocks.
export function markdownRows(source: string, width: number): Row[] {
  const rows: Row[] = []
  let previous: Block | null = null
  for (const block of parseMarkdown(source)) {
    // The items of a list stay together; a numbered list after a bulleted one is another list.
    const sameList = previous?.kind === "item" && block.kind === "item" && /\d/.test(previous.marker) === /\d/.test(block.marker)
    if (previous && !sameList) rows.push([])
    previous = block
    switch (block.kind) {
      case "heading": {
        const style = block.level === 1 ? { bold: true, italic: true, underline: true } : { bold: true }
        rows.push(...wrapSpans(inlineSpans(block.text, style), width))
        break
      }
      case "item": {
        const pad = block.indent * 2
        const hang = block.marker.length + 1
        const lines = wrapSpans(inlineSpans(block.text), Math.max(1, width - pad - hang))
        lines.forEach((line, n) => rows.push([{ text: " ".repeat(pad) + (n === 0 ? `${block.marker} ` : " ".repeat(hang)) }, ...line]))
        break
      }
      case "quote":
        wrapSpans(inlineSpans(block.text, { dim: true }), width - 2).forEach((line) => rows.push([{ text: "▎ ", dim: true }, ...line]))
        break
      case "rule":
        rows.push([{ text: "─".repeat(Math.min(width, 40)), dim: true }])
        break
      case "para":
        for (const line of block.text.split("\n")) rows.push(...wrapSpans(inlineSpans(line), width))
        break
      case "table":
        rows.push(...tableRows(block, width))
        break
      case "code":
        rows.push(...codeRows(block, width))
        break
    }
  }
  return rows
}

export function RowText({ row }: { row: Row }) {
  if (row.length === 0) return <Text> </Text>
  return (
    <Text>
      {row.map((span, i) => (
        <Text key={i} bold={span.bold} italic={span.italic} underline={span.underline} dimColor={span.dim} color={span.color}>{span.text}</Text>
      ))}
    </Text>
  )
}

export const rowString = (row: Row): string => row.map((span) => span.text).join("")
