// The items of a session as Claude Code prints them: the welcome block, the person's request on a grey band,
// ● calls with their ⎿ results, the answer, the closing line. Each is printed once into the scrollback, so each
// is drawn from its data alone; `detailed` is the ctrl+o transcript, where nothing is folded.
import stringWidth from "string-width"
import { Box, Text } from "ink"
import { createContext, useContext, type ReactNode } from "react"

import { diffLines, toLines } from "../../../diff.js"
import { clip, clipLines, formatSeconds, outputLines } from "../../../format.js"
import { isShell } from "../../../shell.js"
import { actionTarget, type ActionResult, type ExploreCounts, type Item, type State } from "../../../state.js"
import { ViewContext } from "../../context.js"
import { jobFailed, jobLabel, jobsCopy, jobTail } from "../../jobs.js"
import { DiffRows, diffSummary } from "./diff.js"
import { Mascot, welcomeSize } from "./mascot.js"
import { HEIST_STARS, heistLine, isHeistDay } from "./heist.js"
import { markdownRows, RowText, wrapSpans, type Row } from "./markdown.js"
import { cc } from "./palette.js"
import { ONE_WORD_DONE, doneLine, span } from "./verbs.js"

type ToolItem = Extract<Item, { kind: "tool" }>

// How wide the thing being drawn may be: the terminal's columns, or the pager's.
export const WidthContext = createContext(80)

// Lines of a command's output under its call before "… +N lines (ctrl+o to expand)".
const FOLDED_LINES = 5
const DETAILED_LINES = 40
const JOB_LINES = 3
const JOB_LINES_DETAILED = 12
// "  ⎿  ": the body of a result starts this many cells in.
const RESULT_INDENT = 5
// Claude Code's own rewording of what Kvist's actions are.
const TOOL_NAMES: Record<string, string> = {
  read_file: "Read",
  read_multiple_files: "Read",
  write_file: "Write",
  append_file: "Update",
  replace_in_file: "Update",
  delete_file: "Delete",
  list_dir: "List",
  list_tree: "List",
  find_files: "Search",
  search_code: "Search",
  git_status: "Bash",
  git_diff: "Bash",
  run_shell: "Bash",
  web_search: "Web Search",
  fetch_url: "Fetch",
  delegate_task: "Task",
  job_output: "Job output",
  job_stop: "Stop job",
}
const FILE_TARGETS = new Set(["read_file", "write_file", "append_file", "replace_in_file", "delete_file"])
const TERMINAL_ACTIONS = new Set(["final_answer", "report_to_user"])

export const str = (value: unknown): string => (typeof value === "string" ? value : "")

export function commandLine(args: Record<string, unknown>): string {
  const command = args.command
  return Array.isArray(command) ? command.map(String).join(" ") : str(command)
}

// `suffix` follows the closing parenthesis: a command that runs in the background says so there.
export function toolHeader(action: string, args: Record<string, unknown>, russian = false): { name: string; target: string; suffix: string } {
  const name = TOOL_NAMES[action] ?? action
  if (action === "run_shell") return { name, target: commandLine(args), suffix: args.background === true ? ` (${jobsCopy(russian).background})` : "" }
  if (action === "git_status") return { name, target: "git status", suffix: "" }
  if (action === "git_diff") return { name, target: `git diff ${actionTarget(args)}`.trim(), suffix: "" }
  return { name, target: actionTarget(args), suffix: "" }
}

// A path that opens the file when the terminal knows hyperlinks (OSC 8).
export function fileLink(path: string, workspace: string, label = path): string {
  if (!path) return label
  const absolute = path.startsWith("/") ? path : `${workspace.replace(/\/$/, "")}/${path}`
  return `\x1b]8;;file://${encodeURI(absolute)}\x1b\\${label}\x1b]8;;\x1b\\`
}

function plural(count: number, one: string, many: string): string {
  return `${count} ${count === 1 ? one : many}`
}

// Russian noun form for a count: 1 файл, 2 файла, 5 файлов.
function pluralRu(count: number, one: string, few: string, many: string): string {
  const tail = count % 100
  if (tail >= 11 && tail <= 14) return `${count} ${many}`
  const last = count % 10
  return `${count} ${last === 1 ? one : last >= 2 && last <= 4 ? few : many}`
}

// "Searched for 2 patterns, read 3 files": what a finished group of calls did, in the order Claude Code lists it.
// The folded calls that are not reads or shell commands, in the words of the summary line.
function otherParts(others: Readonly<Record<string, number>>): string[] {
  let rest = 0
  const parts: string[] = []
  for (const [action, count] of Object.entries(others)) {
    if (action.startsWith("skill:")) parts.push(`called ${action.slice("skill:".length)} ×${count}`)
    else if (action === "web_search") parts.push(`searched the web ${plural(count, "time", "times")}`)
    else if (action === "fetch_url") parts.push(`fetched ${plural(count, "page", "pages")}`)
    else rest += count
  }
  if (rest > 0) parts.push(`made ${plural(rest, "other call", "other calls")}`)
  return parts
}

export function exploreLine(counts: ExploreCounts, shells = 0, russian = false, others: Readonly<Record<string, number>> = {}): string {
  const parts = russian
    ? [
        counts.searches > 0 ? `искала ${pluralRu(counts.searches, "запрос", "запроса", "запросов")}` : "",
        counts.reads > 0 ? `прочитала ${pluralRu(counts.reads, "файл", "файла", "файлов")}` : "",
        counts.lists > 0 ? `просмотрела ${pluralRu(counts.lists, "каталог", "каталога", "каталогов")}` : "",
        counts.git > 0 ? `выполнила ${pluralRu(counts.git, "проверку", "проверки", "проверок")} git` : "",
        shells > 0 ? `выполнила ${pluralRu(shells, "команду", "команды", "команд")} shell` : "",
      ]
    : [
        counts.searches > 0 ? `searched for ${plural(counts.searches, "pattern", "patterns")}` : "",
        counts.reads > 0 ? `read ${plural(counts.reads, "file", "files")}` : "",
        counts.lists > 0 ? `listed ${plural(counts.lists, "directory", "directories")}` : "",
        counts.git > 0 ? `ran ${plural(counts.git, "git check", "git checks")}` : "",
        shells > 0 ? `ran ${plural(shells, "shell command", "shell commands")}` : "",
        ...otherParts(others),
      ]
  const text = parts.filter(Boolean).join(", ")
  return text.charAt(0).toUpperCase() + text.slice(1)
}

// The same group while its calls are still running: "Reading 1 file…".
export function exploreProgress(counts: ExploreCounts, shells = 0, russian = false): string {
  const parts = russian
    ? [
        counts.searches > 0 ? `ищу ${pluralRu(counts.searches, "запрос", "запроса", "запросов")}` : "",
        counts.reads > 0 ? `читаю ${pluralRu(counts.reads, "файл", "файла", "файлов")}` : "",
        counts.lists > 0 ? `просматриваю ${pluralRu(counts.lists, "каталог", "каталога", "каталогов")}` : "",
        counts.git > 0 ? `проверяю git (${counts.git})` : "",
        shells > 0 ? `выполняю ${pluralRu(shells, "команду", "команды", "команд")} shell` : "",
      ]
    : [
        counts.searches > 0 ? `searching for ${plural(counts.searches, "pattern", "patterns")}` : "",
        counts.reads > 0 ? `reading ${plural(counts.reads, "file", "files")}` : "",
        counts.lists > 0 ? `listing ${plural(counts.lists, "directory", "directories")}` : "",
        counts.git > 0 ? `checking git (${counts.git})` : "",
        shells > 0 ? `running ${plural(shells, "shell command", "shell commands")}` : "",
      ]
  const text = parts.filter(Boolean).join(", ")
  return `${text.charAt(0).toUpperCase() + text.slice(1)}…`
}

// Gray text whose numbers are bold, as in "Read 2 files, ran 1 shell command".
export function NumberedText({ text, tone = cc.dim, italic = false }: { text: string; tone?: string; italic?: boolean }) {
  return (
    <Text color={tone} italic={italic}>
      {text.split(/(\d+)/).map((part, i) => (/^\d+$/.test(part) ? <Text key={i} bold>{part}</Text> : part))}
    </Text>
  )
}

// --- the rows every item is made of --------------------------------------------------------------------

// A row of ⎿: the glyph, then a column of text that wraps inside its own width.
export function Result({ children }: { children: ReactNode }) {
  const width = useContext(WidthContext)
  return (
    <Box>
      <Box flexShrink={0}>
        <Text color={cc.dim}>{"  ⎿  "}</Text>
      </Box>
      <Box flexDirection="column" width={Math.max(10, width - RESULT_INDENT)}>{children}</Box>
    </Box>
  )
}

// The lines a result continues on, aligned under the first one (a diff, a command's output).
function Indented({ children }: { children: ReactNode }) {
  return <Box flexDirection="column" paddingLeft={RESULT_INDENT}>{children}</Box>
}

function Dot({ tone, blink = false }: { tone: string; blink?: boolean }) {
  return <Text color={tone}>{blink ? "● " : "● "}</Text>
}

export function Call({ tone, name, target, children, extra }: { tone: string; name: string; target: ReactNode; children?: ReactNode; extra?: ReactNode }) {
  const shown = target !== "" && target !== null && target !== undefined
  return (
    <Box flexDirection="column" marginTop={1}>
      <Text wrap="truncate-end">
        <Dot tone={tone} />
        <Text bold>{name}</Text>
        {shown ? <Text>({target})</Text> : null}
        {extra}
      </Text>
      {children}
    </Box>
  )
}

function OutputLines({ text, tone, limit }: { text: string; tone?: string; limit: number }) {
  const { shown, more } = clipLines(outputLines(text), limit)
  return (
    <>
      {shown.map((line, i) => (i === 0 ? <Text key={i} color={tone} wrap="truncate-end">{line || " "}</Text> : null))}
      {shown.length > 1 ? (
        <Indented>
          {shown.slice(1).map((line, i) => <Text key={i} color={tone} wrap="truncate-end">{line || " "}</Text>)}
        </Indented>
      ) : null}
      {more > 0 ? <Indented><Text color={cc.dim}>… +{plural(more, "line", "lines")} (ctrl+o to expand)</Text></Indented> : null}
    </>
  )
}

// --- tool results ---------------------------------------------------------------------------------------

function ShellResult({ result, limit, russian }: { result: ActionResult; limit: number; russian: boolean }) {
  const code = result.exit_code
  if ((code !== null && code !== 0) || !result.ok) {
    return (
      <Result>
        <Text color={cc.err} wrap="truncate-end">{code !== null && code !== 0 ? `Error: Exit code ${code}` : result.summary}</Text>
        {result.output.trim() ? <Indented><OutputLines text={result.output} tone={cc.dim} limit={limit} /></Indented> : null}
      </Result>
    )
  }
  return <Result>{result.output.trim() ? <OutputLines text={result.output} limit={limit} /> : <Text color={cc.dim}>{russian ? "(нет вывода)" : "(No content)"}</Text>}</Result>
}

function FileResult({ item, width, russian }: { item: ToolItem; width: number; russian: boolean }) {
  const { result, args } = item
  const path = result.path ?? str(args.path)
  const first = result.first_line ?? 1
  if (item.action === "replace_in_file") {
    const rows = diffLines(str(args.old_text), str(args.new_text), first)
    const added = rows.filter((row) => row.kind === "add").length
    const removed = rows.filter((row) => row.kind === "del").length
    return (
      <>
        <Result><NumberedText text={diffSummary(added, removed, russian)} /></Result>
        <Indented><DiffRows rows={rows} path={path} width={width - RESULT_INDENT} /></Indented>
      </>
    )
  }
  const content = str(args.content)
  const lines = toLines(content)
  const appended = item.action === "append_file"
  const rows = lines.map((text, index) => ({ kind: "add" as const, text, oldNo: null, newNo: first + index }))
  return (
    <>
      <Result>
        <NumberedText text={appended ? diffSummary(lines.length, 0, russian) : russian ? `Записано ${lines.length} строк в ${path}` : `Wrote ${plural(lines.length, "line", "lines")} to ${path}`} />
      </Result>
      <Indented><DiffRows rows={rows.slice(0, 12)} path={path} width={width - RESULT_INDENT} plain={!appended} /></Indented>
      {rows.length > 12 ? <Indented><Text color={cc.dim}>… +{rows.length - 12} {russian ? "строк" : "lines"}</Text></Indented> : null}
    </>
  )
}

function Plain({ result, tone }: { result: ActionResult; tone?: string }) {
  if (!result.summary && !result.output.trim()) return null
  return (
    <Result>
      <Text color={tone ?? cc.dim}>{result.summary || clip(result.output, 200)}</Text>
    </Result>
  )
}

function ToolBody({ item, detailed, width, denied, russian }: { item: ToolItem; detailed: boolean; width: number; denied: boolean; russian: boolean }) {
  const { result } = item
  if (denied) return <Result><Text color={cc.dim}>{russian ? "Отклонено" : "Denied"}</Text></Result>
  if (item.action === "run_shell") return <ShellResult result={result} limit={detailed ? DETAILED_LINES : FOLDED_LINES} russian={russian} />
  if (!result.ok) return <Result><Text color={cc.err} wrap="truncate-end">{result.summary}</Text></Result>
  switch (item.action) {
    case "write_file":
    case "append_file":
    case "replace_in_file":
      return <FileResult item={item} width={width} russian={russian} />
    case "git_diff":
      return (
        <Result>
          {result.output.trim() ? <OutputLines text={result.output} limit={detailed ? DETAILED_LINES : FOLDED_LINES} /> : <Text color={cc.dim}>(No changes)</Text>}
        </Result>
      )
    case "delegate_task":
      return <Result>{result.output.trim() ? <OutputLines text={result.output} tone={cc.dim} limit={detailed ? DETAILED_LINES : FOLDED_LINES} /> : <Text color={cc.dim}>{result.summary}</Text>}</Result>
    default:
      return <Plain result={result} />
  }
}

function Target({ action, target, workspace, detailed }: { action: string; target: string; workspace: string; detailed: boolean }) {
  if (!FILE_TARGETS.has(action) || !target) return <>{clip(target, 100)}</>
  const absolute = target.startsWith("/") ? target : `${workspace.replace(/\/$/, "")}/${target}`
  return <>{fileLink(target, workspace, detailed ? absolute : target)}</>
}

export function ToolView({ item, detailed = false }: { item: ToolItem; detailed?: boolean }) {
  const { workspace, russian, denied } = useContext(ViewContext)
  const width = useContext(WidthContext)
  const { name, target, suffix } = toolHeader(item.action, item.args, russian === true)
  const wasDenied = denied?.has(item.step) === true || /denied by (the )?user|declined by (the )?user|отклонен/i.test(item.result.summary)
  const failed = !item.result.ok || (item.action === "run_shell" && (item.result.exit_code ?? 0) !== 0)
  return (
    <Call tone={failed || wasDenied ? (wasDenied ? cc.dim : cc.err) : cc.ok} name={name} target={target ? <Target action={item.action} target={target} workspace={workspace} detailed={detailed} /> : ""} extra={suffix ? <Text color={cc.dim}>{suffix}</Text> : undefined}>
      <ToolBody item={item} detailed={detailed} width={width} denied={wasDenied} russian={russian === true} />
    </Call>
  )
}

// --- items ---------------------------------------------------------------------------------------------

// The person's words on a grey band: "❯ " then the text, continuation lines indented under it.
export function UserBlock({ text, tone = cc.userText, shell = false, trailing }: { text: string; tone?: string; shell?: boolean; trailing?: ReactNode }) {
  const width = useContext(WidthContext)
  const rows = text.split("\n").flatMap((line) => wrapSpans([{ text: line }], Math.max(10, width - 2 - 1)))
  return (
    <Box flexDirection="column" marginTop={1}>
      {rows.map((row, index) => {
        const line = row.map((piece) => piece.text).join("")
        // The band runs the whole width of the window, as Claude Code draws it.
        const fill = " ".repeat(Math.max(1, width - 2 - stringWidth(line)))
        return (
          <Text key={index} backgroundColor={cc.userBg}>
            <Text color={shell ? cc.shell : cc.dim}>{index === 0 ? (shell ? "! " : "❯ ") : "  "}</Text>
            <Text color={tone}>{line}</Text>
            <Text>{fill}</Text>
          </Text>
        )
      })}
      {trailing}
    </Box>
  )
}

// A line a fast model says about the work in the agent's voice: "● text · summary", the grey mark saying it is a
// summary of the work, not the agent's own words (as Space and Claude Code draw it).
export function Aside({ text }: { text: string }) {
  const width = useContext(WidthContext)
  const rows = wrapSpans([{ text: text.trim() }, { text: " · summary", color: cc.dim }], Math.max(10, width - 2))
  return (
    <Box flexDirection="column" marginTop={1}>
      {rows.map((row, index) => (
        <Box key={index}>
          <Box flexShrink={0}><Text color={cc.userText}>{index === 0 ? "● " : "  "}</Text></Box>
          <RowText row={row} />
        </Box>
      ))}
    </Box>
  )
}

export function Said({ text, tone = cc.userText }: { text: string; tone?: string }) {
  const width = useContext(WidthContext)
  const rows = markdownRows(text, Math.max(10, width - 2))
  return (
    <Box flexDirection="column" marginTop={1}>
      {rows.map((row: Row, index) => (
        <Box key={index}>
          <Box flexShrink={0}><Text color={tone}>{index === 0 ? "● " : "  "}</Text></Box>
          <RowText row={row} />
        </Box>
      ))}
    </Box>
  )
}

export function Banner() {
  const { info, effort, workspace } = useContext(ViewContext)
  const reasoning = effort && effort !== "false" ? ` with ${effort} effort` : ""
  const detail = [`${info.model}${reasoning}`.trim(), info.provider].filter(Boolean).join(" · ")
  const { columns, rows } = welcomeSize()
  return (
    <Box>
      <Box flexShrink={0} marginLeft={1} marginRight={2}>
        <Mascot />
      </Box>
      <Box flexDirection="column" width={Math.max(10, useContext(WidthContext) - columns - 3)}>
        {/* The text rows sit in the middle of a tall squirrel and at the top of the small one. */}
        <Box height={Math.max(0, Math.floor((rows - 3) / 2))} />
        <Text wrap="truncate-end">
          <Text bold>Kvist</Text>
          {info.kvistVersion ? <Text color={cc.dim}> v{info.kvistVersion}</Text> : null}
        </Text>
        <Text color={cc.dim} wrap="truncate-end">{detail}</Text>
        <Text color={cc.dim} wrap="truncate-end">{info.location ?? workspace}</Text>
        {isHeistDay() ? (
          <Text wrap="truncate-end">
            <Text color="#ffd23f">{HEIST_STARS}</Text>
            <Text color={cc.dim}> {heistLine()}</Text>
          </Text>
        ) : null}
      </Box>
    </Box>
  )
}

export function FoldLine({ fold }: { fold: Fold }) {
  const { russian } = useContext(ViewContext)
  return (
    <Box marginTop={1} paddingLeft={2}>
      <NumberedText text={exploreLine(fold.counts, fold.shells, russian === true, fold.others)} />
    </Box>
  )
}

function JobEnded({ item, detailed }: { item: Extract<Item, { kind: "job" }>; detailed: boolean }) {
  const copy = jobsCopy(item.russian)
  const failed = jobFailed(item.status, item.exitCode)
  const { shown, earlier } = jobTail(item.output, detailed ? JOB_LINES_DETAILED : JOB_LINES)
  const took = item.seconds >= 1 ? ` · ${formatSeconds(item.seconds)}` : ""
  return (
    <Call tone={failed ? cc.err : cc.ok} name="Bash" target={clip(item.command.join(" ") || item.purpose || jobLabel(item), 100)} extra={<Text color={cc.dim}> ({copy.background})</Text>}>
      <Result>
        <Text color={failed ? cc.err : cc.dim} wrap="truncate-end">{copy.ended(item.status, item.exitCode)}{took}</Text>
      </Result>
      <Indented>
        {earlier > 0 ? <Text color={cc.dim}>{copy.earlier(earlier)}</Text> : null}
        {shown.length === 0 ? <Text color={cc.dim}>{copy.noOutput}</Text> : null}
        {shown.map((line, i) => <Text key={i} color={cc.dim} wrap="truncate-end">{line || " "}</Text>)}
      </Indented>
    </Call>
  )
}

function Note({ item }: { item: Extract<Item, { kind: "note" }> }) {
  const tone = item.tone === "warn" ? cc.auto : item.tone === "error" ? cc.err : cc.dim
  return (
    <Result>
      <Text color={tone}>{item.tone === "debug" ? "› " : ""}{item.text}</Text>
    </Result>
  )
}

export const interruptedLine = (russian: boolean): string => (russian ? "∷ Прервано · Что мне сделать вместо этого?" : "∷ Interrupted · What should Kvist do instead?")

function Thought({ item, russian }: { item: Extract<Item, { kind: "thought" }>; russian: boolean }) {
  const width = useContext(WidthContext)
  const label = item.seconds > 0 ? (russian ? `Думала ${span(item.seconds, true)}` : `Thought for ${formatSeconds(item.seconds)}`) : russian ? "Думала" : "Thought"
  return (
    <Box flexDirection="column" marginTop={1}>
      <Text color={cc.dim} italic>✻ {label}</Text>
      {item.text ? <Box flexDirection="column" paddingLeft={2}>{markdownRows(item.text, Math.max(10, width - 2)).map((row, index) => <RowText key={index} row={row.map((piece) => ({ ...piece, italic: true, color: piece.color ?? cc.dim }))} />)}</Box> : null}
    </Box>
  )
}

// What one item prints. `detailed` is the transcript view: reasoning is shown and the calls are not folded.
export function ClaudeItemView({ item, showDebug = false, detailed = false }: { item: Item; showDebug?: boolean; detailed?: boolean }) {
  const { russian, denied } = useContext(ViewContext)
  switch (item.kind) {
    case "banner":
      return <Banner />
    case "user":
      return isShell(item.text) ? <UserBlock text={item.text.slice(1).trimStart()} shell /> : <UserBlock text={item.text} />
    case "plan":
      return <Said text={`**${item.russian ? "Предложенный план" : "Proposed plan"}**\n\n${item.markdown}`} />
    case "step": {
      // The answer itself follows; a "final_answer" call line would only repeat it.
      if (TERMINAL_ACTIONS.has(item.action)) return null
      const { name, target } = toolHeader(item.action, { path: item.target })
      const wasDenied = denied?.has(item.step) === true
      return (
        <Call tone={cc.dim} name={name} target={clip(target, 100)}>
          {wasDenied ? <Result><Text color={cc.dim}>{russian ? "Отклонено" : "Denied"}</Text></Result> : null}
        </Call>
      )
    }
    case "tool":
      return <ToolView item={item} detailed={detailed} />
    case "thought":
      return detailed ? <Thought item={item} russian={russian === true} /> : null
    case "explored":
      return detailed ? <ExploredCalls item={item} /> : <FoldLine fold={{ counts: item.counts, shells: 0 }} />
    case "say":
    case "answer":
      return <Said text={item.text} />
    case "aside":
      return <Aside text={item.text} />
    case "done":
      if (item.interrupted || item.paused) return <Box marginTop={1}><Text color={cc.dim} italic>{interruptedLine(false)}</Text></Box>
      return (
        <Box marginTop={1}>
          <Text color={cc.dim}>✻ {doneLine({ ...item, russian: false }, ONE_WORD_DONE)}</Text>
        </Box>
      )
    case "shell":
      return <ShellResult result={item.result} limit={detailed ? DETAILED_LINES : FOLDED_LINES} russian={russian === true} />
    case "job":
      return <JobEnded item={item} detailed={detailed} />
    case "job_notice": {
      const lines = item.text.split("\n").filter((line) => line.trim())
      return (
        <Result>
          <Text color={cc.dim} wrap="truncate-end">{jobsCopy(item.russian).told} {clip(lines[0] ?? "", 100)}{lines.length > 1 ? " …" : ""}</Text>
        </Result>
      )
    }
    case "note":
      if (item.tone === "debug" && !showDebug) return null
      return <Note item={item} />
  }
}

// The transcript view of a group of reads: each call on its own, with its result line.
function ExploredCalls({ item }: { item: Extract<Item, { kind: "explored" }> }) {
  const { workspace } = useContext(ViewContext)
  const calls = item.calls ?? []
  if (calls.length === 0) return <FoldLine fold={{ counts: item.counts, shells: 0 }} />
  return (
    <>
      {calls.map((call, index) => {
        const { name, target } = toolHeader(call.action, { path: call.target, pattern: call.target })
        return (
          <Call key={index} tone={cc.ok} name={name} target={target ? <Target action={call.action} target={target} workspace={workspace} detailed /> : ""}>
            {call.summary ? <Result><NumberedText text={call.summary} /></Result> : null}
          </Call>
        )
      })}
    </>
  )
}

// --- folding -------------------------------------------------------------------------------------------

export interface Fold {
  counts: ExploreCounts
  shells: number
  // Other folded calls by action: skills, web searches, fetched pages, the rest.
  others?: Readonly<Record<string, number>>
}

// Calls that stay a line of their own: a changed file shows its diff, a helper is work of its own.
const UNFOLDED_ACTIONS = new Set(["write_file", "append_file", "replace_in_file", "delete_file", "delegate_task"])

export type Entry = { key: number; item: Item } | { key: number; fold: Fold }

// A shell command that succeeded, or a run of reads: what the person needs to know is that they
// happened, and ctrl+o shows the detail. A failed command is never folded away.
function quiet(item: Item): boolean {
  if (item.kind === "explored") return true
  if (item.kind !== "tool" || UNFOLDED_ACTIONS.has(item.action) || TERMINAL_ACTIONS.has(item.action)) return false
  return item.result.ok && (item.action !== "run_shell" || (item.result.exit_code ?? 0) === 0)
}

// Items that add nothing between two folded ones: reasoning is not printed, a hidden debug note or a terminal
// step draws nothing. Left in place they would split one run into a line per call.
function inconsequential(item: Item, showDebug: boolean): boolean {
  if (item.kind === "thought") return true
  if (item.kind === "note") return item.tone === "debug" && !showDebug
  return item.kind === "step" && TERMINAL_ACTIONS.has(item.action)
}

function quietRunEnd(items: readonly Item[], start: number, showDebug: boolean): number {
  let end = start
  let scan = start
  while (scan < items.length) {
    const item = items[scan]!
    if (quiet(item)) end = ++scan
    else if (inconsequential(item, showDebug)) scan++
    else break
  }
  return end
}

// Consecutive quiet items become one dim line, "Read 2 files, ran 1 shell command".
export function collapse(items: readonly Item[], showDebug = false): Entry[] {
  const entries: Entry[] = []
  for (let start = 0; start < items.length; ) {
    const first = items[start]!
    if (!quiet(first)) {
      entries.push({ key: first.id, item: first })
      start++
      continue
    }
    const end = quietRunEnd(items, start, showDebug)
    const run = items.slice(start, end).filter(quiet)
    start = end
    const counts = { reads: 0, searches: 0, lists: 0, git: 0 }
    for (const item of run) {
      if (item.kind !== "explored") continue
      counts.reads += item.counts.reads
      counts.searches += item.counts.searches
      counts.lists += item.counts.lists
      counts.git += item.counts.git
    }
    const others: Record<string, number> = {}
    let shells = 0
    for (const item of run) {
      if (item.kind !== "tool") continue
      if (item.action === "run_shell") shells++
      else {
        // A skill counts under its own id: "called design ×2".
        const key = item.action === "skills" ? `skill:${str(item.args.skill) || str(item.args.op) || "skills"}` : item.action
        others[key] = (others[key] ?? 0) + 1
      }
    }
    entries.push({ key: run[0]!.id, fold: { counts, shells, others } })
  }
  return entries
}

export function isTerminalAction(action: string): boolean {
  return TERMINAL_ACTIONS.has(action)
}

export type { State }
