"use strict"

// `/btw <question>` (UI_API.md section 7): asked of `kvist-session --btw`, one process per question, never of a core.
// The core that runs a goal here reads no commands, and a second one would open the session beside it; the program
// only reads the session's files. What it cannot see there, whether a turn runs and the thought being written, is
// taken from the running core's events. Its `btw_spent` and `btw_access` lines are for a core, so they are dropped:
// the answer's cost is not counted, and an expired ChatGPT token is renewed only by the next task.

const { spawn } = require("node:child_process")

const { NdjsonDecoder } = require("./kvist-process")

const NOT_BUILT =
  "/btw needs the kvist-session program, which is not installed here. / " +
  "Для /btw нужна программа kvist-session, здесь она не установлена."
const NO_ANSWER = "/btw ended without an answer. / /btw завершилась без ответа."

const refusal = (message) => ({ type: "command_result", name: "btw", ok: false, message, effects: {} })

class SideQuestions {
  // program(): {command, prefixArgs} or null; send({workspace, session, event}) takes each event to the window.
  constructor({ program, send, spawnImpl = spawn, env = process.env }) {
    this.program = program
    this.send = send
    this.spawnImpl = spawnImpl
    this.env = env
    this.thinking = ""
    this.running = new Map()
    this.all = new Set()
    this.earlier = new Map()
  }

  // The events of the core that runs a task.
  watch(event) {
    if (event.type === "reasoning_start" || event.type === "turn_end") this.thinking = ""
    if (event.type !== "reasoning_chunk") return
    this.thinking = (event.append === true ? this.thinking : "") + String(event.text || "")
  }

  ask({ workspace, session, question, running }) {
    const deliver = (event) => this.send({ workspace, session, event })
    const program = this.program()
    if (!program) return deliver(refusal(NOT_BUILT))
    const key = `${workspace}\u0000${session}`
    const child = this.spawnImpl(program.command, [...program.prefixArgs, "--btw"], {
      cwd: workspace,
      env: this.env,
      stdio: ["pipe", "pipe", "ignore"],
      windowsHide: true,
    })
    this.all.add(child)
    let btwId = ""
    let ended = false
    const decoder = new NdjsonDecoder((event) => {
      if (event.type !== "btw" && event.type !== "command_result") return
      if (event.type === "btw") {
        btwId = event.btw_id
        this.running.set(btwId, child)
        if (event.state === "done") {
          this.earlier.set(key, [...(this.earlier.get(key) || []), { question, answer: event.text }])
        }
      }
      ended ||= event.type === "command_result"
      deliver(event)
    }, () => {})
    child.stdout.on("data", (chunk) => decoder.push(chunk))
    const finish = () => {
      if (!this.all.delete(child)) return
      decoder.end()
      this.running.delete(btwId)
      if (!ended) deliver(refusal(NO_ANSWER))
    }
    child.on("error", finish)
    // `close`, not `exit`: the last lines may still be in the pipe at `exit`.
    child.on("close", finish)
    child.stdin.on("error", () => {})
    // The input stays open: its end is what stops the answer.
    child.stdin.write(JSON.stringify({
      workspace,
      session,
      question,
      running,
      thinking: running ? this.thinking : "",
      earlier: this.earlier.get(key) || [],
    }) + "\n")
  }

  stop(btwId) {
    this.running.get(btwId)?.stdin.end()
  }

  close() {
    for (const child of this.all) child.stdin.end()
  }
}

module.exports = { SideQuestions }
