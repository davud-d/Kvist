// The paths `@` offers while the person types a request: the tracked files of a git workspace, else a bounded walk
// of the folder. Read once per workspace; a file created later shows up in the next session.
import { execFile } from "node:child_process"
import { accessSync, constants, realpathSync, statSync } from "node:fs"
import { readdir } from "node:fs/promises"
import { devNull, homedir } from "node:os"
import path from "node:path"

const MAX_PATHS = 5000
const MAX_DEPTH = 6
const SKIPPED = new Set([".git", "node_modules", ".venv", "__pycache__", ".kvist", "dist", "build", "target"])

const cache = new Map<string, Promise<string[]>>()

function isInside(folder: string, target: string): boolean {
  const relative = path.relative(folder, target)
  return relative !== ".." && !relative.startsWith(`..${path.sep}`) && !path.isAbsolute(relative)
}

function realPath(target: string): string {
  try {
    return realpathSync(target)
  } catch {
    return path.resolve(target)
  }
}

function isProgram(file: string): boolean {
  try {
    accessSync(file, constants.X_OK)
  } catch {
    return false
  }
  return statSync(file).isFile()
}

// The opened folder may come from anywhere: git is taken from a PATH without that folder's own directories (an
// activated project venv stands first there), and the programs its repository config could name are switched off.
function hostGit(workspace: string) {
  const root = realPath(workspace)
  // A folder that holds the home folder holds the account's own programs, not a project's: PATH stays whole then.
  const wholeAccount = isInside(root, realPath(homedir()))
  const outside = (target: string) => wholeAccount || (!isInside(path.resolve(workspace), target) && !isInside(root, realPath(target)))
  const key = Object.keys(process.env).find((name) => process.platform === "win32" && name.toUpperCase() === "PATH") ?? "PATH"
  // Windows allows an entry written in quotes.
  const unquoted = (entry: string) => (process.platform === "win32" ? entry.replace(/^"(.*)"$/, "$1") : entry)
  const folders = (process.env[key] ?? "").split(path.delimiter).map(unquoted).filter((folder) => path.isAbsolute(folder) && outside(folder))
  const name = process.platform === "win32" ? "git.exe" : "git"
  const command = folders.map((folder) => path.join(folder, name)).find((file) => isProgram(file) && outside(file))
  return {
    command,
    options: ["-c", "core.fsmonitor=false", "-c", `core.hooksPath=${devNull}`, "--no-pager"],
    env: { ...process.env, [key]: folders.join(path.delimiter), GIT_OPTIONAL_LOCKS: "0", GIT_NO_LAZY_FETCH: "1" },
  }
}

function gitFiles(workspace: string): Promise<string[] | null> {
  return new Promise((resolve) => {
    const { command, options, env } = hostGit(workspace)
    if (!command) return resolve(null)
    execFile(command, [...options, "ls-files", "--cached", "--others", "--exclude-standard"], { cwd: workspace, env, maxBuffer: 16 * 1024 * 1024, timeout: 5000 }, (error, stdout) => {
      resolve(error ? null : stdout.split("\n").filter(Boolean))
    })
  })
}

async function walk(root: string, dir = "", depth = 0, found: string[] = []): Promise<string[]> {
  if (depth > MAX_DEPTH || found.length >= MAX_PATHS) return found
  let entries
  try {
    entries = await readdir(path.join(root, dir), { withFileTypes: true })
  } catch {
    // A folder that cannot be read is simply not offered.
    return found
  }
  for (const entry of entries) {
    if (found.length >= MAX_PATHS) break
    if (entry.name.startsWith(".") && entry.name !== ".github") continue
    const relative = dir ? `${dir}/${entry.name}` : entry.name
    if (entry.isDirectory()) {
      if (SKIPPED.has(entry.name)) continue
      await walk(root, relative, depth + 1, found)
    } else found.push(relative)
  }
  return found
}

// Files plus the folders that hold them (a folder ends with "/").
function withFolders(files: readonly string[]): string[] {
  const folders = new Set<string>()
  for (const file of files) {
    const parts = file.split("/")
    for (let i = 1; i < parts.length; i++) folders.add(`${parts.slice(0, i).join("/")}/`)
  }
  return [...[...folders].sort(), ...files]
}

export function workspacePaths(workspace: string): Promise<string[]> {
  let known = cache.get(workspace)
  if (!known) {
    known = gitFiles(workspace).then(async (files) => withFolders(files ?? (await walk(workspace))))
    cache.set(workspace, known)
  }
  return known
}

// The paths that match what was typed after "@": those that start with it first (by file name too), then those that contain it.
export function matchPaths(paths: readonly string[], fragment: string, limit = 50): string[] {
  const needle = fragment.toLowerCase()
  if (!needle) return paths.filter((p) => !p.slice(0, -1).includes("/")).slice(0, limit)
  const base = (p: string) => p.replace(/\/$/, "").split("/").at(-1)!.toLowerCase()
  const first = paths.filter((p) => p.toLowerCase().startsWith(needle) || base(p).startsWith(needle))
  const rest = paths.filter((p) => !first.includes(p) && p.toLowerCase().includes(needle))
  return [...first, ...rest].slice(0, limit)
}

// The "@fragment" the cursor is at the end of, and where it starts; null when the cursor is not in one.
export function atFragment(text: string, cursor: number): { start: number; fragment: string } | null {
  const match = /(^|\s)@([^\s@]*)$/.exec(text.slice(0, cursor))
  if (!match) return null
  const fragment = match[2] ?? ""
  return { start: cursor - fragment.length - 1, fragment }
}
