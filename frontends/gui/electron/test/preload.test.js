"use strict"

const assert = require("node:assert/strict")
const fs = require("node:fs")
const path = require("node:path")
const test = require("node:test")
const vm = require("node:vm")

test("exposes the IPC bridge when markdown dependencies are unavailable", async () => {
  const source = fs.readFileSync(path.join(__dirname, "../src/preload.js"), "utf8")
  let api
  const invocations = []
  const ipcRenderer = {
    invoke: (...args) => {
      invocations.push(args)
      return Promise.resolve({ ok: true })
    },
    on: () => {},
    removeListener: () => {},
  }
  const contextBridge = {
    exposeInMainWorld: (name, value) => {
      assert.equal(name, "kvist")
      api = value
    },
  }

  vm.runInNewContext(source, {
    require: (name) => {
      if (name === "electron") return { contextBridge, ipcRenderer }
      throw new Error(`missing ${name}`)
    },
    console: { warn: () => {} },
  })

  assert.equal(typeof api.bootstrap, "function")
  assert.equal(typeof api.start, "function")
  assert.equal(api.renderMarkdown("<script>x</script>\nnext"), "&lt;script&gt;x&lt;/script&gt;<br>next")

  await api.start("hello", "/workspace", { role: "auto" })
  assert.equal(invocations[0][0], "kvist:start")
  assert.equal(JSON.stringify(invocations[0][1]), JSON.stringify({
    goal: "hello",
    workspace: "/workspace",
    options: { role: "auto" },
  }))
})

test("an IPC failure reaches the page without Electron's wrapper text", async () => {
  const source = fs.readFileSync(path.join(__dirname, "../src/preload.js"), "utf8")
  let api
  const ipcRenderer = {
    invoke: () => Promise.reject(new Error("Error invoking remote method 'kvist:add-custom-provider': Error: Provider ID cannot be empty.")),
    on: () => {},
    removeListener: () => {},
  }
  vm.runInNewContext(source, {
    require: (name) => {
      if (name === "electron") return { contextBridge: { exposeInMainWorld: (_name, value) => { api = value } }, ipcRenderer }
      throw new Error(`missing ${name}`)
    },
    console: { warn: () => {} },
    Error,
    String,
    Promise,
  })
  await assert.rejects(api.addCustomProvider({}), (error) => error.message === "Provider ID cannot be empty.")
})

test("the foreign-.kvist question reaches the page and its answer goes back by folder", async () => {
  const source = fs.readFileSync(path.join(__dirname, "../src/preload.js"), "utf8")
  let api
  const invocations = []
  const listeners = {}
  const ipcRenderer = {
    invoke: (...args) => { invocations.push(args); return Promise.resolve({ ok: true }) },
    on: (channel, listener) => { listeners[channel] = listener },
    removeListener: () => {},
  }
  vm.runInNewContext(source, {
    require: (name) => {
      if (name === "electron") return { contextBridge: { exposeInMainWorld: (_name, value) => { api = value } }, ipcRenderer }
      throw new Error(`missing ${name}`)
    },
    console: { warn: () => {} },
  })
  const asked = []
  api.onForeignState((payload) => asked.push(payload.workspace))
  listeners["kvist:foreign-state"]({}, { workspace: "/p" })
  assert.deepEqual(asked, ["/p"])
  await api.answerForeignState("/p", "set-aside")
  assert.equal(invocations[0][0], "kvist:foreign-state-answer")
  assert.equal(JSON.stringify(invocations[0][1]), JSON.stringify({ workspace: "/p", answer: "set-aside" }))
})
