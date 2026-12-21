import assert from "node:assert/strict"
import { execFileSync } from "node:child_process"
import { existsSync, mkdirSync, mkdtempSync, writeFileSync } from "node:fs"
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
