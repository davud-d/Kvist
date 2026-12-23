"use strict"

// Read-mostly git helpers for the review panel and the commit dialog. Every
// path that comes from the renderer is checked to stay inside the workspace.

const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { execFile } = require("node:child_process")
const { promisify } = require("node:util")

const { sectionName } = require("../renderer/js/diff.js")

const execFileAsync = promisify(execFile)

const EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
const MAX_UNTRACKED_BYTES = 200 * 1024
const MAX_DIFF_BYTES = 4 * 1024 * 1024
const MAX_UNTRACKED_FILES = 60
// Each submodule costs a few git processes; past this, git is told not to enter any.
const MAX_SUBMODULES = 500
// Kvist keeps its own state in the project; it is never part of a review or commit.
const NOT_KVIST = [":(exclude).kvist"]
const NO_DIFF_PROGRAMS = ["--no-ext-diff", "--no-textconv"]
// Whatever diff.noprefix or diff.mnemonicPrefix say, the names are read as a/ and b/.
const PREFIXES = ["--src-prefix=a/", "--dst-prefix=b/"]

// The opened folder may come from anywhere, and its repository config can name programs for git to run.
const NO_REPOSITORY_PROGRAMS = ["-c", "core.fsmonitor=false"]
const LOOK_ONLY = [
  ...NO_REPOSITORY_PROGRAMS,
  "-c", `core.hooksPath=${os.devNull}`,
  "-c", "log.showSignature=false",
  "-c", "diff.submodule=short",
  "--no-pager",
]

function isInside(folder, target) {
  const relative = path.relative(folder, target)
  return relative !== ".." && !relative.startsWith(`..${path.sep}`) && !path.isAbsolute(relative)
}

function realPath(target) {
  try {
    return fs.realpathSync(target)
  } catch {
    return path.resolve(target)
  }
}

// PATH without the opened folder's own directories (an activated project venv stands first there), and the git
// found on what is left.
function hostGit(workspace) {
  const root = realPath(workspace)
  // A folder that holds the home folder holds the account's own programs, not a project's: PATH stays whole then.
  const wholeAccount = isInside(root, realPath(os.homedir()))
  const outside = (target) => wholeAccount || (!isInside(path.resolve(workspace), target) && !isInside(root, realPath(target)))
  const key = Object.keys(process.env).find((name) => name.toUpperCase() === "PATH" && process.platform === "win32") ?? "PATH"
  // Windows allows an entry written in quotes.
  const unquoted = (entry) => (process.platform === "win32" ? entry.replace(/^"(.*)"$/, "$1") : entry)
  const folders = String(process.env[key] ?? "").split(path.delimiter).map(unquoted).filter((folder) => path.isAbsolute(folder) && outside(folder))
  const name = process.platform === "win32" ? "git.exe" : "git"
  const command = folders.map((folder) => path.join(folder, name)).find((file) => {
    try {
      fs.accessSync(file, fs.constants.X_OK)
    } catch {
      return false
    }
    return fs.statSync(file).isFile() && outside(file)
  })
  if (!command) throw new Error("spawn git ENOENT")
  return { command, searchPath: { [key]: folders.join(path.delimiter) } }
}

// `byPerson` is for add and commit, which the person asked for: their hooks, signing and PATH stay as they are.
// `opened` is the folder the person opened when git runs elsewhere, in a submodule of it.
async function git(workspace, args, { allowFailure = false, byPerson = false, maxBuffer = MAX_DIFF_BYTES * 2, opened = workspace } = {}) {
  const { command, searchPath } = hostGit(opened)
  const options = byPerson ? NO_REPOSITORY_PROGRAMS : LOOK_ONLY
  try {
    const { stdout } = await execFileAsync(command, [...options, "-c", "core.quotepath=off", ...args], {
      cwd: workspace,
      encoding: "utf8",
      maxBuffer,
      timeout: 20000,
      windowsHide: true,
      env: {
        ...process.env,
        // A look fetches nothing: no transport is allowed, also for a git that predates GIT_NO_LAZY_FETCH.
        ...(byPerson ? {} : { ...searchPath, GIT_NO_LAZY_FETCH: "1", GIT_ALLOW_PROTOCOL: "" }),
        GIT_OPTIONAL_LOCKS: "0",
        LC_ALL: "C",
      },
    })
    return stdout
  } catch (error) {
    if (allowFailure && typeof error.stdout === "string") return error.stdout
    const failure = new Error(String(error.stderr || error.message).trim().split(/\r?\n/).at(-1))
    failure.code = error.code
    throw failure
  }
}

async function filterKeys(run, scope) {
  try {
    const raw = await run(["config", scope, "--includes", "-z", "--name-only", "--get-regexp", "^filter\\."])
    return raw.split("\0").filter(Boolean)
  } catch (error) {
    if (error.code === 1) return [] // no such key
    throw error
  }
}

// git reads config.worktree only with this extension on; without it `config --worktree` may even refuse to run.
async function hasWorktreeConfig(run) {
  try {
    return (await run(["config", "--local", "--bool", "extensions.worktreeConfig"])).trim() === "true"
  } catch (error) {
    if (error.code === 1) return false
    throw error
  }
}

// Bytes that are not UTF-8 are lost on the way here and back: what they name cannot be looked at or switched off.
const isMangled = (text) => text.includes("\uFFFD")

// Unpopulated means there is no .git. Any other failure (a path too long for us, say) may hide one git reaches.
function isPopulated(module) {
  try {
    fs.statSync(path.join(module, ".git"))
    return true
  } catch (error) {
    if (error.code === "ENOENT" || error.code === "ENOTDIR") return false
    throw error
  }
}

// Status and diff run clean and process filters, in submodules too. Those the repositories' own configs define are
// blanked (`filters`); the person's global ones (Git LFS) keep working. When a submodule cannot be looked at, for
// whatever reason, git is told to enter none (`submodules`).
async function filtersOff(workspace) {
  const names = new Set()
  // Adds the filter names that apply in `folder` and returns its submodules. Config and index are read from the git
  // dir that status and diff use there: core.worktree may put the top elsewhere, even into another repository.
  // `asSubmodule` is how git itself enters a submodule.
  const look = async (folder, asSubmodule = []) => {
    const run = (args, options) => git(folder, [...asSubmodule, ...args], { ...options, opened: workspace })
    const [top, ...rest] = (await run(["rev-parse", "--show-toplevel"])).split("\n")
    const scopes = (await hasWorktreeConfig(run)) ? ["--local", "--worktree"] : ["--local"]
    for (const scope of scopes) {
      for (const key of await filterKeys(run, scope)) {
        const name = /^filter\.(.*)\.(?:clean|smudge|process|required)$/s.exec(key)?.[1]
        if (name === undefined) continue
        // `-c` splits at the first "=", so such a filter cannot be switched off.
        if (name.includes("=") || isMangled(name)) {
          throw new Error(`The repository config defines a filter whose name cannot be switched off / Конфиг репозитория задаёт filter, имя которого нельзя отключить: ${name}`)
        }
        names.add(name)
      }
    }
    const index = await run(["ls-files", "-s", "-z", "--full-name", "--", ":/"], { maxBuffer: 256 * 1024 * 1024 })
    // A line break in the top's own name leaves more than the last, empty, line.
    const unsure = isMangled(top) || rest.join("") !== ""
    return index
      .split("\0")
      .filter((entry) => entry.startsWith("160000 "))
      .map((entry) => ({ top, unsure, name: entry.slice(entry.indexOf("\t") + 1) }))
  }

  const queue = await look(workspace)
  let submodules = []
  try {
    // By folder, not by git dir: includeIf "gitdir:" may give two folders of one git dir different filters.
    const seen = new Set()
    for (let index = 0; index < queue.length; index += 1) {
      const { top, unsure, name } = queue[index]
      if (unsure || isMangled(name)) throw new Error("unreadable submodule path")
      const module = path.join(top, name)
      if (seen.has(module) || !isPopulated(module)) continue
      if (seen.size === MAX_SUBMODULES) throw new Error("too many submodules")
      seen.add(module)
      queue.push(...(await look(module, ["--git-dir=.git"])))
    }
  } catch {
    // Not an error of the person's: the review goes on, only without the changes inside submodules.
    submodules = ["--ignore-submodules=dirty"]
  }
  const filters = [...names].flatMap((name) =>
    ["clean=", "smudge=", "process=", "required=false"].flatMap((setting) => ["-c", `filter.${name}.${setting}`]),
  )
  return { filters, submodules }
}

async function isRepository(workspace) {
  try {
    return (await git(workspace, ["rev-parse", "--is-inside-work-tree"])).trim() === "true"
  } catch {
    return false
  }
}

async function baseRevision(workspace) {
  try {
    await git(workspace, ["rev-parse", "--verify", "--quiet", "HEAD"])
    return "HEAD"
  } catch {
    return EMPTY_TREE
  }
}

// `status --porcelain -z` names every file from the top of the repository, and the opened folder may lie below it:
// this is the part to take off ("" at the top). `diff` does the same for itself with --relative.
async function folderPrefix(workspace) {
  return (await git(workspace, ["rev-parse", "--show-prefix"])).replace(/\r?\n$/, "")
}

// `status --porcelain -z` entries are "XY path" and, for a rename, "XY new\0old".
function parseStatus(raw, prefix = "") {
  const entries = []
  const parts = raw.split("\0")
  for (let index = 0; index < parts.length; index += 1) {
    const item = parts[index]
    if (item.length < 4) continue
    const code = item.slice(0, 2)
    entries.push({ path: item.slice(3 + prefix.length), code, untracked: code === "??" })
    if (code[0] === "R" || code[0] === "C") index += 1
  }
  return entries
}

async function gitInfo(workspace) {
  if (!(await isRepository(workspace))) return { isRepo: false }
  const { filters, submodules } = await filtersOff(workspace)
  const prefix = await folderPrefix(workspace)
  const [branchRaw, statusRaw, numstat] = await Promise.all([
    git(workspace, ["branch", "--show-current"], { allowFailure: true }),
    git(workspace, [...filters, "status", "--porcelain", "-z", "--untracked-files=all", ...submodules, "--", ".", ...NOT_KVIST], { allowFailure: true }),
    git(workspace, [...filters, "diff", await baseRevision(workspace), "--numstat", "--relative", ...NO_DIFF_PROGRAMS, ...submodules, "--", ".", ...NOT_KVIST], { allowFailure: true }),
  ])
  let branch = branchRaw.trim()
  if (!branch) {
    const short = await git(workspace, ["rev-parse", "--short", "HEAD"], { allowFailure: true })
    branch = short.trim() ? `detached @ ${short.trim()}` : "(no commits)"
  }
  let added = 0
  let removed = 0
  for (const line of numstat.split("\n")) {
    const [plus, minus] = line.split("\t")
    added += Number(plus) || 0
    removed += Number(minus) || 0
  }
  return { isRepo: true, branch, files: parseStatus(statusRaw, prefix), added, removed }
}

function newFilePatch(relative, text, mode = "100644") {
  const lines = text.split("\n")
  const ended = lines.at(-1) === ""
  if (ended) lines.pop()
  const body = lines.map((line) => `+${line}`)
  // A link's target never ends with a newline, and git says so.
  if (!ended && mode === "120000") body.push("\\ No newline at end of file")
  return [
    `diff --git a/${relative} b/${relative}`,
    `new file mode ${mode}`,
    "--- /dev/null",
    `+++ b/${relative}`,
    `@@ -0,0 +1,${lines.length} @@`,
    ...body,
    "",
  ].join("\n")
}

// The patch of one untracked path, or null when there is nothing to show. A link is shown as git shows it, by its
// target's path: following it would put a file from anywhere into the review and the commit-message request.
async function untrackedPatch(workspace, relative) {
  const absolute = path.join(workspace, relative)
  try {
    const expected = path.join(await fs.promises.realpath(workspace), path.dirname(relative))
    const actual = await fs.promises.realpath(path.dirname(absolute))
    // macOS stores names decomposed and git gives them composed.
    if (path.relative(expected.normalize("NFC"), actual.normalize("NFC"))) return null
    const stats = await fs.promises.lstat(absolute)
    if (stats.isSymbolicLink()) return newFilePatch(relative, await fs.promises.readlink(absolute), "120000")
    if (!stats.isFile() || stats.size > MAX_UNTRACKED_BYTES) return null
    // O_NOFOLLOW: the file may be swapped for a link after the look above.
    const buffer = await fs.promises.readFile(absolute, { flag: fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW ?? 0) })
    return buffer.includes(0) ? null : newFilePatch(relative, buffer.toString("utf8"))
  } catch {
    return null
  }
}

async function untrackedPatches(workspace, entries) {
  const patches = []
  for (const entry of entries.filter((item) => item.untracked).slice(0, MAX_UNTRACKED_FILES)) {
    const patch = await untrackedPatch(workspace, entry.path)
    if (patch) patches.push(patch)
  }
  return patches
}

async function gitDiff(workspace) {
  if (!(await isRepository(workspace))) return { isRepo: false, patch: "" }
  const base = await baseRevision(workspace)
  const { filters, submodules } = await filtersOff(workspace)
  const prefix = await folderPrefix(workspace)
  const [tracked, statusRaw] = await Promise.all([
    git(workspace, [...filters, "diff", base, "--no-color", "--relative", ...PREFIXES, ...NO_DIFF_PROGRAMS, ...submodules, "--", ".", ...NOT_KVIST], { allowFailure: true }),
    git(workspace, [...filters, "status", "--porcelain", "-z", "--untracked-files=all", ...submodules, "--", ".", ...NOT_KVIST], { allowFailure: true }),
  ])
  const extra = await untrackedPatches(workspace, parseStatus(statusRaw, prefix))
  const patch = [tracked, ...extra].join("\n")
  return { isRepo: true, patch: patch.length > MAX_DIFF_BYTES ? patch.slice(0, MAX_DIFF_BYTES) : patch }
}

function checkedRelativePaths(workspace, paths) {
  if (!Array.isArray(paths) || !paths.length) throw new Error("Choose at least one file.")
  const root = path.resolve(workspace)
  return paths.map((item) => {
    const value = String(item)
    const resolved = path.resolve(root, value)
    if (value.startsWith("-") || !resolved.startsWith(root + path.sep)) {
      throw new Error(`Not a path inside the workspace: ${value}`)
    }
    return path.relative(root, resolved)
  })
}

const isOnDisk = (workspace, file) => fs.lstatSync(path.join(workspace, file), { throwIfNoEntry: false }) !== undefined

// The old names of the chosen files that were moved: the review shows a move as one file under its new name, and
// without the old one the commit would keep it.
async function movedFrom(workspace, files) {
  const { filters, submodules } = await filtersOff(workspace)
  const raw = await git(workspace, [...filters, "diff", await baseRevision(workspace), "--name-status", "-z", "--relative", ...NO_DIFF_PROGRAMS, ...submodules, "--", ".", ...NOT_KVIST])
  const parts = raw.split("\0")
  const old = []
  for (let index = 0; index + 1 < parts.length; index += 2) {
    if (!/^[RC]/.test(parts[index])) continue
    const [from, to] = [parts[index + 1], parts[index + 2]].map(path.normalize)
    // A file made anew under the old name is one of its own, chosen or not.
    if (parts[index][0] === "R" && files.includes(to) && !isOnDisk(workspace, from)) old.push(from)
    index += 1
  }
  return old
}

async function gitCommit(workspace, { message, paths }) {
  const text = String(message || "").trim()
  if (!text) throw new Error("The commit message is empty.")
  const files = checkedRelativePaths(workspace, paths)
  // `add` knows no file that is gone from the disk and from the index; the commit takes its removal by itself.
  const present = files.filter((file) => isOnDisk(workspace, file))
  if (present.length) await git(workspace, ["add", "--", ...present], { byPerson: true })
  await git(workspace, ["commit", "-m", text, "--", ...files, ...(await movedFrom(workspace, files))], { byPerson: true })
  const subject = (await git(workspace, ["log", "-1", "--pretty=%h %s"])).trim()
  return { ok: true, commit: subject }
}

// The payload `--commit-message` expects: one unified diff per selected file.
function splitPatchByFile(patch) {
  const sections = []
  for (const line of patch.split("\n")) {
    if (line.startsWith("diff --git ")) sections.push([line])
    else sections.at(-1)?.push(line)
  }
  return sections.map((lines) => ({ path: sectionName(lines), patch: lines.join("\n") }))
}

module.exports = {
  git,
  gitInfo,
  gitDiff,
  gitCommit,
  splitPatchByFile,
  checkedRelativePaths,
  parseStatus,
  newFilePatch,
  untrackedPatches,
}
