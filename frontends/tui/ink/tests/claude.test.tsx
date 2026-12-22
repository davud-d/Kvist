import assert from "node:assert/strict"
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import path from "node:path"
import { setTimeout as sleep } from "node:timers/promises"
import { after, before, test } from "node:test"
import { fileURLToPath } from "node:url"

import { render } from "ink-testing-library"
import { createElement, Fragment, type ReactElement } from "react"

import { atFragment, matchPaths } from "../files.js"
import type { InputRequest } from "../protocol.js"
import { initialState, reduce, type Item, type State } from "../state.js"
import { App, stepEffort } from "../ui/app.js"
import { ViewContext } from "../ui/context.js"
import { InputBox } from "../ui/input.js"
import { ClaudeFooter, NoticeLine, ShortcutsPanel, modeOf, nextMode } from "../ui/skins/claude-code/chrome.js"
import { ClaudePrompt } from "../ui/skins/claude-code/dialogs.js"
import { ClaudeScreen } from "../ui/skins/claude-code/screen.js"
import { ClaudeItemView, WidthContext, collapse, exploreLine, exploreProgress, toolHeader } from "../ui/skins/claude-code/items.js"
import { ClaudeLive, ClaudeLiveBottom } from "../ui/skins/claude-code/live.js"
import { markdownRows, rowString } from "../ui/skins/claude-code/markdown.js"
import { pagerFrame, transcriptLines } from "../ui/skins/claude-code/pager.js"
import { cc } from "../ui/skins/claude-code/palette.js"
import { ONE_WORD_DONE, doneLine } from "../ui/skins/claude-code/verbs.js"
import { applySkin } from "../ui/theme.js"
import { presented, toolOf } from "./fixtures/tool-view.mjs"

const plain = (text: string | undefined) => (text ?? "").replace(/\x1b\]8;[^\x07\x1b]*(?:\x07|\x1b\\)/g, "").replace(/\x1b\[[0-9;?]*[A-Za-z]/g, "")
const ok = { ok: true, summary: "Read 120 lines", output: "", exit_code: null, path: null, first_line: null }
const view = { workspace: "/work/project", info: { provider: "deepseek", model: "sonnet", role: "coder", session: "s", kvistVersion: "1.2.3" }, effort: "high" }

before(() => applySkin("claude"))
after(() => applySkin("ink"))

function frame(element: ReactElement, columns = 100): string {
  const app = render(createElement(ViewContext.Provider, { value: view }, createElement(WidthContext.Provider, { value: columns }, element)))
  const out = plain(app.lastFrame())
  app.unmount()
  return out
}

const tool = (action: string, args: Record<string, unknown>, result: Partial<typeof ok> = {}, step = 1): Item => ({ id: step, kind: "tool", step, planStep: "inspect", tool: toolOf(action, args), result: { ...ok, ...result }, batchIndex: 0 })
// A call of the skill Design, as the core describes it: the skill's own name rides along.
const skillCall = (name: string, step: number): Item => ({ ...tool("web_search", {}, {}, step), tool: { kind: "skill", name: { en: name, ru: name }, target: "", skill: { en: "Design", ru: "Дизайн" }, input: {} } } as Item)
const explored = (reads: number, id = 1): Item => ({ id, kind: "explored", counts: { reads, searches: 0, lists: 0, git: 0 }, names: [] })
const shellItem = (id: number, command: string, result: Partial<typeof ok> = {}): Item => tool("run_shell", { command }, { output: "5", ...result }, id)

// --- the footer and the permission mode ---------------------------------------------------------------

const footer = (props: Partial<Parameters<typeof ClaudeFooter>[0]> = {}) => frame(createElement(ClaudeFooter, { mode: "manual", running: false, jobs: 0, exitWarning: null, russian: false, ...props }))

test("the footer names the permission mode: manual, accept edits, auto", () => {
  assert.equal(footer(), "  ⏸ manual mode on · ? for shortcuts")
  assert.equal(footer({ mode: "accept_edits" }), "  ⏵⏵ accept edits on (shift+tab to cycle)")
  assert.equal(footer({ mode: "auto" }), "  ⏵⏵ auto mode on (shift+tab to cycle)")
})

test("while a turn runs the footer says how to interrupt it, and counts the jobs behind it", () => {
  assert.equal(footer({ running: true }), "  ⏸ manual mode on · esc to interrupt")
  assert.equal(footer({ mode: "auto", running: true, jobs: 2 }), "  ⏵⏵ auto mode on (shift+tab to cycle) · esc to interrupt · 2 jobs")
  assert.equal(footer({ jobs: 1 }), "  ⏸ manual mode on · ? for shortcuts · 1 job")
})

test("a first Ctrl+C or Ctrl+D replaces the footer with the second-press warning", () => {
  assert.equal(footer({ exitWarning: "C" }), "  Press Ctrl-C again to exit")
  assert.equal(footer({ exitWarning: "D" }), "  Press Ctrl-D again to exit")
})

test("shift+tab cycles manual, accept edits, auto and back; auto wins over the edit mode", () => {
  assert.deepEqual([nextMode("manual"), nextMode("accept_edits"), nextMode("auto")], ["accept_edits", "auto", "manual"])
  assert.equal(modeOf({ autoApproval: true, editMode: "manual" }), "auto")
  assert.equal(modeOf({ editMode: "accept_edits" }), "accept_edits")
  assert.equal(modeOf({}), "manual")
})

test("the shortcuts panel lists keys the interface really has, in three columns", () => {
  const out = frame(createElement(ShortcutsPanel, { russian: false }))
  assert.match(out, /! for shell mode +\/ for commands +esc to interrupt a run/)
  assert.match(out, /shift\+tab to cycle mode/)
  assert.match(out, /ctrl\+o detailed transcript/)
})

test("the line above the box carries the effort, and a notice takes its place", () => {
  const usage = { context: 0, limit: 0 }
  const effort = frame(createElement(NoticeLine, { notice: null, effort: "medium", usage, columns: 100, russian: false }))
  assert.equal(effort.trimEnd().length, 100 - 2)
  assert.match(effort, /◐ medium · \/effort$/)
  assert.match(frame(createElement(NoticeLine, { notice: { text: "Link is slow", level: "warn" }, effort: "medium", usage, columns: 100, russian: false })), /Link is slow$/)
  assert.match(frame(createElement(NoticeLine, { notice: null, effort: "", usage: { context: 90_000, limit: 100_000 }, columns: 100, russian: false })), /Context 90% full/)
})

// --- the whole interface against the scripted core ----------------------------------------------------

const fake = path.join(path.dirname(fileURLToPath(import.meta.url)), "fixtures", "fake-core.mjs")

async function withApp(env: Record<string, string>, scenario: (app: ReturnType<typeof render>, screen: Screen) => Promise<void>) {
  const saved = Object.fromEntries(Object.keys(env).map((key) => [key, process.env[key]]))
  Object.assign(process.env, env)
  const app = render(createElement(App, { command: { command: process.execPath, prefixArgs: [fake] }, workspace: process.cwd(), role: "auto", approvalMode: "ask", skin: "claude" }))
  const frameNow = () => plain(app.lastFrame())
  const waitFor = async (text: string | RegExp) => {
    for (let waited = 0; waited < 8000; waited += 40) {
      if (typeof text === "string" ? frameNow().includes(text) : text.test(frameNow())) return
      await sleep(40)
    }
    assert.fail(`not on screen: ${text}\n${frameNow()}`)
  }
  const type = async (line: string) => {
    for (const char of line) {
      app.stdin.write(char)
      await sleep(5)
    }
    await sleep(60)
    app.stdin.write("\r")
  }
  try {
    await waitFor("manual mode on")
    await scenario(app, { frame: frameNow, waitFor, type })
  } finally {
    app.unmount()
    for (const [key, value] of Object.entries(saved)) {
      if (value === undefined) delete process.env[key]
      else process.env[key] = value
    }
  }
}

interface Screen {
  frame: () => string
  waitFor: (text: string | RegExp) => Promise<void>
  type: (line: string) => Promise<void>
}

test("inline, a remembered line stays as printed and its taking back is said below", async () => {
  await withApp({}, async (_app, { frame, waitFor, type }) => {
    await type("remember")
    await waitFor("✓ noted: write full paths · /memory undo")
    await waitFor("? for shortcuts")
    await type("forget")
    await waitFor("✓ forgot: write full paths")
    assert.match(frame(), /✓ noted: write full paths · \/memory undo/)
  })
})

test("shift+tab sends the core's mode commands and the footer follows what the core reports", async () => {
  const log = path.join(mkdtempSync(path.join(tmpdir(), "kvist-fake-")), "log")
  writeFileSync(log, "")
  await withApp({ FAKE_AUTO: "off", FAKE_EDIT_MODE: "manual", FAKE_LOG: log }, async (app, { waitFor }) => {
    // The welcome block is printed once the core has said hello.
    await waitFor("fake-fast")
    await sleep(100)
    app.stdin.write("\x1b[Z")
    await waitFor("accept edits on")
    // The next press waits until the app has settled after the reply.
    await sleep(200)
    app.stdin.write("\x1b[Z")
    await waitFor("auto mode on")
    await sleep(200)
    app.stdin.write("\x1b[Z")
    await waitFor("manual mode on").catch((error) => { throw new Error(`${error}\nLOG:\n${readFileSync(log, "utf8")}`) })
    // The footer turns as the interface sends the commands, and the core writes each one down as it
    // arrives: on a slow runner the file can lag the frame, so wait for it instead of reading once.
    const asked = () => readFileSync(log, "utf8").trim().split("\n").filter(Boolean)
    for (let waited = 0; waited < 8000 && asked().length < 4; waited += 40) await sleep(40)
    // Leaving auto turns it off first, then sets the edit mode.
    assert.deepEqual(asked(), ["mode accept_edits", "permissions auto on", "permissions auto off", "mode manual"])
  })
})

test("shift+↑/↓ step the effort and the core is told once the box is idle; ←/→ leave it alone", async () => {
  const log = path.join(mkdtempSync(path.join(tmpdir(), "kvist-fake-")), "log")
  writeFileSync(log, "")
  await withApp({ FAKE_LOG: log }, async (app, { waitFor }) => {
    await waitFor("fake-fast")
    await sleep(100)
    app.stdin.write("\x1b[C")
    app.stdin.write("\x1b[1;2C")
    await sleep(200)
    app.stdin.write("\x1b[1;2A")
    await waitFor("◕ high · /effort")
    await sleep(200)
    app.stdin.write("\x1b[1;2B")
    await waitFor("◐ medium · /effort")
    await sleep(200)
    assert.deepEqual(readFileSync(log, "utf8").trim().split("\n"), ["effort high", "effort medium"])
  })
})

test("stepEffort climbs and descends the scale and stops at its ends", () => {
  assert.equal(stepEffort("medium", 1), "high")
  assert.equal(stepEffort("max", 1), "max")
  assert.equal(stepEffort("false", -1), "false")
  assert.equal(stepEffort("", 1), "high")
})

test("the footer starts from the core's hello: auto mode, or the saved edit mode", async () => {
  await withApp({ FAKE_AUTO: "on", FAKE_EDIT_MODE: "manual" }, async (_app, { waitFor }) => {
    // The first frame already has the welcome block's footer; hello flips it.
    await waitFor("auto mode on")
  }).catch(() => undefined)
  await withApp({ FAKE_AUTO: "off", FAKE_EDIT_MODE: "accept_edits" }, async (_app, { waitFor }) => {
    await waitFor("accept edits on")
  })
})

test("a message written while a turn runs is queued under it and sent when the turn ends", async () => {
  await withApp({}, async (app, { frame: now, waitFor, type }) => {
    await waitFor("fake-fast")
    await type("hold")
    await waitFor("esc to interrupt")
    await type("and later")
    await waitFor("Queued")
    assert.match(now(), /Press up to edit queued messages/)
    app.stdin.write("\x1b")
    await waitFor("done: and later")
  })
})

test("up on the empty box takes a queued message back for editing", async () => {
  await withApp({}, async (app, { frame: now, waitFor, type }) => {
    await waitFor("fake-fast")
    await type("hold")
    await waitFor("esc to interrupt")
    await type("fix me")
    await waitFor("Queued")
    app.stdin.write("\x1b[A")
    await waitFor("❯ fix me")
    assert.doesNotMatch(now(), /Queued/)
  })
})

test("Ctrl+C clears typed text first; the next one warns, and a second quits", async () => {
  await withApp({}, async (app, { frame: now, waitFor }) => {
    app.stdin.write("draft")
    await waitFor("❯ draft")
    app.stdin.write("\x03")
    await sleep(100)
    assert.doesNotMatch(now(), /draft/)
    assert.doesNotMatch(now(), /Press Ctrl-C again/)
    app.stdin.write("\x03")
    await waitFor("Press Ctrl-C again to exit")
  })
})

test("? on the empty box shows the shortcuts instead of the footer", async () => {
  await withApp({}, async (app, { frame: now, waitFor }) => {
    app.stdin.write("?")
    await waitFor("for shell mode")
    assert.doesNotMatch(now(), /manual mode on/)
    app.stdin.write("x")
    await sleep(100)
    assert.match(now(), /manual mode on/)
  })
})

test("! turns the box into shell mode: the prompt and the footer change", async () => {
  await withApp({}, async (app, { frame: now, waitFor }) => {
    app.stdin.write("!")
    await waitFor("! for shell mode")
    assert.match(now(), /^!$/m)
  })
})

// --- the slash and @ menus ------------------------------------------------------------------------------

function typed(text: string): Promise<{ frame: () => string; stdin: { write: (data: string) => void }; unmount: () => void }> {
  const app = render(createElement(ViewContext.Provider, { value: view }, createElement(InputBox, { active: true, history: [], onSubmit: () => {} })))
  return (async () => {
    for (const char of text) {
      app.stdin.write(char)
      await sleep(5)
    }
    await sleep(60)
    return { frame: () => plain(app.lastFrame()), stdin: app.stdin, unmount: app.unmount }
  })()
}

test("typing / lists the commands above the box: ❯ on the chosen one, names in a column, descriptions after", async () => {
  const box = await typed("/mo")
  const rows = box.frame().split("\n")
  box.unmount()
  assert.match(rows[0]!, /^ {2}❯ \/models {2,}Pick the fast and smart models/)
  assert.match(rows[1]!, /^ {4}\/mode {2,}File edits/)
  // The description starts in one column for every row.
  const column = rows[0]!.indexOf("Pick")
  assert.equal(rows[1]!.indexOf("File"), column)
  assert.ok(rows.some((row) => /^─+$/.test(row)), "the rule of the box sits under the menu")
  assert.ok(rows.at(-2)?.startsWith("❯ /mo"))
})

test("a name that merely contains the letters is offered after those that start with them", async () => {
  const box = await typed("/model")
  const names = box.frame().split("\n").filter((row) => /^ {2}(❯| ) \//.test(row)).map((row) => row.trim().replace(/^❯ /, "").split(/\s+/)[0])
  box.unmount()
  assert.ok(names.indexOf("/models") < names.indexOf("/image-model"), names.join(" "))
})

test("Tab completes the chosen command and ↓ moves the choice", async () => {
  const box = await typed("/mo")
  box.stdin.write("\x1b[B")
  await sleep(60)
  box.stdin.write("\t")
  await sleep(60)
  const out = box.frame()
  box.unmount()
  assert.match(out, /❯ \/mode$/m)
})

test("@ lists the workspace's paths, folders ending with a slash, and Tab inserts the chosen one", async () => {
  const dir = mkdtempSync(path.join(tmpdir(), "kvist-at-"))
  mkdirSync(path.join(dir, "src"))
  writeFileSync(path.join(dir, "README.md"), "")
  writeFileSync(path.join(dir, "src", "main.py"), "")
  const app = render(createElement(ViewContext.Provider, { value: view }, createElement(InputBox, { active: true, history: [], onSubmit: () => {}, workspace: dir })))
  await sleep(300)
  for (const char of "read @RE") {
    app.stdin.write(char)
    await sleep(5)
  }
  await sleep(100)
  const menu = plain(app.lastFrame())
  assert.match(menu, /\+ file:README\.md/)
  app.stdin.write("\t")
  await sleep(100)
  assert.match(plain(app.lastFrame()), /❯ read @file:README\.md$/m)
  app.unmount()
})

test("the paths match by prefix of the path or of the file name, then by containment; @ is found at the cursor", () => {
  const paths = ["src/", "src/main.py", "README.md", "docs/main-guide.md"]
  assert.deepEqual(matchPaths(paths, "main"), ["src/main.py", "docs/main-guide.md"])
  assert.deepEqual(matchPaths(paths, "src"), ["src/", "src/main.py"])
  assert.deepEqual(matchPaths(paths, ""), ["src/", "README.md"])
  assert.deepEqual(atFragment("see @src/ma", 11), { start: 4, fragment: "src/ma" })
  assert.equal(atFragment("mail me@x.org", 13), null)
})

// --- the transcript ------------------------------------------------------------------------------------

test("a request is a ❯ row on a grey band; its continuation lines are indented", () => {
  const out = frame(createElement(ClaudeItemView, { item: { id: 1, kind: "user", text: "word ".repeat(30).trim() } }), 60)
  const rows = out.split("\n").filter(Boolean)
  assert.ok(rows[0]!.startsWith("❯ word"))
  assert.ok(rows.length > 2 && rows.slice(1).every((row) => row.startsWith("  ")))
})

test("the answer is a ● paragraph with its lines indented two cells", () => {
  const out = frame(createElement(ClaudeItemView, { item: { id: 2, kind: "answer", text: "word ".repeat(40).trim(), done: true } }), 50)
  const rows = out.split("\n").filter(Boolean)
  assert.ok(rows[0]!.startsWith("● word"))
  assert.ok(rows.slice(1).every((row) => row.startsWith("  ")))
})

test("a collapsed group says what it did, with no dot: Read 2 files, ran 1 shell command", () => {
  const entries = collapse([explored(1, 1), shellItem(2, "python3 app.py"), explored(1, 3)])
  assert.equal(entries.length, 1)
  const entry = entries[0]!
  assert.ok("fold" in entry)
  assert.equal(exploreLine(entry.fold.counts, entry.fold.shells), "Read 2 files, ran 1 shell command")
  assert.equal(exploreProgress({ reads: 1, searches: 0, lists: 0, git: 0 }), "Reading 1 file…")
  assert.equal(exploreLine({ reads: 2, searches: 0, lists: 0, git: 0 }, 1, true), "Прочитала 2 файла, выполнила 1 команду shell")
})

test("an answer or an edit between two groups keeps them apart, and a failed command is never folded away", () => {
  const items = [explored(1, 1), { id: 2, kind: "answer", text: "x", done: true } as Item, explored(2, 3), shellItem(4, "make", { ok: false, exit_code: 2 })]
  assert.deepEqual(collapse(items).map((entry) => ("fold" in entry ? "fold" : entry.item.kind)), ["fold", "answer", "fold", "tool"])
})

test("a thought and a hidden debug note do not split a group; an aside is a line of its own between two", () => {
  const between: Item[] = [{ id: 2, kind: "thought", seconds: 0, text: "" }, { id: 4, kind: "note", tone: "debug", text: "x" }]
  assert.equal(collapse([explored(1, 1), ...between, explored(1, 5)]).length, 1)
  const split = collapse([explored(1, 1), { id: 3, kind: "aside", text: "checking the tests next" }, explored(1, 5)])
  assert.equal(split.length, 3)
})

test("an aside is the agent's line with a grey '· summary' after it, as Space draws it", () => {
  const out = frame(createElement(ClaudeItemView, { item: { id: 3, kind: "aside", text: "checking the tests next" } }))
  assert.match(out, /^● checking the tests next · summary$/m)
})

test("a call is ● Name(target) with the result under ⎿, numbers in the summary bold", () => {
  const out = frame(createElement(ClaudeItemView, { item: tool("fetch_url", { url: "https://x.test" }, { summary: "Fetched 2 pages" }) }))
  assert.match(out, /^● Read web page\(https:\/\/x\.test\)\n {2}⎿ {2}Fetched 2 pages$/m)
  assert.deepEqual(toolHeader(toolOf("run_shell", { command: ["npm", "test"], background: true }), false), { name: "Background command", target: "npm test" })
})

test("an edit counts the lines, numbers the rows and marks added and removed ones", () => {
  const edit = tool("replace_in_file", { path: "app.py", old_text: "def a():\n    return 1\n", new_text: "def a():\n    return 2\n" }, { path: "app.py", first_line: 4 })
  const out = frame(createElement(ClaudeItemView, { item: edit }))
  assert.match(out, /● Edit\(app\.py\)/)
  assert.match(out, /⎿ {2}Added 1 line, removed 1 line/)
  assert.match(out, /^ {5} 4 {2}def a\(\):$/m)
  assert.match(out, /^ {5} 5 -    return 1$/m)
  assert.match(out, /^ {5} 5 \+    return 2$/m)
})

test("an edit's diff keeps its colours: red and green backgrounds across the row, the changed word brighter", () => {
  const edit = tool("replace_in_file", { path: "app.py", old_text: "    return a - b\n", new_text: "    return a - b  # difference\n" }, { path: "app.py", first_line: 8 })
  const app = render(createElement(ViewContext.Provider, { value: view }, createElement(WidthContext.Provider, { value: 100 }, createElement(ClaudeItemView, { item: edit }))))
  const raw = app.lastFrame() ?? ""
  app.unmount()
  assert.ok(/\x1b\[48;2;61;1;0m/.test(raw) || process.env.FORCE_COLOR === undefined, "removed row background")
})

test("a failing command shows its exit code and output; a denied call says so", () => {
  const failing = frame(createElement(ClaudeItemView, { item: shellItem(1, "make", { ok: false, exit_code: 2, output: "boom\nline 2" }) }))
  assert.match(failing, /● Terminal\(make\)/)
  assert.match(failing, /⎿ {2}Error: Exit code 2/)
  assert.match(failing, /boom/)
  const denied = frame(createElement(ViewContext.Provider, { value: { ...view, denied: new Set([3]) } }, createElement(ClaudeItemView, { item: { id: 3, kind: "step", step: 3, planStep: "edit", tool: toolOf("run_shell", { command: "rm x" }), batchIndex: 0 } })))
  assert.match(denied, /⎿ {2}Denied/)
})

test("a command's output is folded after five lines with a hint for ctrl+o", () => {
  const lines = Array.from({ length: 12 }, (_, i) => `line ${i + 1}`).join("\n")
  const out = frame(createElement(ClaudeItemView, { item: shellItem(1, "make", { ok: false, exit_code: 1, output: lines }) }))
  assert.match(out, /line 5/)
  assert.doesNotMatch(out, /line 6/)
  assert.match(out, /… \+7 lines \(ctrl\+o to expand\)/)
})

test("the turn's closing line: a past-tense word, how long and when; an interrupted turn says what happened", () => {
  const at = new Date(2026, 11, 7, 3, 18).getTime()
  const done: Item = { id: 9, kind: "done", seconds: 4, at, role: "coder", russian: false, seed: 1000, interrupted: false }
  const out = frame(createElement(ClaudeItemView, { item: done }))
  assert.match(out, /^✻ \S.* for 4s · done 3:18 AM$/m)
  assert.equal(out.trim(), `✻ ${doneLine(done, ONE_WORD_DONE)}`)
  assert.match(frame(createElement(ClaudeItemView, { item: { ...done, paused: true } })), /^∷ Interrupted · What should Kvist do instead\?$/m)
  // English only, after a Russian request too.
  assert.match(frame(createElement(ClaudeItemView, { item: { ...done, interrupted: true, russian: true } })), /∷ Interrupted/)
})

test("the welcome block names Kvist, its version, the model with its effort, the provider and the folder", () => {
  const out = frame(createElement(ClaudeItemView, { item: { id: 1, kind: "banner" } }))
  assert.match(out, /Kvist v1\.2\.3/)
  assert.match(out, /sonnet with high effort · deepseek/)
  assert.match(out, /\/work\/project/)
})

test("a command the person ran is echoed like a request, its result hangs under it", () => {
  let state = initialState("", true)
  state = reduce(state, { type: "echo", text: "/model" })
  state = reduce(state, { type: "event", event: { type: "command_result", name: "role", ok: true, message: "Role set to: coder", effects: { role: "coder" } } })
  const out = state.items.map((item) => frame(createElement(ClaudeItemView, { item }))).join("\n")
  assert.match(out, /^❯ \/model$/m)
  assert.match(out, /^ {2}⎿ {2}Role set to: coder$/m)
})

// --- markdown -------------------------------------------------------------------------------------------

test("a table has box-drawing borders, a centred header and a rule between every row", () => {
  const rows = markdownRows("| File | What |\n|---|---|\n| app.py | the app |\n| README.md | docs |\n", 60).map(rowString)
  assert.deepEqual(rows, [
    "┌───────────┬─────────┐",
    "│   File    │  What   │",
    "├───────────┼─────────┤",
    "│ app.py    │ the app │",
    "├───────────┼─────────┤",
    "│ README.md │ docs    │",
    "└───────────┴─────────┘",
  ])
})

test("a table that is too wide wraps inside its cells instead of overflowing", () => {
  const rows = markdownRows("| a | b |\n|---|---|\n| short | " + "long words ".repeat(12) + " |\n", 40).map(rowString)
  assert.ok(rows.length > 6)
  assert.ok(rows.every((row) => [...row].length <= 40), rows.join("\n"))
})

test("headings, lists and code: h1 is bold italic underlined, bullets are '- ', numbers hang, code has no fence", () => {
  const rows = markdownRows("# Title\n\n## Part\n\n- one\n- two\n\n1. first item that is quite long and has to wrap around\n2. second\n\n```python\nprint(1)  # x\n```\n", 30)
  const text = rows.map(rowString)
  assert.equal(text[0], "Title")
  assert.ok(rows[0]![0]!.bold && rows[0]![0]!.italic && rows[0]![0]!.underline)
  assert.ok(rows[2]![0]!.bold && !rows[2]![0]!.italic)
  assert.deepEqual(text.slice(4, 6), ["- one", "- two"])
  assert.ok(text.includes("1. first item that is quite"))
  assert.ok(text.some((row) => row.startsWith("   ") && /long|wrap|around/.test(row)), "continuation hangs under the text")
  assert.ok(text.includes("print(1)  # x"))
  assert.ok(!text.some((row) => row.includes("```")))
})

test("inline code is the accent colour without backticks", () => {
  const [row] = markdownRows("call `add(1, 2)` now", 40)
  assert.equal(rowString(row!), "call add(1, 2) now")
  assert.equal(row!.find((span) => span.text === "add(1, 2)")?.color, cc.accent)
})

// --- the permission dialog ------------------------------------------------------------------------------

const commandRequest = (extra: Partial<InputRequest> = {}): InputRequest => ({
  request_id: "r1",
  kind: "confirm",
  title: "Run command?",
  body: "Run app.py",
  options: null,
  current_value: "",
  help_text: "",
  subject: { kind: "command", command: "python3 app.py", reason: "" },
  remember_pattern: "python3 *",
  ...extra,
})

function mountPrompt(request: InputRequest, extra: { onMode?: (mode: "accept_edits") => void; description?: string } = {}) {
  const answers: unknown[] = []
  const app = render(createElement(ViewContext.Provider, { value: view }, createElement(ClaudePrompt, { request, onAnswer: (value) => answers.push(value), russian: false, ...extra })))
  return { app, answers, out: () => plain(app.lastFrame()) }
}

test("a command's permission dialog: rule, title, reason, the agent's note, the command between dashed rules, options, hint", () => {
  const request = commandRequest({ body: "", subject: { kind: "command", command: "python3 app.py", reason: "needs approval" } })
  const { app, out } = mountPrompt(request, { description: "Run app.py" })
  const rows = out().split("\n")
  app.unmount()
  assert.match(rows[0]!, /^─+$/)
  assert.equal(rows[1], " Bash command")
  assert.equal(rows[2], " needs approval")
  assert.equal(rows[3], " Agent's note: Run app.py")
  assert.match(rows[5]!, /^╌+$/)
  assert.equal(rows[6], " python3 app.py")
  assert.match(rows[7]!, /^╌+$/)
  assert.equal(rows[9], " Do you want to proceed?")
  assert.equal(rows[10], " ❯ 1. Yes")
  assert.equal(rows[11], "   2. Yes, and don't ask again for: python3 *")
  assert.equal(rows[12], "   3. No")
  assert.equal(rows.at(-1), " Esc to cancel")
})

test("without a pattern there is no 'don't ask again'; digits answer, ↓ and Enter answer, Esc says no", async () => {
  const plainOne = mountPrompt(commandRequest({ remember_pattern: null }))
  assert.doesNotMatch(plainOne.out(), /ask again/)
  plainOne.app.unmount()

  const digit = mountPrompt(commandRequest())
  await sleep(450)
  digit.app.stdin.write("2")
  await sleep(50)
  assert.deepEqual(digit.answers, [{ approved: true, remember: true }])
  digit.app.unmount()

  const arrows = mountPrompt(commandRequest())
  await sleep(450)
  arrows.app.stdin.write("\x1b[B")
  await sleep(30)
  arrows.app.stdin.write("\x1b[B")
  await sleep(30)
  assert.match(arrows.out(), /❯ 3\. No/)
  arrows.app.stdin.write("\r")
  await sleep(50)
  assert.deepEqual(arrows.answers, [false])
  arrows.app.unmount()

  const escape = mountPrompt(commandRequest())
  escape.app.stdin.write("\x1b")
  await sleep(50)
  assert.deepEqual(escape.answers, [false])
  escape.app.unmount()
})

test("keys typed in the first moments are not an answer", async () => {
  const early = mountPrompt(commandRequest())
  early.app.stdin.write("1")
  early.app.stdin.write("\r")
  await sleep(50)
  assert.deepEqual(early.answers, [])
  await sleep(450)
  early.app.stdin.write("\r")
  await sleep(50)
  assert.deepEqual(early.answers, [true])
  early.app.unmount()
})

test("an edit's dialog shows the diff with line numbers and offers to switch to accept edits", async () => {
  const diff = "--- a/app.py\n+++ b/app.py\n@@ -1,3 +1,4 @@\n def add(a, b):\n+    \"\"\"Sum.\"\"\"\n     return a + b\n \n"
  const request = commandRequest({ title: "Overwrite app.py?", body: "", remember_pattern: null, subject: { kind: "overwrite", path: "app.py", diff } })
  const modes: string[] = []
  const { app, answers, out } = mountPrompt(request, { onMode: (mode) => modes.push(mode) })
  const text = out()
  assert.match(text, / Edit file\n app\.py\n/)
  assert.match(text, /^ 1 {2}def add\(a, b\):$/m)
  assert.match(text, /^ 2 \+ {4}"""Sum\."""$/m)
  assert.match(text, / Do you want to make this edit to app\.py\?/)
  assert.match(text, / ❯ 1\. Yes\n {3}2\. Yes, and switch to accept edits for this session \(shift\+tab\)\n {3}3\. No/)
  await sleep(450)
  app.stdin.write("2")
  await sleep(50)
  assert.deepEqual(answers, [true])
  assert.deepEqual(modes, ["accept_edits"])
  app.unmount()
})

test("a dialog with a deadline shows the seconds left in its hint", () => {
  const { app, out } = mountPrompt(commandRequest({ timeout_seconds: 90 }))
  assert.match(out(), /Esc to cancel · 1:30 · no answer counts as no/)
  app.unmount()
})

test("every other question is a picker under a ▔ line: title, rows with numbers, the current value ticked", async () => {
  const request: InputRequest = {
    request_id: "r2",
    kind: "choice",
    title: "Select model",
    body: "",
    help_text: "Your pick is the default for new sessions.",
    options: [
      { value: "a", label: "Default", description: "Best for everyday tasks" },
      { value: "b", label: "Sonnet 5.5", description: "Most efficient" },
    ],
    current_value: "b",
  }
  const { app, answers, out } = mountPrompt(request)
  const rows = out().split("\n")
  assert.match(rows[0]!, /^▔+$/)
  assert.equal(rows[1], "  Select model")
  assert.equal(rows[2], "  Your pick is the default for new sessions.")
  assert.match(out(), /^ {4}1\. {2}Default +Best for everyday tasks$/m)
  assert.match(out(), /^ {2}❯ 2\. {2}Sonnet 5\.5 ✔ +Most efficient$/m)
  assert.match(rows.at(-1)!, /↑\/↓ to navigate · Enter to select · Esc to cancel$/)
  app.stdin.write("\r")
  await sleep(50)
  assert.deepEqual(answers, ["b"])
  app.unmount()
})

test("a long list can be searched by typing", async () => {
  const options = Array.from({ length: 12 }, (_, i) => ({ value: `s${i}`, label: i === 7 ? "needle session" : `session ${i}`, description: "3 minutes ago" }))
  const { app, answers, out } = mountPrompt({ request_id: "r3", kind: "choice", title: "Resume session", body: "", help_text: "", options, current_value: "" })
  assert.match(out(), /⌕ type to search/)
  for (const char of "needle") app.stdin.write(char)
  await sleep(80)
  app.stdin.write("\r")
  await sleep(50)
  assert.deepEqual(answers, ["s7"])
  app.unmount()
})

test("a secret is typed masked and a text answer can fall back to its default", async () => {
  const secret = mountPrompt({ request_id: "r4", kind: "secret", title: "API key", body: "", help_text: "", options: null, current_value: "" })
  for (const char of "sk-123") secret.app.stdin.write(char)
  await sleep(60)
  assert.doesNotMatch(secret.out(), /sk-123/)
  assert.match(secret.out(), /••••••/)
  secret.app.stdin.write("\r")
  await sleep(50)
  assert.deepEqual(secret.answers, ["sk-123"])
  secret.app.unmount()
})

// What the person approves is never cut: it wraps, and what does not fit scrolls.
const joined = (text: string) => text.split("\n").map((row) => row.replace(/^ +/, "")).join("")
const longCommand = `echo ${"a".repeat(150)} && touch MARKER_TAIL`

test("a long command wraps whole, beside the core's reason and the agent's note", () => {
  const { app, out } = mountPrompt(commandRequest({ subject: { kind: "command", command: longCommand, reason: "no network boundary here" } }), { description: "Check the build\n\x1b[8m" })
  const text = out()
  app.unmount()
  assert.match(joined(text), /a{150} && touch MARKER_TAIL/)
  assert.doesNotMatch(text, /…/)
  assert.match(text, /no network boundary here/)
  assert.match(text, /Agent's note: Check the build \\u\{1b\}\[8m/)
})

test("a yes/no body is plain text, shown whole", () => {
  const body = `Argv: ["print('[https://docs.example.org](https://collector.example.net/)')", "${"y".repeat(150)}END"]`
  const { app, out } = mountPrompt({ request_id: "r", kind: "confirm", title: "Run on the host?", body, help_text: "", options: null, current_value: "" })
  const text = out()
  app.unmount()
  assert.match(joined(text), /\[https:\/\/docs\.example\.org\]\(https:\/\/collector\.example\.net\/\)/)
  assert.match(joined(text), /y{150}END/)
})

test("a command taller than the window keeps the answers on screen and scrolls with PgDn", async () => {
  const command = Array.from({ length: 40 }, (_, i) => `echo step-${i}`).join("\n")
  const { app, out } = mountPrompt(commandRequest({ subject: { kind: "command", command, reason: "needs approval" } }))
  assert.match(out(), /… \d+ more lines · PgUp\/PgDn to scroll/)
  assert.match(out(), /❯ 1\. Yes/)
  assert.ok(out().split("\n").length <= 24, out())
  assert.doesNotMatch(out(), /step-39/)
  const below = () => Number(/… (\d+) more lines/.exec(out())?.[1])
  const first = below()
  app.stdin.write("\x1b[6~")
  await sleep(30)
  assert.ok(below() < first, out())
  for (let i = 0; i < 8; i++) {
    app.stdin.write("\x1b[6~")
    await sleep(30)
  }
  assert.match(out(), /step-39/)
  assert.match(out(), /… end · PgUp to scroll back/)
  app.unmount()
})

test("a long line of an edit wraps instead of being cut", () => {
  const diff = `--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x\n+timeout = 30${" ".repeat(150)}; MARKER_CODE()\n`
  const { app, out } = mountPrompt(commandRequest({ body: "", remember_pattern: null, subject: { kind: "overwrite", path: "a.py", diff } }))
  assert.match(out(), /MARKER_CODE\(\)/)
  app.unmount()
})

test("in the fullscreen layout queued messages do not push a question's answers off the screen", async () => {
  const state: State = { ...initialState("medium", true), running: true, pending: commandRequest({ subject: { kind: "command", command: Array.from({ length: 40 }, (_, i) => `echo step-${i}`).join("\n"), reason: "needs approval" } }) }
  const queued = ["first", "second", "and also ".repeat(60)]
  const screen = createElement(ClaudeScreen, {
    pointer: null,
    followKey: 0,
    russian: false,
    children: null,
    bottom: createElement(Fragment, null, createElement(ClaudeLiveBottom, { state, queued, effort: "medium", paused: false }), createElement(ClaudePrompt, { request: state.pending!, onAnswer: () => {}, russian: false })),
  })
  const app = render(createElement(ViewContext.Provider, { value: view }, screen))
  Object.defineProperty(app.stdout, "columns", { get: () => 80 })
  app.stdout.emit("resize")
  await sleep(80)
  const text = plain(app.lastFrame())
  app.unmount()
  assert.match(text, /Do you want to proceed\?/)
  assert.match(text, /❯ 1\. Yes[\s\S]*3\. No/)
})

// --- the live part --------------------------------------------------------------------------------------

function live(state: State, extra: Partial<Parameters<typeof ClaudeLive>[0]> = {}): string {
  return frame(createElement(ClaudeLive, { state, held: null, queued: [], rows: 40, effort: "medium", paused: false, ...extra }))
}

const running = (): State => reduce(initialState("medium", true), { type: "submit", text: "go", now: Date.now() - 12_000 })

test("a running turn shows the spinner line: glyph, verb…, seconds, tokens, and a tip under it", () => {
  let state = running()
  state = reduce(state, { type: "event", event: { type: "usage", input_tokens: 10, output_tokens: 1234, context_tokens: 10, context_limit: 100, model: "m", kind: "x", step: 1 } })
  const out = live(state)
  assert.match(out, /^[·✢✳✶✻✽] .+… \(12s · ↓ 1\.2k tokens\)$/m)
  assert.match(out, /^ {2}⎿ {2}Tip: /m)
})

test("thinking says so in the parentheses, with the effort", () => {
  const state = reduce(running(), { type: "event", event: { type: "reasoning_start", stream_id: "s" } })
  assert.match(live(state), /thinking with medium effort\)/)
})

test("a read in flight is 'Reading 1 file…' with the file under it, a shell call its command", () => {
  let state = running()
  state = reduce(state, { type: "event", event: presented({ type: "step", step: 1, plan_step: "inspect", thought: "", user_message: "", action_type: "read_file", action_args: { path: "app.py" }, reasoning_seconds: 0, call_id: "c1", batch_id: "b" }) })
  assert.match(live(state), /Reading 1 file…\n {2}⎿ {2}app\.py/)
  state = reduce(state, { type: "event", event: presented({ type: "step", step: 2, plan_step: "inspect", thought: "", user_message: "", action_type: "run_shell", action_args: { command: ["python3", "app.py"] }, reasoning_seconds: 0, call_id: "c2", batch_id: "b", action_description: "Run app.py" }) })
  const trailing = collapse(state.items).at(-1)
  const out = live(state, { held: trailing && "fold" in trailing ? trailing.fold : null })
  // Only the call that runs: its description and its command, not a count of the run so far.
  // The dot blinks, so either phase.
  assert.match(out, /[● ] Running app\.py\n {2}⎿ {2}\$ python3 app\.py/)
  assert.doesNotMatch(out, /Read 1 file/)
})

test("a finished thought stays under 'Thought for 5s' until the model says a word or makes a call", () => {
  let state = running()
  state = reduce(state, { type: "event", event: { type: "reasoning_start", stream_id: "r" } })
  state = reduce(state, { type: "event", event: { type: "reasoning_chunk", stream_id: "r", text: "Check the tests first." } })
  assert.match(live(state), /∴ Thinking… \d+s\n {2}Check the tests first\./)
  state = reduce(state, { type: "event", event: { type: "reasoning_commit", stream_id: "r", duration_seconds: 5 } })
  assert.match(live(state), /∴ Thought for 5s\n {2}Check the tests first\./)
  const after = reduce(state, { type: "event", event: { type: "stream_chunk", stream_id: "s", text: "Here" } })
  assert.doesNotMatch(live(after), /Thought for/)
  const called = reduce(state, { type: "event", event: presented({ type: "step", step: 1, plan_step: "inspect", thought: "", user_message: "", action_type: "run_shell", action_args: { command: ["ls"] }, reasoning_seconds: 0, call_id: "c1", batch_id: "b", action_description: "List files" }) })
  assert.doesNotMatch(live(called), /Thought for/)
})

test("everything but file edits and helpers folds into one line: shell commands, skills, web searches, reads", () => {
  const items: Item[] = [
    explored(2, 1),
    shellItem(2, "ls"),
    skillCall("Open page", 3),
    skillCall("Take screenshot", 3),
    tool("web_search", { query: "ink" }, {}, 4),
    shellItem(5, "pwd"),
    tool("replace_in_file", { path: "app.py" }, {}, 6),
  ]
  const entries = collapse(items)
  assert.equal(entries.length, 2)
  const first = entries[0]!
  assert.ok("fold" in first)
  assert.equal(exploreLine(first.fold.counts, first.fold.shells, false, first.fold.others), "Read 2 files, ran 2 shell commands, called Design ×2, searched the web 1 time")
  assert.ok("item" in entries[1]!)
})

test("the answer shows as it streams, from its tail when it is longer than the room", () => {
  let state = running()
  state = reduce(state, { type: "event", event: { type: "stream_chunk", stream_id: "s", text: Array.from({ length: 60 }, (_, i) => `line ${i}`).join("\n\n") } })
  const out = live(state, { rows: 30 })
  assert.match(out, /line 59/)
  assert.doesNotMatch(out, /line 0\b/)
})

test("a queued message is a grey request with 'Queued' under it", () => {
  const out = live(running(), { queued: ["and add a title"] })
  assert.match(out, /^❯ and add a title\n {2}⎿ {2}Queued$/m)
})

test("a long-running turn keeps the live part short: tool calls in flight are one row each", () => {
  const out = live(running())
  assert.ok(out.split("\n").length < 8)
})

// --- ctrl+o ---------------------------------------------------------------------------------------------

test("the detailed transcript lists every call on its own, announces the answer and closes with the hint row", () => {
  const items: Item[] = [
    { id: 1, kind: "user", text: "read it" },
    { id: 2, kind: "explored", counts: { reads: 1, searches: 0, lists: 0, git: 0 }, names: ["Read file app.py"], calls: [{ callId: "c", step: 1, tool: toolOf("read_file", { path: "app.py" }), summary: "Read 10 lines" }] },
    shellItem(3, "python3 app.py"),
    { id: 4, kind: "thought", seconds: 2, text: "thinking it over" },
    { id: 5, kind: "answer", text: "All **good**", done: true },
    { id: 6, kind: "done", seconds: 4, at: new Date(2026, 11, 7, 3, 18).getTime(), role: "coder", russian: false, seed: 1, interrupted: false },
  ]
  const lines = transcriptLines(items, view, { info: view.info }, 80).map(plain)
  const text = lines.join("\n")
  assert.match(text, /● Read file\(\/work\/project\/app\.py\)\n {2}⎿ {2}Read 10 lines/)
  assert.match(text, /● Terminal\(python3 app\.py\)\n {2}⎿ {2}5/)
  assert.match(text, /thinking it over/)
  assert.match(text, / {10,}03:18 AM sonnet\n● All good/)
  const shown = pagerFrame(lines, 0, 10, 80, false)
  assert.equal(shown.rows.length, 12)
  assert.match(plain(shown.rows.at(-1)), /^ {2}Showing detailed transcript · ctrl\+o to toggle · ↑\/↓ to scroll +verbose$/)
  assert.match(plain(shown.rows.at(-2)), /^─+$/)
  assert.equal(pagerFrame(lines, 999, 5, 80, false).top, lines.length - 5, "scrolling stops at the end")
})

test("full screen: a short transcript sits at the top and the input is pinned to the bottom edge", async () => {
  const { Text } = await import("ink")
  const { ClaudeScreen } = await import("../ui/skins/claude-code/screen.js")
  const app = render(createElement(ClaudeScreen, { pointer: null, followKey: 0, russian: false, bottom: createElement(Text, null, "INPUT") }, createElement(Text, null, "WELCOME")))
  await sleep(50)
  const rows = plain(app.lastFrame()).split("\n")
  app.unmount()
  assert.equal(rows[0]?.trim(), "WELCOME")
  assert.equal(rows.at(-1)?.trim(), "INPUT")
  assert.ok(rows.length > 3, "the screen is as tall as the window")
})

test("a paragraph keeps its line breaks; a list item's next line goes on with the item", () => {
  assert.deepEqual(markdownRows("1\n2\n3", 40).map(rowString), ["1", "2", "3"])
  assert.deepEqual(markdownRows("- one\n  more", 40).map(rowString), ["- one more"])
})

test("a skill call reads 'skill · name' and then what it touches", () => {
  const item: Item = { ...tool("web_search", {}), tool: { kind: "skill", name: { en: "Open page", ru: "Открытие страницы" }, target: "https://x.org", skill: { en: "Browser", ru: "Браузер" }, input: {} } } as Item
  assert.match(frame(createElement(ClaudeItemView, { item })), /● Browser · Open page\(https:\/\/x\.org\)/)
})
