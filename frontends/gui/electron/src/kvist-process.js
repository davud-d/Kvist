"use strict"

const { EventEmitter } = require("node:events")
const { spawn } = require("node:child_process")

const { PROTOCOL_VERSION } = require("./protocol-state")

// How long a core may take to go once it is told to stop: it ends the running command and writes down where the task
// stands. Killed before that, nobody knows what the command did, and the task cannot be continued.
const LEAVE_MS = 10000

// The commands this app starts as commands: the turns of UI_API.md §8c and the sign-in for food orders.
const TURN_COMMANDS = new Set(["council", "best-of", "food"])

class NdjsonDecoder {
  constructor(onValue, onError) {
    this.buffer = ""
    this.onValue = onValue
    this.onError = onError
  }

  push(chunk) {
    this.buffer += chunk.toString("utf8")
    const lines = this.buffer.split("\n")
    this.buffer = lines.pop() ?? ""
    for (const rawLine of lines) {
      this.decode(rawLine)
    }
  }

  end() {
    if (this.buffer.trim()) {
      this.decode(this.buffer)
    }
    this.buffer = ""
  }

  decode(rawLine) {
    const line = rawLine.trim()
    if (!line) return
    try {
      this.onValue(JSON.parse(line))
    } catch (error) {
      this.onError(new Error(`Invalid NDJSON from Kvist: ${error.message}`))
    }
  }
}

function redactDiagnostic(value) {
  return String(value)
    .replace(/\b(sk-(?:proj-)?[A-Za-z0-9_-]{16,})\b/g, "[REDACTED]")
    .replace(/(authorization\s*:\s*bearer\s+)[^\s]+/gi, "$1[REDACTED]")
    .replace(/((?:api[_-]?key|token|secret)\s*[=:]\s*)[^\s,;]+/gi, "$1[REDACTED]")
    .slice(-6000)
}

function normalizeRunOptions(options = {}) {
  const provider = String(options.provider || "").trim()
  const role = String(options.role || "auto").trim()
  const approvalMode = String(options.approvalMode || "ask").trim()
  const models = {
    fast: String(options.models?.fast || "").trim(),
    smart: String(options.models?.smart || "").trim(),
  }
  const modelValues = Object.values(models)
  if (modelValues.some(Boolean) && !modelValues.every(Boolean)) {
    throw new Error("Set both model roles, or leave both empty.")
  }
  if (!new Set(["auto", "coder", "reader", "devops", "chat", "universal"]).has(role)) {
    throw new Error("Unsupported Kvist role.")
  }
  if (!new Set(["ask", "deny"]).has(approvalMode)) {
    throw new Error("Unsupported approval mode.")
  }
  return { provider, role, approvalMode, models }
}

class KvistProcess extends EventEmitter {
  constructor({ workspace, command, prefixArgs = [], spawnImpl = spawn, env = process.env }) {
    super()
    this.workspace = workspace
    this.command = command
    this.prefixArgs = prefixArgs
    this.spawnImpl = spawnImpl
    this.env = env
    this.child = null
    this.handshakeComplete = false
    this.pendingRequests = new Map()
    this.stopping = false
    this.turnCommand = ""
    this.turnOver = false
    this.dismissed = false
    this.toldToStopAt = 0
  }

  start(goal, options = {}) {
    if (this.child) throw new Error("Kvist is already running.")
    const normalizedGoal = String(goal).replace(/\r?\n/g, " ").trim()
    if (!normalizedGoal) throw new Error("Task cannot be empty.")
    this._launch(normalizeRunOptions(options), { goal: normalizedGoal })
  }

  resume(options = {}) {
    if (this.child) throw new Error("Kvist is already running.")
    this._launch(normalizeRunOptions(options), { resume: true })
  }

  // A command that is a turn (`council`, `best-of`; UI_API.md §8c) needs the long-lived core, which serves
  // `command` messages: one command per process, and the process ends with the command's `command_result`.
  runTurnCommand(name, args, options = {}) {
    if (this.child) throw new Error("Kvist is already running.")
    const words = (Array.isArray(args) ? args : []).map(String)
    if (!TURN_COMMANDS.has(name)) throw new Error("Unsupported command.")
    this.turnCommand = String(name)
    this._launch(normalizeRunOptions(options), { command: { name: this.turnCommand, args: words } })
  }

  // A line taken back after its task ended: there is no core to tell, so one runs `/memory undo <id>` and exits.
  undoRemembered(lineId, options = {}) {
    if (this.child) throw new Error("Kvist is already running.")
    this.turnCommand = "memory"
    this._launch(normalizeRunOptions(options), { command: { name: this.turnCommand, args: ["undo", String(lineId)] } })
  }

  _launch(runOptions, { goal = "", resume = false, command = null } = {}) {
    const args = [
      ...this.prefixArgs,
      "--workspace",
      this.workspace,
      "--frontend",
      command ? "stdio-multi" : "stdio",
    ]
    if (resume) args.push("--resume")
    if (runOptions.provider) args.push("--provider", runOptions.provider)
    if (runOptions.models.fast) {
      args.push(
        "--fast-model", runOptions.models.fast,
        "--smart-model", runOptions.models.smart,
      )
    }
    args.push("--role", runOptions.role, "--approval-mode", runOptions.approvalMode)
    const child = this.spawnImpl(this.command, args, {
      cwd: this.workspace,
      env: this.env,
      stdio: ["pipe", "pipe", "pipe"],
      windowsHide: true,
    })
    this.child = child

    const decoder = new NdjsonDecoder(
      (event) => this.handleEvent(event),
      (error) => this.handleProtocolError(error),
    )
    child.stdout.on("data", (chunk) => decoder.push(chunk))
    child.stdout.on("end", () => decoder.end())
    child.stderr.on("data", (chunk) => {
      const diagnostic = redactDiagnostic(chunk.toString("utf8"))
      if (diagnostic.trim()) this.emit("diagnostic", diagnostic)
    })
    child.on("error", (error) => this.emit("process-error", error))
    child.on("exit", (code, signal) => {
      this.child = null
      this.pendingRequests.clear()
      this.emit("exit", { code, signal, expected: this.stopping || this.dismissed })
    })

    // A resumed task has no goal line; its input stays open all the same, for answers, a pause and a stop.
    if (command) child.stdin.write(JSON.stringify({ type: "command", name: command.name, args: command.args }) + "\n")
    else if (!resume) child.stdin.write(goal + "\n")
  }

  handleEvent(event) {
    if (!event || typeof event !== "object" || typeof event.type !== "string") {
      this.handleProtocolError(new Error("Kvist emitted a non-event JSON value."))
      return
    }

    if (!this.handshakeComplete) {
      if (event.type !== "hello") {
        this.handleProtocolError(new Error("The first Kvist event was not hello."))
        return
      }
      if (event.protocol_version !== PROTOCOL_VERSION) {
        this.handleProtocolError(
          new Error(`Unsupported Kvist protocol ${event.protocol_version}; expected ${PROTOCOL_VERSION}.`),
        )
        return
      }
      this.handshakeComplete = true
    }

    if (event.type === "input_request" && typeof event.request_id === "string") {
      this.pendingRequests.set(event.request_id, event.kind)
    }
    this.emit("event", event)
    // The one command this process was started for is over (a refusal included): end its input so it exits.
    if (event.type === "command_result" && event.name === this.turnCommand) this.child?.stdin.end()
    if (event.type === "turn_end") {
      this.turnOver = true
      if (this.dismissed) this.dismiss()
    }
  }

  // Something else is to start. A core whose turn is over goes as soon as its input ends; what it was still reading
  // is left for the next one.
  dismiss() {
    this.dismissed = true
    if (this.turnOver) this.child?.stdin.end()
  }

  handleProtocolError(error) {
    this.emit("protocol-error", error)
    void this.stop()
  }

  respond(payload) {
    if (!this.child || !this.child.stdin.writable) {
      throw new Error("Kvist is not accepting input.")
    }
    if (!payload || typeof payload.request_id !== "string") {
      throw new TypeError("A request_id is required.")
    }

    const kind = this.pendingRequests.get(payload.request_id)
    if (!kind) throw new Error("The input request is no longer pending.")

    let response
    if (kind === "confirm") {
      response = { request_id: payload.request_id, approved: payload.approved === true }
      // "Always allow" saves the request's remember_pattern to the project's permissions.
      if (payload.approved === true && payload.remember === true) response.remember = true
    } else {
      const value = payload.value
      if (value !== null && typeof value !== "string") {
        throw new TypeError("Input response value must be a string or null.")
      }
      response = { request_id: payload.request_id, value }
    }

    this.pendingRequests.delete(payload.request_id)
    this.child.stdin.write(JSON.stringify(response) + "\n")
  }

  // Control messages the core reads beside input responses: "pause" stops at
  // the next safe point and keeps the task; "cancel" stops everything the task
  // owns; "helper_stop" stops one helper agent; "takeover" asks a core on a server to let this
  // frontend write; "undo_remembered" takes back a line of a `remembered` event.
  control(type, extra = {}) {
    if (!this.child || !this.child.stdin.writable) {
      throw new Error("Kvist is not running.")
    }
    if (!["pause", "cancel", "helper_stop", "takeover", "undo_remembered"].includes(type)) {
      throw new TypeError("Unknown control message.")
    }
    if (type === "cancel") this.toldToStopAt ||= Date.now()
    this.child.stdin.write(JSON.stringify({ ...extra, type }) + "\n")
  }

  failClosedPending() {
    if (!this.child || !this.child.stdin.writable) return
    for (const [requestId, kind] of this.pendingRequests) {
      const response = kind === "confirm"
        ? { request_id: requestId, approved: false }
        : { request_id: requestId, value: null }
      this.child.stdin.write(JSON.stringify(response) + "\n")
    }
    this.pendingRequests.clear()
  }

  stop() {
    const child = this.child
    if (!child) return Promise.resolve()
    this.stopping = true
    this.failClosedPending()
    // An ended input alone does not stop a run: without a word it goes on for seconds with nobody watching. A pause
    // would wait for the running command. Either way the task can be resumed at the next launch.
    if (!this.turnOver && child.stdin.writable) this.control("cancel")
    child.stdin.end()
    // Told by the Stop button before, it has had a part of its time.
    this.toldToStopAt ||= Date.now()
    const left = Math.max(500, this.toldToStopAt + LEAVE_MS - Date.now())

    return new Promise((resolve) => {
      let settled = false
      const finish = () => {
        if (settled) return
        settled = true
        resolve()
      }
      child.once("exit", finish)
      const terminateTimer = setTimeout(() => {
        if (this.child === child) child.kill("SIGTERM")
      }, left)
      const killTimer = setTimeout(() => {
        if (this.child === child) child.kill("SIGKILL")
        finish()
      }, left + 2000)
      terminateTimer.unref()
      killTimer.unref()
    })
  }
}

module.exports = { KvistProcess, NdjsonDecoder, TURN_COMMANDS, normalizeRunOptions, redactDiagnostic }
