import { useEffect, useRef, useState } from "preact/hooks"

import { diffLines, numberWidth, toLines, type DiffRow } from "../../../tui/ink/diff"
import { clipLines, formatSeconds, formatThought, lastLines, outputLines } from "../../../tui/ink/format"
import type { ToolView } from "../../../tui/ink/protocol"
import { exploreSummary, type ActionResult, type ExploredCall, type Item } from "../../../tui/ink/state"
import { inputText, toolLabel, toolName } from "../../../tui/ink/toolview"
import { post } from "./host"
import { Icon } from "./icons"
import { FileIcon } from "./file-icons"
import { Markdown } from "./markdown"
import { turnSlice, turnToText } from "./export"
import { classifyRun, worseOf, type Tone } from "./outcome"
import { jobFailed, jobLabel, jobsCopy } from "./jobs"
import { gistOf, jobOutcome } from "./jobText"
import { useRussian } from "./lang"

type ToolItem = Extract<Item, { kind: "tool" }>

export const OUTPUT_LINES = 15
const WRITE_LINES = 12
const DIFF_ROWS = 30
// How long a finished thought stays open before it folds itself away.
const FOLD_AFTER_MS = 1400

const text = (value: unknown): string => (typeof value === "string" ? value : "")

// The kinds of call whose target is a file.
export const FILE_KINDS = new Set(["read", "write", "edit", "delete"])

// The file name carries the meaning, so it leads and its folder recedes.
function FilePath({ path, open }: { path: string; open?: number | null }) {
  const normalized = path.replaceAll("\\", "/")
  const cut = normalized.lastIndexOf("/")
  const name = normalized.slice(cut + 1)
  const dir = cut >= 0 ? normalized.slice(0, cut + 1) : ""
  const body = (
    <>
      <FileIcon path={path} /><span class="file-name">{name}</span>
      {dir ? <span class="file-dir">{dir}</span> : null}
    </>
  )
  if (open === undefined) return <span class="file">{body}</span>
  return (
    <button class="file" title={`Open ${path}`} onClick={(event) => { event.preventDefault(); post({ type: "openFile", path, line: open }) }}>
      {body}
    </button>
  )
}

function Subject({ tool, detail }: { tool: ToolView; detail: string }) {
  const path = inputText(tool, "path")
  if (FILE_KINDS.has(tool.kind) && path) return <FilePath path={path} open={null} />
  const paths = tool.input?.paths
  if (Array.isArray(paths) && paths.length > 0) {
    const names = paths.map(String)
    return <span class="file"><FileIcon path={names[0]} /><span class="file-name">{names[0]}</span><span class="file-dir">{names.length > 1 ? ` and ${names.length - 1} more` : ""}</span></span>
  }
  if (tool.kind === "search") return <span class="query"><FileIcon kind={tool.kind} />{detail}</span>
  return <span class="file"><FileIcon kind={tool.kind} path={detail} /><span class="file-name">{detail}</span></span>
}

export const commandLine = (tool: ToolView): string => inputText(tool, "command")

function Node({ kind }: { kind: "ok" | "warn" | "bad" | "idle" | "run" }) {
  return (
    <span class={`node ${kind}`}>
      {kind === "ok" || kind === "warn" ? <Icon name="check" size={12} /> : kind === "bad" ? <Icon name="cross" size={12} /> : null}
    </span>
  )
}

export function Output({ text: value }: { text: string }) {
  const { shown, more } = clipLines(outputLines(value), OUTPUT_LINES)
  if (shown.length === 0) return null
  return (
    <pre class="output">
      {shown.join("\n")}
      {more > 0 ? `\n… ${more} more lines` : ""}
    </pre>
  )
}

export function Failure({ result }: { result: ActionResult }) {
  const detail = result.output.trim()
  return (
    <>
      <div class="failure">{result.summary}</div>
      {detail && !result.summary.includes(detail) ? <Output text={result.output} /> : null}
    </>
  )
}

export interface CodeLine {
  no: number | null
  sign: string
  text: string
  kind: "ctx" | "add" | "del" | "plain"
}

// `onMore` draws the rest: a card of the feed only says how much it leaves out, a question must be readable whole.
export function CodeBlock({ lines, more, onMore }: { lines: CodeLine[]; more: number; onMore?: () => void }) {
  const width = String(lines.reduce((widest, line) => Math.max(widest, line.no ?? 0), 1)).length
  return (
    <div class="code" style={{ "--nw": `${width}ch` }}>
      {lines.map((line, i) => (
        <div key={i} class={`code-row ${line.kind}`}>
          <span class="gutter">{line.no ?? ""}</span>
          <span class="sign">{line.sign}</span>
          <span class="code-text">{line.text || " "}</span>
        </div>
      ))}
      {more > 0 && !onMore ? <div class="code-more">… {more} more lines</div> : null}
      {more > 0 && onMore ? <button class="code-more" onClick={onMore}>Show {more} more lines</button> : null}
    </div>
  )
}

export function fileLines(content: string, first: number, sign: string, kind: CodeLine["kind"]): { lines: CodeLine[]; more: number } {
  const all = toLines(content)
  const shown = all.slice(0, WRITE_LINES)
  return { lines: shown.map((line, i) => ({ no: first + i, sign, text: line, kind })), more: all.length - shown.length }
}

export function diffRows(rows: DiffRow[], limit = DIFF_ROWS): { lines: CodeLine[]; more: number } {
  const shown = rows.slice(0, limit)
  const lines = shown.map((row): CodeLine =>
    row.kind === "ctx" ? { no: row.newNo, sign: " ", text: row.text, kind: "ctx" }
    : row.kind === "del" ? { no: row.oldNo, sign: "−", text: row.text, kind: "del" }
    : { no: row.newNo, sign: "+", text: row.text, kind: "add" })
  return { lines, more: rows.length - shown.length }
}

function Head({ result, verb, path, children }: { result: ActionResult; verb: string; path: string; children?: preact.ComponentChildren }) {
  return (
    <summary>
      <Node kind={result.ok ? "ok" : "bad"} />
      <span class="verb">{verb}</span>
      <span class="grow"><FilePath path={path} open={result.ok ? result.first_line : undefined} /></span>
      {children}
    </summary>
  )
}

function WriteCard({ item, sign, kind }: { item: ToolItem; sign: string; kind: CodeLine["kind"] }) {
  const russian = useRussian()
  const { result, tool } = item
  const path = result.path ?? inputText(tool, "path")
  // An edit with no old text appends its new text.
  const content = inputText(tool, tool.kind === "edit" ? "new_text" : "content")
  const { lines, more } = fileLines(content, result.first_line ?? 1, sign, kind)
  return (
    <details class="work" open>
      <Head result={result} verb={toolName(tool, russian)} path={path}>
        {result.ok ? <span class="count">{toLines(content).length} lines</span> : null}
      </Head>
      {result.ok ? <CodeBlock lines={lines} more={more} /> : <Failure result={result} />}
    </details>
  )
}

function EditCard({ item }: { item: ToolItem }) {
  const russian = useRussian()
  const { result, tool } = item
  const path = result.path ?? inputText(tool, "path")
  const rows = result.ok ? diffLines(inputText(tool, "old_text"), inputText(tool, "new_text"), result.first_line ?? 1) : []
  const added = rows.filter((row) => row.kind === "add").length
  const removed = rows.filter((row) => row.kind === "del").length
  const { lines, more } = diffRows(rows)
  return (
    <details class="work" open>
      <Head result={result} verb={toolName(tool, russian)} path={path}>
        {result.ok ? <span class="count"><span class="plus">+{added}</span> <span class="minus">−{removed}</span></span> : null}
      </Head>
      {result.ok ? <CodeBlock lines={lines} more={more} /> : <Failure result={result} />}
    </details>
  )
}

type RingPhase = "idle" | "run" | "finish" | "done"

// A command that ends within this time needs no ceremony; a longer one gets a light around it.
const LONG_RUN_MS = 2000
// The finishing animation takes a second, then the ring stays a moment and fades.
const FINISH_MS = 1000
const HOLD_MS = 700
const LIVE_LINES = 6

export function tailLines(value: string, count: number): { shown: string[]; earlier: number } {
  const lines = outputLines(value)
  return { shown: lines.slice(-count), earlier: Math.max(0, lines.length - count) }
}

interface ShellProps {
  command: string
  result: ActionResult | null
  // When the command started; 0 means it is not being watched live, so no ring.
  startedAt: number
  live: string
}

// One component for the running and the finished command, so the ring that was
// circling keeps its element and hands over to the finishing animation.
export function ShellCard({ command, result, startedAt, live }: ShellProps) {
  const [phase, setPhase] = useState<RingPhase>("idle")
  const worst = useRef<Tone>("ok")
  const finished = result !== null
  // What the live output has shown so far. The tail is short, so an error that has scrolled
  // out of it must not turn the light green again: the worst tone seen is kept.
  worst.current = worseOf(worst.current, classifyRun({ ok: true, exit_code: 0, output: live }))
  const tone = result ? worseOf(worst.current, classifyRun(result)) : worst.current

  useEffect(() => {
    if (finished || startedAt === 0) return
    const timer = setTimeout(() => setPhase("run"), Math.max(0, LONG_RUN_MS - (Date.now() - startedAt)))
    return () => clearTimeout(timer)
  }, [finished])

  useEffect(() => {
    if (!finished || phase !== "run") return
    setPhase("finish")
    const timer = setTimeout(() => setPhase("done"), FINISH_MS + HOLD_MS)
    return () => clearTimeout(timer)
  }, [finished])

  const { shown, earlier } = tailLines(result ? result.output : live, result ? OUTPUT_LINES : LIVE_LINES)
  const code = result?.exit_code ?? null
  return (
    <div class="work">
      <Node kind={!result ? "run" : tone} />
      <div class={`term tone-${tone} ${phase === "idle" ? "" : `ring-${phase}`}`}>
        <div class="term-head">
          <span class="prompt">{document.getElementById("root")?.dataset.layout === "workspace" ? <FileIcon kind="terminal" /> : "$"}</span>
          <span class="term-cmd">{command}</span>
          {code !== null ? <span class={`exit ${tone}`}>exit {code}</span> : null}
        </div>
        {shown.length > 0 ? (
          <pre class="term-out">
            {earlier > 0 ? `… ${earlier} earlier lines\n` : ""}
            {shown.join("\n")}
          </pre>
        ) : null}
        {result && shown.length === 0 && result.ok ? <div class="term-empty">No output</div> : null}
        {result && !result.ok && code === null ? <div class="failure">{result.summary}</div> : null}
      </div>
    </div>
  )
}

// The editor page tells how a background command went in words and keeps its output one click away.
function JobOutcome({ item, failed, shown, earlier }: { item: Extract<Item, { kind: "job" }>; failed: boolean; shown: string[]; earlier: number }) {
  const copy = jobsCopy(item.russian)
  const gist = gistOf(item.output)
  return (
    <details class={`outcome ${failed ? "bad" : "ok"}`}>
      <summary class="outcome-line">
        <span class="outcome-mark"><Icon name={failed ? "cross" : "check"} size={13} /></span>
        <span class="outcome-title" title={item.command.join(" ")}>{jobLabel(item)}</span>
        <span class="outcome-state">{jobOutcome(item.status, item.exitCode, item.russian)} · {formatSeconds(item.seconds)}</span>
        {shown.length > 0 ? <span class="act-chev"><Icon name="chevron" size={11} /></span> : null}
        {gist ? <span class="outcome-gist">{gist}</span> : null}
      </summary>
      {shown.length > 0 ? <pre class="outcome-out">{earlier > 0 ? `${copy.earlier(earlier)}\n` : ""}{shown.join("\n")}</pre> : null}
    </details>
  )
}

// A background job that ended. The running ones live in the strip above the composer.
function JobCard({ item }: { item: Extract<Item, { kind: "job" }> }) {
  const copy = jobsCopy(item.russian)
  const failed = jobFailed(item.status, item.exitCode)
  const { shown, earlier } = tailLines(item.output, OUTPUT_LINES)
  if (document.getElementById("root")?.dataset.layout === "workspace") return <JobOutcome item={item} failed={failed} shown={shown} earlier={earlier} />
  return (
    <div class="work">
      <Node kind={failed ? "bad" : "ok"} />
      <div class={`term tone-${failed ? "bad" : "ok"}`}>
        <div class="term-head">
          <span class="prompt">{document.getElementById("root")?.dataset.layout === "workspace" ? <FileIcon kind="terminal" /> : "$"}</span>
          <span class="term-cmd" title={item.command.join(" ")}>{jobLabel(item)}</span>
          <span class="exit">{copy.background}</span>
          <span class={`exit ${failed ? "bad" : ""}`}>{copy.ended(item.status, item.exitCode)} · {formatSeconds(item.seconds)}</span>
        </div>
        {shown.length > 0 ? (
          <pre class="term-out">
            {earlier > 0 ? `${copy.earlier(earlier)}\n` : ""}
            {shown.join("\n")}
          </pre>
        ) : null}
      </div>
    </div>
  )
}

export function diffLineKind(line: string): string {
  if (/^(diff --git|index |--- |\+\+\+ |@@)/.test(line)) return "meta"
  if (line.startsWith("+")) return "add"
  if (line.startsWith("-")) return "del"
  return ""
}

function GitCard({ item }: { item: ToolItem }) {
  const russian = useRussian()
  const { result } = item
  const { shown, more } = clipLines(outputLines(result.output), OUTPUT_LINES * 2)
  const { target } = item.tool
  return (
    <details class="work" open={shown.length > 0}>
      <summary>
        <Node kind={result.ok ? "ok" : "bad"} />
        <span class="prompt">{document.getElementById("root")?.dataset.layout === "workspace" ? <FileIcon kind="terminal" /> : "$"}</span>
        <span class="target cmd">{toolName(item.tool, russian)}{target ? ` ${target}` : ""}</span>
      </summary>
      {!result.ok ? <Failure result={result} /> : null}
      {result.ok && shown.length === 0 ? <div class="summary">No changes</div> : null}
      {shown.length > 0 ? (
        <div class="code">
          {shown.map((line, i) => <div key={i} class={`code-row ${diffLineKind(line)}`}><span class="code-text">{line || " "}</span></div>)}
          {more > 0 ? <div class="code-more">… {more} more lines</div> : null}
        </div>
      ) : null}
    </details>
  )
}

// A web call's own line says what it found; every other call says what it touched.
function LineCard({ item }: { item: ToolItem }) {
  const russian = useRussian()
  const { result, tool } = item
  const isWeb = tool.kind === "web"
  const detail = isWeb ? result.summary : tool.target
  const body = !result.ok ? <Failure result={result} /> : tool.kind === "handoff" ? <Output text={result.output} /> : null
  return (
    <details class="work" open={!result.ok}>
      <summary>
        <Node kind={result.ok ? "ok" : "bad"} />
        <span class="verb">{toolLabel(tool, russian)}</span>
        <span class="grow"><Subject tool={tool} detail={detail} /></span>
        {result.ok && !isWeb && result.summary ? <span class="count">{result.summary}</span> : null}
      </summary>
      {body}
    </details>
  )
}

function Tool({ item }: { item: ToolItem }) {
  switch (item.tool.kind) {
    case "write":
      return <WriteCard item={item} sign="" kind="plain" />
    case "edit":
      return item.tool.input?.old_text === undefined ? <WriteCard item={item} sign="+" kind="add" /> : <EditCard item={item} />
    case "terminal":
      return <ShellCard command={commandLine(item.tool)} result={item.result} startedAt={0} live="" />
    case "git":
      return <GitCard item={item} />
    default:
      return <LineCard item={item} />
  }
}

// Thoughts that already folded once stay folded when the panel is redrawn.
const folded = new Set<string>()

function Thought({ item, uid, settled }: { item: Extract<Item, { kind: "thought" }>; uid: string; settled: boolean }) {
  const hasText = item.text.trim().length > 0
  // A thought redrawn from history has nothing to fold: it starts closed.
  const [open, setOpen] = useState(hasText && !settled && !folded.has(uid))
  const touched = useRef(false)

  useEffect(() => {
    if (!open) return
    const timer = setTimeout(() => {
      if (touched.current) return
      folded.add(uid)
      setOpen(false)
    }, FOLD_AFTER_MS)
    return () => clearTimeout(timer)
  }, [])

  const label = formatThought(item.seconds).replace(":", " for")
  if (!hasText) {
    return (
      <div class="work quiet">
        <Node kind="idle" />
        {label}
      </div>
    )
  }
  return (
    <div class={`work quiet fold ${open ? "open" : ""}`}>
      <button class="fold-head" onClick={() => { touched.current = true; setOpen(!open) }}>
        <Node kind="idle" />
        <span>{label}</span>
        <span class="fold-chevron"><Icon name="chevron" size={14} /></span>
      </button>
      <div class="fold-body">
        <div class="fold-inner">
          <div class="thought-text">{item.text}</div>
        </div>
      </div>
    </div>
  )
}

// The thought as it is written: the newest lines stay in view, and the header counts the seconds.
export function Thinking({ reasoning, since }: { reasoning: string; since: number | null }) {
  const [now, setNow] = useState(Date.now())
  const body = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 250)
    return () => clearInterval(timer)
  }, [])
  useEffect(() => {
    const element = body.current
    if (!element) return
    element.scrollTo({ top: element.scrollHeight })
    // The fade at the top only makes sense once older lines have scrolled out of view.
    element.classList.toggle("overflowing", element.scrollHeight > element.clientHeight)
  }, [reasoning])
  return (
    <div class="work live thinking">
      <span class="node run" />
      <div class="thinking-head">
        <span class="shimmer">Thinking</span>
        {since ? <span class="thinking-time">{formatSeconds((now - since) / 1000)}</span> : null}
      </div>
      {reasoning ? <div class="thinking-body" ref={body}>{lastLines(reasoning, 40)}</div> : null}
    </div>
  )
}

export function Working({ label, target, kind = "list", hint = "" }: { label: string; target: string; kind?: string; hint?: string }) {
  return (
    <div class="work live">
      <span class="node run" />
      <span class="verb">{label}</span>
      {target ? <span class="file"><FileIcon kind={kind} path={target} /><span class="file-name">{target}</span></span> : null}
      {hint ? <span class="live-hint">{hint}</span> : null}
    </div>
  )
}

function ExploredName({ call }: { call: ExploredCall }) {
  const russian = useRussian()
  const { tool } = call
  return (
    <>
      <span class="verb">{toolLabel(tool, russian)}</span>
      {FILE_KINDS.has(tool.kind) && tool.target ? <FilePath path={tool.target} /> : <span class="file"><FileIcon kind={tool.kind} path={tool.target} /><span class="file-name">{tool.target}</span></span>}
    </>
  )
}

function Explored({ item }: { item: Extract<Item, { kind: "explored" }> }) {
  const calls = item.calls ?? []
  if (calls.length === 0) {
    return (
      <div class="work quiet">
        <Node kind="idle" />
        Explored {exploreSummary(item.counts)}
      </div>
    )
  }
  return (
    <details class="work quiet">
      <summary>
        <Node kind="idle" />
        <span>Explored {exploreSummary(item.counts)}</span>
        <span class="fold-chevron"><Icon name="chevron" size={14} /></span>
      </summary>
      <ul class="names">{calls.map((call, i) => <li key={i}><ExploredName call={call} /></li>)}</ul>
    </details>
  )
}

// How fast letters appear, and the ceiling so a long line does not take forever.
const TYPE_MS_PER_CHAR = 12
const TYPE_MAX_MS = 500

// The model's one-line comment, typed out before the action it describes settles in
// (the action's own card gets a short matching entrance delay in CSS). A line redrawn
// from history appears whole: only fresh narration is worth watching type itself out.
function Say({ text: full, settled }: { text: string; settled: boolean }) {
  const [shown, setShown] = useState(settled ? full : "")
  useEffect(() => {
    if (settled) return
    const step = Math.max(1, Math.round(full.length / (TYPE_MAX_MS / TYPE_MS_PER_CHAR)))
    const timer = setInterval(() => {
      setShown((current) => {
        const next = full.slice(0, current.length + step)
        if (next.length >= full.length) clearInterval(timer)
        return next
      })
    }, TYPE_MS_PER_CHAR)
    return () => clearInterval(timer)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  return (
    <div class="work quiet say">
      <Node kind="idle" />
      {shown}
    </div>
  )
}

// How long the button shows a checkmark after a successful copy.
const COPIED_HOLD_MS = 1200

export async function copy(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    // Some webview states (no focus) reject the async API; the legacy path still works there.
    const field = document.createElement("textarea")
    field.value = text
    field.style.position = "fixed"
    field.style.opacity = "0"
    document.body.appendChild(field)
    field.select()
    const ok = document.execCommand("copy")
    field.remove()
    return ok
  }
}

// Bottom-right of the answer: a quiet icon that opens a two-line choice between the
// answer alone and everything the agent did to produce it.
function CopyMenu({ answerText, turnText }: { answerText: string; turnText: () => string }) {
  const [open, setOpen] = useState(false)
  const [copied, setCopied] = useState(false)
  const root = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const onOutside = (event: MouseEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false)
    }
    document.addEventListener("mousedown", onOutside)
    return () => document.removeEventListener("mousedown", onOutside)
  }, [open])

  async function pick(text: string): Promise<void> {
    setOpen(false)
    if (await copy(text)) {
      setCopied(true)
      setTimeout(() => setCopied(false), COPIED_HOLD_MS)
    }
  }

  return (
    <div class="copy-menu" ref={root}>
      <button class="icon" title="Copy" onClick={() => setOpen(!open)}>
        <Icon name={copied ? "check" : "copy"} />
      </button>
      {open ? (
        <div class="copy-options">
          <button onClick={() => pick(answerText)}>Copy answer</button>
          <button onClick={() => pick(turnText())}>Copy full turn</button>
        </div>
      ) : null}
    </div>
  )
}

// The core streams the words that introduce a response's calls the same way it streams the answer,
// so the feed holds them as an answer item. Calls after them in the same turn mean they were the
// model's running commentary, which reads as a quiet line, not as a reply to copy.
export function isInterim(items: readonly Item[], id: number): boolean {
  const start = items.findIndex((item) => item.id === id)
  for (const item of items.slice(start + 1)) {
    if (item.kind === "tool" || item.kind === "explored" || item.kind === "job") return true
    if (item.kind === "step") return true
    if (item.kind === "thought" || item.kind === "note" || item.kind === "aside" || item.kind === "say" || item.kind === "remembered") continue
    return false
  }
  return false
}

function Answer({ item, items }: { item: Extract<Item, { kind: "answer" }>; items: Item[] }) {
  const russian = useRussian()
  return (
    <div class="answer-block">
      <Markdown text={item.text} />
      <div class="answer-actions">
        <CopyMenu answerText={item.text.trim()} turnText={() => turnToText(turnSlice(items, item.id), russian)} />
      </div>
    </div>
  )
}

// A call that never got a result (blocked, or the turn ended first).
function StepLine({ item }: { item: Extract<Item, { kind: "step" }> }) {
  const russian = useRussian()
  const { tool } = item
  return (
    <div class="work quiet">
      <Node kind="idle" />
      <span class="verb">{toolLabel(tool, russian)}</span>
      <span class="file"><FileIcon kind={tool.kind} path={tool.target} /><span class="file-name">{tool.target}</span></span>
    </div>
  )
}

// The core's own words about the person's page, with the way back beside them.
function Remembered({ item, undo }: { item: Extract<Item, { kind: "remembered" }>; undo: (lineId: string) => void }) {
  const russian = useRussian()
  return (
    <div class="note remembered">
      <Icon name="check" size={12} />
      {/* The word goes in the text's own box, so that it stays with the end of a wrapped line. */}
      <span>
        {item.message}
        {item.undo === "closed" ? null : <> <button class="undo" disabled={item.undo === "asked"} onClick={() => undo(item.lineId)}>{russian ? "отменить" : "undo"}</button></>}
      </span>
    </div>
  )
}

export function TranscriptItem({ item, uid, settled, items, undo }: { item: Item; uid: string; settled: boolean; items: Item[]; undo: (lineId: string) => void }) {
  switch (item.kind) {
    case "banner":
      return null
    case "user":
      return <div class="user">{item.text}</div>
    case "plan":
      return (
        <div class="plan">
          <div class="plan-head">{item.russian ? "Предложенный план" : "Proposed plan"}</div>
          <Markdown text={item.markdown} />
        </div>
      )
    case "step":
      return <StepLine item={item} />
    case "tool":
      // The later calls of one model response sit under the first as one group.
      return item.batchIndex > 0 ? <div class="in-batch"><Tool item={item} /></div> : <Tool item={item} />
    case "thought":
      return <Thought item={item} uid={uid} settled={settled} />
    case "explored":
      return <Explored item={item} />
    case "say":
      return <Say text={item.text} settled={settled} />
    case "answer":
      // The stream already showed these words as they came, so the line appears whole.
      return isInterim(items, item.id) ? <Say text={item.text.trim()} settled /> : <Answer item={item} items={items} />
    case "aside":
      return <div class="note aside">{item.text}<span class="aside-tag"> · summary</span></div>
    case "note":
      return <div class={`note ${item.tone}`}>{item.text}</div>
    case "remembered":
      return <Remembered item={item} undo={undo} />
    // A command the person typed after "!": the card a command of the model gets.
    case "shell":
      return <ShellCard command={item.command} result={item.result} startedAt={0} live="" />
    case "job":
      return <JobCard item={item} />
    case "job_notice":
      return <div class="note job-notice">{jobsCopy(item.russian).told}{"\n"}{item.text}</div>
  }
}
