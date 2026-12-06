// The paths `@` offers while the person types a request: the tracked files of a git workspace, else a bounded walk
// of the folder. Read once per workspace; a file created later shows up in the next session.
import { execFile } from "node:child_process"
import { readdir } from "node:fs/promises"
import path from "node:path"

const MAX_PATHS = 5000
const MAX_DEPTH = 6
const SKIPPED = new Set([".git", "node_modules", ".venv", "__pycache__", ".kvist", "dist", "build", "target"])

const cache = new Map<string, Promise<string[]>>()

function gitFiles(workspace: string): Promise<string[] | null> {
  return new Promise((resolve) => {
    execFile("git", ["ls-files", "--cached", "--others", "--exclude-standard"], { cwd: workspace, maxBuffer: 16 * 1024 * 1024, timeout: 5000 }, (error, stdout) => {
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
