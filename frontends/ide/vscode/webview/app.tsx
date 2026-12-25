import workspaceMark from "../../../gui/electron-legacy/renderer/kvist-mark.svg"
import { readImages, imageGoal, MAX_IMAGES, type ImageAttachment } from "../../../gui/electron-legacy/renderer/image-attachments.js"
import { FolderOpen, History } from "lucide-preact"
import { useEffect, useMemo, useReducer, useRef, useState } from "preact/hooks"

import { ALL_COMMANDS, parseSlash, routeOf, sessionArgs, sideQuestion, suggest } from "../../../tui/ink/commands"
import { contextLabel, formatSeconds, formatTokens, outputLines } from "../../../tui/ink/format"
import { exploreSummary, initialState, lastInflight, neighborsLabel, reduce, requestIsRussian } from "../../../tui/ink/state"
import { relaunchOf, remoteNotice } from "../../../tui/ink/remote"
import { findProvider, type ConfigInfo, type ProviderInfo, type SessionInfo, type ToWebview } from "../src/messages"
import { BtwCard } from "./btw"
import { Dialog, type Answer } from "./dialog"
import { FirstRun, type ModelListState } from "./firstRun"
import { CursorGlow } from "./glow"
import { Home } from "./home"
import { Icon, Ring } from "./icons"
import { KvistMark } from "./mark"
import { JobStrip, ScreenStrip } from "./jobs"
import { plainStatus } from "./jobText"
import { opensNewSession } from "./closed"
import { onMessage, post } from "./host"
import { Markdown } from "./markdown"
import { NO_METRICS, shortSeconds, trackMetrics, type TurnMetrics } from "./metrics"
import { RecentSessions } from "./sessions"
import { Settings } from "./settings"
import { SettingsPage } from "./settingsPage"
import { ActivityGroup, isActivity, type ActivityItem } from "./activity"
import { RussianContext } from "./lang"
import { ShellCard, Thinking, TranscriptItem, Working, commandLine } from "./transcript"
import { toolLabel, toolName } from "../../../tui/ink/toolview"

// The terminal-only commands make no sense inside an editor panel.
const PANEL_COMMANDS = ALL_COMMANDS.filter((command) => command.name !== "tui" && command.name !== "quit")
// What is taken while something runs too (`/btw`).
const SIDE_COMMANDS = PANEL_COMMANDS.filter((command) => command.route === "side")
const workspacePage = document.getElementById("root")?.dataset.layout === "workspace"
const logoUrl = workspacePage ? workspaceMark : document.getElementById("root")?.dataset.logo ?? ""
const projectName = document.getElementById("root")?.dataset.project ?? ""
// The IDE page has no language setting of its own; the page follows the IDE's locale.
const russianUi = /^ru/i.test(navigator.language)
const STARTERS = ["Explain this project", "Review my uncommitted changes", "Find and fix failing tests"]
const HELP = PANEL_COMMANDS.map((command) => `/${command.name} — ${command.hint}`).join("\n")

export function App() {
  const [state, dispatch] = useReducer(reduce, undefined, () => initialState())
  const [view, setView] = useState<"chat" | "settings">("chat")
  const [config, setConfig] = useState<ConfigInfo | null>(null)
  const [sessions, setSessions] = useState<SessionInfo | null>(null)
  const [helloEffort, setHelloEffort] = useState("")
  const [text, setText] = useState("")
  const [mentions, setMentions] = useState<string[]>([])
  const [selected, setSelected] = useState(0)
  const [, setTick] = useState(0)
  const [metrics, setMetrics] = useState<TurnMetrics>(NO_METRICS)
  const [attachments, setAttachments] = useState<string[]>([])
  const [images, setImages] = useState<ImageAttachment[]>([])
  const [loadingImages, setLoadingImages] = useState(false)
  const imagePicker = useRef<HTMLInputElement>(null)
  const [liveOutput, setLiveOutput] = useState<{ step: number; text: string } | null>(null)
  const [environment, setEnvironment] = useState<Record<string, string> | null>(null)
  // null: unknown yet or already set up. An array: the panel has never run a turn because
  // no provider has usable credentials, so it shows the setup screen instead of the chat.
  const [needsSetup, setNeedsSetup] = useState<ProviderInfo[] | null>(null)
  const [setupBusy, setSetupBusy] = useState(false)
  const [setupError, setSetupError] = useState("")
  const [modelList, setModelList] = useState<ModelListState>({ provider: "", busy: false, options: [], error: "" })
  // When each shell command started, by step: the light around it begins after a couple of seconds.
  const shellStarts = useRef(new Map<number, number>())
  const bottom = useRef<HTMLDivElement>(null)
  const input = useRef<HTMLTextAreaElement>(null)
  const callStart = useRef(Date.now())

  const busy = state.running || state.command !== null
  const nearby = neighborsLabel(state.neighbors, requestIsRussian(state))
  const runCommandRef = useRef<(name: string, args?: string[]) => void>(() => {})

  function runCommand(name: string, args: string[] = []): void {
    if (name === "resume") beginTurn()
    dispatch(name === "resume" ? { type: "resume_start" } : { type: "command_start", name })
    post({ type: "command", name, args: name === "session" ? sessionArgs(args) : args })
    setView("chat")
  }
  runCommandRef.current = runCommand

  // `council` and `best-of` are turns that a command starts (UI_API.md §8c): the person's line is the request,
  // the run can be stopped until `turn_end`, and a refusal comes back as a lone `command_result`.
  function runTurnCommand(name: string, args: string[], text: string): void {
    beginTurn()
    dispatch({ type: "turn_command_start", name, text })
    post({ type: "command", name, args })
    setView("chat")
  }

  function applyEnvironment(next: Record<string, string>): void {
    post({ type: "setEnvironment", env: next })
    dispatch({ type: "note", tone: "info", text: "Environment saved. Restarting the Kvist core…" })
  }

  function beginTurn(): void {
    setMetrics(NO_METRICS)
    callStart.current = Date.now()
  }

  function submitProvider(provider: string, apiKey: string, model: string): void {
    setSetupBusy(true)
    setSetupError("")
    post({ type: "setProvider", provider, apiKey, model })
  }

  function listModels(provider: string, apiKey: string): void {
    setModelList({ provider, busy: true, options: [], error: "" })
    post({ type: "listModels", provider, apiKey })
  }

  useEffect(() => {
    function handle(message: ToWebview): void {
      switch (message.type) {
        case "event": {
          const core = message.event
          if (core.type === "manifest") setMentions(core.mentions ?? [])
          const now = Date.now()
          setMetrics((current) => trackMetrics(current, core, (now - callStart.current) / 1000))
          if ((core.type === "usage" && !core.agent_id && !core.side) || core.type === "action_result") callStart.current = now
          if (core.type === "step" && core.tool?.kind === "terminal") shellStarts.current.set(core.step, now)
          if (core.type === "action_output") setLiveOutput({ step: core.step, text: core.output })
          if (core.type === "action_result") setLiveOutput(null)
          if (core.type === "hello") setHelloEffort(core.effort ?? "")
          let freshSession = false
          if (core.type === "command_result") {
            const effects = core.effects ?? {}
            freshSession = core.ok && (core.name === "new" || core.name === "session") && effects.changed !== false && !effects.cancelled
            if (freshSession) post({ type: "getSessions" })
            // Switching to an existing session redraws it; a new one has nothing to show.
            if (freshSession && core.name === "session" && typeof effects.session === "string") post({ type: "getHistory", name: effects.session })
            if (core.ok && core.name === "provider") post({ type: "getConfig" })
            // The core asked this panel to work somewhere else (machines, remote): the extension restarts its core there.
            const relaunch = relaunchOf(effects)
            if (relaunch) post({ type: "relaunch", machine: relaunch.machine, host: relaunch.host, folder: relaunch.folder, session: relaunch.session })
          }
          if (core.type === "turn_end") post({ type: "getSessions" })
          // After the question about a foreign .kvist the list on screen is stale (a set-aside folder has none of it).
          if (core.type === "session") post({ type: "getSessions" })
          // Background generation lands after that turn's own refresh above, so the
          // sidebar needs its own trigger or a late title never reaches it.
          if (core.type === "session_title") post({ type: "getSessions" })
          dispatch({ type: "event", event: core })
          // Cleared after the event: the reducer turns the core's "session started" message into a
          // note, and a note left behind would keep the welcome screen from showing.
          if (freshSession) dispatch({ type: "clear" })
          return
        }
        case "exit":
          return dispatch({ type: "core_exit", expected: message.expected, code: message.code })
        case "diagnostic":
          return dispatch({ type: "note", tone: "debug", text: message.text.trim() })
        case "fault":
          return dispatch({ type: "note", tone: "error", text: message.message })
        case "attached":
          return setAttachments((current) => [...new Set([...current, ...message.paths])])
        case "environment":
          return setEnvironment(message.env)
        case "history":
          setImages([])
          setAttachments([])
          // A page that starts mid-way says so at the top of the feed.
          return dispatch({ type: "restore", events: message.hasMore ? [{ type: "journal_notice" }, ...message.events] : message.events })
        case "config":
          return setConfig(message.info)
        case "sessions":
          return setSessions(message.info)
        case "invoke":
          return runCommandRef.current(message.name, message.args)
        case "showSettings":
          return setView("settings")
        case "needsSetup":
          setSetupBusy(false)
          return setNeedsSetup(message.providers)
        case "setupResult":
          setSetupBusy(false)
          if (!message.ok) return setSetupError(message.error || "Could not save the provider.")
          setSetupError("")
          return setNeedsSetup(null)
        case "modelList":
          return setModelList({ provider: message.provider, busy: false, options: message.models, names: message.modelNames, error: message.ok ? message.error ?? "" : message.error || "Could not load models." })
      }
    }
    const stop = onMessage(handle)
    post({ type: "ready" })
    post({ type: "getConfig" })
    post({ type: "getSessions" })
    return stop
  }, [])

  useEffect(() => {
    if (!state.running) return
    const timer = setInterval(() => setTick((n) => n + 1), 1000)
    return () => clearInterval(timer)
  }, [state.running])

  useEffect(() => {
    const field = input.current
    if (!field) return
    field.style.height = "0px"
    field.style.height = `${field.scrollHeight}px`
  }, [text])

  useEffect(() => bottom.current?.scrollIntoView({ block: "end" }), [state.items.length, state.live?.answer, state.live?.reasoning, state.pending])

  // What stands where the composer was: a link to a server that is down, a session another frontend
  // drives (Enter takes over), a session end_session closed (Enter opens a new one).
  const banner = state.remote ? remoteNotice(state.remote, russianUi) : state.observer ?? state.closed
  const watching = !state.remote && state.observer !== null
  const bannerEnter = state.remote ? null : watching ? () => post({ type: "takeover" }) : state.closed !== null && !busy && !state.pending ? () => runCommandRef.current("new") : null
  useEffect(() => {
    if (!bannerEnter) return
    function onKey(event: KeyboardEvent): void {
      const targetTag = event.target instanceof Element ? event.target.tagName : ""
      if (!opensNewSession({ key: event.key, shiftKey: event.shiftKey, ctrlKey: event.ctrlKey, altKey: event.altKey, metaKey: event.metaKey, targetTag })) return
      event.preventDefault()
      bannerEnter?.()
    }
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [state.closed, state.observer, state.remote, busy, state.pending])

  async function attachImages(files: FileList | File[]): Promise<void> {
    if (busy || loadingImages) return
    setLoadingImages(true)
    try {
      const added = await readImages(files)
      if (images.length + added.length > MAX_IMAGES) throw new Error("Up to 8 images / Не больше 8 изображений")
      if ([...images, ...added].reduce((size, item) => size + item.data_url.length, 0) > 28 * 1024 * 1024) throw new Error("Images exceed 20 MiB / Изображения больше 20 МиБ")
      setImages(previous => [...previous, ...added])
    } catch (error) {
      dispatch({ type: "note", tone: "error", text: String(error) })
    } finally {
      setLoadingImages(false)
    }
  }

  function submit(): void {
    const value = text.trim()
    if ((!value && !images.length) || loadingImages) return
    const slash = parseSlash(value)
    const route = slash ? routeOf(slash.name) : null
    // While something runs only `/btw` goes; anything else waits in the box.
    if (busy && route !== "side") return
    setText("")
    if (route === "side") {
      const question = sideQuestion(value)
      post({ type: "command", name: "btw", args: question ? [question] : [] })
      return setView("chat")
    }
    // "goal": the core expands `/name request` itself, so the line goes as it was typed.
    if (!slash || route === "goal") {
      // Names only: the agent reads a file itself when it needs the content.
      const files = attachments
      const line = files.length && !slash ? `[Attached files, contents not included, read them if needed: ${files.join(", ")}] ${value}` : value
      beginTurn()
      dispatch({ type: "submit", text: (files.length ? `${value}\n[${files.join(", ")}]` : value) + images.map((_, index) => ` [Image #${index + 1}]`).join("") })
      post({ type: "submit", text: imageGoal(line, images) })
      setImages([])
      setAttachments([])
      return
    }
    if (route === "core") return runCommand(slash.name, slash.args)
    if (route === "turn") return runTurnCommand(slash.name, slash.args, value)
    if (slash.name === "help") return dispatch({ type: "note", tone: "info", text: HELP })
    if (slash.name === "clear") return dispatch({ type: "clear" })
    if (slash.name === "debug") return dispatch({ type: "toggle_debug" })
    dispatch({ type: "note", tone: "error", text: route ? `/${slash.name} is not available in this panel.` : `Unknown command: /${slash.name}` })
  }

  const prefix = text.startsWith("@") ? "@" : "/"
  const suggestions = prefix === "@" && !/\s/.test(text)
    ? mentions.filter((item) => item.toLowerCase().startsWith(text.toLowerCase())).slice(0, 12)
        .map((item) => ({ name: item.slice(1), hint: "", needsArgument: true }))
    : suggest(text, busy ? SIDE_COMMANDS : PANEL_COMMANDS)

  // A dialog of the running turn takes the card's place; the card is back once it is answered.
  const btw = state.pending ? null : state.btw
  function closeBtw(): void {
    if (btw?.state === "answering") post({ type: "stopBtw", btwId: btw.id })
    dispatch({ type: "btw_close" })
  }
  useEffect(() => {
    if (!btw) return
    function onKey(event: KeyboardEvent): void {
      if (event.key === "Escape" && !event.defaultPrevented) closeBtw()
    }
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [btw?.id, btw?.state])

  function onKeyDown(event: KeyboardEvent): void {
    // Escape closes the card and leaves the turn alone.
    if (event.key === "Escape" && btw) {
      event.preventDefault()
      closeBtw()
      return
    }
    if (event.key === "Escape" && state.running && !state.pending) {
      // Escape pauses the agent and its helpers at a safe point; the stop button stops all.
      event.preventDefault()
      post({ type: "pause" })
      return
    }
    if (suggestions.length > 0 && (event.key === "Tab" || event.key === "ArrowDown" || event.key === "ArrowUp")) {
      event.preventDefault()
      if (event.key === "Tab") return setText(`${prefix}${suggestions[selected]?.name ?? suggestions[0].name} `)
      return setSelected((selected + (event.key === "ArrowDown" ? 1 : suggestions.length - 1)) % suggestions.length)
    }
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault()
      const pick = suggestions[selected]
      if (pick?.needsArgument) return setText(`${prefix}${pick.name} `)
      if (pick && text !== `/${pick.name}`) setText(`/${pick.name}`)
      submit()
    }
  }

  function undoRemembered(lineId: string): void {
    post({ type: "undoRemembered", lineId })
    dispatch({ type: "undo_remembered", lineId })
  }

  const answer: Answer = (value, remember = false) => {
    if (!state.pending) return
    post({ type: "respond", requestId: state.pending.request_id, answer: value, remember })
    dispatch({ type: "answered" })
  }

  const effort = state.effort || helloEffort || "medium"
  const active = sessions?.active_session ?? state.info.session
  const items = sessions?.session_items ?? []
  const recent = items.filter((item) => item.name !== active)
  // The core's hello leaves an invisible banner item, so the chat counts as empty with only that.
  const isEmpty = !state.live && state.items.every((item) => item.kind === "banner")
  const sessionTitle = isEmpty ? "" : items.find((item) => item.name === active)?.title ?? state.info.title ?? ""
  useEffect(() => post({ type: "sessionTitle", title: sessionTitle }), [sessionTitle])
  const usage = contextLabel(state.usage.context, state.usage.limit)
  const contextShare = state.usage.limit > 0 ? state.usage.context / state.usage.limit : 0
  const elapsed = state.startedAt ? formatSeconds((Date.now() - state.startedAt) / 1000) : ""
  const thinking = state.live?.thinking === true
  const lightState = state.running ? (thinking ? "thinking" : "working") : ""

  // The running command and its finished card share one key, so the element (and the
  // light circling it) survives the moment the result arrives.
  const shellKey = (step: number) => `shell-${state.epoch}-${step}`
  const startOf = (step: number) => shellStarts.current.get(step) ?? 0
  const running = lastInflight(state)
  // Typing and the elapsed timer do not change the transcript or its DOM selection.
  const feed = useMemo(() => {
    const visible = state.items.filter((item) => item.kind !== "note" || item.tone !== "debug" || state.showDebug)
    if (workspacePage) return groupedFeed(visible)
    const cards = visible.map((item) =>
      item.kind === "tool" && item.tool.kind === "terminal"
        ? <ShellCard key={shellKey(item.step)} command={commandLine(item.tool)} result={item.result} startedAt={startOf(item.step)} live="" />
        : <TranscriptItem key={`${state.epoch}-${item.id}`} uid={`${state.epoch}-${item.id}`} settled={item.id <= state.settledThrough} item={item} items={state.items} undo={undoRemembered} />)
    if (running?.tool.kind === "terminal") {
      const { step, tool } = running
      cards.push(<ShellCard key={shellKey(step)} command={commandLine(tool)} result={null} startedAt={startOf(step)} live={liveOutput?.step === step ? liveOutput.text : ""} />)
    }
    return cards
  }, [state.items, state.epoch, state.settledThrough, state.showDebug, state.running, running, liveOutput])

  // The editor page folds the agent's work between two things it says into one quiet line.
  function groupedFeed(visible: typeof state.items) {
    const cards: preact.ComponentChildren[] = []
    let group: ActivityItem[] = []
    const flush = (last: boolean) => {
      if (group.length === 0) return
      cards.push(<ActivityGroup key={`${state.epoch}-act-${group[0].id}`} items={group} live={last && state.running} />)
      group = []
    }
    for (const item of visible) {
      // What the model was told about its background jobs is plumbing; it stays in the debug view.
      if (item.kind === "job_notice" && !state.showDebug) continue
      if (isActivity(item)) {
        group.push(item)
        continue
      }
      flush(false)
      cards.push(<TranscriptItem key={`${state.epoch}-${item.id}`} uid={`${state.epoch}-${item.id}`} settled={item.id <= state.settledThrough} item={item} items={state.items} undo={undoRemembered} />)
    }
    flush(true)
    return cards
  }

  if (needsSetup) {
    return (
      <>
        <CursorGlow />
        <FirstRun
          logoUrl={logoUrl}
          providers={needsSetup}
          busy={setupBusy}
          error={setupError}
          submit={submitProvider}
          modelList={modelList}
          onListModels={listModels}
        />
      </>
    )
  }

  if (view === "settings" && workspacePage) {
    return (
      <SettingsPage
        russian={russianUi}
        config={config}
        provider={state.info.provider}
        model={state.info.model}
        role={state.info.role || "auto"}
        effort={effort}
        environment={environment}
        busy={busy}
        run={runCommand}
        applyEnvironment={applyEnvironment}
        close={() => setView("chat")}
      />
    )
  }

  if (view === "settings") {
    return (
      <>
        <CursorGlow />
        <Settings
          config={config}
          provider={state.info.provider}
          role={state.info.role || "auto"}
          effort={effort}
          environment={environment}
          busy={busy}
          run={runCommand}
          applyEnvironment={applyEnvironment}
          close={() => setView("chat")}
        />
      </>
    )
  }

  return (
    <RussianContext.Provider value={requestIsRussian(state)}>
    <div class={`app ${workspacePage ? `workspace-app ${isEmpty ? "workspace-idle" : ""}` : ""}`}>
      <CursorGlow />
      <header class="header">
        {workspacePage ? (
          <div class="brand">
            <KvistMark size={22} still />
            <span class="brand-name">Kvist</span>
            {projectName ? <span class="brand-project" title={projectName}><FolderOpen size={14} strokeWidth={1.65} aria-hidden="true" /><span>{projectName}</span></span> : null}
          </div>
        ) : null}
        <label class="session-picker" title="Switch session">
          <span class="session-current">{isEmpty ? "Greeting" : (items.find((item) => item.name === active)?.title ?? active)}</span>
          <Icon name="chevron" size={14} />
          <select
            value={active}
            disabled={busy}
            onFocus={() => post({ type: "getSessions" })}
            onChange={(event) => runCommand("session", [(event.target as HTMLSelectElement).value])}
          >
            {(items.length ? items : [{ name: active, title: active, updated_at: 0 }]).map((item) => (
              <option key={item.name} value={item.name}>{item.title}</option>
            ))}
          </select>
        </label>
        {workspacePage ? <button class="icon" title="Files Kvist changed: review them or undo with /revert" disabled={busy} onClick={() => runCommand("changes")}><History size={16} strokeWidth={1.65} aria-hidden="true" /></button> : null}
        <button class="icon" title="New session" disabled={busy} onClick={() => runCommand("new")}><Icon name="add" /></button>
        <button class="icon" title="Settings" onClick={() => setView("settings")}><Icon name="settings" /></button>
      </header>

      <main class="transcript">
        {isEmpty ? (
          <>
            {workspacePage ? (
              <Home
                russian={russianUi}
                project={projectName}
                provider={(config && findProvider(config, state.info.provider)?.label) || state.info.provider}
                sessions={recent}
                disabled={busy}
                pick={(prompt) => { setText(prompt); input.current?.focus() }}
                open={(name) => runCommand("session", [name])}
              />
            ) : (
              <>
                <RecentSessions items={recent} disabled={busy} open={(name) => runCommand("session", [name])} />
                <div class="welcome">
                  <div class="logo-wrap" style={{ "--logo": `url(${logoUrl})` }}>
                    <img class="logo" src={logoUrl} alt="Kvist" />
                    <div class="logo-sheen" />
                  </div>
                  <div class="welcome-title">What should Kvist work on?</div>
                  <div class="starters">
                    {STARTERS.map((starter) => (
                      <button key={starter} class="starter" disabled={busy} onClick={() => { setText(starter); input.current?.focus() }}>{starter}</button>
                    ))}
                  </div>
                </div>
              </>
            )}
          </>
        ) : null}
        {feed}
        {state.exploring ? <Working label="Exploring" target={exploreSummary(state.exploring)} /> : null}
        {state.queued.length > 0 && !running ? <Working kind={state.queued.at(-1)?.tool.kind} label={`${state.queued.length} calls written`} target={state.queued.at(-1)?.tool.target ?? ""} /> : null}
        {running && running.tool.kind !== "terminal" ? <Working kind={running.tool.kind} label={toolLabel(running.tool, requestIsRussian(state))} target={running.tool.target} /> : null}
        {workspacePage && running?.tool.kind === "terminal" ? <Working kind="terminal" label={toolName(running.tool, requestIsRussian(state))} target={commandLine(running.tool)} hint={liveOutput?.step === running.step ? outputLines(liveOutput.text).filter((line) => line.trim()).at(-1) ?? "" : ""} /> : null}
        {thinking ? <Thinking reasoning={state.live?.reasoning ?? ""} since={state.live?.thinkingSince ?? null} /> : null}
        {state.live?.answer ? <Markdown text={state.live.answer} /> : null}
        {state.aside ? <div class="note aside">{state.aside.text}<span class="aside-tag"> · summary</span></div> : null}
        {state.pending && !watching ? <Dialog key={state.pending.request_id} request={state.pending} answer={answer} /> : null}
        <div ref={bottom} />
      </main>

      <footer class="footer">
        {suggestions.length > 0 ? (
          <div class="suggestions">
            {suggestions.map((command, i) => (
              <div key={command.name} class={`suggestion ${i === selected ? "selected" : ""}`} onClick={() => setText(`${prefix}${command.name} `)}>
                <span class="suggestion-name">{prefix}{command.name}</span>
                <span class="hint">{command.hint}</span>
              </div>
            ))}
          </div>
        ) : null}
        <ScreenStrip screen={state.screen} stream={state.screen?.stream ?? ""} russian={russianUi} onOpen={(url) => post({ type: "openScreen", url })} />
        <JobStrip jobs={state.jobs} russian={requestIsRussian(state)} now={Date.now()} compact={workspacePage} />
        {state.running || metrics.thinking > 0 || metrics.tokensPerSecond ? (
          <div class="strip">
            {state.running ? <span class="shimmer strip-status">{workspacePage && state.status ? plainStatus(state.status.text, requestIsRussian(state)) : state.status?.text ?? "Working"}</span> : null}
            {state.running ? <span>{elapsed}</span> : null}
            {state.running && state.status?.step && !workspacePage ? <span>Step {state.status.step}</span> : null}
            {nearby ? <span>{nearby}</span> : null}
            {metrics.thinking > 0 ? <span>Thought for {shortSeconds(metrics.thinking)}</span> : null}
            {metrics.tokensPerSecond && !workspacePage ? <span title="Estimated from output tokens and call time">≈{Math.round(metrics.tokensPerSecond)} tokens/s</span> : null}
          </div>
        ) : null}
        {btw ? <BtwCard btw={btw} close={closeBtw} /> : null}
        {banner !== null ? (
          // The core's notice where the composer was, as tall as it: a calm stop, not an error.
          <div class="composer closed-bar" role="status">
            <div class="closed-notice" onClick={() => bannerEnter?.()} style={bannerEnter ? { cursor: "pointer" } : undefined}>{banner}</div>
            <div class="toolbar" aria-hidden="true" />
          </div>
        ) : (
        <div class={`composer lit ${lightState}`}
          onDragOver={event => event.preventDefault()}
          onDrop={event => { event.preventDefault(); void attachImages(Array.from(event.dataTransfer?.files || [])) }}>
          <input ref={imagePicker} type="file" accept="image/png,image/jpeg,image/webp,image/gif,image/bmp,image/tiff" multiple hidden
            onChange={event => { void attachImages(Array.from(event.currentTarget.files || [])); event.currentTarget.value = "" }} />
          {images.length ? <div class="image-attachments" aria-label="Attached images">
            {images.map((image, index) => <div class="image-attachment" key={index} title={image.name}>
              <img src={image.data_url} alt={`Image #${index + 1}: ${image.name}`} />
              <button class="image-remove" title="Remove image / Удалить изображение" onClick={() => setImages(previous => previous.filter(item => item !== image))}>×</button>
            </div>)}
          </div> : null}
          {attachments.length > 0 ? (
            <div class="chips">
              {attachments.map((file) => (
                <span key={file} class="chip" title={file}>
                  {file.split("/").at(-1)}
                  <button class="chip-remove" title="Remove" onClick={() => setAttachments(attachments.filter((item) => item !== file))}><Icon name="cross" size={12} /></button>
                </span>
              ))}
            </div>
          ) : null}
          <textarea
            ref={input}
            rows={1}
            disabled={state.pending !== null}
            placeholder={workspacePage && russianUi ? (busy ? "Работаю… /btw — спросить, как идёт" : "Опишите задачу или введите / для команд") : busy ? "Working… /btw asks how it goes" : "Ask Kvist, or type / for commands"}
            value={text}
            onInput={(event) => {
              setText((event.target as HTMLTextAreaElement).value)
              setSelected(0)
            }}
            onPaste={event => {
              const files = Array.from(event.clipboardData?.files || []).filter(file => file.type.startsWith("image/"))
              if (files.length) { event.preventDefault(); void attachImages(files) }
            }}
            onKeyDown={onKeyDown}
          />
          <div class="toolbar">
            <button class="icon" title="Attach images / Прикрепить изображения" disabled={busy || loadingImages} onClick={() => imagePicker.current?.click()}>{workspacePage ? <Icon name="image" /> : "▧"}</button>
            <button class="icon" title="Attach files by name" disabled={busy} onClick={() => post({ type: "pickFiles" })}><Icon name={workspacePage ? "paperclip" : "add"} /></button>
            <button class="pill" title="Change models" disabled={busy} onClick={() => runCommand("models")}>{state.info.model || "Model"}</button>
            <button class="pill" title="Reasoning effort" disabled={busy} onClick={() => runCommand("effort")}>{effort}</button>
            <span class="spacer" />
            {usage ? (
              <span class="ring" title={`Context ${usage}, sent ${formatTokens(state.usage.input)}, received ${formatTokens(state.usage.output)}`}>
                <Ring value={contextShare} />
              </span>
            ) : null}
            {state.running && state.taskState !== "pause_requested" ? (
              <button class="pill" title="Pause: the agent and its helpers stop at a safe point and keep the task (Esc)" onClick={() => post({ type: "pause" })}>Pause</button>
            ) : state.running ? <span class="hint">Pausing…</span> : null}
            {state.running ? (
              <button class="send" title="Stop all: the agent, its helpers and every process of the task" onClick={() => post({ type: "cancel" })}><Icon name="stop" /></button>
            ) : (
              <button class="send" title="Send" disabled={busy || loadingImages || (!text.trim() && !images.length)} onClick={submit}><Icon name="arrowUp" /></button>
            )}
          </div>
        </div>
        )}
        {workspacePage ? <div class="composer-hint">{russianUi ? "Enter — отправить" : "Enter to send"} <span>{russianUi ? "Shift + Enter — новая строка" : "Shift + Enter for a new line"}</span></div> : null}
      </footer>
    </div>
    </RussianContext.Provider>
  )
}
