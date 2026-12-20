import { execFile } from "node:child_process"

import type { CoreCommand } from "./core.js"
import type { JournalEvent } from "./protocol.js"

export interface SessionStatus {
  ok: boolean
  error?: string
  active_session?: string
  sessions?: string[]
  // Only `list` reports these: `journal_bytes` is 0 for a session nothing happened in.
  session_items?: { name: string; has_checkpoint: boolean; journal_bytes: number }[]
}

export interface SessionHistory {
  ok: boolean
  error?: string
  events: JournalEvent[]
}

// Session lifecycle is a one-shot mode of the core; the UI never touches .kvist/. The native
// session program answers the same requests without starting the core, when the launcher named it.
function runOp<T extends { ok: boolean; error?: string }>(command: CoreCommand, workspace: string, extra: string[], input?: string): Promise<T | { ok: false; error: string }> {
  const program = command.session ?? command
  const args = [...program.prefixArgs, "--workspace", workspace, ...extra]
  return new Promise((resolve) => {
    const child = execFile(program.command, args, { cwd: workspace, timeout: 20_000, maxBuffer: 64 * 1024 * 1024, windowsHide: true }, (error, stdout) => {
      try {
        resolve(JSON.parse(stdout.trim().split("\n").at(-1) ?? "") as T)
      } catch {
        resolve({ ok: false, error: error?.message ?? "Unreadable session-op reply." })
      }
    })
    if (input !== undefined) child.stdin?.end(input)
  })
}

export function sessionOp(
  command: CoreCommand,
  workspace: string,
  op: "status" | "list" | "launch" | "new" | "switch" | "delete",
  name?: string,
): Promise<SessionStatus> {
  return runOp<SessionStatus>(command, workspace, ["--session-op", op, ...(name ? ["--session-name", name] : [])])
}

export interface OpenedSession extends SessionStatus {
  // The session whose earlier conversation is to be drawn (`--session`), or null for a fresh one.
  restored: string | null
}

// How a frontend takes its session at start-up (UI_API.md section 8a). `--resume` keeps its meaning (the caller then
// starts a resume turn). `--session` (after `/restart`) takes that session as it is, idle; if it is gone, a fresh launch.
export async function openSession(command: CoreCommand, workspace: string, resume: string | undefined, session: string | undefined, op: typeof sessionOp = sessionOp): Promise<OpenedSession> {
  if (resume === undefined && session) {
    const switched = await op(command, workspace, "switch", session)
    if (switched.ok) return { ...switched, restored: session }
  }
  const opened = resume === undefined ? await op(command, workspace, "launch") : resume ? await op(command, workspace, "switch", resume) : { ok: true }
  return { ...opened, restored: null }
}

const HISTORY_LIMIT = 500

// The newest events of a session's journal, oldest first (UI_API.md, "Restoring a session's feed").
export async function sessionHistory(command: CoreCommand, workspace: string, name: string): Promise<SessionHistory> {
  const reply = await runOp<{ ok: boolean; error?: string; events?: { event: JournalEvent }[] }>(command, workspace, [
    "--session-op", "history", "--session-name", name, "--history-limit", String(HISTORY_LIMIT),
  ])
  return { ok: reply.ok, error: reply.error, events: "events" in reply ? (reply.events ?? []).map((entry) => entry.event) : [] }
}

// The workspace's last inputs, oldest first, kept by the core across restarts.
export async function inputHistory(command: CoreCommand, workspace: string): Promise<string[]> {
  const reply = await runOp<{ ok: boolean; error?: string; entries?: string[] }>(command, workspace, ["--session-op", "input-history"])
  return "entries" in reply ? (reply.entries ?? []) : []
}

// The core skips blank, repeated and over-long inputs and keeps the last hundred.
export function addInputHistory(command: CoreCommand, workspace: string, text: string): Promise<unknown> {
  return runOp(command, workspace, ["--session-op", "input-history-add"], text)
}
