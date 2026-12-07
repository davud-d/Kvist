// The part of the screen that is still changing: the call that waits for its result or an approval, the answer as
// it streams, the messages queued behind the turn, and the spinner. Everything above it is already in the
// scrollback; this is redrawn in place, so it is kept short.
import { Box, Text } from "ink"
import { useContext, useEffect, useState } from "react"

import { clip, formatSeconds } from "../../../format.js"
import { type ExploreCounts, type State } from "../../../state.js"
import { ViewContext } from "../../context.js"
import { markdownRows, RowText } from "./markdown.js"
import { cc } from "./palette.js"
import { sweepColor } from "./shimmer.js"
import { tipFor } from "./tips.js"
import { spinnerWord } from "./verbs.js"
import { FoldLine, NumberedText, Result, UserBlock, WidthContext, commandLine, exploreProgress, isTerminalAction, toolHeader, type Fold } from "./items.js"

// No ✽: many fonts draw it wider than a cell, and it runs into the verb.
const REASONING_LINES = 8
const SPINNER = ["·", "✢", "✳", "✶", "✻", "✶", "✳", "✢"]
// Rows the live region keeps for what is not the stream: the spinner and its tip, the input box, the footer.
const RESERVED_ROWS = 14
const COMMAND_LINES = 4
// How long "thought for Ns" stays in the spinner after the thinking ends.
const THOUGHT_SHOWN_MS = 2000

export function useNow(active: boolean, every: number): number {
  const [now, setNow] = useState(Date.now())
  useEffect(() => {
    if (!active) return
    const timer = setInterval(() => setNow(Date.now()), every)
    return () => clearInterval(timer)
  }, [active, every])
  return now
}

// "8.5k" for 8 512.
function tokenCount(count: number): string {
  return count < 1000 ? String(count) : `${(count / 1000).toFixed(1)}k`
}

function addCounts(a: ExploreCounts, b: ExploreCounts | null): ExploreCounts {
  return b ? { reads: a.reads + b.reads, searches: a.searches + b.searches, lists: a.lists + b.lists, git: a.git + b.git } : a
}

const NONE: ExploreCounts = { reads: 0, searches: 0, lists: 0, git: 0 }

// The shell description is an instruction ("Run app.py"); while it runs it is a gerund.
function runningLabel(description: string, russian: boolean): string {
  const text = description.trim()
  if (!text) return russian ? "Выполняю 1 команду shell…" : "Running 1 shell command…"
  return /^run\b/i.test(text) ? `Running${text.slice(3)}` : text
}

// The dot of a call that has no result yet: it blinks, so a run that waits for the person is told from a dead one.
function Blinking({ now }: { now: number }) {
  return <Text color={cc.dim}>{Math.floor(now / 500) % 2 === 0 ? "● " : "  "}</Text>
}

function RunningCall({ call, now, russian }: { call: State["inflight"][number]; now: number; russian: boolean }) {
  const { name, target, suffix } = toolHeader(call.action, call.args, russian)
  return (
    <Box marginTop={1}>
      <Blinking now={now} />
      <Text bold>{name}</Text>
      {target ? <Text>({clip(target, 100)})</Text> : null}
      {suffix ? <Text color={cc.dim}>{suffix}</Text> : null}
    </Box>
  )
}

function RunningShell({ call, now, russian, label }: { call: State["inflight"][number]; now: number; russian: boolean; label: string }) {
  const lines = commandLine(call.args).split("\n")
  const shown = lines.slice(0, COMMAND_LINES)
  return (
    <Box flexDirection="column" marginTop={1}>
      <Box>
        <Blinking now={now} />
        <Text wrap="truncate-end">{label}</Text>
      </Box>
      <Result>
        {shown.map((line, index) => (
          <Text key={index} color={cc.dim} wrap="truncate-end">{index === 0 ? "$ " : "  "}{line || " "}</Text>
        ))}
        {lines.length > shown.length ? <Text color={cc.dim}>… +{lines.length - shown.length} {russian ? "строк" : "lines"}</Text> : null}
      </Result>
    </Box>
  )
}

function Reading({ now, text, target }: { now: number; text: string; target: string }) {
  return (
    <Box flexDirection="column" marginTop={1}>
      <Box>
        <Blinking now={now} />
        <NumberedText text={text} tone={cc.userText} />
      </Box>
      {target ? <Result><Text color={cc.dim} wrap="truncate-end">{target}</Text></Result> : null}
    </Box>
  )
}

function Spinner({ glyph, verb, detail, thinking, tip, now }: { glyph: string; verb: string; detail: string; thinking: string; tip: string; now: number }) {
  const text = `${verb}…`
  const chars = [...text]
  // Nothing under it but the row of notices above the input's rule, as in Claude Code.
  return (
    <Box flexDirection="column" marginTop={1}>
      <Text wrap="truncate-end">
        <Text color={cc.brand}>{glyph} </Text>
        {chars.map((char, index) => (
          <Text key={index} color={sweepColor(chars.length, now, index)}>{char}</Text>
        ))}
        <Text color={cc.brand}> </Text>
        <Text color={cc.dim}>({detail}{thinking ? " · " : ""}</Text>
        {thinking ? <Text color={cc.detail}>{thinking}</Text> : null}
        <Text color={cc.dim}>)</Text>
      </Text>
      {tip ? <Result><Text color={cc.dim} wrap="truncate-end">{tip}</Text></Result> : null}
    </Box>
  )
}

// The model's reasoning: a dim header, then the last lines of the text, dim and italic.
function Reasoning({ header, text }: { header: string; text: string }) {
  const width = useContext(WidthContext)
  const lines = text ? markdownRows(text, width - 2).slice(-REASONING_LINES) : []
  return (
    <Box flexDirection="column" marginTop={1}>
      <Text color={cc.dim} italic>∴ {header}</Text>
      <Box flexDirection="column" paddingLeft={2}>
        {lines.map((row, index) => <RowText key={index} row={row.map((span) => ({ ...span, dim: true, italic: true }))} />)}
      </Box>
    </Box>
  )
}

// A finished thought stays on screen until the model does the next thing: says a word or makes a call.
function trailingThought(state: State, running: boolean): Extract<State["items"][number], { kind: "thought" }> | null {
  if (!state.running || running || state.live?.answer || state.live?.thinking) return null
  const last = state.items.findLast((item) => item.kind !== "aside")
  return last?.kind === "thought" ? last : null
}

function Streaming({ answer, reasoning, rows }: { answer: string; reasoning: string; rows: number }) {
  const width = useContext(WidthContext)
  if (reasoning && !answer) return <Reasoning header="Thinking…" text={reasoning} />
  if (!answer) return null
  // The tail only: the text above scrolls out of the live region, and the whole answer is printed when it is committed.
  const all = markdownRows(answer, Math.max(10, width - 2))
  const lines = all.slice(-rows)
  return (
    <Box flexDirection="column" marginTop={1}>
      {lines.map((row, index) => (
        <Box key={index}>
          <Box flexShrink={0}><Text color={cc.userText}>{index === 0 && lines.length === all.length ? "● " : "  "}</Text></Box>
          <RowText row={row} />
        </Box>
      ))}
    </Box>
  )
}

export interface LiveProps {
  state: State
  // The trailing fold of the transcript while the turn runs: it may still grow, so it is not printed yet.
  held: Fold | null
  // Messages the person wrote while the turn ran; they are sent when it ends.
  queued: readonly string[]
  rows: number
  // The effort the status line names.
  effort: string
  paused: boolean
  // Full screen: the queued messages and the spinner are pinned above the input (ClaudeLiveBottom), not here.
  pinned?: boolean
}

export function ClaudeLive({ state, held, queued, rows, effort, paused, pinned = false }: LiveProps) {
  // The claude skin speaks English only, whatever the request's language.
  const russian = false
  const busy = state.running || state.command !== null
  const now = useNow(busy || state.inflight.length > 0, 120)
  const room = Math.max(4, rows - RESERVED_ROWS)

  const calls = state.inflight.filter((call) => !isTerminalAction(call.action))
  const shell = calls.findLast((call) => call.action === "run_shell") ?? null
  const others = calls.filter((call) => call !== shell)
  const counts = addCounts(held?.counts ?? NONE, state.exploring)
  const grouped = counts.reads + counts.searches + counts.lists + counts.git > 0
  const waiting = state.exploreSteps.length > 0
  const latestRead = state.exploringCalls.at(-1)?.target ?? ""
  const shells = held?.shells ?? 0

  const live = state.live
  const streaming = state.running && !state.pending ? live : null

  // While a call runs only that call is on screen, as Claude Code shows it; the run so far is one dim line
  // once nothing runs, and it is printed for good when the model says something or edits a file.
  const running = waiting || calls.length > 0
  const heldOthers = held?.others ?? {}
  const folded = grouped || shells > 0 || Object.keys(heldOthers).length > 0
  const thought = trailingThought(state, running)

  return (
    <Box flexDirection="column">
      {folded && !running ? <FoldLine fold={{ counts, shells: held?.shells ?? 0, others: heldOthers }} /> : null}
      {waiting && !shell ? <Reading now={now} text={exploreProgress(addCounts(NONE, state.exploring), 0, russian)} target={latestRead} /> : null}
      {shell ? <RunningShell call={shell} now={now} russian={russian} label={runningLabel(shell.note, russian)} /> : null}
      {others.map((call) => <RunningCall key={call.callId || call.step} call={call} now={now} russian={russian} />)}
      {thought ? <Reasoning header={`Thought for ${formatSeconds(thought.seconds)}`} text={thought.text} /> : null}
      {state.shell ? <TypedOutput output={state.shell.output} russian={russian} /> : null}
      {streaming ? <Streaming answer={streaming.answer} reasoning={streaming.thinking ? streaming.reasoning : ""} rows={room} /> : null}
      {pinned ? null : <QueuedAndSpinner state={state} queued={queued} now={now} effort={effort} paused={paused} />}
    </Box>
  )
}

function QueuedAndSpinner({ state, queued, now, effort, paused }: { state: State; queued: readonly string[]; now: number; effort: string; paused: boolean }) {
  return (
    <>
      {queued.map((text, index) => (
        <UserBlock key={index} text={text} tone={cc.dim} trailing={<Result><Text color={cc.dim}>Queued</Text></Result>} />
      ))}
      <SpinnerLine state={state} now={now} russian={false} effort={effort} paused={paused} />
    </>
  )
}

// Full screen: what sits right above the input while a turn runs, whatever the transcript's scroll.
export function ClaudeLiveBottom({ state, queued, effort, paused }: Pick<LiveProps, "state" | "queued" | "effort" | "paused">) {
  const busy = state.running || state.command !== null
  const now = useNow(busy, 120)
  return (
    <Box flexDirection="column">
      <QueuedAndSpinner state={state} queued={queued} now={now} effort={effort} paused={paused} />
    </Box>
  )
}

// A command typed after "!" that is still running: the newest of its output.
function TypedOutput({ output, russian }: { output: string; russian: boolean }) {
  const lines = output.split("\n").filter((line, index, all) => line.trim() || index < all.length - 1).slice(-5)
  return (
    <Result>
      {lines.length === 0 ? <Text color={cc.dim}>{russian ? "Выполняется…" : "Running…"}</Text> : null}
      {lines.map((line, i) => <Text key={i} wrap="truncate-end">{line || " "}</Text>)}
    </Result>
  )
}

// The status line above the input while a turn or a command runs.
function SpinnerLine({ state, now, russian, effort, paused }: { state: State; now: number; russian: boolean; effort: string; paused: boolean }) {
  const glyph = SPINNER[Math.floor(now / 120) % SPINNER.length] ?? "·"
  if (state.pending) return null
  if (state.command) return <Spinner glyph={glyph} verb={`${russian ? "Выполняю" : "Running"} /${state.command}`} detail={russian ? "команда" : "command"} thinking="" tip="" now={now} />
  if (!state.running) return null
  const seconds = state.startedAt ? Math.max(0, (now - state.startedAt) / 1000) : 0
  const role = state.info.routedRole ?? state.info.role
  const tokens = Math.max(0, state.usage.output - state.turnStartOutput)
  const reasoning = effort && effort !== "false" ? ` with ${effort} effort` : ""
  const justThought = state.thought && now - state.thought.at < THOUGHT_SHOWN_MS ? `thought for ${formatSeconds(state.thought.seconds)}` : ""
  const thinking = state.live?.thinking ? (russian ? `думаю${reasoning ? ` (${effort})` : ""}` : `thinking${reasoning}`) : justThought
  const status = thinking ? "" : clip(state.status?.text ?? "", 48)
  const detail = [paused ? (russian ? "пауза…" : "pausing…") : "", formatSeconds(seconds), tokens > 0 ? `↓ ${tokenCount(tokens)} ${russian ? "токенов" : "tokens"}` : "", status].filter(Boolean).join(" · ")
  const aside = state.aside?.text ?? lastAside(state)
  const tip = aside ? clip(aside, 120) : tipFor(state.startedAt ?? 0, "", seconds)
  return (
    <Spinner
      glyph={glyph}
      verb={spinnerWord(role, state.startedAt ?? 0, seconds)}
      detail={detail}
      thinking={thinking}
      tip={tip ? (aside ? tip : `Tip: ${tip}`) : ""}
      now={now}
    />
  )
}

// The newest line the agent said in its own voice since the person's request.
function lastAside(state: State): string {
  for (let index = state.items.length - 1; index >= 0; index -= 1) {
    const item = state.items[index]!
    if (item.kind === "aside") return item.text
    if (item.kind === "user") return ""
  }
  return ""
}
