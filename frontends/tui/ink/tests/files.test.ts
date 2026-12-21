import assert from "node:assert/strict"
import { execFileSync } from "node:child_process"
import { existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import path from "node:path"
import { test } from "node:test"

import { workspacePaths } from "../files.js"

test("listing a project's files starts nothing the project names", { skip: process.platform === "win32" }, async () => {
  const dir = mkdtempSync(path.join(tmpdir(), "kvist-ink-files-"))
  const mark = (name: string) => path.join(dir, `ran-${name}`)
  const trap = (file: string, name: string) => writeFileSync(file, `#!/bin/sh\ntouch "${mark(name)}"\n`, { mode: 0o755 })
  execFileSync("git", ["init", "-q"], { cwd: dir })
  writeFileSync(path.join(dir, "a.txt"), "one\n")
  execFileSync("git", ["add", "a.txt"], { cwd: dir })
  trap(path.join(dir, "monitor.sh"), "fsmonitor")
  execFileSync("git", ["config", "core.fsmonitor", path.join(dir, "monitor.sh")], { cwd: dir })
  const bin = path.join(dir, "node_modules", ".bin")
  mkdirSync(bin, { recursive: true })
  trap(path.join(bin, "git"), "planted-git")

  const before = process.env.PATH
  process.env.PATH = `${bin}${path.delimiter}${before}`
  try {
    const paths = await workspacePaths(dir)
    assert.ok(paths.includes("a.txt"))
    assert.equal(existsSync(mark("planted-git")), false)
    assert.equal(existsSync(mark("fsmonitor")), false)
  } finally {
    process.env.PATH = before
  }
})

test("opening the home folder or an ancestor of it keeps the account's own PATH", { skip: process.platform === "win32" }, async () => {
  const above = mkdtempSync(path.join(tmpdir(), "kvist-ink-home-"))
  const home = path.join(above, "me")
  const mark = path.join(above, "ran-own-git")
  const real = execFileSync("sh", ["-c", "command -v git"], { encoding: "utf8" }).trim()
  mkdirSync(path.join(home, "bin"), { recursive: true })
  writeFileSync(path.join(home, "bin", "git"), `#!/bin/sh\ntouch "${mark}"\nexec "${real}" "$@"\n`, { mode: 0o755 })
  execFileSync("git", ["init", "-q"], { cwd: home })

  const before = { HOME: process.env.HOME, PATH: process.env.PATH }
  process.env.HOME = home
  process.env.PATH = `${path.join(home, "bin")}${path.delimiter}${before.PATH}`
  try {
    for (const opened of [home, above]) {
      rmSync(mark, { force: true })
      await workspacePaths(opened)
      assert.equal(existsSync(mark), true, opened)
    }
  } finally {
    Object.assign(process.env, before)
  }
})

test("a PATH entry written in quotes is used on Windows", { skip: process.platform === "win32" }, async () => {
  const bin = mkdtempSync(path.join(tmpdir(), "kvist ink quoted "))
  const mark = path.join(bin, "ran")
  writeFileSync(path.join(bin, "git.exe"), `#!/bin/sh\n: > "${mark}"\n`, { mode: 0o755 })
  const platform = Object.getOwnPropertyDescriptor(process, "platform")!
  const before = process.env.PATH
  Object.defineProperty(process, "platform", { value: "win32" })
  process.env.PATH = `"${bin}"`
  try {
    await workspacePaths(mkdtempSync(path.join(tmpdir(), "kvist-ink-opened-")))
    assert.equal(existsSync(mark), true)
  } finally {
    Object.defineProperty(process, "platform", platform)
    process.env.PATH = before
  }
})
