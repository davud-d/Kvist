import { Box, Static, Text, useApp, useInput, useStdout } from "ink"
import { writeFileSync } from "node:fs"
import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react"

import { CLASSIC_COMMAND, EFFORTS, FRONTENDS, FRONTEND_REQUEST_ID, MAX_VISIBLE_SUGGESTIONS, NAME_WIDTH, frontendOf, parseSlash, routeOf, sessionArgs, newPluginProblems, setConnectedServices, setPluginCommands, sideQuestion, suggest } from "../commands.js"
import { copyToClipboard } from "../clipboard.js"
import { restoreWindowTitle, setWindowTitle } from "../window-title.js"
import { KvistCore, type CoreCommand } from "../core.js"
import type { Pointer } from "../pointer.js"
import type { CoreEvent, JournalEvent } from "../protocol.js"
import { contextLabel, englishOnly } from "../format.js"
import { addInputHistory, inputHistory, sessionHistory } from "../session.js"
import { answerFromEnd, initialState, neighborsLabel, reduce, requestIsRussian, type State } from "../state.js"
import type { Starters } from "../starters.js"
import { ClaudePrompt } from "./skins/claude-code/dialogs.js"
import { ClaudeFooter, NoticeLine, nextMode, modeOf, type Mode } from "./skins/claude-code/chrome.js"
import { ClaudeScreen } from "./skins/claude-code/screen.js"
import { ClaudeItemView, FoldLine, WidthContext, collapse, type Entry } from "./skins/claude-code/items.js"
import { ClaudeLive, ClaudeLiveBottom } from "./skins/claude-code/live.js"
import { Pager, transcriptLines } from "./skins/claude-code/pager.js"
import { useWindowSize } from "./window-size.js"
import { BtwPanel, btwRows } from "./btw.js"
import { ViewContext } from "./context.js"
import { NoticeBar, InputBox } from "./input.js"
import { saveSnow, snowWanted } from "../snow-choice.js"
import { Snow } from "./snow.js"
import { welcomeSize } from "./skins/claude-code/mascot.js"
import { relaunchOf, remoteNotice, restartOf } from "../remote.js"
import { JobStrip, ScreenLine } from "./jobs.js"
import { ItemView } from "./skins/kvist/items.js"
import { Live } from "./skins/kvist/live.js"
import { Prompt } from "./prompts.js"
import { color, type Skin } from "./theme.js"

export interface AppProps {
  command: CoreCommand
  workspace: string
  provider?: string
  models?: { fast: string; smart: string }
  role: string
  approvalMode: string
  resume?: string
  // The earlier conversation of a session opened by `--session`, drawn once the core says hello.
  restored?: JournalEvent[]
  skin: Skin
  // Told the session that is on screen, so the launcher can point back to it on exit.
  onSession?: (name: string, russian: boolean) => void
  // `claude-full`: the claude skin on the alternate screen, with the mouse it owns (see pointer.ts).
  pointer?: Pointer | null
  // Requests offered to a person who has not sent one yet (null: none).
  starters?: Starters | null
}

const STOP_CONFIRM_MS = 3000
// How long the "press Ctrl+C again" warning stays, and so how long a second press counts.
const EXIT_WARNING_MS = 2000
const NOTICE_MS = 8000
// Two Esc presses this close ask for the undo list.
const DOUBLE_ESC_MS = 1500
const SWITCH_CODE = 64
// A window lower than this has no room for snow.
const SNOW_MIN_ROWS = 16
// Rows left to the welcome of the Ink skin, and the spare ones that keep the live region under the window's height
// (at that height Ink clears the whole screen on every frame, see commands.ts).
const INK_WELCOME_ROWS = 3
const SPARE_ROWS = 2

// Build is the only mode there is; the label is here so the line already has
// the shape it will keep when a second one exists.
function ModeLine({ model, role, effort }: { model: string; role: string; effort: string }) {
  const parts = ["Build", model, role, effort === "false" ? "no reasoning" : effort].filter(Boolean)
  return (
    <Box paddingX={2}>
      <Text color={color.dim} wrap="truncate-end">{parts.join(" · ")}</Text>
    </Box>
  )
}

function Footer({ running, armed, usage, version }: { running: boolean; armed: boolean; usage: { context: number; limit: number }; version?: string }) {
  const context = contextLabel(usage.context, usage.limit)
  // One row on any width: a wrapped footer is an unbudgeted row in the live frame.
  return (
    <Box justifyContent="space-between" paddingX={2}>
      {armed ? <Text color={color.warn} wrap="truncate-end">esc again to pause · ctrl+c stops all</Text> : running ? <Text color={color.dim} wrap="truncate-end">esc pause · ctrl+c stop all</Text> : <Text> </Text>}
      <Text wrap="truncate-end">
        {version ? <Text color={color.dim}>v{version}   </Text> : null}
        {context ? <Text color={color.dim}>{context}   </Text> : null}
        <Text>/</Text>
        <Text color={color.dim}> commands</Text>
      </Text>
    </Box>
  )
}

// One level up or down the effort scale, stopping at its ends; an unknown level starts from medium.
export function stepEffort(effort: string, step: 1 | -1): string {
  // "persistent" is costly and unattended: chosen by name with /effort, never reached by stepping.
  if (effort === "persistent") return step < 0 ? "max" : effort
  const steps = EFFORTS.filter((level) => level !== "persistent")
  const at = (steps as readonly string[]).indexOf(effort)
  const from = at < 0 ? steps.indexOf("medium") : at
  return steps[Math.max(0, Math.min(steps.length - 1, from + step))]!
}

function initialEffort(): string {
  const value = process.env.AGENT_REASONING_EFFORT ?? ""
  return (EFFORTS as readonly string[]).includes(value) ? value : ""
}

const CLASSIC_NOTE = `Available in Classic Legacy: ${CLASSIC_COMMAND}`

const helpText = () => [
  ...suggest("/").map((c) => `/${c.name.padEnd(NAME_WIDTH)} ${c.hint}`),
  "",
  "enter send · esc esc stop a run · ctrl+d quit",
].join("\n")

export function App(props: AppProps) {
  const { exit } = useApp()
  const { columns, rows } = useWindowSize()
  const { stdout } = useStdout()
  // `/snow` and the season; the box is told apart from the feed, since typing hides the snow and an erased line brings it back.
  const [snowOn, setSnowOn] = useState(() => snowWanted())
  const [boxEmpty, setBoxEmpty] = useState(true)
  const [leaving, setLeaving] = useState(false)
  // Only the full screen redraws what it has shown; the inline skins print each item once.
  const [state, dispatch] = useReducer(reduce, undefined, () => initialState(initialEffort(), props.skin === "claude", !props.pointer))
  const [mentions, setMentions] = useState<string[]>([])
  const [history, setHistory] = useState<string[]>([])
  // Typed lines of earlier runs are read from the core; starters wait for them so they do not
  // flash up for a person who already has a history.
  const [historyRead, setHistoryRead] = useState(false)
  const [stopArmedAt, setStopArmedAt] = useState(0)
  // A first Ctrl+C or Ctrl+D at the idle prompt only warns, naming the key; the ref lets a second press
  // in the same key chunk see it. Only the same key confirms.
  const [exitWarning, setExitWarning] = useState<"C" | "D" | null>(null)
  const exitArmed = useRef<"C" | "D" | null>(null)
  // The claude skin's line above the input: a notice of the core, until it is old.
  const [notice, setNotice] = useState<{ text: string; level: "info" | "warn" | "error" } | null>(null)
  // Ctrl+O in the claude skin: the whole session as a transcript.
  const [pager, setPager] = useState<string[] | null>(null)
  // What was typed while a turn ran, sent one by one when it ends.
  const [queued, setQueued] = useState<string[]>([])
  // The mode the person asked for with shift+tab; it is sent once no turn is running (commands wait for the turn's end).
  const [wantedMode, setWantedMode] = useState<Mode | null>(null)
  // An effort picked with Shift+↑/↓: sent when no turn runs, the core taking no command during one.
  const [wantedEffort, setWantedEffort] = useState<string | null>(null)
  // When the effort was last changed from the keyboard: the line above the box shows it for a while.
  const [effortChangedAt, setEffortChangedAt] = useState(0)
  const silent = useRef<{ steps: string[][]; active: boolean }>({ steps: [], active: false })
  const lastEscape = useRef(0)
  const denied = useRef(new Set<number>())
  const inputBox = useRef<{ text: string; clear: () => void } | null>(null)
  const core = useRef<KvistCore | null>(null)
  // What a `relaunch` from the core does (set where `switchRemote` is defined).
  const relaunchRef = useRef<(choice: string) => void>(() => {})
  const stateRef = useRef(state)
  stateRef.current = state

  const note = useCallback((text: string, tone: "info" | "warn" | "error" = "info") => dispatch({ type: "note", tone, text }), [])

  useEffect(() => {
    void inputHistory(props.command, props.workspace).then((entries) => {
      setHistory((typed) => [...entries, ...typed])
      setHistoryRead(true)
    })
  }, [props.command, props.workspace])

  useEffect(() => {
    const instance = new KvistCore(props.command)
    core.current = instance
    // Switching to a session that already has a feed: the reducer has emptied the screen,
    // and the session's own journal fills it back in.
    const redrawSession = async (event: Extract<CoreEvent, { type: "command_result" }>) => {
      const name = event.effects?.session
      if (!event.ok || event.effects?.changed !== true || event.name === "new" || typeof name !== "string") return
      const history = await sessionHistory(props.command, props.workspace, name)
      if (!history.ok || history.events.length === 0 || stateRef.current.running) return
      dispatch({ type: "restore", events: history.events, banner: true })
      dispatch({ type: "note", tone: "info", text: englishOnly(event.message) })
    }
    // A mode switched from the keyboard answers silently: only the footer changes, and the next step is sent.
    const nextSilentStep = (event: Extract<CoreEvent, { type: "command_result" }>) => {
      silent.current.active = false
      dispatch({ type: "effects", effects: event.effects ?? {} })
      const [next, ...rest] = silent.current.steps
      if (!event.ok || !next) {
        silent.current.steps = []
        setWantedEffort(null)
        return setWantedMode(null)
      }
      silent.current = { steps: rest, active: true }
      instance.sendCommand(next[0]!, next.slice(1))
    }
    let resumeAfterQuestion = false
    let resumeStarted = false
    let restoredDrawn = false
    // Behind the native gateway a second hello or manifest can follow the first: it is applied again, never drawn twice.
    const shownProblems = new Set<string>()
    instance.on("event", (event: CoreEvent) => {
      if (event.type === "command_result" && silent.current.active && (event.name === "mode" || event.name === "permissions" || event.name === "effort")) return nextSilentStep(event)
      // The claude skin shows a notice on the line above its input instead of in the feed.
      if (event.type === "notice" && props.skin === "claude") {
        setNotice({ text: event.text, level: event.level ?? "info" })
        return
      }
      if (event.type === "manifest") {
        const visible = new Set(event.slash_commands.map((command) => command.name))
        setConnectedServices(["gmail", "telegram"].filter((name) => !visible.has(name)))
        setMentions(event.mentions ?? [])
        setPluginCommands(event.plugin_commands ?? [])
        for (const problem of newPluginProblems(event.plugin_problems, shownProblems)) note(`Plugin skipped: ${problem}`, "warn")
      }
      if (event.type === "command_result" && event.ok && Array.isArray(event.effects?.connected_services)) {
        setConnectedServices(event.effects.connected_services as string[])
      }
      dispatch({ type: "event", event })
      if (event.type === "hello" && props.restored?.length && !restoredDrawn) {
        restoredDrawn = true
        dispatch({ type: "restore", events: props.restored, banner: true })
      }
      // A foreign `.kvist` is asked about first: the resume turn starts when the real session is named, not at the early hello.
      if (event.type === "hello" && props.resume !== undefined) {
        if (event.state_pending) resumeAfterQuestion = true
        else if (!resumeStarted) {
          resumeStarted = true
          dispatch({ type: "resume_start" })
        }
      } else if (event.type === "session" && resumeAfterQuestion) {
        resumeAfterQuestion = false
        resumeStarted = true
        dispatch({ type: "resume_start" })
      }
      if (event.type === "command_result") {
        void redrawSession(event)
        const relaunch = relaunchOf(event.effects)
        if (relaunch) relaunchRef.current(relaunch.switch)
        const restart = restartOf(event.effects)
        if (restart) relaunchRef.current(restart)
      }
    })
    instance.on("diagnostic", (text: string) => dispatch({ type: "event", event: { type: "debug", message: text.trim() } }))
    instance.on("fault", (error: Error) => note(error.message, "error"))
    instance.on("exit", ({ code, expected }: { code: number | null; expected: boolean }) => dispatch({ type: "core_exit", expected, code }))
    instance.start({
      workspace: props.workspace,
      role: props.role,
      approvalMode: props.approvalMode,
      resume: props.resume,
      provider: props.provider,
      models: props.models,
    })
    return () => void instance.stop()
  }, [props, note])

  const quit = useCallback(async () => {
    // The last frame stays in the scrollback: it must not keep an empty sky.
    setLeaving(true)
    await core.current?.stop()
    exit()
  }, [exit])

  const sendCommand = useCallback((name: string, args: string[]) => {
    if (stateRef.current.running || stateRef.current.command) return note("Wait for the current run to finish.", "warn")
    try {
      core.current?.sendCommand(name, args)
      // `resume` is a turn of the agent, not a wizard: the core answers it with
      // the turn's events and `turn_end`, never with `command_result`.
      dispatch(name === "resume" ? { type: "resume_start" } : { type: "command_start", name })
    } catch (error) {
      note(error instanceof Error ? error.message : String(error), "error")
    }
  }, [note])

  // `council` and `best-of` are turns that a command starts: shown as a request, running (and stoppable with
  // Ctrl+C) until `turn_end`; a refusal comes back as a lone `command_result`.
  const sendTurnCommand = useCallback((name: string, args: string[], text: string) => {
    if (stateRef.current.running || stateRef.current.command) return note("Wait for the current run to finish.", "warn")
    try {
      core.current?.sendCommand(name, args)
      dispatch({ type: "turn_command_start", name, text })
    } catch (error) {
      note(error instanceof Error ? error.message : String(error), "error")
    }
  }, [note])

  // `/btw` goes at any moment: the core answers it beside whatever runs, so nothing here waits or locks.
  const askAside = useCallback((question: string) => {
    try {
      core.current?.sendCommand("btw", question ? [question] : [])
    } catch (error) {
      note(error instanceof Error ? error.message : String(error), "error")
    }
  }, [note])

  const closeBtw = useCallback(() => {
    const btw = stateRef.current.btw
    if (btw?.state === "answering") core.current?.stopBtw(btw.id)
    dispatch({ type: "btw_close" })
  }, [])

  // The launcher checks the server (and offers to install the service there), then starts this
  // interface again with the core on it, or on this machine for "local".
  const switchRemote = useCallback((choice: string) => {
    const target = process.env.KVIST_SWITCH_FILE
    if (!target) return note("Switching needs Kvist to be started through its launcher (kvist or python -m kernel).", "warn")
    try {
      writeFileSync(target, `${frontendOf(props.skin)}\n\n${choice}`, "utf8")
    } catch (error) {
      return note(`Could not record the choice: ${error instanceof Error ? error.message : String(error)}`, "error")
    }
    process.exitCode = SWITCH_CODE
    void quit()
  }, [note, quit, props.skin, props.pointer])

  const runLocal = useCallback((name: string, args: string[]) => {
    switch (name) {
      case "help":
        return note(helpText())
      case "quit":
        return void quit()
      case "clear":
        // Full screen: through the pointer, which then knows to repaint every row.
        ;(props.pointer?.stdout ?? process.stdout).write("\x1b[2J\x1b[3J\x1b[H")
        // The claude skin starts over with its welcome block.
        return props.skin === "claude" ? dispatch({ type: "restore", events: [], banner: true }) : dispatch({ type: "clear" })
      case "debug":
        return dispatch({ type: "toggle_debug" })
      case "snow": {
        const on = !snowWanted()
        try {
          saveSnow(on)
        } catch (error) {
          return note(`Could not save the choice: ${error instanceof Error ? error.message : String(error)}`, "error")
        }
        setSnowOn(on)
        return note(on ? "Snow is on: it falls while the screen is empty (/clear or /new)." : "Snow is off. /snow brings it back.")
      }
      case "copy": {
        const fromEnd = Math.max(1, Number.parseInt(args[0] ?? "1", 10) || 1)
        const text = answerFromEnd(stateRef.current.items, fromEnd)
        if (!text) return note("No answer to copy yet.", "warn")
        const { chars } = copyToClipboard(text)
        return note(`Copied ${chars} character${chars === 1 ? "" : "s"} to the clipboard.`)
      }
      case "tui":
        // A local dialog: it is answered here, never sent to the core.
        return dispatch({
          type: "event",
          event: {
            type: "input_request",
            request_id: FRONTEND_REQUEST_ID,
            kind: "choice",
            title: "Terminal interface",
            body: "",
            help_text: "The choice is saved and used from the next launch.",
            options: FRONTENDS.map(({ value, label, description }) => ({ value, label, description })),
            current_value: frontendOf(props.skin),
          },
        })
    }
  }, [note, quit, props.skin])

  relaunchRef.current = switchRemote

  const switchFrontend = useCallback((value: string) => {
    if (value === frontendOf(props.skin)) return
    const target = process.env.KVIST_SWITCH_FILE
    if (!target) return note("Switching needs Kvist to be started through its launcher (kvist or python -m kernel).", "warn")
    try {
      writeFileSync(target, value, "utf8")
    } catch (error) {
      return note(`Could not record the choice: ${error instanceof Error ? error.message : String(error)}`, "error")
    }
    // The launcher reads the file, saves the preference and starts that interface.
    process.exitCode = SWITCH_CODE
    void quit()
  }, [note, quit, props.skin])

  const runCommand = useCallback((text: string) => {
    const parsed = parseSlash(text)
    if (!parsed) return
    const { name, args } = parsed
    switch (routeOf(name)) {
      case "local":
        return runLocal(name, args)
      case "core":
        return sendCommand(name, name === "session" ? sessionArgs(args) : name === "new" ? args.slice(0, 1) : args)
      case "turn":
        return sendTurnCommand(name, args, text.trim())
      case "side":
        return askAside(sideQuestion(text))
      case "classic":
        return note(CLASSIC_NOTE, "warn")
      default:
        return note(`Unknown command /${name}. Try /help.`, "warn")
    }
  }, [runLocal, sendCommand, sendTurnCommand, askAside, note])

  const submit = useCallback((raw: string, shown: string = raw) => {
    const text = raw.trim()
    if (!text) return
    setHistory((old) => [...old, shown])
    void addInputHistory(props.command, props.workspace, shown)
    // A message written while a turn runs waits for its end; a command would be refused, so it is run (and told so) now.
    if (props.skin === "claude" && (stateRef.current.running || stateRef.current.command) && !text.startsWith("/")) return setQueued((waiting) => [...waiting, raw])
    // A "goal" command is an ordinary request the core expands itself.
    if (text.startsWith("/") && routeOf(parseSlash(text)?.name ?? "") !== "goal") {
      // The reply of a command hangs off its echo, as in Claude Code; a turn command shows its own request, and
      // `/btw` has its panel.
      const route = routeOf(parseSlash(text)?.name ?? "")
      if (props.skin === "claude" && route !== "turn" && route !== "side") dispatch({ type: "echo", text })
      return void runCommand(text)
    }
    try {
      core.current?.send(text)
      dispatch({ type: "submit", text: shown.trim(), request: text })
    } catch (error) {
      note(error instanceof Error ? error.message : String(error), "error")
    }
  }, [runCommand, note, props.skin, props.command, props.workspace])

  const answer = useCallback((value: boolean | string | null | { approved: boolean; remember: boolean }) => {
    const request = stateRef.current.pending
    if (!request) return
    if (request.request_id === FRONTEND_REQUEST_ID) {
      dispatch({ type: "answered" })
      return typeof value === "string" ? switchFrontend(value) : undefined
    }
    const turnedDown = value === false || (typeof value === "object" && value !== null && "approved" in value && !value.approved)
    const waiting = stateRef.current.inflight.at(-1)
    if (turnedDown && waiting && request.kind === "confirm") denied.current.add(waiting.step)
    if (typeof value === "object" && value !== null && "approved" in value && "remember" in value) {
      core.current?.respond(request.request_id, value.approved, value.remember)
    } else {
      core.current?.respond(request.request_id, value)
    }
    dispatch({ type: "answered" })
  }, [switchFrontend])

  // The turn is over: what was written meanwhile goes first, then a mode the person asked for.
  const idle = !state.running && state.command === null && state.pending === null
  useEffect(() => {
    if (props.skin !== "claude" || !idle || state.closed !== null || state.observer !== null || state.remote !== null) return
    if ((wantedMode !== null || wantedEffort !== null) && !silent.current.active) {
      const current = modeOf(stateRef.current.info)
      const steps: string[][] = []
      if (wantedMode !== null && current === "auto" && wantedMode !== "auto") steps.push(["permissions", "auto", "off"])
      if (wantedMode === "auto") steps.push(["permissions", "auto", "on"])
      else if (wantedMode !== null && current !== wantedMode) steps.push(["mode", wantedMode])
      if (wantedEffort !== null && wantedEffort !== stateRef.current.effort) steps.push(["effort", wantedEffort])
      const [first, ...rest] = steps
      if (!first) {
        setWantedEffort(null)
        return setWantedMode(null)
      }
      silent.current = { steps: rest, active: true }
      core.current?.sendCommand(first[0]!, first.slice(1))
      return
    }
    const [next, ...rest] = queued
    if (next === undefined || silent.current.active) return
    setQueued(rest)
    submit(next)
  }, [idle, queued, wantedMode, wantedEffort, props.skin, submit, state.closed, state.observer, state.remote])

  // The Ink skin takes only a `/btw` line while a turn runs; anything else stays in the box.
  const takenWhileBusy = (line: string) => {
    if (!stateRef.current.running || routeOf(parseSlash(line.trim())?.name ?? "") === "side") return true
    note("Wait for the current run to finish.", "warn")
    return false
  }

  // Ctrl+C stops everything the task runs; Escape (twice) pauses it and keeps its state.
  const stop = () => {
    setQueued([])
    dispatch({ type: "interrupt" })
    core.current?.cancel()
  }

  const pause = () => {
    core.current?.pause()
  }

  // /memory meet sends many requests one after another; stopped, it offers what it has found by then.
  const stopReading = (command: string) => {
    if (command === "memory") core.current?.cancel()
  }

  // The claude skin asks for a second press, as Claude Code does, so a stray one costs nothing.
  const askToExit = (letter: "C" | "D") => {
    if (props.skin !== "claude" || exitArmed.current === letter) return void quit()
    exitArmed.current = letter
    setExitWarning(letter)
  }

  useInput((input, key) => {
    const current = stateRef.current
    if (props.skin === "claude" && pager) return
    // Escape closes the `/btw` panel and leaves the turn alone.
    if (key.escape && btwShown(current)) return closeBtw()
    if (input === "d" && key.ctrl && !current.running && !current.pending) return askToExit("D")
    if (props.skin === "claude" && key.ctrl && input === "o" && !current.pending) {
      return setPager(transcriptLines(current.items, view, current, Math.max(20, columns - 1), current.showDebug))
    }
    if (props.skin === "claude" && key.tab && key.shift && !current.pending && current.closed === null && current.observer === null) {
      return setWantedMode((wanted) => nextMode(wanted ?? modeOf(current.info)))
    }
    if (props.skin === "claude" && key.shift && (key.upArrow || key.downArrow) && !current.pending && current.closed === null && current.observer === null) {
      setEffortChangedAt(Date.now())
      return setWantedEffort((wanted) => stepEffort(wanted ?? current.effort, key.upArrow ? 1 : -1))
    }
    if (key.ctrl && input === "c") {
      // The claude box clears what is typed before Ctrl+C means anything else.
      if (props.skin === "claude" && inputBox.current?.text && !current.running && !current.pending) return inputBox.current.clear()
      // A command is not a turn: there is nothing to cancel in the core but a long reading, and
      // quitting would take the whole process down with it.
      if (current.command) return current.pending ? answer(null) : stopReading(current.command)
      if (current.running) return stop()
      return askToExit("C")
    }
    if (key.escape && current.command && !current.pending) return stopReading(current.command)
    if (key.escape && stateRef.current.running && !stateRef.current.pending && props.skin === "claude") return pause()
    if (key.escape && stateRef.current.running && !stateRef.current.pending) {
      const now = Date.now()
      if (now - stopArmedAt < STOP_CONFIRM_MS) {
        setStopArmedAt(0)
        return pause()
      }
      setStopArmedAt(now)
    }
  })

  useEffect(() => {
    if (!stopArmedAt) return
    const timer = setTimeout(() => setStopArmedAt(0), STOP_CONFIRM_MS)
    return () => clearTimeout(timer)
  }, [stopArmedAt])

  useEffect(() => {
    if (!exitWarning) return
    const timer = setTimeout(() => {
      exitArmed.current = null
      setExitWarning(null)
    }, EXIT_WARNING_MS)
    return () => clearTimeout(timer)
  }, [exitWarning])

  const russianSession = props.skin === "claude" ? false : requestIsRussian(state)
  useEffect(() => {
    if (state.info.session) props.onSession?.(state.info.session, russianSession)
  }, [state.info.session, russianSession, props])

  useEffect(() => {
    setWindowTitle(state.info.title)
  }, [state.info.title])

  useEffect(() => () => restoreWindowTitle(), [])

  const claude = props.skin === "claude"
  // The role the router picked belongs to the turn that is running; between turns the footer
  // shows the configured one again (usually "auto").
  const configuredRole = state.info.role || props.role
  const role = state.running ? (state.info.routedRole ?? configuredRole) : configuredRole
  const armed = stopArmedAt > 0
  const aside = btwShown(state)
  // The claude skin speaks English only.
  const russian = props.skin === "claude" ? false : requestIsRussian(state)
  const view = { workspace: props.workspace, info: state.info, effort: state.effort, russian, denied: denied.current, pointer: props.pointer ?? null }

  useEffect(() => {
    const pointer = props.pointer
    if (!pointer) return
    return pointer.onCopied(({ chars }) => {
      setNotice({ text: `Copied ${chars} character${chars === 1 ? "" : "s"}`, level: "info" })
    })
  }, [props.pointer])

  useEffect(() => {
    if (!effortChangedAt) return
    const timer = setTimeout(() => setEffortChangedAt(0), NOTICE_MS)
    return () => clearTimeout(timer)
  }, [effortChangedAt])

  useEffect(() => {
    if (!notice) return
    const timer = setTimeout(() => setNotice(null), NOTICE_MS)
    return () => clearTimeout(timer)
  }, [notice])

  // The claude skin prints what is settled into the scrollback and keeps the rest in its live region: the trailing
  // fold of a running turn may still grow, so it waits there.
  const entries = useMemo(() => (claude ? collapse(state.items, state.showDebug).filter((entry) => printed(entry, state.showDebug)) : []), [claude, state.items, state.showDebug])
  const trailing = entries.at(-1)
  const held = claude && state.running && trailing && "fold" in trailing ? trailing : null
  const settled = held ? entries.slice(0, -1) : entries
  // The welcome block names the model, which is known once the core has said hello.
  const welcomed = state.info.model !== "" || state.info.provider !== "" || settled.length > 1
  const shown = useRef<Entry[]>([])
  // While the transcript is open the scrollback is not touched: what arrives meanwhile is printed after it closes.
  if (!pager) shown.current = welcomed ? settled : []

  // Snow falls while there is nothing to read: only the welcome on the screen and nothing asked.
  const untouched = claude ? entries.every((entry) => "item" in entry && entry.item.kind === "banner") : state.items.every((item) => item.kind === "banner")
  const waiting = idle && state.btw === null && state.closed === null && state.observer === null && state.remote === null && !pager && !leaving
  const sky = snowOn && untouched && waiting && stdout.isTTY === true && rows >= SNOW_MIN_ROWS
  const snow = sky && boxEmpty ? <Snow hint="/snow to turn off" /> : null
  // Inline, the sky keeps its room while a line is typed, so the input does not jump; the first message takes it away.
  const skyRows = sky ? rows - (claude ? welcomeSize().rows : INK_WELCOME_ROWS) - SPARE_ROWS : 0

  if (claude) {
    const runningJobs = state.jobs.filter((job) => job.status === "running").length
    const mode = wantedMode ?? modeOf(state.info)
    const footer = <ClaudeFooter mode={mode} running={state.running} jobs={runningJobs} nearby={neighborsLabel(state.neighbors, russian)} exitWarning={exitWarning} russian={russian} />
    const showEffort = !state.items.some((item) => item.kind === "user") || effortChangedAt > 0
    const above = <NoticeLine notice={notice} effort={showEffort ? (wantedEffort ?? state.effort) : ""} usage={state.usage} columns={columns} russian={russian} />
    const claudeInput = state.remote ? (
      <NoticeBar notice={remoteNotice(state.remote, russian)} active={false} caption={footer} onEnter={() => {}} />
    ) : state.observer !== null ? (
      <NoticeBar notice={state.observer} active onEnter={() => core.current?.takeOver()} caption={footer} />
    ) : state.pending ? (
      <>
        {above}
        <ClaudePrompt
          key={state.pending.request_id}
          request={state.pending}
          onAnswer={answer}
          onMode={(next) => setWantedMode(next)}
          description={state.inflight.at(-1)?.tool.purpose}
          russian={russian}
        />
      </>
    ) : aside ? (
      <BtwPanel btw={aside} />
    ) : state.closed !== null ? (
      <NoticeBar notice={state.closed} active={!state.running && !state.command} caption={footer} onEnter={() => sendCommand("new", [])} />
    ) : (
      <InputBox mentions={mentions}
        active={!state.command}
        running={state.running}
        history={history}
        placeholder={queued.length > 0 ? (russian ? "Нажми ↑, чтобы изменить сообщение в очереди" : "Press up to edit queued messages") : undefined}
        starters={historyRead && history.length === 0 && !state.items.some((item) => item.kind === "user") ? props.starters : null}
        caption={footer}
        above={above}
        workspace={props.workspace}
        russian={russian}
        controlRef={inputBox}
        onEmpty={setBoxEmpty}
        recallQueued={() => {
          const last = queued.at(-1)
          if (last === undefined) return null
          setQueued((waiting) => waiting.slice(0, -1))
          return last
        }}
        onEscapeEmpty={() => {
          const now = Date.now()
          if (now - lastEscape.current <= DOUBLE_ESC_MS) {
            lastEscape.current = 0
            return sendCommand("revert", [])
          }
          lastEscape.current = now
          setNotice({ text: russian ? "Esc ещё раз — откатить изменения" : "Press Esc again to undo changes", level: "info" })
        }}
        onSubmit={submit}
      />
    )
    // What the panel takes, the streamed answer above it gives up.
    const liveRows = aside ? rows - btwRows(rows) : rows
    const live = <ClaudeLive state={state} held={held?.fold ?? null} queued={queued} rows={liveRows} effort={state.effort} paused={state.taskState === "pause_requested"} />
    if (props.pointer) {
      const followKey = state.items.filter((item) => item.kind === "user").length + queued.length
      return (
        <ViewContext.Provider value={view}>
          <WidthContext.Provider value={columns}>
            {pager ? (
              <>
                {/* The transcript draws over the whole screen; Ink's frame stays blank and still meanwhile. */}
                <Box height={rows} />
                <Pager lines={pager} russian={russian} columns={columns} rows={rows} screen={props.pointer.stdout} onClose={() => setPager(null)} />
              </>
            ) : (
              <ClaudeScreen
                pointer={props.pointer}
                followKey={followKey}
                russian={russian}
                behind={snow}
                bottom={
                  <>
                    <ClaudeLiveBottom state={state} queued={queued} effort={state.effort} paused={state.taskState === "pause_requested"} />
                    <ScreenLine screen={state.screen} russian={russian} />
                    {claudeInput}
                  </>
                }
              >
                {(welcomed ? settled : []).map((entry) => (
                  <Box key={entry.key} flexDirection="column">
                    {"item" in entry ? <ClaudeItemView item={entry.item} showDebug={state.showDebug} /> : <FoldLine fold={entry.fold} />}
                  </Box>
                ))}
                <ClaudeLive state={state} held={held?.fold ?? null} queued={queued} rows={liveRows} effort={state.effort} paused={state.taskState === "pause_requested"} pinned />
              </ClaudeScreen>
            )}
          </WidthContext.Provider>
        </ViewContext.Provider>
      )
    }
    return (
      <ViewContext.Provider value={view}>
        <WidthContext.Provider value={columns}>
          <Static key={state.epoch} items={shown.current}>
            {(entry) => (
              <Box key={entry.key} flexDirection="column">
                {"item" in entry ? <ClaudeItemView item={entry.item} showDebug={state.showDebug} /> : <FoldLine fold={entry.fold} />}
              </Box>
            )}
          </Static>
          {pager ? (
            <Pager lines={pager} russian={russian} columns={columns} rows={rows} onClose={() => setPager(null)} />
          ) : (
            <Box flexDirection="column" minHeight={skyRows}>
              {sky ? <Box flexGrow={1}>{snow}</Box> : null}
              {live}
              <ScreenLine screen={state.screen} russian={russian} />
              {claudeInput}
            </Box>
          )}
        </WidthContext.Provider>
      </ViewContext.Provider>
    )
  }

  const jobs = (
    <>
      <ScreenLine screen={state.screen} russian={russian} />
      <JobStrip jobs={state.jobs} russian={russian} />
    </>
  )
  const caption = <ModeLine model={state.info.model} role={role} effort={state.effort} />
  const input = state.remote ? (
    <NoticeBar notice={remoteNotice(state.remote, russian)} active={false} caption={caption} onEnter={() => {}} />
  ) : state.observer !== null ? (
    // Dialogs of a session another frontend drives are the driver's to answer.
    <NoticeBar notice={state.observer} active onEnter={() => core.current?.takeOver()} caption={caption} />
  ) : state.pending ? (
    <Prompt key={state.pending.request_id} request={state.pending} onAnswer={answer} />
  ) : aside ? (
    <BtwPanel btw={aside} />
  ) : state.closed !== null ? (
    // Enter takes the same way as /new.
    <NoticeBar notice={state.closed} active={!state.running && !state.command} caption={caption} onEnter={() => sendCommand("new", [])} />
  ) : (
    <InputBox mentions={mentions}
      active={!state.command}
      accepts={takenWhileBusy}
      history={history}
      placeholder={state.command ? `running /${state.command}…` : state.running ? "working…" : "Ask Kvist, or / for commands"}
      starters={historyRead && history.length === 0 && !state.items.some((item) => item.kind === "user") ? props.starters : null}
      caption={caption}
      onEmpty={setBoxEmpty}
      onSubmit={submit}
    />
  )

  return (
    <ViewContext.Provider value={view}>
      <Static key={state.epoch} items={state.items}>
        {(item) => (
          <Box key={item.id} flexDirection="column">
            <ItemView item={item} showDebug={state.showDebug} />
          </Box>
        )}
      </Static>
      <Box flexDirection="column" minHeight={skyRows}>
        {sky ? <Box flexGrow={1}>{snow}</Box> : null}
        {/* A panel below, or the command menu of a line being typed, takes its rows from the streamed answer. */}
        <Live state={state} rows={rows - (aside ? btwRows(rows) : boxEmpty ? 0 : MAX_VISIBLE_SUGGESTIONS + 1)} />
        {jobs}
        {input}
        {/* Under the panel its keys would be wrong: Escape closes it. */}
        {aside ? null : <Footer running={state.running} armed={armed} usage={state.usage} version={state.info.kvistVersion} />}
      </Box>
    </ViewContext.Provider>
  )
}

// The `/btw` panel, unless something that needs the person stands in its place; it comes back after.
function btwShown(state: State): State["btw"] {
  return state.pending === null && state.remote === null && state.observer === null ? state.btw : null
}

// What an entry of the claude skin draws; reasoning and hidden debug notes draw nothing.
function printed(entry: Entry, showDebug: boolean): boolean {
  if (!("item" in entry)) return true
  const { item } = entry
  if (item.kind === "thought") return false
  if (item.kind === "note") return item.skill !== true && (item.tone !== "debug" || showDebug)
  return true
}
