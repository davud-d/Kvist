"use strict"
// The thread model: turns protocol events (live, or replayed from a session's
// journal) into the items the timeline draws. No DOM here, so it runs in node.

;(function defineThread(root) {
  const K = (root.K = root.K || {})

  // Kinds of the core's `tool` object (docs/TOOL_VIEW.md) that change files, and the one that runs commands.
  const EDIT_KINDS = new Set(["write", "edit", "delete"])
  const SHELL_KIND = "terminal"

  // The interface has no language setting: follow the system's, English when it is not Russian.
  const toolLang = () => (/^ru/i.test(root.navigator?.language || "") ? "ru" : "en")
  // A tool's name for the person, in the interface's language.
  const toolName = (tool) => tool?.name?.[toolLang()] || tool?.name?.en || ""

  class Thread {
    constructor() {
      this.onChange = null
      this.reset()
    }

    reset() {
      this.items = []
      this.nextId = 1
      this.turn = null
      this.turnCount = 0
      this.calls = new Map() // call_id -> call
      this.callsByStep = new Map()
      this.jobs = new Map()
      this.helpers = new Map()
      this.status = { text: "", error: false }
      this.taskState = "idle"
      this.closedNotice = ""
      this.role = ""
      this.stats = this.freshStats()
      this.silent = false
      this.folded = new Set()
      this.eventTs = null
    }

    freshStats() {
      return { steps: 0, tokensIn: 0, tokensOut: 0, contextTokens: 0, contextLimit: 0, costUsd: 0, costKnown: true, reasoningSeconds: 0 }
    }

    // --- item plumbing ------------------------------------------------------------
    emit(item, mode = "update", before = null) {
      if (!this.silent && this.onChange) this.onChange(item, mode, before)
    }

    push(item) {
      item.turn = this.turnCount
      item.at = this.clock()
      item.id = this.nextId
      this.nextId += 1
      this.items.push(item)
      this.emit(item, "add")
      return item
    }

    insertBefore(item, before) {
      const index = before ? this.items.indexOf(before) : -1
      if (index === -1) return this.push(item)
      item.turn = this.turnCount
      item.at = this.clock()
      item.id = this.nextId
      this.nextId += 1
      this.items.splice(index, 0, item)
      this.emit(item, "insert", before)
      return item
    }

    remove(item) {
      const index = this.items.indexOf(item)
      if (index === -1) return
      this.items.splice(index, 1)
      this.emit(item, "remove")
    }

    last() {
      return this.items.at(-1) || null
    }

    find(predicate) {
      for (let index = this.items.length - 1; index >= 0; index -= 1) {
        if (predicate(this.items[index])) return this.items[index]
      }
      return null
    }

    // --- turns ---------------------------------------------------------------------
    beginTurn(ts) {
      this.turnCount += 1
      this.turn = { number: this.turnCount, start: ts ?? null, end: null, ended: false, firstIndex: this.items.length, calls: 0, group: null, header: null }
    }

    ensureTurn(ts) {
      if (!this.turn || this.turn.ended) this.beginTurn(ts)
      return this.turn
    }

    addUser(text, { ts = null, resumed = false, woken = false, images = 0 } = {}) {
      this.eventTs = ts
      this.beginTurn(ts)
      if (!this.silent) this.turn.liveStart = Date.now()
      this.turn.firstIndex = this.items.length
      return this.push({ kind: "user", text: String(text || ""), resumed, woken, images })
    }

    endTurn(ts) {
      const turn = this.turn
      if (!turn || turn.ended) return
      turn.ended = true
      turn.end = ts ?? null
      for (const call of this.calls.values()) {
        if (call.state === "running" || call.state === "writing") {
          call.state = "stopped"
          this.emit(call.group, "update")
        }
      }
      for (const item of this.items) {
        if (item.kind === "thinking" && !item.done) {
          item.done = true
          this.emit(item)
        }
        if (item.kind === "assistant" && item.streaming) {
          item.streaming = false
          this.emit(item)
        }
      }
      this.closeGroups()
      const header = turn.header
      if (header) {
        header.live = false
        header.seconds = turn.start !== null && turn.end !== null ? turn.end - turn.start : this.liveSeconds(turn)
        this.folded.add(turn.number)
        this.emit(header, "refold")
      }
    }

    liveSeconds(turn) {
      return turn.liveStart ? (Date.now() - turn.liveStart) / 1000 : 0
    }

    // "Working for 12s" / "Worked for 1m 3s": one line at the head of a turn's work.
    // The header goes right under the person's message even when words streamed
    // before the first action, so the whole turn's work sits beneath it.
    ensureHeader(ts) {
      const turn = this.ensureTurn(ts)
      if (turn.header) return turn.header
      const header = { kind: "summary", live: true, start: this.silent ? null : turn.liveStart || Date.now(), seconds: 0 }
      const anchor = this.items.find((item, index) => index >= turn.firstIndex && item.turn === turn.number && item.kind !== "user")
      turn.header = anchor ? this.insertBefore(header, anchor) : this.push(header)
      return turn.header
    }

    // Words the agent said on the way, before more work in the same turn: Codex shows them dimmer than the answer.
    isCommentary(item) {
      if (item.kind !== "assistant") return false
      const index = this.items.indexOf(item)
      return this.items.some((entry, at) => at > index && entry.turn === item.turn && (entry.kind === "assistant" || entry.kind === "work"))
    }

    // The answer that closes a finished turn: it gets the action bar and the changes card.
    isFinal(item) {
      if (item.kind !== "assistant" || item.streaming) return false
      if (this.turn && this.turn.number === item.turn && !this.turn.ended) return false
      return !this.isCommentary(item)
    }

    turnChanges(turn) {
      const files = new Map()
      for (const item of this.items) {
        if (item.kind !== "work" || item.turn !== turn) continue
        for (const call of item.calls) {
          if (!EDIT_KINDS.has(call.kind) || call.state !== "ok" || !call.patch) continue
          const entry = files.get(call.path) || { path: call.path, patches: [], added: 0, removed: 0 }
          entry.patches.push(call.patch)
          entry.added += call.added || 0
          entry.removed += call.removed || 0
          files.set(call.path, entry)
        }
      }
      return [...files.values()]
    }

    // Once a turn is over its work folds away; the last answer stays.
    isFolded(item) {
      if (!this.folded.has(item.turn)) return false
      if (item.kind === "summary") return false
      if (["work", "thinking", "notice", "helper", "image"].includes(item.kind)) return true
      if (item.kind !== "assistant") return false
      let last = null
      for (const entry of this.items) if (entry.turn === item.turn && entry.kind === "assistant") last = entry
      return last !== item
    }

    toggleFold(turn) {
      if (this.folded.has(turn)) this.folded.delete(turn)
      else this.folded.add(turn)
    }

    markLiveStart() {
      if (this.turn && !this.turn.liveStart) this.turn.liveStart = Date.now()
    }

    closeGroups() {
      for (const item of this.items) {
        if (item.kind === "work" && !item.closed) {
          item.closed = true
          this.emit(item)
        }
      }
    }

    // --- the work group -------------------------------------------------------------
    groupFor(batchId, ts) {
      const turn = this.ensureTurn(ts)
      const last = this.last()
      // Consecutive actions share one group until the agent says something, as in Codex.
      if (last && last.kind === "work" && !last.closed) {
        if (batchId) last.batchId = batchId
        return last
      }
      const group = this.push({ kind: "work", batchId: batchId || "", calls: [], closed: false })
      turn.group = group
      return group
    }

    newCall(group, fields) {
      const call = {
        callId: "", step: 0, kind: "other", tool: null, state: "running", summary: "", output: "", live: "",
        exitCode: null, path: "", patch: "", added: null, removed: null, writing: {}, group,
        ...fields,
      }
      group.calls.push(call)
      if (call.callId) this.calls.set(call.callId, call)
      if (call.step) this.callsByStep.set(call.step, call)
      return call
    }

    findCall(event) {
      if (event.call_id && this.calls.has(event.call_id)) return this.calls.get(event.call_id)
      return this.callsByStep.get(event.step) || null
    }

    // --- the person's page ------------------------------------------------------------
    // The word beside a remembered line was pressed: it waits for the core's answer.
    askUndo(item) {
      item.undo = "asked"
      this.emit(item)
    }

    // What was asked and not answered (an error, the core gone) can be asked again.
    offerUndoAgain() {
      for (const item of this.items) {
        if (item.kind !== "remembered" || item.undo !== "asked") continue
        item.undo = "offered"
        this.emit(item)
      }
    }

    // --- events ---------------------------------------------------------------------
    apply(event, ts = null) {
      const handler = HANDLERS[event.type]
      this.eventTs = ts
      if (handler) handler.call(this, event, ts)
    }

    // Seconds since the epoch: the journal's time on replay, now when live.
    clock() {
      return typeof this.eventTs === "number" ? this.eventTs : Date.now() / 1000
    }

    applyAll(events) {
      const wasSilent = this.silent
      this.silent = true
      for (const record of events) this.apply(record.event, record.ts ?? null)
      this.eventTs = null
      this.silent = wasSilent
    }

    // Everything the review panel needs, aggregated over the thread's edits.
    changes() {
      const files = new Map()
      for (const item of this.items) {
        if (item.kind !== "work") continue
        for (const call of item.calls) {
          if (!EDIT_KINDS.has(call.kind) || call.state !== "ok" || !call.patch) continue
          const entry = files.get(call.path) || { path: call.path, patches: [], added: 0, removed: 0 }
          entry.patches.push(call.patch)
          entry.added += call.added || 0
          entry.removed += call.removed || 0
          files.set(call.path, entry)
        }
      }
      return [...files.values()]
    }

    shellCalls() {
      const result = []
      for (const item of this.items) {
        if (item.kind !== "work") continue
        for (const call of item.calls) if (call.kind === SHELL_KIND) result.push(call)
      }
      return result
    }

    activeJobs() {
      return [...this.jobs.values()]
    }
  }

  function lastAnswer(thread) {
    const turn = thread.turn
    const start = turn ? turn.firstIndex : 0
    for (let index = thread.items.length - 1; index >= start; index -= 1) {
      if (thread.items[index].kind === "assistant") return thread.items[index]
    }
    return null
  }

  function lastAnswerText(thread) {
    return lastAnswer(thread)?.text.trim() || ""
  }

  function addAnswer(thread, text, extra = {}) {
    const clean = String(text || "")
    if (!clean.trim()) return null
    thread.closeGroups()
    return thread.push({ kind: "assistant", text: clean, streaming: false, streamId: "", ...extra })
  }

  const HANDLERS = {
    user(event, ts) {
      this.beginTurn(ts)
      this.turn.firstIndex = this.items.length
      if (event.woken) this.push({ kind: "notice", level: "info", text: "Background work finished; Kvist continued on its own." })
      else this.push({ kind: "user", text: event.text || "", resumed: Boolean(event.resumed), woken: false, images: 0 })
    },

    route(event) {
      this.role = event.role || ""
    },

    status(event) {
      this.status = { text: event.user_message || event.status || "", error: Boolean(event.is_error) }
      this.emit({ kind: "status-line" }, "status")
    },

    live_start(_event, ts) {
      this.ensureTurn(ts)
      this.markLiveStart()
    },

    task_state(event) {
      this.taskState = event.state || "idle"
      this.emit({ kind: "status-line" }, "status")
    },

    plan(event) {
      this.closeGroups()
      this.push({ kind: "plan", markdown: event.markdown || "" })
    },

    // Taking a line back rewrites the very line that told of it. Not a `notice`: those fold away with the turn.
    remembered(event) {
      if (!event.message) return
      const undone = event.state === "undone"
      const shown = undone && this.find((item) => item.kind === "remembered" && item.lineId === event.line_id)
      if (shown) {
        Object.assign(shown, { message: event.message, undo: "closed" })
        this.emit(shown)
        return
      }
      for (const item of this.items) {
        if (!event.replaces || item.kind !== "remembered" || item.lineId !== event.replaces) continue
        item.undo = "closed"
        this.emit(item)
      }
      this.push({ kind: "remembered", lineId: event.line_id || "", message: event.message, undo: !undone && event.line_id ? "offered" : "closed" })
    },

    sandbox_notice(event) {
      this.push({ kind: "notice", level: "info", text: event.note || "" })
    },

    notice(event) {
      this.push({ kind: "notice", level: event.level || "info", text: event.text || "" })
    },

    error(event, ts) {
      this.offerUndoAgain()
      this.push({ kind: "error", text: event.message || "Kvist reported an error." })
      this.endTurn(ts)
    },

    stream_start() {},

    stream_chunk(event) {
      updateStream(this, event, false)
    },

    stream_commit(event, ts) {
      updateStream(this, event, true, ts)
    },

    reasoning_start(event, ts) {
      this.ensureTurn(ts)
      const existing = this.find((item) => item.kind === "thinking" && item.streamId === event.stream_id)
      if (existing) return
      this.ensureHeader(ts)
      this.closeGroups()
      this.push({ kind: "thinking", streamId: event.stream_id, text: "", seconds: 0, done: false })
    },

    reasoning_chunk(event) {
      const item = this.find((entry) => entry.kind === "thinking" && entry.streamId === event.stream_id)
        || this.push({ kind: "thinking", streamId: event.stream_id, text: "", seconds: 0, done: false })
      item.text = event.append === true ? item.text + (event.text || "") : event.text || ""
      this.emit(item)
    },

    reasoning_commit(event) {
      const seconds = Number(event.duration_seconds) || 0
      let item = this.find((entry) => entry.kind === "thinking" && entry.streamId === event.stream_id)
      if (!item) item = this.push({ kind: "thinking", streamId: event.stream_id, text: "", seconds: 0, done: false })
      item.done = true
      item.seconds = seconds
      this.stats.reasoningSeconds += seconds
      this.emit(item)
    },

    message(event) {
      if (event.source === "notice") {
        this.push({ kind: "notice", level: "info", text: event.markdown || "" })
        return
      }
      if (String(event.markdown || "").trim() === lastAnswerText(this)) return
      addAnswer(this, event.markdown, { skill: event.source === "skill" })
    },

    final(event, ts) {
      // `shown`: the core says the stream already drew it, so there is no answer to add.
      const message = event.shown ? "" : String(event.message || "").trim()
      const shown = lastAnswer(this)
      // The runtime may append a line to the answer that already streamed (a
      // clean-up note); that is the same message, not a second one.
      if (shown && message.startsWith(shown.text.trim())) {
        if (message !== shown.text.trim()) {
          shown.text = message
          this.emit(shown)
        }
      } else if (message && message !== lastAnswerText(this)) {
        addAnswer(this, event.message)
      }
      if (event.closed) this.closedNotice = this.closedNotice || " "
      else if (event.paused) this.push({ kind: "status", tone: "muted", text: "Paused. Write a correction or “continue”." })
      else if (event.outcome === "incomplete") this.push({ kind: "status", tone: "warn", text: "Finished, but not done." })
      this.endTurn(ts)
    },

    turn_end(_event, ts) {
      this.endTurn(ts)
    },

    session_ended(event) {
      this.closedNotice = event.closed_notice || " "
    },

    step(event, ts) {
      const turn = this.ensureTurn(ts)
      this.stats.steps = Math.max(this.stats.steps, Number(event.step) || 0)
      // A step without `tool` is the model's words only.
      if (!event.tool) {
        if (event.user_message && event.user_message.trim() !== lastAnswerText(this)) addAnswer(this, event.user_message)
        return
      }
      this.ensureHeader(ts)
      const existing = this.findCall(event)
      let call = existing && existing.state === "writing" ? existing : null
      if (event.user_message && String(event.user_message).trim() && !call) {
        if (event.user_message.trim() !== lastAnswerText(this)) addAnswer(this, event.user_message)
      }
      const group = call ? call.group : this.groupFor(event.batch_id, ts)
      const fields = {
        callId: event.call_id || "",
        step: Number(event.step) || 0,
        kind: event.tool.kind || "other",
        tool: event.tool,
        state: "running",
      }
      if (call) {
        Object.assign(call, fields)
        if (call.callId) this.calls.set(call.callId, call)
        if (call.step) this.callsByStep.set(call.step, call)
      } else {
        call = this.newCall(group, fields)
        turn.calls += 1
      }
      this.emit(group)
    },

    call_begin(event, ts) {
      const turn = this.ensureTurn(ts)
      if (this.calls.has(event.call_id)) return
      this.ensureHeader(ts)
      const group = this.groupFor("", ts)
      this.newCall(group, {
        callId: event.call_id,
        kind: event.tool?.kind || "other",
        tool: event.tool || null,
        path: event.tool?.input?.path || "",
        state: "writing",
      })
      turn.calls += 1
      this.emit(group)
    },

    call_stream(event) {
      const call = this.calls.get(event.call_id)
      if (!call) return
      const field = event.field || "content"
      const current = call.writing[field] || ""
      // A delta at line 0 restarts the field only once text has passed line 0.
      const restart = Number(event.line) === 0 && current.includes("\n")
      call.writing[field] = (restart ? "" : current) + String(event.text || "")
      if (event.path) call.path = event.path
      this.emit(call.group)
    },

    action_output(event) {
      const call = this.findCall(event)
      if (!call) return
      call.live = event.output || ""
      this.emit(call.group)
    },

    action_result(event) {
      const call = this.findCall(event)
      if (!call) return
      call.state = event.ok ? "ok" : "failed"
      call.summary = event.summary || ""
      call.output = event.output || ""
      call.live = ""
      call.exitCode = event.exit_code ?? null
      if (event.path) call.path = event.path
      call.patch = event.patch || ""
      call.added = event.lines_added ?? null
      call.removed = event.lines_removed ?? null
      this.emit(call.group)
    },

    job_started(event, ts) {
      this.ensureTurn(ts)
      this.closeGroups()
      const job = { kind: "job", jobId: event.job_id, command: event.command || [], purpose: event.purpose || "", status: "running", output: "", exitCode: null }
      this.jobs.set(job.jobId, job)
      this.push(job)
    },

    job_output(event) {
      const job = this.jobs.get(event.job_id)
      if (!job) return
      job.output = event.output || ""
      this.emit(job)
    },

    job_finished(event) {
      let job = this.jobs.get(event.job_id) || this.find((item) => item.kind === "job" && item.jobId === event.job_id)
      if (!job) job = this.push({ kind: "job", jobId: event.job_id, command: [], purpose: "", status: "", output: "", exitCode: null })
      job.status = event.status || "exited"
      job.exitCode = event.exit_code ?? null
      job.output = event.output || job.output
      this.jobs.delete(event.job_id)
      this.emit(job)
    },

    skill(event) {
      const verb = event.state === "detached" ? "detached" : "attached"
      this.push({ kind: "notice", level: "info", text: `Skill “${event.name || event.skill}” ${verb}.` })
    },

    helper(event) {
      let item = this.helpers.get(event.agent_id)
      if (!item) {
        item = this.push({ kind: "helper", agentId: event.agent_id, state: "", task: "", summary: "", session: "", activity: "" })
        this.helpers.set(event.agent_id, item)
      }
      item.state = event.state || item.state
      item.task = event.task || item.task
      item.summary = event.summary || item.summary
      item.session = event.session || item.session
      this.emit(item)
    },

    helper_activity(event) {
      const item = this.helpers.get(event.agent_id)
      if (!item) return
      if (event.phase === "step") item.activity = event.tool ? [toolName(event.tool), event.tool.target].filter(Boolean).join(" ") : ""
      this.emit(item)
    },

    artifact(event) {
      this.closeGroups()
      this.push({ kind: "artifact", name: event.name || "", mime: event.mime || "", path: event.path || "", caption: event.caption || "", skill: event.skill || "", preview: event.preview || "" })
    },

    image_job(event) {
      let item = this.find((entry) => entry.kind === "image" && entry.imageId === event.image_id)
      if (!item) item = this.push({ kind: "image", imageId: event.image_id, state: "", name: "", prompt: "", error: "" })
      Object.assign(item, { state: event.state || "", name: event.name || item.name, prompt: event.prompt || item.prompt, error: event.error || "" })
      this.emit(item)
    },

    screen(event) {
      let item = this.find((entry) => entry.kind === "screen" && entry.screenId === event.screen_id)
      if (!item) item = this.push({ kind: "screen", screenId: event.screen_id, title: "", state: "", url: "", streamUrl: "" })
      Object.assign(item, { title: event.title || event.skill || "", state: event.state || "", url: event.url || "", streamUrl: event.stream_url || "" })
      this.emit(item)
    },

    usage(event) {
      this.stats.tokensIn += Number(event.input_tokens) || 0
      this.stats.tokensOut += Number(event.output_tokens) || 0
      this.stats.contextTokens = Number(event.context_tokens) || this.stats.contextTokens
      this.stats.contextLimit = Number(event.context_limit) || this.stats.contextLimit
      if (typeof event.cost_usd === "number") this.stats.costUsd += event.cost_usd
      else this.stats.costKnown = false
      this.emit({ kind: "stats" }, "stats")
    },

    context(event) {
      this.stats.contextTokens = Number(event.context_tokens) || 0
      this.stats.contextLimit = Number(event.context_limit) || this.stats.contextLimit
      this.emit({ kind: "stats" }, "stats")
    },
  }

  function updateStream(thread, event, committed, ts) {
    const piece = String(event.text || "")
    let item = thread.find((entry) => entry.kind === "assistant" && entry.streamId === event.stream_id)
    // A chunk with `append` is the next piece of the answer; without it (older cores, a commit) the whole answer.
    const text = item && !committed && event.append === true ? item.text + piece : piece
    if (!item) {
      // Empty text: nothing to draw yet (and an empty commit is end_session's hidden tag).
      if (!text.trim()) return
      thread.ensureTurn(ts)
      thread.closeGroups()
      item = thread.push({ kind: "assistant", text, streaming: !committed, streamId: event.stream_id })
      return
    }
    item.text = text
    item.streaming = !committed
    if (committed && !text.trim()) thread.remove(item)
    else thread.emit(item)
  }

  K.Thread = Thread
  K.EDIT_KINDS = EDIT_KINDS
  K.toolName = toolName
  K.toolLang = toolLang

  if (typeof module === "object" && module.exports) module.exports = { Thread, EDIT_KINDS }
})(typeof window !== "undefined" ? window : globalThis)
