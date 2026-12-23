"use strict"

// The main process around a core that has answered and still reads the message: whatever comes next sends it off
// instead of being refused, and its exit does not end the task that waited for it.
const assert = require("node:assert/strict")
const fs = require("node:fs")
const Module = require("node:module")
const os = require("node:os")
const path = require("node:path")
const test = require("node:test")

const folder = fs.mkdtempSync(path.join(os.tmpdir(), "kvist-leaving-"))
const handlers = {}
const sent = []
const listeners = new Set()
const appEvents = {}

function send(channel, payload) {
  sent.push({ channel, payload })
  for (const listener of listeners) listener()
}

function happened(matches) {
  return new Promise((resolve) => {
    const look = () => {
      if (!sent.some(matches)) return
      listeners.delete(look)
      resolve()
    }
    listeners.add(look)
    look()
  })
}

class BrowserWindow {
  constructor() {
    this.webContents = { send, on() {}, once() {}, setWindowOpenHandler() {} }
  }
  loadFile() {}
  hide() {}
  on() {}
  once() {}
  isDestroyed() { return false }
}

const electron = {
  app: { whenReady: () => Promise.resolve(), on: (name, handler) => { appEvents[name] = handler }, quit() {}, requestSingleInstanceLock: () => true, releaseSingleInstanceLock() {}, getPath: () => folder, isPackaged: false },
  BrowserWindow,
  Menu: { setApplicationMenu() {} },
  dialog: { showErrorBox: (_title, message) => { throw new Error(message) } },
  ipcMain: { handle: (name, handler) => { handlers[name] = handler } },
  nativeTheme: {},
  screen: { getPrimaryDisplay: () => ({ workAreaSize: { width: 1200, height: 800 }, workArea: { x: 0, y: 0, width: 1200, height: 800 } }) },
  shell: {},
}
const core = { command: process.execPath, prefixArgs: [path.join(__dirname, "fixtures", "lingering-kvist")] }
const load = Module._load
Module._load = (request, ...rest) => {
  if (request === "electron") return electron
  if (request === "./command-resolver") return { resolveKvistCommand: () => core, resolveSessionCommand: () => null }
  return load(request, ...rest)
}
process.argv.push("--workspace", folder)
require("../src/main.js")
Module._load = load

const turnEnded = ({ channel, payload }) => channel === "kvist:event" && payload.type === "turn_end"
const exited = ({ channel }) => channel === "kvist:exit"

test.before(async () => {
  while (!handlers["kvist:start"]) await new Promise((resolve) => setImmediate(resolve))
})
test.after(async () => {
  await handlers["kvist:stop"]()
  fs.rmSync(folder, { recursive: true, force: true })
})

for (const [name, payload] of [["kvist:new-session", undefined], ["kvist:start", { goal: "and one more thing" }]]) {
  test(`${name} does not wait for a core that is only reading`, { timeout: 20000 }, async () => {
    await handlers["kvist:stop"]()
    sent.length = 0
    await handlers["kvist:start"]({}, { goal: "hello" })
    await happened(turnEnded)
    assert.equal(sent.some(exited), false)

    await handlers[name]({}, payload)
    // Neither its last events nor its exit (`idle`) may look like a part of the task that is starting.
    const types = sent.filter(({ channel }) => channel === "kvist:event").map(({ payload: event }) => event.type)
    assert.deepEqual(types.slice(0, 4), ["hello", "message", "turn_end", "session_title"])
    assert.deepEqual(sent.filter(exited).map(({ payload: exit }) => [exit.idle, exit.code]), [[true, 0]])
  })
}

test("a stop that comes while a start still waits is for that start", { timeout: 20000 }, async () => {
  await handlers["kvist:stop"]()
  sent.length = 0
  const starting = handlers["kvist:start"]({}, { goal: "hello" })
  assert.deepEqual(handlers["kvist:stop-all"]({}), { ok: true })
  await starting

  // Nothing was launched, and the window is told that its task is over.
  assert.deepEqual(sent.map(({ channel, payload }) => [channel, payload.idle]), [["kvist:exit", false]])
})

test("a pause that comes while a start still waits keeps the message", { timeout: 20000 }, async () => {
  await handlers["kvist:stop"]()
  sent.length = 0
  const starting = handlers["kvist:start"]({}, { goal: "hello" })
  assert.deepEqual(handlers["kvist:pause"]({}), { ok: true })
  await starting

  await happened(({ payload }) => payload.title === '{"type":"pause"}')
  assert.ok(sent.some(({ payload }) => payload.markdown === "You said: hello"))
})

test("quitting while a start still waits leaves no core behind", { timeout: 20000 }, async () => {
  await handlers["kvist:stop"]()
  sent.length = 0
  const starting = handlers["kvist:start"]({}, { goal: "hello" })
  appEvents["before-quit"]({ preventDefault: () => assert.fail("there is no core to wait for") })
  await starting

  assert.deepEqual(sent.map(({ channel }) => channel), ["kvist:exit"])
})

test("the app waits for its core before it quits", { timeout: 20000 }, async () => {
  await handlers["kvist:stop"]()
  await handlers["kvist:start"]({}, { goal: "hello" })
  await happened(turnEnded)
  let prevented = 0
  const quit = new Promise((resolve) => { electron.app.quit = resolve })
  appEvents["before-quit"]({ preventDefault: () => { prevented += 1 } })
  await quit
  appEvents["before-quit"]({ preventDefault: () => { prevented += 1 } })

  assert.equal(prevented, 1)
})

test("a task that is still running refuses what cannot share the folder with it", { timeout: 20000 }, async () => {
  await handlers["kvist:stop"]()
  const starting = handlers["kvist:start"]({}, { goal: "hello" })
  const second = handlers["kvist:start"]({}, { goal: "the same click twice" })

  await starting
  await assert.rejects(second, /current task/)
})
