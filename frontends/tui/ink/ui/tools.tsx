import { Box, Text } from "ink"
import { useWindowSize } from "./window-size.js"
import { useContext, type ReactNode } from "react"
import stringWidth from "string-width"

import { diffLines, numberWidth, pairRows, toLines, type DiffRow } from "../diff.js"
import { clipLines, fit, outputLines } from "../format.js"
import { type ActionResult, type Item } from "../state.js"
import { inputText, toolLabel, toolName } from "../toolview.js"
import { ViewContext } from "./context.js"
import { jobsCopy } from "./jobs.js"
import { wrapRows } from "./scroll.js"
import { color, planStepColor } from "./theme.js"

type ToolItem = Extract<Item, { kind: "tool" }>

const WRITE_LINES = 12
const DIFF_ROWS = 30
const OUTPUT_LINES = 15
export const SPLIT_MIN_COLUMNS = 100
// Body indent plus one spare column: a row painted to the very edge wraps in
// some terminals.
const INDENT = 2
const MARGIN = 3

export const commandLine = (tool: ToolItem["tool"]): string => inputText(tool, "command")

function Failure({ result }: { result: ActionResult }) {
  const detail = result.output.trim()
  return (
    <>
      <Text color={color.err} wrap="truncate-end">✗ {result.summary}</Text>
      {detail && !result.summary.includes(detail) ? <Output text={result.output} /> : null}
    </>
  )
}

function Output({ text }: { text: string }) {
  const { shown, more } = clipLines(outputLines(text), OUTPUT_LINES)
  return (
    <Box flexDirection="column">
      {shown.map((line, i) => (
        <Text key={i} color={color.dim} wrap="truncate-end">{line || " "}</Text>
      ))}
      {more > 0 ? <Text color={color.faint}>… {more} more lines</Text> : null}
    </Box>
  )
}

interface RowProps {
  no: number | null
  numW: number
  sign: string
  text: string
  width: number
  bg?: string
  signColor?: string
  textColor?: string
}

export function CodeRow({ no, numW, sign, text, width, bg, signColor, textColor }: RowProps) {
  const gutter = ` ${no === null ? "" : String(no)}`.padStart(numW + 1).padEnd(numW + 2)
  const mark = sign ? `${sign} ` : ""
  const body = fit(text, width - gutter.length - mark.length)
  return (
    <Text backgroundColor={bg} wrap="truncate-end">
      <Text color={color.faint}>{gutter}</Text>
      <Text color={signColor}>{mark}</Text>
      <Text color={textColor}>{body}</Text>
    </Text>
  )
}

function Header({ mark, markColor, label, path }: { mark: string; markColor?: string; label: string; path: string }) {
  return (
    <Text wrap="truncate-end">
      <Text color={markColor ?? color.dim}>{mark} </Text>
      <Text color={color.dim}>{label} </Text>
      <Text>{path}</Text>
    </Text>
  )
}

export function More({ count }: { count: number }) {
  return count > 0 ? <Text color={color.faint}>… {count} more lines</Text> : null
}

function Body({ children }: { children: ReactNode }) {
  return (
    <Box flexDirection="column" paddingLeft={INDENT}>
      {children}
    </Box>
  )
}

function WriteCard({ item, width, label }: { item: ToolItem; width: number; label: string }) {
  const { result } = item
  const path = result.path ?? inputText(item.tool, "path")
  const lines = toLines(inputText(item.tool, "content"))
  const first = result.first_line ?? 1
  const shown = lines.slice(0, WRITE_LINES)
  const numW = String(first + shown.length).length
  return (
    <Box flexDirection="column" marginTop={1}>
      <Header mark="#" label={label} path={path} />
      <Body>
        {result.ok ? (
          <>
            {shown.map((text, i) => (
              <CodeRow key={i} no={first + i} numW={numW} sign="" text={text} width={width} bg={color.panel} />
            ))}
            <More count={lines.length - shown.length} />
          </>
        ) : (
          <Failure result={result} />
        )}
      </Body>
    </Box>
  )
}

function AppendCard({ item, width, label }: { item: ToolItem; width: number; label: string }) {
  const { result } = item
  const path = result.path ?? inputText(item.tool, "path")
  const lines = toLines(inputText(item.tool, "new_text"))
  const first = result.first_line ?? 1
  const shown = lines.slice(0, WRITE_LINES)
  const numW = String(first + shown.length).length
  return (
    <Box flexDirection="column" marginTop={1}>
      <Header mark="+" markColor={color.ok} label={label} path={path} />
      <Body>
        {result.ok ? (
          <>
            {shown.map((text, i) => (
              <CodeRow key={i} no={first + i} numW={numW} sign="+" signColor={color.ok} text={text} width={width} bg={color.addBg} />
            ))}
            <More count={lines.length - shown.length} />
          </>
        ) : (
          <Failure result={result} />
        )}
      </Body>
    </Box>
  )
}

function unifiedRow(row: DiffRow, numW: number, width: number, key: number) {
  if (row.kind === "ctx") return <CodeRow key={key} no={row.newNo} numW={numW} sign=" " text={row.text} width={width} textColor={color.dim} />
  if (row.kind === "del") return <CodeRow key={key} no={row.oldNo} numW={numW} sign="−" signColor={color.err} text={row.text} width={width} bg={color.delBg} />
  return <CodeRow key={key} no={row.newNo} numW={numW} sign="+" signColor={color.ok} text={row.text} width={width} bg={color.addBg} />
}

function splitCell(row: DiffRow | null, numW: number, width: number) {
  if (!row) return <Text>{" ".repeat(width)}</Text>
  if (row.kind === "ctx") return <CodeRow no={row.oldNo} numW={numW} sign=" " text={row.text} width={width} textColor={color.dim} />
  if (row.kind === "del") return <CodeRow no={row.oldNo} numW={numW} sign="−" signColor={color.err} text={row.text} width={width} bg={color.delBg} />
  return <CodeRow no={row.newNo} numW={numW} sign="+" signColor={color.ok} text={row.text} width={width} bg={color.addBg} />
}

export function DiffBody({ rows, width, split }: { rows: DiffRow[]; width: number; split: boolean }) {
  const numW = numberWidth(rows)
  if (!split) {
    const shown = rows.slice(0, DIFF_ROWS)
    return (
      <>
        {shown.map((row, i) => unifiedRow(row, numW, width, i))}
        <More count={rows.length - shown.length} />
      </>
    )
  }
  const paired = pairRows(rows)
  const shown = paired.slice(0, DIFF_ROWS)
  const half = Math.floor((width - 1) / 2)
  return (
    <>
      {shown.map((pair, i) => (
        <Box key={i}>
          <Box width={half}>{splitCell(pair.left, numW, half)}</Box>
          <Text> </Text>
          <Box width={half}>{splitCell(pair.right, numW, half)}</Box>
        </Box>
      ))}
      <More count={paired.length - shown.length} />
    </>
  )
}

// One side of a diff row as the screen rows it needs, each `width` cells: an approval shows every character.
function approvalCell(row: DiffRow | null, no: number | null, numW: number, width: number): ReactNode[] {
  if (!row) return []
  const sign = row.kind === "add" ? "+" : row.kind === "del" ? "−" : " "
  const bg = row.kind === "add" ? color.addBg : row.kind === "del" ? color.delBg : undefined
  const signColor = row.kind === "add" ? color.ok : row.kind === "del" ? color.err : undefined
  const gutter = ` ${no === null ? "" : String(no)}`.padStart(numW + 1).padEnd(numW + 2)
  const room = Math.max(1, width - gutter.length - 2)
  return wrapRows(row.text, room).map((text, i) => (
    <Text key={i} backgroundColor={bg}>
      <Text color={color.faint}>{i ? " ".repeat(gutter.length) : gutter}</Text>
      <Text color={signColor}>{i ? "  " : `${sign} `}</Text>
      <Text color={row.kind === "ctx" ? color.dim : undefined}>{text + " ".repeat(Math.max(0, room - stringWidth(text)))}</Text>
    </Text>
  ))
}

export function approvalDiffRows(rows: DiffRow[], width: number, split: boolean): ReactNode[] {
  const numW = numberWidth(rows)
  if (!split) return rows.flatMap((row) => approvalCell(row, row.kind === "del" ? row.oldNo : row.newNo, numW, width))
  const half = Math.floor((width - 1) / 2)
  const blank = <Text>{" ".repeat(half)}</Text>
  return pairRows(rows).flatMap(({ left, right }) => {
    const before = approvalCell(left, left?.oldNo ?? null, numW, half)
    const after = approvalCell(right, (right?.kind === "add" ? right.newNo : right?.oldNo) ?? null, numW, half)
    return Array.from({ length: Math.max(before.length, after.length) }, (_, i) => (
      <Box key={i}>
        <Box width={half}>{before[i] ?? blank}</Box>
        <Text> </Text>
        <Box width={half}>{after[i] ?? blank}</Box>
      </Box>
    ))
  })
}

function EditCard({ item, width, columns, label }: { item: ToolItem; width: number; columns: number; label: string }) {
  const { result } = item
  const path = result.path ?? inputText(item.tool, "path")
  const rows = result.ok ? diffLines(inputText(item.tool, "old_text"), inputText(item.tool, "new_text"), result.first_line ?? 1) : []
  return (
    <Box flexDirection="column" marginTop={1}>
      <Header mark="←" label={label} path={path} />
      <Body>
        {result.ok ? <DiffBody rows={rows} width={width} split={columns >= SPLIT_MIN_COLUMNS} /> : <Failure result={result} />}
      </Body>
    </Box>
  )
}

function ShellCard({ item }: { item: ToolItem }) {
  const { result } = item
  const code = result.exit_code
  const exited = code !== null && code !== 0
  const { russian } = useContext(ViewContext)
  return (
    <Box flexDirection="column" marginTop={1}>
      <Text wrap="truncate-end">
        <Text color={color.dim}>$ </Text>
        <Text>{commandLine(item.tool)}</Text>
        {item.tool.input?.background === true ? <Text color={color.dim}> ({jobsCopy(russian === true).background})</Text> : null}
      </Text>
      <Body>
        {result.output.trim() ? <Output text={result.output} /> : <Text color={color.faint}>(no output)</Text>}
        {exited ? <Text color={color.err}>Command exited with code {code}</Text> : null}
        {!exited && !result.ok ? <Text color={color.err} wrap="truncate-end">✗ {result.summary}</Text> : null}
      </Body>
    </Box>
  )
}

export function diffLineColor(line: string): string | undefined {
  if (/^(diff --git|index |--- |\+\+\+ |@@)/.test(line)) return color.dim
  if (line.startsWith("+")) return color.ok
  if (line.startsWith("-")) return color.err
  return undefined
}

function GitCard({ item, label }: { item: ToolItem; label: string }) {
  const { result } = item
  const { shown, more } = clipLines(outputLines(result.output), OUTPUT_LINES)
  const { target } = item.tool
  return (
    <Box flexDirection="column" marginTop={1}>
      <Text wrap="truncate-end">
        <Text color={color.dim}>$ </Text>
        <Text>{label}{target ? ` ${target}` : ""}</Text>
      </Text>
      <Body>
        {!result.ok ? <Text color={color.err} wrap="truncate-end">✗ {result.summary}</Text> : null}
        {result.ok && shown.length === 0 ? <Text color={color.faint}>(no changes)</Text> : null}
        {shown.map((line, i) => (
          <Text key={i} color={diffLineColor(line)} wrap="truncate-end">{line || " "}</Text>
        ))}
        {more > 0 ? <Text color={color.faint}>… {more} more lines</Text> : null}
      </Body>
    </Box>
  )
}

// A web call's own line says what it found; every other call says what it touched.
function LineCard({ item, label }: { item: ToolItem; label: string }) {
  const { result } = item
  const dot = result.ok ? (planStepColor[item.planStep] ?? color.dim) : color.err
  const isWeb = item.tool.kind === "web"
  const detail = isWeb ? result.summary : item.tool.target
  return (
    <Box flexDirection="column">
      <Text wrap="truncate-end">
        <Text color={dot}>● </Text>
        <Text bold>{label}</Text>
        {detail ? <Text color={result.ok ? color.dim : color.err}>  {detail}</Text> : null}
      </Text>
      {!result.ok && !isWeb ? (
        <Body>
          <Failure result={result} />
        </Body>
      ) : null}
      {result.ok && item.tool.kind === "handoff" && result.output.trim() ? (
        <Body>
          <Output text={result.output} />
        </Body>
      ) : null}
    </Box>
  )
}

// A command typed after "!": its output hangs under the person's line from a "⎿", as in Claude Code.
function TypedShell({ children }: { children: ReactNode }) {
  return (
    <Box paddingLeft={2}>
      <Box flexShrink={0}><Text color={color.shell}>⎿  </Text></Box>
      <Box flexDirection="column" flexGrow={1}>{children}</Box>
    </Box>
  )
}

export function TypedShellOutput({ result }: { result: ActionResult }) {
  const code = result.exit_code
  const exited = code !== null && code !== 0
  const { shown, more } = clipLines(outputLines(result.output), OUTPUT_LINES)
  return (
    <TypedShell>
      {shown.map((line, i) => <Text key={i} wrap="truncate-end">{line || " "}</Text>)}
      {more > 0 ? <Text color={color.faint}>… {more} more lines</Text> : null}
      {shown.length === 0 && result.ok ? <Text color={color.faint}>(no output)</Text> : null}
      {exited ? <Text color={color.err}>exit {code}</Text> : null}
      {!exited && !result.ok ? <Text color={color.err} wrap="truncate-end">✗ {result.summary}</Text> : null}
    </TypedShell>
  )
}

export function TypedShellRunning({ output, spinner }: { output: string; spinner: string }) {
  const lines = outputLines(output)
  const shown = lines.slice(-OUTPUT_LINES)
  return (
    <TypedShell>
      {lines.length > shown.length ? <Text color={color.faint}>… {lines.length - shown.length} earlier lines</Text> : null}
      {shown.map((line, i) => <Text key={i} wrap="truncate-end">{line || " "}</Text>)}
      <Text color={color.shell}>{spinner}</Text>
    </TypedShell>
  )
}

export function ToolCard({ item }: { item: ToolItem }) {
  const { columns } = useWindowSize()
  const { russian } = useContext(ViewContext)
  const width = Math.max(20, columns - INDENT - MARGIN)
  switch (item.tool.kind) {
    case "write":
      return <WriteCard item={item} width={width} label={toolName(item.tool, russian === true)} />
    case "edit":
      // An append has no old text: it only adds lines.
      return item.tool.input?.old_text === undefined
        ? <AppendCard item={item} width={width} label={toolName(item.tool, russian === true)} />
        : <EditCard item={item} width={width} columns={columns} label={toolName(item.tool, russian === true)} />
    case "terminal":
      return <ShellCard item={item} />
    case "git":
      return <GitCard item={item} label={toolName(item.tool, russian === true)} />
    default:
      return <LineCard item={item} label={toolLabel(item.tool, russian === true)} />
  }
}
