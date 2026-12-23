import { afterEach, describe, expect, test } from "bun:test"
import { readFileSync } from "node:fs"
import path from "node:path"

import { mount, type Mounted } from "./helpers.js"

let app: Mounted | undefined
afterEach(() => {
  app?.destroy()
  app = undefined
})

const sent = (mounted: Mounted) =>
  readFileSync(path.join(mounted.workspace, "stdin.log"), "utf8")
    .split("\n")
    .filter((line) => line.startsWith("{"))
    .map((line) => JSON.parse(line) as Record<string, unknown>)

// The stand-in core logs what it is sent into its working folder, the test's workspace.
async function start(env: Record<string, string> = {}): Promise<Mounted> {
  const mounted = await mount({ height: 30, env: { FAKE_STDIN_LOG: "stdin.log", ...env } })
  await mounted.waitFor("fake-fast")
  return mounted
}

async function ask(mounted: Mounted, line: string): Promise<void> {
  await mounted.type(line)
  mounted.enter()
}

async function escape(mounted: Mounted): Promise<void> {
  mounted.press("escape")
  await mounted.settle(150)
}

describe("/btw", () => {
  test("during a turn: the panel answers, and Escape closes it without touching the turn", async () => {
    app = await start()
    await ask(app, "hold")
    await app.settle(200)
    await ask(app, "/btw how is it going")
    await app.waitFor("c to copy")
    await app.waitFor("I am halfway through: how is it going")
    expect(app.frame()).toContain("/btw how is it going")
    expect(app.frame()).toContain("c to copy · esc to close")
    await escape(app)
    expect(app.frame()).not.toContain("halfway")
    expect(sent(app).map((message) => message.type)).toEqual(["goal", "command"])
    expect(sent(app)[1]).toEqual({ type: "command", name: "btw", args: ["how is it going"] })
  })

  test("at rest: it opens on the home screen and leaves the prompt as it was", async () => {
    app = await start()
    await ask(app, "/btw how is it going")
    await app.waitFor("c to copy")
    await escape(app)
    expect(app.frame()).not.toContain("halfway")
    await ask(app, "hello again")
    await app.waitFor("done: hello again")
  })

  test("closing an unfinished answer stops it, not the turn", async () => {
    app = await start()
    await ask(app, "hold")
    await app.settle(200)
    await ask(app, "/btw hold")
    await app.waitFor("So far")
    await escape(app)
    await app.settle(200)
    expect(sent(app).slice(2)).toEqual([{ type: "btw_stop", btw_id: "btw_1" }])
  })

  test("an approval of the running turn takes the panel's place, then the panel is back", async () => {
    app = await start({ FAKE_DELAY_MS: "900" })
    await ask(app, "approve-cmd")
    await app.settle(200)
    await ask(app, "/btw still there")
    await app.waitFor("Permission required")
    expect(app.frame()).not.toContain("esc to close")
    await app.settle(700)
    app.enter()
    await app.waitFor("I am halfway through: still there")
    await app.waitFor("esc to close")
  })

  test("a long answer scrolls inside the panel", async () => {
    app = await start()
    await ask(app, "/btw long")
    await app.waitFor("esc to close")
    await app.waitFor("point 1")
    expect(app.frame()).not.toContain("point 30")
    for (let i = 0; i < 4; i++) app.press("down")
    await app.settle(200)
    expect(app.frame()).not.toMatch(/point 4 /)
    expect(app.frame()).toContain("point 5")
    expect(app.frame()).toContain("esc to close")
  })

  test("a bare /btw completes the line; sent empty, the core says how to use it", async () => {
    app = await start()
    await ask(app, "/btw")
    await app.settle(200)
    expect(app.frame()).toContain("/btw")
    expect(app.frame()).not.toContain("esc to close")
    app.enter()
    await app.waitFor("Usage: /btw <question>")
    expect(app.frame()).not.toContain("esc to close")
  })
})
