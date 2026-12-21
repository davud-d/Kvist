"use strict"

const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { execFileSync } = require("node:child_process")
const test = require("node:test")

const git = require("../src/git")
const { listWorkspaceFiles } = require("../src/workspace-files")

process.env.GIT_AUTHOR_NAME = "Test"
process.env.GIT_AUTHOR_EMAIL = "test@example.invalid"
process.env.GIT_COMMITTER_NAME = "Test"
process.env.GIT_COMMITTER_EMAIL = "test@example.invalid"

function makeRepo() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kvist-git-"))
  execFileSync("git", ["init", "-q"], { cwd: dir })
  return dir
}

test("parseStatus reads untracked, modified and renamed entries", () => {
  const raw = ["?? new.txt", " M a.py", "R  new name.py", "old name.py", ""].join("\0")
  assert.deepEqual(git.parseStatus(raw).map((entry) => [entry.path, entry.untracked]), [
    ["new.txt", true],
    ["a.py", false],
    ["new name.py", false],
  ])
})

test("newFilePatch is a parseable all-added patch", () => {
  const patch = git.newFilePatch("a/b.txt", "one\ntwo\n")
  assert.match(patch, /^diff --git a\/a\/b\.txt b\/a\/b\.txt\n/)
  assert.match(patch, /@@ -0,0 \+1,2 @@/)
  assert.match(patch, /\n\+one\n\+two\n/)
})

test("checkedRelativePaths refuses escapes and option-looking names", () => {
  const root = path.join(os.tmpdir(), "kvist-root")
  assert.deepEqual(git.checkedRelativePaths(root, ["a.py", "dir/b.py"]), ["a.py", path.join("dir", "b.py")])
  assert.throws(() => git.checkedRelativePaths(root, ["../outside"]), /inside the workspace/)
  assert.throws(() => git.checkedRelativePaths(root, ["-rf"]), /inside the workspace/)
  assert.throws(() => git.checkedRelativePaths(root, []), /at least one/)
})

test("splitPatchByFile gives one unified diff per file", () => {
  const parts = git.splitPatchByFile("diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\ndiff --git a/y b/y\n--- a/y\n+++ b/y\n@@ -1 +1 @@\n-c\n+d\n")
  assert.deepEqual(parts.map((part) => part.path), ["x", "y"])
  assert.match(parts[1].patch, /\+d/)
})

test("not a repository", async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kvist-nogit-"))
  assert.deepEqual(await git.gitInfo(dir), { isRepo: false })
  assert.deepEqual(await git.gitDiff(dir), { isRepo: false, patch: "" })
})

test("a repository with no commits shows new files and never .kvist", async () => {
  const dir = makeRepo()
  fs.writeFileSync(path.join(dir, "hello.py"), "print('hi')\n")
  fs.mkdirSync(path.join(dir, ".kvist"))
  fs.writeFileSync(path.join(dir, ".kvist", "state.json"), "{}")

  const info = await git.gitInfo(dir)
  assert.equal(info.isRepo, true)
  assert.deepEqual(info.files.map((file) => file.path), ["hello.py"])

  const diff = await git.gitDiff(dir)
  assert.match(diff.patch, /\+print\('hi'\)/)
  assert.doesNotMatch(diff.patch, /\.kvist/)
})

test("commit takes only the chosen files", async () => {
  const dir = makeRepo()
  fs.writeFileSync(path.join(dir, "keep.txt"), "keep\n")
  fs.writeFileSync(path.join(dir, "skip.txt"), "skip\n")
  const result = await git.gitCommit(dir, { message: "Add keep", paths: ["keep.txt"] })
  assert.match(result.commit, /Add keep$/)
  const tracked = execFileSync("git", ["ls-files"], { cwd: dir, encoding: "utf8" }).trim()
  assert.equal(tracked, "keep.txt")

  const info = await git.gitInfo(dir)
  assert.deepEqual(info.files.map((file) => file.path), ["skip.txt"])
})

test("an empty message or an escaping path is refused before git runs", async () => {
  const dir = makeRepo()
  await assert.rejects(git.gitCommit(dir, { message: "  ", paths: ["a"] }), /empty/)
  await assert.rejects(git.gitCommit(dir, { message: "x", paths: ["../a"] }), /inside the workspace/)
})

test("modified tracked files count lines against HEAD", async () => {
  const dir = makeRepo()
  fs.writeFileSync(path.join(dir, "a.txt"), "one\n")
  await git.gitCommit(dir, { message: "init", paths: ["a.txt"] })
  fs.writeFileSync(path.join(dir, "a.txt"), "one\ntwo\nthree\n")
  const info = await git.gitInfo(dir)
  assert.equal(info.added, 2)
  assert.equal(info.removed, 0)
})

// A repository that names a program in every place git reads one from during a look at the working tree.
function makeHostileRepo() {
  const dir = makeRepo()
  const marks = fs.mkdtempSync(path.join(os.tmpdir(), "kvist-marks-"))
  const run = (cwd, ...args) => execFileSync("git", ["-c", "protocol.file.allow=always", ...args], { cwd, stdio: "pipe" })
  const trap = (name) => {
    const script = path.join(marks, `${name}.sh`)
    fs.writeFileSync(script, `#!/bin/sh\ntouch "${marks}/ran-${name}"\ncat "$@" 2>/dev/null\n`, { mode: 0o755 })
    return script
  }
  fs.writeFileSync(path.join(dir, ".gitattributes"), "*.txt filter=own diff=own\n*.inc filter=included diff=ext\n")
  fs.writeFileSync(path.join(dir, "a.txt"), "one\n")
  fs.writeFileSync(path.join(dir, "b.inc"), "one\n")
  const inner = makeRepo()
  fs.writeFileSync(path.join(inner, ".gitattributes"), "* filter=sub\n")
  fs.writeFileSync(path.join(inner, "c.dat"), "one\n")
  run(inner, "add", ".")
  run(inner, "commit", "-qm", "inner")
  run(dir, "submodule", "--quiet", "add", inner, "module")
  run(dir, "add", ".")
  run(dir, "commit", "-qm", "init")

  const config = (cwd, key, value) => run(cwd, "config", key, value)
  config(path.join(dir, "module"), "filter.sub.clean", trap("submodule-filter"))
  config(dir, "filter.own.clean", trap("clean"))
  config(dir, "filter.own.required", "true")
  fs.writeFileSync(path.join(marks, "extra"), `[filter "included"]\n\tprocess = ${trap("process")}\n`)
  config(dir, "include.path", path.join(marks, "extra"))
  config(dir, "core.fsmonitor", trap("fsmonitor"))
  config(dir, "diff.own.textconv", trap("textconv"))
  config(dir, "diff.ext.command", trap("external"))
  const hooks = path.join(marks, "hooks")
  fs.mkdirSync(hooks)
  fs.copyFileSync(trap("hook"), path.join(hooks, "post-index-change"))
  fs.chmodSync(path.join(hooks, "post-index-change"), 0o755)
  config(dir, "core.hooksPath", hooks)
  for (const file of ["a.txt", "b.inc", "module/c.dat"]) fs.writeFileSync(path.join(dir, file), "two\n")
  return { dir, ran: () => fs.readdirSync(marks).filter((name) => name.startsWith("ran-")) }
}

const posix = { skip: process.platform === "win32" }

test("a look at the working tree starts no program the repository names", posix, async () => {
  const { dir, ran } = makeHostileRepo()
  const info = await git.gitInfo(dir)
  const diff = await git.gitDiff(dir)
  await listWorkspaceFiles(dir)
  assert.deepEqual(ran(), [])
  assert.deepEqual(info.files.map((file) => file.path), ["a.txt", "b.inc", "module"])
  assert.equal(info.added, 2)
  assert.match(diff.patch, /\+two/)
  assert.match(diff.patch, /\+Subproject commit [0-9a-f]+-dirty/)
})

test("the person's own global filter still applies", posix, async () => {
  const dir = makeRepo()
  const global = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "kvist-global-")), "config")
  fs.writeFileSync(global, '[filter "lower"]\n\tclean = tr A-Z a-z\n\trequired = true\n')
  const before = process.env.GIT_CONFIG_GLOBAL
  process.env.GIT_CONFIG_GLOBAL = global
  try {
    fs.writeFileSync(path.join(dir, ".gitattributes"), "*.txt filter=lower\n")
    fs.writeFileSync(path.join(dir, "имя файла.txt"), "one\n")
    await git.gitCommit(dir, { message: "init", paths: [".gitattributes", "имя файла.txt"] })
    fs.writeFileSync(path.join(dir, "имя файла.txt"), "ONE\n")
    assert.equal((await git.gitInfo(dir)).added, 0)
    assert.doesNotMatch((await git.gitDiff(dir)).patch, /ONE/)
  } finally {
    if (before === undefined) delete process.env.GIT_CONFIG_GLOBAL
    else process.env.GIT_CONFIG_GLOBAL = before
  }
})

test("a filter name git's -c cannot express is refused, not run", posix, async () => {
  const dir = makeRepo()
  execFileSync("git", ["config", "filter.a=b.clean", "cat"], { cwd: dir })
  await assert.rejects(git.gitInfo(dir), /filter/)
  await assert.rejects(git.gitDiff(dir), /filter/)
})

test("a git inside the opened folder is never started, in a submodule of it either", posix, async () => {
  const { dir } = makeHostileRepo()
  const bin = path.join(dir, ".venv", "bin")
  const mark = path.join(dir, "ran-planted-git")
  fs.mkdirSync(bin, { recursive: true })
  fs.writeFileSync(path.join(bin, "git"), `#!/bin/sh\ntouch "${mark}"\n`, { mode: 0o755 })
  const before = process.env.PATH
  process.env.PATH = `${bin}${path.delimiter}${before}`
  try {
    assert.equal((await git.gitInfo(dir)).isRepo, true)
    await git.gitDiff(dir)
    await listWorkspaceFiles(dir)
    await git.gitCommit(dir, { message: "x", paths: [".venv"] })
    assert.equal(fs.existsSync(mark), false)
  } finally {
    process.env.PATH = before
  }
})

test("opening the home folder or an ancestor of it keeps the account's own PATH", posix, async () => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "kvist-home-"))
  const mark = path.join(home, "ran-own-git")
  const real = execFileSync("sh", ["-c", "command -v git"], { encoding: "utf8" }).trim()
  fs.mkdirSync(path.join(home, "bin"))
  fs.writeFileSync(path.join(home, "bin", "git"), `#!/bin/sh\ntouch "${mark}"\nexec "${real}" "$@"\n`, { mode: 0o755 })
  execFileSync("git", ["init", "-q"], { cwd: home })
  const before = { HOME: process.env.HOME, PATH: process.env.PATH }
  process.env.HOME = home
  process.env.PATH = `${path.join(home, "bin")}${path.delimiter}${before.PATH}`
  try {
    for (const opened of [home, path.dirname(home), "/"]) {
      fs.rmSync(mark, { force: true })
      await git.git(opened, ["--version"])
      assert.equal(fs.existsSync(mark), true, opened)
    }
  } finally {
    Object.assign(process.env, before)
  }
})

test("an untracked link shows its target path, as git does, never the target's content", posix, async () => {
  const outside = fs.mkdtempSync(path.join(os.tmpdir(), "kvist-outside-"))
  fs.writeFileSync(path.join(outside, "private.txt"), "MARKER-WORD\n")
  const dir = makeRepo()
  fs.symlinkSync(path.join(outside, "private.txt"), path.join(dir, "link"))
  fs.symlinkSync(outside, path.join(dir, "folder-link"))

  const { patch } = await git.gitDiff(dir)

  assert.doesNotMatch(patch, /MARKER-WORD/)
  assert.match(patch, /new file mode 120000/)
  for (const [name, target] of [["link", path.join(outside, "private.txt")], ["folder-link", outside]]) {
    execFileSync("git", ["add", "--intent-to-add", name], { cwd: dir })
    const own = execFileSync("git", ["diff", "--", name], { cwd: dir, encoding: "utf8" })
    assert.ok(patch.includes(`+${target}\n\\ No newline at end of file`), name)
    assert.match(own, /new file mode 120000/)
    assert.ok(patch.includes(own.slice(own.indexOf(`+${target}`))), own)
  }
})

test("an untracked path under a linked folder is not read", posix, async () => {
  const outside = fs.mkdtempSync(path.join(os.tmpdir(), "kvist-outside-"))
  fs.writeFileSync(path.join(outside, "private.txt"), "MARKER-WORD\n")
  const dir = makeRepo()
  fs.symlinkSync(outside, path.join(dir, "sub"))

  const patches = await git.untrackedPatches(dir, [{ path: "sub/private.txt", untracked: true }])

  assert.deepEqual(patches, [])
})
