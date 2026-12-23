import { spawn, type ChildProcess } from "node:child_process"
import { EventEmitter } from "node:events"
import { existsSync } from "node:fs"
import path from "node:path"
import { fileURLToPath } from "node:url"

import { PROTOCOL_VERSION, type CoreEvent, type InputKind, type Reply } from "./protocol.js"

export interface CoreCommand {
  command: string
  prefixArgs: string[]
  // What runs the one-shot session and config operations instead of the core: the native
  // program, when the launcher named it (KVIST_SESSION_CMD, only for a core on this machine).
  session?: { command: string; prefixArgs: string[] }
}

export interface CoreOptions {
  workspace: string
  role: string
  approvalMode: string
  resume?: string
  provider?: string
  models?: { fast: string; smart: string }
  env?: Record<string, string>
}

// The Python launcher passes the exact interpreter/binary it is running as, so
// a frozen `kvist` binary and a source checkout both work without guessing.
export function resolveCoreCommand(env: NodeJS.ProcessEnv = process.env): CoreCommand {
  const session = sessionCommand(env.KVIST_SESSION_CMD)
  if (env.KVIST_CORE_CMD) {
    const parts: unknown = JSON.parse(env.KVIST_CORE_CMD)
    if (!Array.isArray(parts) || parts.length === 0 || !parts.every((p) => typeof p === "string")) {
      throw new Error("KVIST_CORE_CMD must be a non-empty JSON array of strings.")
    }
    return { command: parts[0] as string, prefixArgs: parts.slice(1) as string[], ...session }
  }
  const repoRoot = findRepoRoot(path.dirname(fileURLToPath(import.meta.url)))
  const venvPython = path.join(repoRoot, ".venv", "bin", "python")
  const python = existsSync(venvPython) ? venvPython : "python3"
  return { command: python, prefixArgs: [path.join(repoRoot, "kernel", "__main__.py")], ...session }
}

// KVIST_SESSION_CMD is a convenience the launcher adds: a value that cannot be used leaves
// the session operations with the core, which serves them either way.
function sessionCommand(raw: string | undefined): Pick<CoreCommand, "session"> {
  if (!raw) return {}
  let parts: unknown
  try {
    parts = JSON.parse(raw)
  } catch {
    return {}
  }
  if (!Array.isArray(parts) || parts.length === 0 || !parts.every((p) => typeof p === "string" && p !== "")) return {}
  return { session: { command: parts[0] as string, prefixArgs: parts.slice(1) as string[] } }
}

// Without the launcher (`npm run dev`, a bare `node dist-ui/kvist-tui.mjs`) the
// core is the checkout this file sits in; the source and the bundle sit at
// different depths inside it.
function findRepoRoot(start: string): string {
  let dir = start
  while (!existsSync(path.join(dir, "kernel", "__main__.py"))) {
    const parent = path.dirname(dir)
    if (parent === dir) return start
    dir = parent
  }
  return dir
}

export function splitLines(buffer: string): { lines: string[]; rest: string } {
  const parts = buffer.split("\n")
  return { lines: parts.slice(0, -1), rest: parts.at(-1) ?? "" }
}

function coreArgs(options: CoreOptions): string[] {
  // `--wake`: this app and the VS Code panel handle turns the core starts by itself (`wake`).
  const args = ["--workspace", options.workspace, "--frontend", "stdio-multi", "--wake"]
  if (options.resume !== undefined) args.push("--resume", ...(options.resume ? [options.resume] : []))
  if (options.provider) args.push("--provider", options.provider)
  if (options.models) {
    args.push(
      "--fast-model", options.models.fast,
      "--smart-model", options.models.smart,
    )
  }
  args.push("--role", options.role, "--approval-mode", options.approvalMode)
  return args
}

// Events: "event" (CoreEvent), "diagnostic" (stderr text), "fault" (Error),
// "exit" ({ code, expected }).
export class KvistCore extends EventEmitter {
  private child: ChildProcess | null = null
  private pending = new Map<string, InputKind>()
  private stopping = false
  // The question about a foreign `.kvist`: closing is never an answer. The core exits with code 2 and changes nothing
  // when stdin ends unanswered, whereas a "no" would set the person's folder aside.
  private undecided = new Set<string>()
  // The `/btw` answer being written: a newer question takes its panel, so it is stopped then.
  private btwAnswering = ""

  constructor(private readonly command: CoreCommand) {
    super()
  }

  get running(): boolean {
    return this.child !== null
  }

  start(options: CoreOptions): void {
    if (this.child) throw new Error("Kvist core is already running.")
    this.stopping = false
    const child = spawn(this.command.command, [...this.command.prefixArgs, ...coreArgs(options)], {
      cwd: options.workspace,
      env: { ...process.env, ...options.env },
      stdio: ["pipe", "pipe", "pipe"],
      // A console core started from a GUI (VS Code, Electron) on Windows otherwise opens its own console window.
      windowsHide: true,
    })
    this.child = child

    let buffer = ""
    let greeted = false
    child.stdout.setEncoding("utf8")
    child.stdout.on("data", (chunk: string) => {
      const { lines, rest } = splitLines(buffer + chunk)
      buffer = rest
      for (const line of lines) greeted = this.decode(line, greeted)
    })
    child.stderr.setEncoding("utf8")
    child.stderr.on("data", (text: string) => this.emit("diagnostic", text))
    child.on("error", (error) => this.emit("fault", error))
    child.on("exit", (code) => {
      this.child = null
      this.pending.clear()
      this.emit("exit", { code, expected: this.stopping })
    })
  }

  private decode(raw: string, greeted: boolean): boolean {
    const line = raw.trim()
    if (!line) return greeted
    let event: CoreEvent
    try {
      event = JSON.parse(line) as CoreEvent
    } catch {
      this.emit("fault", new Error(`Core emitted invalid JSON: ${line.slice(0, 120)}`))
      return greeted
    }
    if (!greeted) {
      if (event.type !== "hello" || event.protocol_version !== PROTOCOL_VERSION) {
        this.emit("fault", new Error(`Unsupported core handshake (expected hello, protocol ${PROTOCOL_VERSION}).`))
        void this.stop()
        return greeted
      }
    }
    if (event.type === "input_request") {
      this.pending.set(event.request_id, event.kind)
      if (event.purpose === "foreign_state") this.undecided.add(event.request_id)
    }
    if (event.type === "btw") this.followBtw(event)
    this.emit("event", event)
    return true
  }

  private followBtw(event: Extract<CoreEvent, { type: "btw" }>): void {
    if (event.state === "started") {
      if (this.btwAnswering && this.child?.stdin?.writable) this.stopBtw(this.btwAnswering)
      this.btwAnswering = event.btw_id
    } else if (event.state !== "delta" && event.btw_id === this.btwAnswering) {
      this.btwAnswering = ""
    }
  }

  private write(payload: unknown): void {
    const stdin = this.child?.stdin
    if (!stdin?.writable) throw new Error("Kvist core is not accepting input.")
    stdin.write(JSON.stringify(payload) + "\n")
  }

  // Always a `goal` message: a raw line that happens to be a JSON object (a pasted package.json) would be
  // refused by the core as an unknown message, and line breaks survive in `text`.
  send(goal: string): void {
    const text = goal.replace(/\r\n?/g, "\n").trim()
    if (!text) return
    this.write({ type: "goal", text })
  }

  // A slash command that runs inside the core (UI_API.md §8c); its dialogs come
  // back as ordinary input requests and it ends with a `command_result`.
  sendCommand(name: string, args: string[]): void {
    this.write({ type: "command", name, args })
  }

  // `remember` matters only for an approval that was granted.
  respond(requestId: string, answer: boolean | string | null, remember = false): void {
    const kind = this.pending.get(requestId)
    if (!kind) return
    this.pending.delete(requestId)
    this.undecided.delete(requestId)
    const reply: Reply =
      kind === "confirm"
        ? { request_id: requestId, approved: answer === true, ...(answer === true && remember ? { remember: true as const } : {}) }
        : { request_id: requestId, value: typeof answer === "string" ? answer : null }
    this.write(reply)
  }

  // "Stop all": the turn, its helpers, calls and every process the task owns.
  cancel(): void {
    this.write({ type: "cancel" })
  }

  // Pause at the next safe point; the task and its live resources stay.
  pause(): void {
    this.write({ type: "pause" })
  }

  // A `/btw` answer nobody will read: its panel was closed before `done`.
  stopBtw(btwId: string): void {
    this.write({ type: "btw_stop", btw_id: btwId })
  }

  // A core on a server lets one frontend write; this asks to be that one (UI_API.md section 8g).
  takeOver(): void {
    this.write({ type: "takeover" })
  }

  stopHelper(agentId: string): void {
    this.write({ type: "helper_stop", agent_id: agentId })
  }

  // Takes back a line of a `remembered` event, during a turn too; the answer is another `remembered`.
  undoRemembered(lineId: string): void {
    this.write({ type: "undo_remembered", line_id: lineId })
  }

  // Closing stdin is the core's normal exit signal; open requests deny first.
  stop(): Promise<void> {
    const child = this.child
    if (!child) return Promise.resolve()
    this.stopping = true
    for (const [id, kind] of this.pending) {
      if (this.undecided.has(id)) continue
      this.write(kind === "confirm" ? { request_id: id, approved: false } : { request_id: id, value: null })
    }
    this.pending.clear()
    this.undecided.clear()
    child.stdin?.end()
    return new Promise((resolve) => {
      child.once("exit", () => resolve())
      setTimeout(() => child.kill("SIGTERM"), 500).unref()
      setTimeout(() => child.kill("SIGKILL"), 2500).unref()
    })
  }
}
