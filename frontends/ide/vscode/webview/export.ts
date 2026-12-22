import { diffLines, toLines } from "../../../tui/ink/diff"
import { clipLines, formatThought, outputLines } from "../../../tui/ink/format"
import { exploreSummary, type Item } from "../../../tui/ink/state"
import { inputText, toolLine, toolName } from "../../../tui/ink/toolview"

// Caps mirror what transcript.tsx already shows on screen, so a copied turn never
// dumps more than what was visible to copy in the first place.
const WRITE_LINES = 12
const DIFF_ROWS = 30
const OUTPUT_LINES = 15

// The items of the turn a given answer belongs to: back to the nearest preceding
// "user" item (a turn's own request), inclusive of both ends. Falls back to the
// start of the feed if none is found (e.g. a redrawn turn with no request line).
export function turnSlice(items: Item[], answerId: number): Item[] {
  const end = items.findIndex((item) => item.id === answerId)
  if (end === -1) return []
  let start = 0
  for (let i = end - 1; i >= 0; i--) {
    if (items[i]?.kind === "user") {
      start = i
      break
    }
  }
  return items.slice(start, end + 1)
}

function capped(lines: string[], max: number): string {
  const { shown, more } = clipLines(lines, max)
  return more > 0 ? [...shown, `… ${more} more lines`].join("\n") : shown.join("\n")
}

function fence(lang: string, body: string): string {
  return body.trim() ? `\`\`\`${lang}\n${body}\n\`\`\`` : ""
}

function writeText(item: Extract<Item, { kind: "tool" }>, russian: boolean, sign: string): string {
  const { result, tool } = item
  const verb = toolName(tool, russian)
  const path = result.path ?? inputText(tool, "path")
  // An edit with no old text appends its new text.
  const lines = toLines(inputText(tool, tool.kind === "edit" ? "new_text" : "content")).map((line) => `${sign}${line}`)
  const head = `**${verb} \`${path}\`**`
  if (!result.ok) return `${head}\n✗ ${result.summary}`
  return `${head}\n${fence("diff", capped(lines, WRITE_LINES))}`
}

function editText(item: Extract<Item, { kind: "tool" }>, russian: boolean): string {
  const { result, tool } = item
  const path = result.path ?? inputText(tool, "path")
  const head = `**${toolName(tool, russian)} \`${path}\`**`
  if (!result.ok) return `${head}\n✗ ${result.summary}`
  const rows = diffLines(inputText(tool, "old_text"), inputText(tool, "new_text"), result.first_line ?? 1)
  const lines = rows.map((row) => `${row.kind === "add" ? "+" : row.kind === "del" ? "-" : " "}${row.text}`)
  return `${head}\n${fence("diff", capped(lines, DIFF_ROWS))}`
}

function shellText(item: Extract<Item, { kind: "tool" }>): string {
  const { result, tool } = item
  const code = result.exit_code
  const head = `$ ${inputText(tool, "command")}`
  const body = capped(outputLines(result.output), OUTPUT_LINES)
  const tail = code !== null ? `\nexit ${code}` : result.ok ? "" : `\n✗ ${result.summary}`
  return `${fence("", body ? `${head}\n${body}` : head)}${tail}`
}

function toolText(item: Extract<Item, { kind: "tool" }>, russian: boolean): string {
  switch (item.tool.kind) {
    case "write":
      return writeText(item, russian, "")
    case "edit":
      return item.tool.input?.old_text === undefined ? writeText(item, russian, "+") : editText(item, russian)
    case "terminal":
      return item.tool.input?.job_id === undefined ? shellText(item) : `${toolLine(item.tool, russian)}\n${item.result.summary}`.trim()
    case "git": {
      const body = capped(outputLines(item.result.output), OUTPUT_LINES * 2)
      return body ? fence("diff", body) : "No changes"
    }
    default: {
      const line = toolLine(item.tool, russian)
      return item.result.ok ? line : `${line}\n✗ ${item.result.summary}`
    }
  }
}

function itemText(item: Item, russian: boolean): string {
  switch (item.kind) {
    case "banner":
      return ""
    case "user":
      return `**You:** ${item.text}`
    case "plan":
      return `**${item.russian ? "Предложенный план" : "Proposed plan"}**\n\n${item.markdown}`
    case "step":
      return `${toolLine(item.tool, russian)} (no result)`
    case "tool":
      return toolText(item, russian)
    case "shell": {
      const body = capped(outputLines(item.result.output), OUTPUT_LINES)
      return fence("", body ? `$ ${item.command}\n${body}` : `$ ${item.command}`)
    }
    case "thought":
      // formatThought already reads "Thought" or "Thought: 2.4s"; an em dash separates
      // it from the note instead of a second colon.
      return item.text ? `_${formatThought(item.seconds)}_ — ${item.text}` : `_${formatThought(item.seconds)}_`
    case "explored":
      return `Explored: ${exploreSummary(item.counts)}`
    case "say":
      return `_${item.text}_`
    case "answer":
      return item.text.trim()
    case "aside":
      return `${item.text} _· summary_`
    case "note":
      return item.tone === "debug" ? "" : item.text
    case "remembered":
      return item.message
    case "done":
      return ""
    case "job": {
      const head = `$ ${item.command.join(" ") || item.purpose} (background)`
      const body = capped(outputLines(item.output), OUTPUT_LINES)
      const end = item.status === "exited" ? `exit ${item.exitCode ?? "?"}` : item.status.replace("_", " ")
      return `${fence("", body ? `${head}\n${body}` : head)}\n${end}`
    }
    // What the model was told, not something the person did or saw as a result.
    case "job_notice":
      return ""
  }
}

// The turn as readable Markdown: what was asked, what the agent did, and its answer.
export function turnToText(items: Item[], russian = false): string {
  return items
    .map((item) => itemText(item, russian))
    .filter((text) => text.trim() !== "")
    .join("\n\n")
}

export function answerToText(item: Extract<Item, { kind: "answer" }>): string {
  return item.text.trim()
}
