"use strict"

const fs = require("node:fs")
const path = require("node:path")
const { execFile, spawn } = require("node:child_process")
const { promisify } = require("node:util")

const { app, BrowserWindow, dialog, ipcMain, screen, shell } = require("electron")

const { resolveKvistCommand } = require("./command-resolver")
const { KvistProcess } = require("./kvist-process")
const { ProjectStore } = require("./project-store")
const { buildWindowOptions, applyMaximizeOnShow } = require("./window-config")
const { PROTOCOL_VERSION } = require("./protocol-state")
const { ensureDefaultWorkspace } = require("./workspace-path")
const { createStateGate } = require("./state-gate")

const execFileAsync = promisify(execFile)

let windowRef = null
let runner = null
let workspace = null
let lastDiagnostic = ""
let projectStore = null
// Nobody reads the window any more, and it must not notify of a task that ends because the app goes.
let leavingApp = false

const BUSY_MESSAGE = "Finish or interrupt the current task first."

function argumentValue(name) {
  const index = process.argv.indexOf(name)
  if (index === -1) return null
  return process.argv[index + 1] || null
}

function defaultWorkspace() {
  const requested = argumentValue("--workspace")
  if (requested) return path.resolve(requested)
  return app.isPackaged ? ensureDefaultWorkspace(app.getPath("home")) : path.resolve(__dirname, "../../../..")
}

function resolveCommand() {
  return resolveKvistCommand({
    appIsPackaged: app.isPackaged,
    resourcesPath: process.resourcesPath,
    projectRoot: path.resolve(__dirname, "../../../.."),
  })
}

function validateWorkspace(value) {
  if (typeof value !== "string" || !value.trim()) {
    throw new Error("Choose a workspace before starting Kvist.")
  }
  const resolved = path.resolve(value)
  let stats
  try {
    stats = fs.statSync(resolved)
  } catch {
    throw new Error(`Workspace does not exist: ${resolved}`)
  }
  if (!stats.isDirectory()) throw new Error("The selected workspace is not a directory.")
  return resolved
}

function rememberWorkspace(value) {
  const resolved = validateWorkspace(value)
  projectStore.remember(resolved)
  return resolved
}

async function runSessionOp(projectPath, op, name = "") {
  const resolved = validateWorkspace(projectPath)
  const command = resolveCommand()
  const args = [
    ...command.prefixArgs,
    "--workspace", resolved,
    "--session-op", op,
  ]
  if (name) args.push("--session-name", name)
  let stdout = ""
  try {
    const completed = await execFileAsync(command.command, args, {
      cwd: resolved,
      encoding: "utf8",
      timeout: 30000,
      maxBuffer: 4 * 1024 * 1024,
      windowsHide: true,
    })
    stdout = completed.stdout
  } catch (error) {
    stdout = typeof error.stdout === "string" ? error.stdout : ""
    if (!stdout.trim()) throw new Error("Kvist session process failed.")
  }
  const line = stdout.trim().split(/\r?\n/).filter(Boolean).at(-1)
  let payload
  try {
    payload = JSON.parse(line || "")
  } catch {
    throw new Error("Kvist returned an invalid session response.")
  }
  if (!payload.ok) throw new Error(payload.error || "Session operation failed.")
  return payload
}

async function runConfigInfo(flags = ["--config-info"]) {
  const command = resolveCommand()
  const args = [...command.prefixArgs, "--workspace", workspace, ...flags]
  let stdout = ""
  try {
    const completed = await execFileAsync(command.command, args, {
      cwd: workspace,
      encoding: "utf8",
      timeout: 30000,
      maxBuffer: 4 * 1024 * 1024,
      windowsHide: true,
    })
    stdout = completed.stdout
  } catch (error) {
    stdout = typeof error.stdout === "string" ? error.stdout : ""
    if (!stdout.trim()) throw new Error("Kvist could not read its configuration.")
  }
  const line = stdout.trim().split(/\r?\n/).filter(Boolean).at(-1)
  let payload
  try {
    payload = JSON.parse(line || "")
  } catch {
    throw new Error("Kvist returned an invalid configuration response.")
  }
  if (!payload.ok) throw new Error(payload.error || "Could not read configuration.")
  return payload
}

// The payload can hold an API key, so it goes in on stdin — never argv, which
// is world-readable via `ps` and `/proc`.
function runConfigOp(op, payload) {
  const command = resolveCommand()
  const args = [...command.prefixArgs, "--workspace", workspace, "--config-op", op]
  return new Promise((resolve, reject) => {
    const child = spawn(command.command, args, {
      cwd: workspace,
      windowsHide: true,
      stdio: ["pipe", "pipe", "pipe"],
    })
    let stdout = ""
    const timer = setTimeout(() => child.kill("SIGKILL"), ["chatgpt-login", "claude-agent-login"].includes(op) ? 190000 : 30000)
    child.stdout.setEncoding("utf8")
    child.stdout.on("data", (chunk) => { stdout += chunk })
    child.on("error", () => {
      clearTimeout(timer)
      reject(new Error("Kvist could not update its configuration."))
    })
    child.on("close", () => {
      clearTimeout(timer)
      const line = stdout.trim().split(/\r?\n/).filter(Boolean).at(-1)
      let result
      try {
        result = JSON.parse(line || "")
      } catch {
        reject(new Error("Kvist returned an invalid configuration response."))
        return
      }
      if (!result.ok) reject(new Error(result.error || "Configuration update failed."))
      else resolve(result)
    })
    child.stdin.end(JSON.stringify(payload ?? {}))
  })
}

// A `.kvist` Kvist did not make here is asked about before anything reads it (docs/UI_API.md, `--state-op`): this
// app's runs use `--frontend stdio`, which cannot ask. Closing the question is no answer: nothing runs.
function runStateOp(folder, op) {
  const command = resolveCommand()
  return execFileAsync(command.command, [...command.prefixArgs, "--workspace", folder, "--state-op", op], {
    cwd: folder,
    encoding: "utf8",
    timeout: 30000,
    windowsHide: true,
  }).then(
    (done) => JSON.parse(done.stdout.trim().split(/\r?\n/).filter(Boolean).at(-1) || ""),
    (error) => {
      throw new Error(String(error.stderr || "").trim().split(/\r?\n/).at(-1) || "Kvist could not check this folder's history.")
    },
  )
}

const stateGate = createStateGate({
  status: async (folder) => (await runStateOp(folder, "status")).state,
  ask: async (folder) => {
    const choice = await dialog.showMessageBox(windowRef && !windowRef.isDestroyed() ? windowRef : undefined, {
      type: "question",
      title: "Kvist",
      message: "Trust the Kvist history that came with this folder? / Доверять истории Kvist, которая пришла вместе с этой папкой?",
      detail: `${folder}\n\nThis folder's Kvist history (sessions, memory, undo journal) was not created by Kvist on this computer: it came with the project from elsewhere, or it is from before this one-time check. Trust keeps it. Set aside moves it into .kvist/foreign-... (nothing is deleted) and starts clean.\n\nИстория Kvist в этой папке (сессии, память, журнал отката) создана не Kvist на этом компьютере: она пришла с проектом откуда-то ещё или осталась от времён до этой разовой проверки. «Доверять» оставляет её. «Отложить» переносит её в .kvist/foreign-... (ничего не удаляется) и начинает с чистого листа.`,
      buttons: ["Set aside / Отложить", "Trust / Доверять", "Not now / Не сейчас"],
      defaultId: 2,
      cancelId: 2,
      noLink: true,
    })
    return choice.response === 0 ? "set-aside" : choice.response === 1 ? "trust" : null
  },
  settle: (folder, answer) => runStateOp(folder, answer),
})

async function runJournalOp(op) {
  const resolved = validateWorkspace(workspace)
  await stateGate.ensure(resolved)
  const command = resolveCommand()
  const args = [...command.prefixArgs, "--workspace", resolved, "--journal-op", op]
  let stdout = ""
  try {
    const completed = await execFileAsync(command.command, args, {
      cwd: resolved,
      encoding: "utf8",
      timeout: 30000,
      maxBuffer: 8 * 1024 * 1024,
      windowsHide: true,
    })
    stdout = completed.stdout
  } catch (error) {
    stdout = typeof error.stdout === "string" ? error.stdout : ""
    if (!stdout.trim()) throw new Error("Kvist could not read its change journal.")
  }
  const line = stdout.trim().split(/\r?\n/).filter(Boolean).at(-1)
  let payload
  try {
    payload = JSON.parse(line || "")
  } catch {
    throw new Error("Kvist returned an invalid change-journal response.")
  }
  if (!payload.ok) throw new Error(payload.error || "Change-journal operation failed.")
  return payload
}

async function projectSnapshot(project) {
  try {
    const status = await runSessionOp(project.path, "status")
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
      // Fall through to the workspace picker for an invalid explicit path.
    }
  } else {
    for (const project of projectStore.load()) {
      try {
        return validateWorkspace(project.path)
      } catch {
        // Keep missing projects in the sidebar, but do not activate one.
      }
    }
  }
  const fallback = defaultWorkspace()
  if (fallback) return validateWorkspace(fallback)
  const result = await dialog.showOpenDialog({
    title: "Choose Kvist workspace",
    defaultPath: app.getPath("documents"),
    properties: ["openDirectory", "createDirectory"],
  })
  if (result.canceled || !result.filePaths[0]) return null
  return validateWorkspace(result.filePaths[0])
}

function send(channel, payload) {
  if (leavingApp || !windowRef || windowRef.isDestroyed()) return
  windowRef.webContents.send(channel, payload)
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
    // A chat reply has no `final`.
    if (event.type === "final" || event.type === "turn_end") letLeave(active)
    send("kvist:event", event)
  })
  active.on("diagnostic", (diagnostic) => {
    lastDiagnostic = diagnostic
  })
  active.on("protocol-error", (error) => {
    send("kvist:protocol-error", { message: error.message })
  })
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
  lastDiagnostic = ""
  const command = resolveCommand()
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

function registerIpc() {
  ipcMain.handle("kvist:bootstrap", async () => ({
    ...(await navigationSnapshot()),
    protocolVersion: PROTOCOL_VERSION,
    initialGoal: process.env.KVIST_INITIAL_GOAL || "",
  }))

  ipcMain.handle("kvist:navigation", () => navigationSnapshot())

  ipcMain.handle("kvist:mentions", () => runConfigInfo(["--skill-op", "mentions"]))
  ipcMain.handle("kvist:config-info", () => runConfigInfo())

  ipcMain.handle("kvist:add-custom-provider", async (_event, payload) => {
    await requireIdle()
    return runConfigOp("add-custom-provider", payload)
  })

  ipcMain.handle("kvist:delete-custom-provider", async (_event, payload) => {
    await requireIdle()
    return runConfigOp("delete-custom-provider", payload)
  })

  ipcMain.handle("kvist:claude-agent-auth", async (_event, connect) => {
    await requireIdle()
    return runConfigOp(connect ? "claude-agent-login" : "claude-agent-logout", {})
  })
  ipcMain.handle("kvist:chatgpt-login", async () => {
    await requireIdle()
    return runConfigOp("chatgpt-login", {})
  })
  ipcMain.handle("kvist:chatgpt-logout", async () => {
    await requireIdle()
    return runConfigOp("chatgpt-logout", {})
  })

  ipcMain.handle("kvist:changes", () => runJournalOp("changes"))

  ipcMain.handle("kvist:revert", async () => {
    await requireIdle()
    return runJournalOp("revert")
  })

  ipcMain.handle("kvist:get-api-settings", () => runConfigOp("get-api-settings", null))

  ipcMain.handle("kvist:update-api-settings", async (_event, payload) => {
    await requireIdle()
    return runConfigOp("update-api-settings", payload)
  })

  ipcMain.handle("kvist:full-reset", async () => {
    await requireIdle()
    return runConfigOp("full-reset", null)
  })

  ipcMain.handle("kvist:delete-session", async (_event, payload) => {
    await requireIdle()
    const resolved = rememberWorkspace(payload?.workspace || workspace)
    await runSessionOp(resolved, "delete", payload?.name || "")
    return { navigation: await navigationSnapshot() }
  })

  ipcMain.handle("kvist:choose-workspace", async () => {
    const result = await dialog.showOpenDialog(windowRef, {
      title: "Choose Kvist workspace",
      defaultPath: workspace,
      properties: ["openDirectory", "createDirectory"],
    })
    if (result.canceled || !result.filePaths[0]) return null
    workspace = rememberWorkspace(result.filePaths[0])
    return workspace
  })

  ipcMain.handle("kvist:activate-project", async (_event, projectPath) => {
    await requireIdle()
    workspace = rememberWorkspace(projectPath)
    return navigationSnapshot()
  })

  ipcMain.handle("kvist:new-session", async (_event, projectPath) => {
    await requireIdle()
    workspace = rememberWorkspace(projectPath || workspace)
    const status = await runSessionOp(workspace, "new")
    return { name: status.active_session, navigation: await navigationSnapshot() }
  })

  ipcMain.handle("kvist:switch-session", async (_event, payload) => {
    await requireIdle()
    workspace = rememberWorkspace(payload?.workspace)
    const status = await runSessionOp(workspace, "switch", payload?.name || "")
    return { status, navigation: await navigationSnapshot() }
  })

  ipcMain.handle("kvist:start", (_event, payload) =>
    startRunner(payload, (active) => active.start(payload?.goal || "", payload?.options || {})))
  ipcMain.handle("kvist:resume", (_event, payload) =>
    startRunner(payload, (active) => active.resume(payload?.options || {})))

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

  // A helper's service session is read here without switching the person's
  // conversation: --session-op history only reads its journal.
  ipcMain.handle("kvist:helper-history", async (_event, payload) => {
    const name = String(payload?.session || "")
    if (!/^helper-[A-Za-z0-9._-]{1,120}$/.test(name)) throw new Error("Not a helper session.")
    return runSessionOp(workspace, "history", name)
  })

  ipcMain.handle("kvist:show-artifact", (_event, payload) => {
    const target = path.resolve(String(payload?.path || ""))
    const root = path.resolve(workspace || "", ".kvist", "artifacts")
    if (!workspace || !target.startsWith(root + path.sep)) throw new Error("Not a Kvist artifact.")
    shell.showItemInFolder(target)
    return { ok: true }
  })
}

function createWindow() {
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

  const openPanel = process.env.KVIST_CAPTURE_PANEL
  windowRef.loadFile(
    path.join(__dirname, "../renderer/index.html"),
    openPanel ? { query: { panel: openPanel } } : undefined,
  )
  windowRef.webContents.setWindowOpenHandler(({ url }) => {
    if (/^(https?:|mailto:)/i.test(url)) void shell.openExternal(url)
    return { action: "deny" }
  })
  windowRef.webContents.on("render-process-gone", () => {
    if (runner) runner.failClosedPending()
    void stopRunner()
  })
  windowRef.on("closed", () => {
    windowRef = null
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
  workspace = await resolveInitialWorkspace()
  if (!workspace) {
    app.quit()
    return
  }
  workspace = rememberWorkspace(workspace)
  // A launch starts in its own session instead of reopening the previous
  // run's conversation. An interrupted task keeps its session so it stays
  // resumable, so a failure here must not block startup.
  try {
    await runSessionOp(workspace, "launch")
  } catch (error) {
    lastDiagnostic = error.message
  }
  registerIpc()
  createWindow()
}).catch((error) => {
  void dialog.showErrorBox("Kvist failed to start", error.message)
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
