"use strict"
// `/btw <question>` (UI_API.md section 7): the panel above the message box, one per session. UI state only:
// nothing of it enters the thread.

;(function defineBtw(root) {
  const K = (root.K = root.K || {})

  const UNFINISHED = new Set(["waiting", "streaming"])

  // The question of a "/btw" line, "" while none is written; null when the line is something else.
  function sideQuestion(text) {
    const match = /^\/(?:btw|иец)(?:\s+([\s\S]*))?$/i.exec(String(text).trim())
    return match ? (match[1] || "").trim() : null
  }

  const createSlot = () => ({ panel: null, unstarted: 0, seen: new Set() })

  // The id of an answer that is still being written and no longer wanted, else "".
  const unwanted = (panel) => (panel?.id && UNFINISHED.has(panel.status) ? panel.id : "")

  function ask(slot, question) {
    const stop = unwanted(slot.panel)
    slot.panel = { id: "", question, text: "", reason: "", status: "waiting" }
    slot.unstarted++
    return stop
  }

  function close(slot) {
    const stop = unwanted(slot.panel)
    slot.panel = null
    return stop
  }

  function move(panel, state, text) {
    if (state === "delta") {
      panel.text += text
      panel.status = "streaming"
      return
    }
    if (state === "done") panel.text = text
    if (state === "failed") panel.reason = text
    panel.status = state
  }

  // Folds a `btw` event or its `command_result` into the slot. Returns {stop: id} for an answer to stop,
  // {notice: message} for a refusal to show.
  function receive(slot, event) {
    const panel = slot.panel
    if (event.type === "btw" && event.state === "started") {
      if (!slot.unstarted) return {}
      slot.unstarted--
      slot.seen.add(event.btw_id)
      // Answers start in the order asked: with questions still to start, this one was replaced.
      if (slot.unstarted || !panel) return { stop: event.btw_id }
      panel.id = event.btw_id
      return {}
    }
    if (event.type === "btw") {
      if (panel?.id === event.btw_id) move(panel, event.state, event.text)
      return {}
    }
    const id = event.effects?.btw_id || ""
    if (id && panel?.id === id) {
      if (UNFINISHED.has(panel.status)) move(panel, event.ok ? "done" : event.message ? "failed" : "stopped", event.message)
      return {}
    }
    if (slot.seen.has(id)) return {}
    // It broke off after it had started: that result carries no id.
    if (!id && !event.ok && panel?.id && UNFINISHED.has(panel.status)) {
      move(panel, "failed", event.message)
      return {}
    }
    if (!slot.unstarted) return {}
    // It ended without ever starting: a missing program, one too old to know --btw.
    slot.unstarted--
    if (!slot.unstarted && panel && !panel.id) slot.panel = null
    return event.ok ? {} : { notice: event.message }
  }

  // The panels of every session asked in, drawn for the one that is open.
  // host: { send(workspace, session, question), stop(btwId), markdown(text) -> node, copy(text), toast(text) }
  class SidePanel {
    constructor(node, host) {
      const { h } = K
      this.host = host
      this.node = node
      this.slots = new Map()
      this.key = ""
      this.drawn = null
      this.queued = false
      this.question = h("span", { class: "btw-question" })
      this.copy = h("button", { class: "icon-btn small", type: "button", title: "Copy", "aria-label": "Copy", onclick: () => host.copy(this.panel().text) }, K.icon("copy", 15))
      const closeButton = h("button", { class: "icon-btn small", type: "button", title: "Close (Esc)", "aria-label": "Close", onclick: () => this.close() }, K.icon("x", 15))
      this.body = h("div", { class: "btw-body" })
      node.replaceChildren(
        h("div", { class: "btw-head" }, h("p", { class: "btw-line" }, h("span", { class: "btw-command" }, "/btw "), this.question), this.copy, closeButton),
        this.body,
      )
    }

    static keyOf(workspace, session) {
      return `${workspace}\u0000${session}`
    }

    slot(key) {
      if (!this.slots.has(key)) this.slots.set(key, createSlot())
      return this.slots.get(key)
    }

    panel() {
      return this.slots.get(this.key)?.panel || null
    }

    show(workspace, session) {
      const key = SidePanel.keyOf(workspace, session)
      if (key === this.key) return
      this.key = key
      this.draw()
    }

    ask(workspace, session, question) {
      this.show(workspace, session)
      const old = ask(this.slot(this.key), question)
      if (old) this.host.stop(old)
      this.host.send(workspace, session, question)
      this.draw()
    }

    // False when there was no panel to close.
    close() {
      if (!this.panel()) return false
      const id = close(this.slot(this.key))
      if (id) this.host.stop(id)
      this.draw()
      return true
    }

    receive({ workspace, session, event }) {
      const slot = this.slots.get(SidePanel.keyOf(workspace, session))
      if (!slot) return
      const outcome = receive(slot, event)
      if (outcome.stop) this.host.stop(outcome.stop)
      // The core's messages are "English / Русский"; this window is English.
      if (outcome.notice) this.host.toast(String(outcome.notice).split(" / ")[0])
      this.schedule()
    }

    // Deltas come many times a second; the panel is drawn once a frame.
    schedule() {
      if (this.queued) return
      this.queued = true
      root.requestAnimationFrame(() => {
        this.queued = false
        this.draw()
      })
    }

    draw() {
      const { h } = K
      const panel = this.panel()
      this.node.classList.toggle("is-hidden", !panel)
      if (!panel) {
        this.drawn = null
        return
      }
      const fresh = panel !== this.drawn
      const follow = this.body.scrollHeight - this.body.scrollTop - this.body.clientHeight < 40
      this.drawn = panel
      this.question.textContent = panel.question
      this.question.title = panel.question
      this.copy.disabled = !panel.text
      const parts = []
      if (panel.text) parts.push(this.host.markdown(panel.text))
      else if (UNFINISHED.has(panel.status)) parts.push(h("p", { class: "btw-note btw-thinking" }, "thinking…"))
      if (panel.status === "failed") parts.push(h("p", { class: "btw-note" }, String(panel.reason).split(" / ")[0]))
      if (panel.status === "stopped") parts.push(h("p", { class: "btw-note" }, "Stopped"))
      this.body.replaceChildren(...parts)
      if (fresh) this.body.scrollTop = 0
      else if (follow) this.body.scrollTop = this.body.scrollHeight
    }
  }

  K.sideQuestion = sideQuestion
  K.btwState = { createSlot, ask, close, receive }
  K.SidePanel = SidePanel
  if (typeof module === "object" && module.exports) module.exports = K
})(typeof window !== "undefined" ? window : globalThis)
