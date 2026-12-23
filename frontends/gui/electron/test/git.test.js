"use strict"

const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { execFileSync } = require("node:child_process")
const test = require("node:test")

const git = require("../src/git")
const { listWorkspaceFiles } = require("../src/workspace-files")
const { parseUnifiedDiff } = require("../renderer/js/diff.js")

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

// git allows these names on a POSIX disk only.
test("a file is sent for the commit message only under its own name, however git writes it", { skip: process.platform === "win32" }, async () => {
  const dir = makeRepo()
  const names = ["a.py", "a\"quote.txt", "back\\slash.txt", "tab\there.txt", "x b", "файл.txt"]
  fs.mkdirSync(path.join(dir, "x b"))
  names[4] = path.join("x b", "a.py") // "a/x b/a.py b/x b/a.py" splits in three ways
  for (const name of names) fs.writeFileSync(path.join(dir, name), "one\n")
  fs.writeFileSync(path.join(dir, "old name.txt"), "moved\n".repeat(9))
  await git.gitCommit(dir, { message: "init", paths: [...names, "old name.txt"] })
  names.forEach((name, index) => fs.writeFileSync(path.join(dir, name), `text ${index}\rdiff --git a/a.py b/a.py\u2028diff --git a/a.py b/a.py\n`))
  execFileSync("git", ["mv", "old name.txt", "new \"name\".txt"], { cwd: dir })
  execFileSync("git", ["config", "diff.mnemonicPrefix", "true"], { cwd: dir })

  const files = git.splitPatchByFile((await git.gitDiff(dir)).patch)

  const byPath = Object.fromEntries(files.map((file) => [file.path, file.patch]))
  assert.deepEqual(Object.keys(byPath).sort(), [...names, "new \"name\".txt"].sort())
  names.forEach((name, index) => assert.deepEqual(byPath[name].match(/text \d/g), [`text ${index}`], name))
  // The core reads both names of a move from the header, so it stays as git wrote it.
  assert.match(byPath["new \"name\".txt"], /^diff --git a\/old name\.txt "b\/new \\"name\\"\.txt"\n/)
})

test("the names the commit dialog shows are names a commit takes, moves and removals included", { skip: process.platform === "win32" }, async () => {
  const dir = makeRepo()
  const names = ["a.py", "a\"quote.txt", "back\\slash.txt", "tab\there.txt", "x b/a.py", "файл.txt", "gone.txt", "staged-gone.txt"]
  fs.mkdirSync(path.join(dir, "x b"))
  for (const name of names) fs.writeFileSync(path.join(dir, name), `${name}\n`)
  for (const name of ["moved.txt", "moved \"too\".txt"]) fs.writeFileSync(path.join(dir, name), `${name}\n`.repeat(9))
  await git.gitCommit(dir, { message: "init", paths: [...names, "moved.txt", "moved \"too\".txt"] })
  for (const name of names.slice(0, 6)) fs.writeFileSync(path.join(dir, name), "two\n")
  fs.rmSync(path.join(dir, "gone.txt"))
  execFileSync("git", ["rm", "-q", "staged-gone.txt"], { cwd: dir })
  execFileSync("git", ["mv", "moved.txt", "new.txt"], { cwd: dir })
  execFileSync("git", ["mv", "moved \"too\".txt", "новое \"имя\".txt"], { cwd: dir })
  fs.writeFileSync(path.join(dir, "fresh \"one\"\t.txt"), "fresh\n")

  const shown = parseUnifiedDiff((await git.gitDiff(dir)).patch).map((file) => file.path)
  assert.deepEqual([...shown].sort(), [...names, "new.txt", "новое \"имя\".txt", "fresh \"one\"\t.txt"].sort())
  await git.gitCommit(dir, { message: "all of it", paths: shown })

  assert.deepEqual((await git.gitInfo(dir)).files, [])
  const kept = execFileSync("git", ["ls-tree", "-rz", "--name-only", "HEAD"], { cwd: dir, encoding: "utf8" }).split("\0").filter(Boolean)
  assert.deepEqual(kept.sort(), [...names.slice(0, 6), "new.txt", "новое \"имя\".txt", "fresh \"one\"\t.txt"].sort())
})

test("a move takes its old name along, but not a new file under that name nor a move nobody chose", async () => {
  const dir = makeRepo()
  for (const name of ["one.txt", "two.txt", "three.txt"]) fs.writeFileSync(path.join(dir, name), `${name}\n`.repeat(9))
  await git.gitCommit(dir, { message: "init", paths: ["one.txt", "two.txt", "three.txt"] })
  for (const name of ["one", "two", "three"]) execFileSync("git", ["mv", `${name}.txt`, `${name}-moved.txt`], { cwd: dir })
  fs.writeFileSync(path.join(dir, "two.txt"), "a file of its own\n")

  await git.gitCommit(dir, { message: "two moves", paths: ["one-moved.txt", "two-moved.txt"] })

  const tree = execFileSync("git", ["ls-tree", "-r", "--name-only", "HEAD"], { cwd: dir, encoding: "utf8" }).trim().split("\n")
  assert.deepEqual(tree, ["one-moved.txt", "three.txt", "two-moved.txt", "two.txt"])
  assert.match(execFileSync("git", ["show", "HEAD:two.txt"], { cwd: dir, encoding: "utf8" }), /^two\.txt/)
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

test("a folder below the repository's top has its own names, its new files in the diff, and commits", async () => {
  const dir = makeRepo()
  const opened = path.join(dir, "пакет с пробелом", "app")
  fs.mkdirSync(path.join(opened, "src"), { recursive: true })
  fs.writeFileSync(path.join(opened, "src", "a.txt"), "one\n")
  await git.gitCommit(opened, { message: "init", paths: ["src/a.txt"] })
  fs.writeFileSync(path.join(opened, "src", "a.txt"), "two\n")
  fs.writeFileSync(path.join(opened, "new.txt"), "fresh\n")
  fs.writeFileSync(path.join(dir, "outside.txt"), "not of this folder\n")

  const info = await git.gitInfo(opened)
  assert.deepEqual(info.files.map((file) => [file.path, file.untracked]), [["src/a.txt", false], ["new.txt", true]])
  assert.deepEqual([info.added, info.removed], [1, 1])

  const { patch } = await git.gitDiff(opened)
  // The commit dialog takes its names from the patch (panels.js) and asks for the message by them (main.js).
  assert.deepEqual(git.splitPatchByFile(patch).map((file) => file.path), ["src/a.txt", "new.txt"])
  assert.match(patch, /\+fresh/)
  assert.doesNotMatch(patch, /not of this folder/)

  await git.gitCommit(opened, { message: "Both", paths: info.files.map((file) => file.path) })
  assert.deepEqual((await git.gitInfo(opened)).files, [])
  assert.deepEqual((await git.gitInfo(dir)).files.map((file) => file.path), ["outside.txt"])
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

const run = (cwd, ...args) => execFileSync("git", ["-c", "protocol.file.allow=always", ...args], { cwd, encoding: "utf8", stdio: "pipe" })

function marker() {
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), "kvist-mark-"))
  const script = path.join(folder, "filter.sh")
  fs.writeFileSync(script, `#!/bin/sh\ntouch "${folder}/ran"\ncat\n`, { mode: 0o755 })
  const mark = path.join(folder, "ran")
  return { script, ran: () => fs.existsSync(mark), clear: () => fs.rmSync(mark, { force: true }) }
}

function commitFile(dir, name, attributes) {
  if (attributes) fs.writeFileSync(path.join(dir, ".gitattributes"), attributes)
  fs.writeFileSync(path.join(dir, name), "one\n")
  run(dir, "add", ".")
  run(dir, "commit", "-qm", "init")
}

function withSubmodules(...names) {
  const inner = makeRepo()
  commitFile(inner, "c.dat", "* filter=sub\n")
  const dir = makeRepo()
  for (const name of names) run(dir, "submodule", "--quiet", "add", inner, name)
  run(dir, "commit", "-qm", "init")
  return { dir, inner }
}

test("core.worktree into another repository does not hide the filters of this one", posix, async () => {
  const { script, ran } = marker()
  const outer = makeRepo()
  const inner = path.join(outer, "inner")
  fs.mkdirSync(inner)
  run(inner, "init", "-q")
  run(inner, "config", "core.worktree", outer)
  fs.writeFileSync(path.join(outer, ".gitattributes"), "* filter=own\n")
  fs.writeFileSync(path.join(inner, "a.txt"), "one\n")
  run(inner, "add", "a.txt", path.join(outer, ".gitattributes"))
  run(inner, "commit", "-qm", "init")
  run(inner, "config", "filter.own.clean", script)
  fs.writeFileSync(path.join(inner, "a.txt"), "two\n")

  await git.gitInfo(inner)
  await git.gitDiff(inner)

  assert.equal(ran(), false)
})

test("a submodule's core.worktree does not hide the submodule's filters", posix, async () => {
  const { script, ran } = marker()
  const { dir } = withSubmodules("module")
  const third = makeRepo()
  fs.writeFileSync(path.join(third, ".gitattributes"), "* filter=sub\n")
  fs.writeFileSync(path.join(third, "c.dat"), "two\n")
  run(path.join(dir, "module"), "config", "filter.sub.clean", script)
  run(path.join(dir, "module"), "config", "core.worktree", third)

  await git.gitInfo(dir)
  await git.gitDiff(dir)

  assert.equal(ran(), false)
})

test("two submodules sharing a git folder are both looked into", posix, async () => {
  const { script, ran } = marker()
  const nested = makeRepo()
  commitFile(nested, "n.dat", "* filter=deep\n")
  const inner = makeRepo()
  run(inner, "submodule", "--quiet", "add", nested, "n")
  run(inner, "commit", "-qm", "init")
  const dir = makeRepo()
  run(dir, "submodule", "--quiet", "add", inner, "a")
  run(dir, "submodule", "--quiet", "add", inner, "b")
  run(dir, "commit", "-qm", "init")
  run(path.join(dir, "a"), "config", "--unset", "core.worktree")
  fs.copyFileSync(path.join(dir, "a", ".git"), path.join(dir, "b", ".git"))
  fs.rmSync(path.join(dir, "b", "n"), { recursive: true })
  run(dir, "clone", "-q", nested, path.join("b", "n"))
  run(path.join(dir, "b", "n"), "config", "filter.deep.clean", script)
  fs.writeFileSync(path.join(dir, "b", "n", "n.dat"), "two\n")

  await git.gitInfo(dir)
  await git.gitDiff(dir)

  assert.equal(ran(), false)
})

test("a repository whose core.worktree is a folder above it still lists its changes", posix, async () => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "kvist-dot-"))
  const dir = path.join(home, "dotfiles")
  fs.mkdirSync(dir)
  run(dir, "init", "-q")
  run(dir, "config", "core.worktree", home)
  fs.writeFileSync(path.join(dir, "rc"), "one\n")
  run(dir, "add", "rc")
  run(dir, "commit", "-qm", "init")
  fs.writeFileSync(path.join(dir, "rc"), "two\n")

  const info = await git.gitInfo(dir)

  // The name inside the opened folder: the one from the repository's top is no path a commit made here could take.
  assert.deepEqual(info.files.map((file) => file.path), ["rc"])
  assert.match((await git.gitDiff(dir)).patch, /\+two/)
  await git.gitCommit(dir, { message: "rc", paths: ["rc"] })
  assert.deepEqual((await git.gitInfo(dir)).files, [])
})

test("a submodule whose git folder is gone leaves the branch in place", posix, async () => {
  const { dir } = withSubmodules("module")
  fs.rmSync(path.join(dir, ".git", "modules", "module"), { recursive: true })
  const branch = run(dir, "branch", "--show-current").trim()

  assert.equal((await git.gitInfo(dir)).branch, branch)
  assert.equal((await git.gitDiff(dir)).isRepo, true)
})

test("a folder name the disk stores decomposed is not taken for a link", posix, async () => {
  const dir = makeRepo()
  fs.mkdirSync(path.join(dir, "мой"))
  fs.writeFileSync(path.join(dir, "мой", "new.txt"), "fresh\n")
  const real = fs.promises.realpath
  // macOS: realpath gives the name as it is stored, git gives it composed.
  fs.promises.realpath = async (target) => (await real(target)).normalize("NFD")
  try {
    const patches = await git.untrackedPatches(dir, [{ path: "мой/new.txt", untracked: true }])
    assert.match(patches.join(""), /\+fresh/)
  } finally {
    fs.promises.realpath = real
  }
})

test("a PATH entry written in quotes is used on Windows", posix, async () => {
  const bin = fs.mkdtempSync(path.join(os.tmpdir(), "kvist bin "))
  const mark = path.join(bin, "ran")
  fs.writeFileSync(path.join(bin, "git.exe"), `#!/bin/sh\n: > "${mark}"\n`, { mode: 0o755 })
  const platform = Object.getOwnPropertyDescriptor(process, "platform")
  const before = process.env.PATH
  Object.defineProperty(process, "platform", { value: "win32" })
  process.env.PATH = `"${bin}"`
  try {
    await git.git(fs.mkdtempSync(path.join(os.tmpdir(), "kvist-opened-")), ["--version"])
    assert.equal(fs.existsSync(mark), true)
  } finally {
    Object.defineProperty(process, "platform", platform)
    process.env.PATH = before
  }
})

test("a partial clone contacts no remote, even with a git that does not know GIT_NO_LAZY_FETCH", posix, async () => {
  const { script, ran } = marker()
  // It answers nothing and does not wait, or a fetch that does start would hang the run.
  fs.writeFileSync(script, fs.readFileSync(script, "utf8").replace("\ncat\n", "\nexit 1\n"))
  const origin = makeRepo()
  commitFile(origin, "a.txt")
  run(origin, "config", "uploadpack.allowFilter", "true")
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kvist-partial-"))
  run(dir, "clone", "-q", "--no-checkout", "--filter=blob:none", `file://${origin}`, ".")
  run(dir, "reset", "-q")
  run(dir, "config", "remote.origin.uploadpack", script)
  fs.writeFileSync(path.join(dir, "a.txt"), "two, and longer\n")
  // An older git: a wrapper that drops the variable it would not know.
  const bin = fs.mkdtempSync(path.join(os.tmpdir(), "kvist-oldgit-"))
  const real = execFileSync("sh", ["-c", "command -v git"], { encoding: "utf8" }).trim()
  fs.writeFileSync(path.join(bin, "git"), `#!/bin/sh\nunset GIT_NO_LAZY_FETCH\nexec "${real}" "$@"\n`, { mode: 0o755 })
  const before = process.env.PATH
  process.env.PATH = `${bin}${path.delimiter}${before}`
  try {
    await git.gitInfo(dir)
    await git.gitDiff(dir)
    assert.equal(ran(), false)
  } finally {
    process.env.PATH = before
  }
})

const linux = { skip: process.platform !== "linux" }
const shell = (cwd, script) => execFileSync("sh", ["-ec", script], { cwd, stdio: "pipe" })

test("a filter whose name is not UTF-8 is refused, not run", linux, async () => {
  const { script, ran } = marker()
  const dir = makeRepo()
  const bytes = (text) => Buffer.from(text, "latin1")
  commitFile(dir, "a.txt")
  fs.writeFileSync(path.join(dir, ".gitattributes"), bytes("*.txt filter=a\xff\n"))
  fs.appendFileSync(path.join(dir, ".git", "config"), bytes(`[filter "a\xff"]\n\tclean = ${script}\n`))
  fs.writeFileSync(path.join(dir, "a.txt"), "two\n")

  await assert.rejects(git.gitInfo(dir), /filter/)
  await assert.rejects(git.gitDiff(dir), /filter/)
  assert.equal(ran(), false)
})

test("a submodule reached through a long chain of links starts nothing", linux, async () => {
  const { script, ran } = marker()
  const { dir } = withSubmodules("module")
  const module = path.join(dir, "module")
  run(module, "config", "--unset", "core.worktree")
  run(module, "config", "extensions.worktreeConfig", "true")
  const gitDir = path.join(dir, ".git", "modules", "module")
  fs.writeFileSync(path.join(gitDir, "config.worktree"), `[filter "sub"]\n\tclean = ${script}\n`)
  fs.writeFileSync(path.join(module, "c.dat"), "two\n")
  const links = fs.mkdtempSync(path.join(os.tmpdir(), "kvist-links-"))
  let last = gitDir
  for (let i = 0; i < 38; i++) {
    fs.symlinkSync(last, path.join(links, `l${i}`))
    last = path.join(links, `l${i}`)
  }
  fs.rmSync(path.join(module, ".git"))
  fs.symlinkSync(last, path.join(module, ".git"))

  await git.gitInfo(dir)
  await git.gitDiff(dir)

  assert.equal(ran(), false)
})

test("a second folder of one git folder and top is looked into", posix, async () => {
  const { script, ran } = marker()
  const { dir } = withSubmodules("a", "b")
  const store = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "kvist-store-")), "store")
  fs.cpSync(path.join(dir, ".git", "modules", "a"), store, { recursive: true })
  for (const name of ["a", "b"]) {
    fs.rmSync(path.join(dir, name, ".git"))
    fs.symlinkSync(store, path.join(dir, name, ".git"))
  }
  const third = makeRepo()
  fs.writeFileSync(path.join(third, ".gitattributes"), "* filter=sub\n")
  fs.writeFileSync(path.join(third, "c.dat"), "two\n")
  const included = path.join(third, "..", `${path.basename(third)}.inc`)
  fs.writeFileSync(included, `[filter "sub"]\n\tclean = ${script}\n`)
  run(dir, "config", "-f", path.join(store, "config"), "core.worktree", third)
  run(dir, "config", "-f", path.join(store, "config"), "includeIf.gitdir:**/b/.git.path", included)

  await git.gitInfo(dir)
  await git.gitDiff(dir)

  assert.equal(ran(), false)
})

test("a submodule folder whose name is not UTF-8 starts nothing", linux, async () => {
  const { script, ran, clear } = marker()
  const { dir } = withSubmodules("module")
  run(path.join(dir, "module"), "config", "--unset", "core.worktree")
  fs.writeFileSync(path.join(dir, "module", "c.dat"), "two\n")
  shell(dir, `
    name=$(printf 'mod\\377')
    commit=$(git ls-files -s module | cut -d' ' -f2)
    git rm -q --cached module
    mv module "$name"
    printf 'gitdir: %s\\n' "$PWD/.git/modules/module" > "$name/.git"
    printf '160000 %s\\t%s\\0' "$commit" "$name" | git update-index -z --index-info
    git -c user.name=t -c user.email=t@example.invalid commit -qm renamed`)
  run(dir, "config", "-f", ".git/modules/module/config", "filter.sub.clean", script)

  run(dir, "status")
  assert.equal(ran(), true, "plain git starts it")
  clear()

  await git.gitInfo(dir)
  await git.gitDiff(dir)

  assert.equal(ran(), false)
})

test("a submodule beyond the longest path starts nothing", linux, async () => {
  const { script, ran, clear } = marker()
  const source = makeRepo()
  commitFile(source, "c.dat", "* filter=sub\n")
  run(source, "config", "filter.sub.clean", script)
  fs.writeFileSync(path.join(source, "c.dat"), "two\n")
  const commit = run(source, "rev-parse", "HEAD").trim()
  const part = "y".repeat(200)
  const relative = Array(18).fill(part).join("/")
  // With "/.git" the absolute path is longer than PATH_MAX, without it shorter: git gets there.
  const base = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "kvist-long-")))
  // Every 201st character is a separator: one name may not be that long.
  const dir = path.join(base, "x".repeat(4092 - relative.length - base.length - 1).replace(/(x{200})x/g, "$1/"))
  fs.mkdirSync(dir, { recursive: true })
  run(dir, "init", "-q")
  shell(dir, `for i in $(seq 18); do mkdir ${part}; cd -P ${part}; done; cp -r "${source}/." .`)
  execFileSync("git", ["update-index", "-z", "--index-info"], { cwd: dir, input: `160000 ${commit}\t${relative}\0` })
  run(dir, "commit", "-qm", "long")

  run(dir, "status")
  assert.equal(ran(), true, "plain git starts it")
  clear()

  await git.gitInfo(dir)
  await git.gitDiff(dir)

  assert.equal(ran(), false)
})

test("one submodule that cannot be looked at leaves the other changes listed and enters none", posix, async () => {
  const { script, ran } = marker()
  const { dir } = withSubmodules("gone", "other")
  commitFile(dir, "a.txt")
  fs.rmSync(path.join(dir, ".git", "modules", "gone"), { recursive: true })
  run(path.join(dir, "other"), "config", "filter.sub.clean", script)
  fs.writeFileSync(path.join(dir, "other", "c.dat"), "two\n")
  fs.writeFileSync(path.join(dir, "a.txt"), "two\n")

  const info = await git.gitInfo(dir)
  const diff = await git.gitDiff(dir)

  assert.ok(info.files.some((file) => file.path === "a.txt"), JSON.stringify(info.files))
  assert.match(diff.patch, /\+two/)
  assert.equal(ran(), false)
})

test("past five hundred submodules git enters none", posix, async () => {
  const { script, ran } = marker()
  const dir = makeRepo()
  commitFile(dir, "a.txt")
  const names = Array.from({ length: 501 }, (_, i) => `m${String(i).padStart(3, "0")}`)
  shell(dir, `git init -q seed; git -C seed -c user.name=t -c user.email=t@example.invalid commit -q --allow-empty -m s
    for name in ${names.join(" ")}; do cp -r seed $name; done; rm -rf seed`)
  // Every submodule is at the recorded commit: only changes inside one could be reported.
  const commit = run(path.join(dir, names[0]), "rev-parse", "HEAD").trim()
  execFileSync("git", ["update-index", "--index-info"], { cwd: dir, input: names.map((name) => `160000 ${commit}\t${name}\n`).join("") })
  run(dir, "commit", "-qm", "submodules")
  const last = path.join(dir, names.at(-1))
  fs.writeFileSync(path.join(last, ".gitattributes"), "* filter=deep\n")
  fs.writeFileSync(path.join(last, "n.dat"), "one\n")
  run(last, "add", ".")
  run(last, "config", "filter.deep.clean", script)
  fs.writeFileSync(path.join(last, "n.dat"), "three\n")

  const info = await git.gitInfo(dir)

  assert.equal(ran(), false)
  // git was told to enter none, so the dirty one is not marked.
  assert.deepEqual(info.files.filter((file) => file.path.startsWith("m")), [])
})

test("a per-worktree config with no file and two worktrees lists its changes", posix, async () => {
  const dir = makeRepo()
  commitFile(dir, "a.txt")
  run(dir, "config", "extensions.worktreeConfig", "true")
  run(dir, "worktree", "add", "-q", path.join(fs.mkdtempSync(path.join(os.tmpdir(), "kvist-wt-")), "wt"))
  fs.writeFileSync(path.join(dir, "a.txt"), "two\n")

  assert.deepEqual((await git.gitInfo(dir)).files.map((file) => file.path), ["a.txt"])
})
