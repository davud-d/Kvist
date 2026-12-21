// The rows of a diff as Claude Code draws them: a dim line number, a sign, the code in Monokai colours,
// a red or green background across the whole row, and a brighter one on the words that changed.
import { Text } from "ink"
import { useMemo, type ReactNode } from "react"
import stringWidth from "string-width"

import { numberWidth, type DiffRow } from "../../../diff.js"
import { highlightLines, languageOf, type Segment } from "../../../highlight.js"
import { cc, monokai } from "./palette.js"
import { syntaxColor } from "./syntax.js"

const MAX_ROWS = 30

export function diffSummary(added: number, removed: number, russian = false): string {
  const lines = (count: number) => (russian ? `${count} ${pluralRu(count)}` : `${count} line${count === 1 ? "" : "s"}`)
  if (added && removed) return russian ? `Добавлено ${lines(added)}, удалено ${lines(removed)}` : `Added ${lines(added)}, removed ${lines(removed)}`
  if (added) return russian ? `Добавлено ${lines(added)}` : `Added ${lines(added)}`
  if (removed) return russian ? `Удалено ${lines(removed)}` : `Removed ${lines(removed)}`
  return russian ? "Без изменений" : "No changes"
}

function pluralRu(count: number): string {
  const tail = count % 100
  if (tail >= 11 && tail <= 14) return "строк"
  const last = count % 10
  return last === 1 ? "строка" : last >= 2 && last <= 4 ? "строки" : "строк"
}

interface Piece extends Segment {
  changed: boolean
}

// The span of a replaced line that differs from its partner: what is left after the common start and end.
function changedRange(own: string, other: string): [number, number] {
  let head = 0
  while (head < own.length && head < other.length && own[head] === other[head]) head++
  let tail = 0
  while (tail < own.length - head && tail < other.length - head && own[own.length - 1 - tail] === other[other.length - 1 - tail]) tail++
  return [head, own.length - tail]
}

// The row's segments with the characters in [from, to) marked as changed.
function mark(segments: readonly Segment[], from: number, to: number): Piece[] {
  const pieces: Piece[] = []
  let at = 0
  for (const segment of segments) {
    const end = at + segment.text.length
    const cuts = [at, Math.min(Math.max(from, at), end), Math.min(Math.max(to, at), end), end]
    for (let i = 0; i < 3; i++) {
      const text = segment.text.slice(cuts[i]! - at, cuts[i + 1]! - at)
      if (text) pieces.push({ text, scope: segment.scope, changed: i === 1 })
    }
    at = end
  }
  return pieces
}

// Every row's segments: the old side and the new side are highlighted as the files they came from, so a
// string that spans rows is still a string.
function rowSegments(rows: readonly DiffRow[], language: string | null): Segment[][] {
  const before = highlightLines(rows.filter((row) => row.kind !== "add").map((row) => row.text).join("\n"), language)
  const after = highlightLines(rows.filter((row) => row.kind !== "del").map((row) => row.text).join("\n"), language)
  let oldAt = 0
  let newAt = 0
  return rows.map((row) => {
    const own = row.kind === "add" ? after[newAt] : before[oldAt]
    if (row.kind !== "add") oldAt++
    if (row.kind !== "del") newAt++
    return own && own.length ? own : [{ text: row.text, scope: null }]
  })
}

// Which rows pair up for the word-level highlight: the i-th removal of a run with the i-th addition after it.
function partners(rows: readonly DiffRow[]): Map<number, number> {
  const pairs = new Map<number, number>()
  for (let i = 0; i < rows.length; ) {
    if (rows[i]!.kind !== "del") {
      i++
      continue
    }
    const dels: number[] = []
    const adds: number[] = []
    for (; i < rows.length && rows[i]!.kind === "del"; i++) dels.push(i)
    for (; i < rows.length && rows[i]!.kind === "add"; i++) adds.push(i)
    for (let k = 0; k < Math.min(dels.length, adds.length); k++) {
      pairs.set(dels[k]!, adds[k]!)
      pairs.set(adds[k]!, dels[k]!)
    }
  }
  return pairs
}

// A row's pieces as the screen rows they need at `room` cells.
function fold(pieces: readonly Piece[], room: number): Piece[][] {
  const lines: Piece[][] = [[]]
  let used = 0
  for (const piece of pieces) {
    let part = ""
    for (const char of piece.text.replace(/\t/g, "    ")) {
      const cells = stringWidth(char)
      if (used + cells > room && used > 0) {
        if (part) lines.at(-1)!.push({ ...piece, text: part })
        lines.push([])
        part = ""
        used = 0
      }
      part += char
      used += cells
    }
    if (part) lines.at(-1)!.push({ ...piece, text: part })
  }
  return lines
}

interface Prepared {
  rows: readonly DiffRow[]
  segments: Segment[][]
  pairs: Map<number, number>
  numW: number
  width: number
  plain: boolean
}

// Every screen row of one diff row; the number and the sign stand on the first.
function screenRows({ rows, segments, pairs, numW, width, plain }: Prepared, index: number): ReactNode[] {
  const row = rows[index]!
  const no = row.kind === "del" ? row.oldNo : row.newNo
  const gutter = ` ${no === null ? "" : String(no).padStart(numW)} `
  const sign = row.kind === "add" ? "+" : row.kind === "del" ? "-" : " "
  const bg = row.kind === "add" ? cc.addBg : row.kind === "del" ? cc.delBg : undefined
  const wordBg = row.kind === "add" ? cc.addWordBg : cc.delWordBg
  const partner = pairs.get(index)
  const [from, to] = partner === undefined ? [0, 0] : changedRange(row.text, rows[partner]!.text)
  const room = Math.max(1, width - gutter.length - 1)
  return fold(mark(segments[index]!, from, to), room).map((pieces, line) => {
    const used = pieces.reduce((cells, piece) => cells + stringWidth(piece.text), 0)
    const pad = bg ? " ".repeat(Math.max(0, room - used)) : ""
    return (
      <Text key={`${index}:${line}`} backgroundColor={bg}>
        <Text dimColor={!bg} color={bg ? (row.kind === "add" ? cc.addFg : cc.delFg) : undefined}>{line ? " ".repeat(gutter.length) : gutter}</Text>
        <Text color={row.kind === "add" ? cc.addFg : row.kind === "del" ? cc.delFg : undefined}>{line ? " " : sign}</Text>
        {pieces.map((piece, k) => (
          <Text key={k} backgroundColor={piece.changed && bg ? wordBg : bg} color={plain ? undefined : syntaxColor(piece.scope, piece.text) ?? (bg ? monokai.plain : undefined)}>
            {piece.text}
          </Text>
        ))}
        {pad ? <Text>{pad}</Text> : null}
      </Text>
    )
  })
}

function prepare(rows: readonly DiffRow[], path: string, width: number, plain: boolean): Prepared {
  return { rows, segments: rowSegments(rows, languageOf(path)), pairs: partners(rows), numW: numberWidth(rows as DiffRow[]), width, plain }
}

// The whole change for an approval: every row, wrapped, nothing cut.
export function approvalDiffRows(rows: readonly DiffRow[], path: string, width: number): ReactNode[] {
  const prepared = prepare(rows, path, width, false)
  return rows.flatMap((_, index) => screenRows(prepared, index))
}

export function DiffRows({ rows, path, width, plain = false }: { rows: readonly DiffRow[]; path: string; width: number; plain?: boolean }) {
  const prepared = useMemo(() => prepare(rows, path, width, plain), [rows, path, width, plain])
  const shown = rows.slice(0, MAX_ROWS)
  return (
    <>
      {/* In the transcript a row is cut to the width: only its first screen row is drawn. */}
      {shown.map((_, index) => screenRows(prepared, index)[0])}
      {rows.length > shown.length ? <Text dimColor>… +{rows.length - shown.length} lines (ctrl+o to expand)</Text> : null}
    </>
  )
}
