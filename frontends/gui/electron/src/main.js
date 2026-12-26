"use strict"

const fs = require("node:fs")
const path = require("node:path")

const { app, BrowserWindow, Menu, dialog, ipcMain, nativeTheme, screen, shell } = require("electron")

const { SideQuestions } = require("./btw")
const { resolveKvistCommand, resolveSessionCommand: resolveNativeSessionCommand } = require("./command-resolver")
const { runCoreJson, runCoreOk, runConfigOk } = require("./core-ops")
const { gitInfo, gitDiff, gitCommit, splitPatchByFile } = require("./git")
const { KvistProcess } = require("./kvist-process")
const { ProjectStore } = require("./project-store")
const { PROTOCOL_VERSION } = require("./protocol-state")
const { createStateGate } = require("./state-gate")
const { buildWindowOptions, applyMaximizeOnShow } = require("./window-config")
const { listWorkspaceFiles } = require("./workspace-files")
const { ensureDefaultWorkspace } = require("./workspace-path")

const BUSY_MESSAGE = "Finish or stop the current task first."
const SESSION_NAME = /^[A-Za-z0-9._-]{1,120}$/

let windowRef = null
let runner = null
let workspace = null
let lastDiagnostic = ""
let projectStore = null
// Nobody reads the window any more, and it must not notify of a task that ends because the app goes.
let leavingApp = false

function argumentValue(name) {
  const index = process.argv.indexOf(name)
  if (index === -1) return null
  return process.argv[index + 1] || null
}

function resolveCommand() {
  return resolveKvistCommand({
    appIsPackaged: app.isPackaged,
    resourcesPath: process.resourcesPath,
    projectRoot: path.resolve(__dirname, "../../../.."),
  })
}

// What runs the one-shot session operations: the native session program when there is
// one, else the core.
function resolveSessionCommand() {
  return nativeCommand() || resolveCommand()
}

// The native program also answers the config operations; null without one.
function nativeCommand() {
  return resolveNativeSessionCommand({
    appIsPackaged: app.isPackaged,
    resourcesPath: process.resourcesPath,
    projectRoot: path.resolve(__dirname, "../../../.."),
  })
}

function validateWorkspace(value) {
  if (typeof value !== "string" || !value.trim()) {
    throw new Error("Choose a project before starting Kvist.")
  }
  const resolved = path.resolve(value)
  let stats
  try {
    stats = fs.statSync(resolved)
  } catch {
    throw new Error(`Project folder does not exist: ${resolved}`)
  }
  if (!stats.isDirectory()) throw new Error("The selected project is not a folder.")
  return resolved
}

function rememberWorkspace(value) {
  const resolved = validateWorkspace(value)
  projectStore.remember(resolved)
  return resolved
}

function checkedSessionName(name) {
  if (!SESSION_NAME.test(String(name || ""))) throw new Error("Not a session name.")
  return String(name)
}

// --- one-shot core operations -----------------------------------------------

function sessionOp(projectPath, op, extraArgs = []) {
  const resolved = validateWorkspace(projectPath)
  return runCoreOk(
    resolveSessionCommand(),
    ["--workspace", resolved, "--session-op", op, ...extraArgs],
    { cwd: resolved, failure: "Kvist session process failed." },
  )
}

// --- a `.kvist` Kvist did not make here ------------------------------------------

// The page's answers, by folder: the question is asked once per folder at a time (state-gate.js).
const stateAnswers = new Map()

const stateGate = createStateGate({
  status: async (folder) => (await runCoreJson(
    resolveCommand(),
    ["--workspace", folder, "--state-op", "status"],
    { cwd: folder, failure: "Kvist could not check this folder's history." },
  )).state,
  ask: (folder) => new Promise((resolve) => {
    if (!windowRef || windowRef.isDestroyed()) return resolve(null)
    stateAnswers.set(folder, resolve)
    // A window that closes with the question open has not answered it.
    windowRef.once("closed", () => resolve(null))
    send("kvist:foreign-state", { workspace: folder })
  }).finally(() => stateAnswers.delete(folder)),
  settle: (folder, answer) => runCoreJson(
    resolveCommand(),
    ["--workspace", folder, "--state-op", answer],
    { cwd: folder, failure: "Kvist could not settle this folder's history." },
  ),
})

async function coreOp(flag, op, { extraArgs = [], payload = null, timeout, failure }) {
  await stateGate.ensure(workspace)
  return runCoreOk(
    resolveCommand(),
    ["--workspace", workspace, flag, op, ...extraArgs],
    {
      cwd: workspace,
      stdin: payload === null ? "" : JSON.stringify(payload),
      timeout,
      failure,
    },
  )
}

// The core is resolved only if it is needed: a missing one must not stop the native program.
const configInfo = () => runConfigOk(
  nativeCommand(),
  resolveCommand,
  ["--workspace", workspace, "--config-info"],
  { cwd: workspace, failure: "Kvist could not read its configuration." },
)

// The payload can hold an API key, so it goes in on stdin: never argv.
const configOp = (op, payload) => runConfigOk(
  nativeCommand(),
  resolveCommand,
  ["--workspace", workspace, "--config-op", op],
  {
    cwd: workspace,
    stdin: JSON.stringify(payload ?? {}),
    timeout: (["chatgpt-login", "claude-agent-login"].includes(op) || (op === "set-provider" && payload?.provider === "claude-agent")) ? 190000 : 30000,
    failure: "Kvist could not update its configuration.",
  },
)

const journalOp = (op) => coreOp("--journal-op", op, {
  failure: "Kvist could not read its change journal.",
})

const listOp = (flag, extraArgs = []) => coreOp(flag, "list", {
  extraArgs: [...extraArgs, "--json"],
  failure: "Kvist could not read that list.",
})

async function projectSnapshot(project) {
  try {
    const status = await sessionOp(project.path, "list")
    return { ...project, available: true, status }
  } catch (error) {
    return { ...project, available: false, error: error.message, status: null }
  }
}

async function navigationSnapshot() {
  const stored = projectStore.load()
  const projects = new Array(stored.length)
  let nextIndex = 0
  async function worker() {
    while (nextIndex < stored.length) {
      const index = nextIndex
      nextIndex += 1
      projects[index] = await projectSnapshot(stored[index])
    }
  }
  await Promise.all(Array.from({ length: Math.min(4, stored.length) }, worker))
  return { workspace, projects }
}

async function resolveInitialWorkspace() {
  const requested = argumentValue("--workspace")
  if (requested) {
    try {
      return validateWorkspace(requested)
    } catch {
      // An invalid explicit path falls through to the remembered projects.
    }
  } else {
    for (const project of projectStore.load()) {
      try {
        return validateWorkspace(project.path)
      } catch {
        // A missing project stays in the sidebar but is not activated.
      }
    }
  }
  return ensureDefaultWorkspace(app.getPath("home"))
}

// --- the running task -----------------------------------------------------------

function send(channel, payload) {
  if (leavingApp || !windowRef || windowRef.isDestroyed()) return
  windowRef.webContents.send(channel, payload)
}

// `/btw` runs beside the task, never through it.
const sideQuestions = new SideQuestions({ program: nativeCommand, send: (payload) => send("kvist:btw", payload) })

function askSide(payload) {
  const folder = validateWorkspace(payload?.workspace)
  const session = checkedSessionName(payload?.session)
  const question = String(payload?.question || "").trim()
  if (!question) throw new Error("The question is empty.")
  const running = Boolean(runner?.child && !runner.turnOver && runner.workspace === folder)
  sideQuestions.ask({ workspace: folder, session, question, running })
  return { ok: true }
}

async function stopRunner() {
  const active = runner
  if (!active) return
  active.failClosedPending()
  await active.stop()
  if (runner === active) runner = null
}

// A core that is done but still here: it may be reading the last message for how the person likes to work.
let leaving = null
// What it may still say then. The rest is about its own turn and would land in the next one, on screen already.
const AFTER_TURN = new Set(["remembered", "session_title", "command_result"])

function letLeave(active) {
  // Its last event can be read after it has exited.
  if (runner !== active) return
  const gone = new Promise((resolve) => {
    active.once("exit", resolve)
    active.once("process-error", resolve)
  })
  leaving = { active, gone }
}

// Before anything that cannot share the folder with a task. A core that is only leaving is sent off, not waited out.
async function requireIdle() {
  if (leaving) {
    leaving.active.dismiss()
    await leaving.gone
    leaving = null
  }
  if (runner?.stopping) await stopRunner()
  if (runner) throw new Error(BUSY_MESSAGE)
}

function attachRunner(active) {
  active.on("event", (event) => {
    if (active.turnOver && !AFTER_TURN.has(event.type)) return
    sideQuestions.watch(event)
    // A chat reply has no `final`.
    if (event.type === "final" || event.type === "turn_end") letLeave(active)
    send("kvist:event", event)
  })
  active.on("diagnostic", (diagnostic) => { lastDiagnostic = diagnostic })
  active.on("protocol-error", (error) => send("kvist:protocol-error", { message: error.message }))
  active.on("process-error", (error) => {
    send("kvist:process-error", { message: error.message })
    if (runner === active && !active.child) runner = null
  })
  active.on("exit", ({ code, signal, expected }) => {
    // `idle`: its turn was over, so the window may be in the next one already, and this must not end it.
    const idle = leaving?.active === active
    if (!expected && code !== 0) {
      send("kvist:process-error", {
        message: lastDiagnostic.trim() || `Kvist exited with code ${code ?? "unknown"}.`,
        idle,
      })
    }
    send("kvist:exit", { code, signal, expected, idle })
    if (runner === active) runner = null
  })
}

function launchRunner(launch) {
  // Another start may have come first while this one waited.
  if (runner) throw new Error(BUSY_MESSAGE)
  const command = resolveCommand()
  lastDiagnostic = ""
  const active = new KvistProcess({
    workspace,
    command: command.command,
    prefixArgs: command.prefixArgs,
  })
  runner = active
  attachRunner(active)
  launch(active)
  return { ok: true }
}

// Starts that wait for the folder's check or for the core before them; a stop or a pause that comes meanwhile is for them.
const starting = new Set()

async function startRunner(payload, launch) {
  const start = { told: "" }
  starting.add(start)
  try {
    await requireIdle()
    workspace = rememberWorkspace(payload?.workspace || workspace)
    await stateGate.ensure(workspace)
  } finally {
    starting.delete(start)
  }
  if (start.told === "cancel") {
    // The window hears of it as it does of a core that went without an answer.
    send("kvist:exit", { code: 0, signal: null, expected: true, idle: false })
    return { ok: true }
  }
  const launched = launchRunner(launch)
  // A paused task is kept for later, so its message has to reach a core first.
  if (start.told === "pause") runner.control("pause")
  return launched
}

function control(type, extra) {
  if (starting.size && (type === "cancel" || type === "pause")) {
    for (const start of starting) if (start.told !== "cancel") start.told = type
    return { ok: true }
  }
  if (!runner) return { ok: false }
  runner.control(type, extra)
  return { ok: true }
}

// --- IPC --------------------------------------------------------------------------

function registerSessionIpc() {
  ipcMain.handle("kvist:bootstrap", async () => ({
    ...(await navigationSnapshot()),
    protocolVersion: PROTOCOL_VERSION,
    initialGoal: process.env.KVIST_INITIAL_GOAL || "",
  }))
  ipcMain.handle("kvist:navigation", () => navigationSnapshot())

  ipcMain.handle("kvist:choose-workspace", async () => {
    const result = await dialog.showOpenDialog(windowRef, {
      title: "Choose a project folder",
      defaultPath: workspace,
      properties: ["openDirectory", "createDirectory"],
    })
    if (result.canceled || !result.filePaths[0]) return null
    await requireIdle()
    workspace = rememberWorkspace(result.filePaths[0])
    return workspace
  })

  ipcMain.handle("kvist:activate-project", async (_event, projectPath) => {
    await requireIdle()
    workspace = rememberWorkspace(projectPath)
    return navigationSnapshot()
  })

  ipcMain.handle("kvist:remove-project", async (_event, projectPath) => {
    await requireIdle()
    projectStore.forget(path.resolve(String(projectPath || "")))
    return navigationSnapshot()
  })

  ipcMain.handle("kvist:new-session", async (_event, projectPath) => {
    await requireIdle()
    workspace = rememberWorkspace(projectPath || workspace)
    const status = await sessionOp(workspace, "new")
    return { name: status.active_session, navigation: await navigationSnapshot() }
  })

  ipcMain.handle("kvist:switch-session", async (_event, payload) => {
    await requireIdle()
    workspace = rememberWorkspace(payload?.workspace)
    const status = await sessionOp(workspace, "switch", ["--session-name", checkedSessionName(payload?.name)])
    return { status, navigation: await navigationSnapshot() }
  })

  ipcMain.handle("kvist:delete-session", async (_event, payload) => {
    await requireIdle()
    const resolved = rememberWorkspace(payload?.workspace || workspace)
    await sessionOp(resolved, "delete", ["--session-name", checkedSessionName(payload?.name)])
    return { navigation: await navigationSnapshot() }
  })

  // Reads one session's journal without switching to it.
  ipcMain.handle("kvist:session-history", (_event, payload) => {
    const extra = ["--session-name", checkedSessionName(payload?.name), "--history-limit", "1500"]
    if (Number.isInteger(payload?.before)) extra.push("--history-before", String(payload.before))
    return sessionOp(payload?.workspace || workspace, "history", extra)
  })

  ipcMain.handle("kvist:input-history", () => sessionOp(workspace, "input-history"))
  ipcMain.handle("kvist:input-history-add", (_event, text) => runCoreJson(
    resolveSessionCommand(),
    ["--workspace", workspace, "--session-op", "input-history-add"],
    { cwd: workspace, stdin: String(text || ""), failure: "Could not save the input." },
  ))
}

function registerRunIpc() {
  ipcMain.handle("kvist:btw", (_event, payload) => askSide(payload))
  ipcMain.handle("kvist:btw-stop", (_event, payload) => {
    sideQuestions.stop(String(payload?.btwId || ""))
    return { ok: true }
  })
  ipcMain.handle("kvist:undo-remembered", async (_event, payload) => {
    const lineId = String(payload?.lineId || "")
    if (!/^[A-Za-z0-9_-]{1,64}$/.test(lineId)) throw new Error("Unknown line.")
    // A running task's core takes the message itself; one that is leaving may go without an answer.
    if (runner && !leaving) return control("undo_remembered", { line_id: lineId })
    await requireIdle()
    workspace = rememberWorkspace(payload?.workspace || workspace)
    await stateGate.ensure(workspace)
    return launchRunner((active) => {
      active.undoRemembered(lineId, payload?.options || {})
      letLeave(active)
    })
  })
  ipcMain.handle("kvist:start", (_event, payload) =>
    startRunner(payload, (active) => active.start(payload?.goal || "", payload?.options || {})))
  ipcMain.handle("kvist:resume", (_event, payload) =>
    startRunner(payload, (active) => active.resume(payload?.options || {})))
  ipcMain.handle("kvist:command", (_event, payload) =>
    startRunner(payload, (active) => active.runTurnCommand(payload?.name, payload?.args, payload?.options || {})))
  ipcMain.handle("kvist:foreign-state-answer", (_event, payload) => {
    const answer = payload?.answer === "trust" || payload?.answer === "set-aside" ? payload.answer : null
    stateAnswers.get(String(payload?.workspace || ""))?.(answer)
    return { ok: true }
  })
  ipcMain.handle("kvist:respond", (_event, payload) => {
    if (!runner) throw new Error("Kvist is no longer running.")
    runner.respond(payload)
    return { ok: true }
  })
  ipcMain.handle("kvist:stop", async () => {
    await stopRunner()
    return { ok: true }
  })
  ipcMain.handle("kvist:pause", () => control("pause"))
  ipcMain.handle("kvist:takeover", () => control("takeover"))
  ipcMain.handle("kvist:stop-all", () => control("cancel"))
  ipcMain.handle("kvist:stop-helper", (_event, payload) => {
    const agentId = String(payload?.agentId || "")
    if (!/^h[0-9]{1,3}$/.test(agentId)) throw new Error("Unknown helper.")
    return control("helper_stop", { agent_id: agentId })
  })

  // The agent's screen viewer listens on 127.0.0.1 with its own token; only
  // such a link may be handed to the system browser from here.
  ipcMain.handle("kvist:open-viewer", (_event, payload) => {
    const url = String(payload?.url || "")
    if (!/^http:\/\/127\.0\.0\.1:[0-9]{1,5}\/\?t=[A-Za-z0-9_-]+$/.test(url)) {
      throw new Error("Not a Kvist screen link.")
    }
    void shell.openExternal(url)
    return { ok: true }
  })

  ipcMain.handle("kvist:show-artifact", (_event, payload) => {
    const target = path.resolve(String(payload?.path || ""))
    const root = path.resolve(workspace || "", ".kvist", "artifacts")
    if (!workspace || !target.startsWith(root + path.sep)) throw new Error("Not a Kvist artifact.")
    shell.showItemInFolder(target)
    return { ok: true }
  })
}

function registerConfigIpc() {
  ipcMain.handle("kvist:config-info", () => configInfo())
  ipcMain.handle("kvist:add-custom-provider", async (_event, payload) => {
    await requireIdle()
    return configOp("add-custom-provider", payload)
  })
  ipcMain.handle("kvist:delete-custom-provider", async (_event, payload) => {
    await requireIdle()
    return configOp("delete-custom-provider", payload)
  })
  // Saves a provider and its API key (the key travels on stdin, see configOp).
  ipcMain.handle("kvist:set-provider", async (_event, payload) => {
    await requireIdle()
    return configOp("set-provider", payload)
  })
  ipcMain.handle("kvist:list-models", (_event, payload) => configOp("list-models", payload))
  ipcMain.handle("kvist:claude-agent-auth", async (_event, connect) => {
    await requireIdle()
    return configOp(connect ? "claude-agent-login" : "claude-agent-logout", {})
  })
  ipcMain.handle("kvist:chatgpt-login", async () => {
    await requireIdle()
    return configOp("chatgpt-login", {})
  })
  ipcMain.handle("kvist:chatgpt-logout", async () => {
    await requireIdle()
    return configOp("chatgpt-logout", {})
  })
  ipcMain.handle("kvist:get-api-settings", () => configOp("get-api-settings", null))
  ipcMain.handle("kvist:update-api-settings", async (_event, payload) => {
    await requireIdle()
    return configOp("update-api-settings", payload)
  })
  ipcMain.handle("kvist:full-reset", async () => {
    await requireIdle()
    return configOp("full-reset", null)
  })
  ipcMain.handle("kvist:changes", () => journalOp("changes"))
  ipcMain.handle("kvist:revert", async () => {
    await requireIdle()
    return journalOp("revert")
  })
}

function registerCatalogIpc() {
  ipcMain.handle("kvist:mentions", () => coreOp("--skill-op", "mentions", { failure: "Could not load mentions. / Не удалось загрузить упоминания." }))
  ipcMain.handle("kvist:skills", () => listOp("--skill-op"))
  ipcMain.handle("kvist:memory", async () => {
    const [status, list] = await Promise.all([
      coreOp("--memory-op", "status", { extraArgs: ["--json"], failure: "Could not read memory." }),
      coreOp("--memory-op", "list", { extraArgs: ["--json"], failure: "Could not read memory." }),
    ])
    return { status, records: list.records || [] }
  })
  ipcMain.handle("kvist:memory-forget", (_event, payload) => coreOp("--memory-op", "forget", {
    payload: { id: String(payload?.id || "") },
    extraArgs: ["--json"],
    failure: "Could not forget that memory.",
  }))
  ipcMain.handle("kvist:mcp", () => listOp("--mcp-op"))
  ipcMain.handle("kvist:connections", () => listOp("--connection-op"))
}

function registerWorkspaceIpc() {
  ipcMain.handle("kvist:git-info", () => gitInfo(workspace))
  ipcMain.handle("kvist:git-diff", () => gitDiff(workspace))
  ipcMain.handle("kvist:git-commit", async (_event, payload) => {
    await requireIdle()
    return gitCommit(workspace, payload)
  })
  ipcMain.handle("kvist:commit-message", async (_event, payload) => {
    const { patch } = await gitDiff(workspace)
    const wanted = new Set(Array.isArray(payload?.paths) ? payload.paths : [])
    const files = splitPatchByFile(patch).filter((file) => wanted.has(file.path))
    const result = await runCoreJson(
      resolveCommand(),
      ["--commit-message"],
      {
        cwd: workspace,
        stdin: JSON.stringify({ files, recent_subjects: payload?.recentSubjects || [] }),
        timeout: 90000,
        failure: "Kvist could not write a commit message.",
      },
    )
    if (!result.ok) throw new Error(result.error || "Kvist could not write a commit message.")
    return result
  })
  ipcMain.handle("kvist:list-files", (_event, query) => listWorkspaceFiles(workspace, query))
  ipcMain.handle("kvist:open-project-folder", async () => {
    const failure = await shell.openPath(workspace)
    if (failure) throw new Error(failure)
    return { ok: true }
  })
  ipcMain.handle("kvist:set-theme", (_event, theme) => {
    nativeTheme.themeSource = ["light", "dark"].includes(theme) ? theme : "system"
    return { ok: true }
  })
}

function createWindow() {
  // The default menu binds Ctrl+R / Ctrl+Shift+R to reloading the page, which
  // would drop a running task's screen. macOS needs it for copy and paste.
  if (process.platform !== "darwin") Menu.setApplicationMenu(null)
  const capture = Boolean(process.env.KVIST_CAPTURE_PATH)
  windowRef = new BrowserWindow({
    ...buildWindowOptions(screen),
    show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: false,
    },
  })
  applyMaximizeOnShow(windowRef, { capture })

  windowRef.loadFile(path.join(__dirname, "../renderer/index.html"))
  windowRef.webContents.setWindowOpenHandler(({ url }) => {
    if (/^(https?:|mailto:)/i.test(url)) void shell.openExternal(url)
    return { action: "deny" }
  })
  // The page never navigates elsewhere; only a reload of itself (language change) is allowed.
  windowRef.webContents.on("will-navigate", (event, url) => {
    if (url !== windowRef.webContents.getURL()) event.preventDefault()
  })
  windowRef.webContents.on("render-process-gone", () => {
    if (runner) runner.failClosedPending()
    void stopRunner()
  })
  windowRef.on("closed", () => {
    windowRef = null
    sideQuestions.close()
    for (const start of starting) start.told = "cancel"
    void stopRunner()
  })

  const capturePath = process.env.KVIST_CAPTURE_PATH
  if (capturePath) {
    windowRef.webContents.once("did-finish-load", () => {
      setTimeout(async () => {
        const image = await windowRef.webContents.capturePage()
        await fs.promises.writeFile(path.resolve(capturePath), image.toPNG())
        app.quit()
      }, Number(process.env.KVIST_CAPTURE_DELAY || 3000))
    })
  }
}

// One that was just closed may still wait for its core, out of sight: the folder and the window's storage are its own until
// then. Before `ready`, when Chromium opens that storage, so this waits in place.
while (!app.requestSingleInstanceLock()) Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 100)
app.releaseSingleInstanceLock()

app.whenReady().then(async () => {
  projectStore = new ProjectStore(path.join(app.getPath("userData"), "projects.json"))
  workspace = rememberWorkspace(await resolveInitialWorkspace())
  // A launch starts in its own session instead of reopening the previous
  // run's conversation. An interrupted task keeps its session so it stays
  // resumable, so a failure here must not block startup.
  try {
    await sessionOp(workspace, "launch")
  } catch (error) {
    lastDiagnostic = error.message
  }
  registerSessionIpc()
  registerRunIpc()
  registerConfigIpc()
  registerCatalogIpc()
  registerWorkspaceIpc()
  createWindow()
}).catch((error) => {
  dialog.showErrorBox("Kvist failed to start", error.message)
  app.quit()
})

app.on("before-quit", (event) => {
  // One that still waits would leave its core behind, with no app to end it.
  for (const start of starting) start.told = "cancel"
  if (!runner) return
  // The timers that end a core which does not go by itself die with the app, so the app waits for it, out of sight.
  event.preventDefault()
  app.requestSingleInstanceLock()
  leavingApp = true
  windowRef?.hide()
  void stopRunner().finally(() => app.quit())
})

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") app.quit()
})

app.on("activate", () => {
  if (!BrowserWindow.getAllWindows().length) createWindow()
})
