// How the core's actions are worded and which kind of card they get. Pure.
// OpenCode draws short calls as one muted line (inline) and calls that carry content
// (a command's output, a file, a diff) as a raised block; Kvist's actions fall into
// the same two groups.

import { diffLines, type DiffRow } from "../../ink/diff.js"
import type { ToolView } from "../../ink/protocol.js"
import { toolLabel, toolLine } from "../../ink/toolview.js"

export interface Inline {
  icon: string
  text: string
  // Shown with a spinner while the call has no result yet.
  pending: string
}

export const str = (value: unknown): string => (typeof value === "string" ? value : "")

export const commandLine = (input: Record<string, unknown>): string => str(input.command)

// The marks OpenCode puts before a call's line, by what the call does; a kind not listed gets the generic one.
const ICONS: Record<string, string> = {
  read: "→", list: "→", git: "→", question: "→", plan: "→",
  search: "✱",
  write: "←", edit: "←", delete: "←",
  web: "◈",
  helper: "│", handoff: "│",
  wait: "◷", schedule: "◷",
}

function lineRange(input: Record<string, unknown> | undefined): string {
  const start = typeof input?.start_line === "number" ? input.start_line : null
  const end = typeof input?.end_line === "number" ? input.end_line : null
  if (start === null && end === null) return ""
  return `:${start ?? 1}-${end ?? ""}`
}

// A call's line is the core's own words for it: name, target (and a read's line range).
export function inlineOf(tool: ToolView, russian: boolean): Inline {
  return { icon: ICONS[tool.kind] ?? "⚙", text: toolLine(tool, russian) + lineRange(tool.input), pending: `${toolLabel(tool, russian)}…` }
}

export type BlockKind = "shell" | "write" | "append" | "edit"

// Calls that carry content get a block once they have a result; the rest stay inline.
export function blockOf(tool: ToolView): BlockKind | null {
  switch (tool.kind) {
    case "terminal":
      // A background job's output or stop names a job, not a command.
      return tool.input?.job_id === undefined ? "shell" : null
    case "write":
      return "write"
    case "edit":
      return tool.input?.old_text === undefined ? "append" : "edit"
    default:
      return null
  }
}

export const HUNK_CONTEXT = 3

// A unified patch of an edit: what the diff view of the edit block is fed.
export function editPatch(path: string, args: Record<string, unknown>, firstLine: number | null): string {
  const rows: DiffRow[] = diffLines(str(args.old_text), str(args.new_text), firstLine ?? 1, HUNK_CONTEXT)
  if (!rows.length) return ""
  const oldCount = rows.filter((row) => row.kind !== "add").length
  const newCount = rows.filter((row) => row.kind !== "del").length
  const first = rows[0]!
  const oldStart = first.oldNo ?? (first.newNo ?? 1)
  const newStart = first.newNo ?? oldStart
  const body = rows.map((row) => `${row.kind === "add" ? "+" : row.kind === "del" ? "-" : " "}${row.text}`)
  return [`--- a/${path}`, `+++ b/${path}`, `@@ -${oldStart},${oldCount} +${newStart},${newCount} @@`, ...body].join("\n") + "\n"
}

// Extension → tree-sitter filetype OpenTUI knows; anything else renders as plain text.
export function filetypeOf(file: string): string | undefined {
  const extension = file.split(".").at(-1)?.toLowerCase()
  switch (extension) {
    case "ts": return "typescript"
    case "tsx": return "typescriptreact"
    case "js": case "mjs": case "cjs": case "jsx": return "javascript"
    case "md": return "markdown"
    case "zig": return "zig"
    default: return undefined
  }
}
