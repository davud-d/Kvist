// The files `@` offers: what the project holds, minus what Kvist never lets the agent read.

import { execFile } from "node:child_process"
import { accessSync, constants, realpathSync, statSync } from "node:fs"
import { readdir } from "node:fs/promises"
import { devNull, homedir } from "node:os"
import path from "node:path"

const MAX_FILES = 5000
const SKIPPED_DIRECTORIES = new Set([".git", "node_modules", ".kvist", "dist", "build", "target", "__pycache__", ".venv", "venv"])

// A path the core refuses to read (secret_paths.py) is not offered either.
const PROTECTED = [
  /(^|\/)\.env($|\.)/,
  /(^|\/)\.(ssh|aws|gnupg|kube|azure)\//,
  /(^|\/)(id_rsa|id_ed25519|id_ecdsa|credentials)$/,
  /\.(pem|key|p12|pfx|crt)$/,
]

export function isOffered(file: string): boolean {
  return !PROTECTED.some((pattern) => pattern.test(file)) && !file.split("/").some((part) => SKIPPED_DIRECTORIES.has(part))
}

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

// Null when git is missing or this is not a repository: the caller walks the folder instead.
function gitFiles(workspace: string): Promise<string[] | null> {
  return new Promise((resolve) => {
    const { command, options, env } = hostGit(workspace)
    if (!command) return resolve(null)
    execFile(
      command,
      [...options, "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
      { cwd: workspace, env, maxBuffer: 32 * 1024 * 1024, timeout: 5000 },
      (error, stdout) => resolve(error ? null : stdout.split("\0").filter(Boolean)),
    )
  })
}

// A folder that cannot be read has no files to offer; anything else is a real fault.
const UNREADABLE = new Set(["ENOENT", "EACCES", "EPERM", "ENOTDIR"])

async function entriesOf(directory: string) {
  try {
    return await readdir(directory, { withFileTypes: true })
  } catch (error) {
    if (UNREADABLE.has((error as NodeJS.ErrnoException).code ?? "")) return []
    throw error
  }
}

async function walk(root: string, directory = "", found: string[] = []): Promise<string[]> {
  if (found.length >= MAX_FILES) return found
  const entries = await entriesOf(path.join(root, directory))
  for (const entry of entries) {
    if (found.length >= MAX_FILES) break
    const relative = directory ? `${directory}/${entry.name}` : entry.name
    if (entry.isDirectory()) {
      if (!SKIPPED_DIRECTORIES.has(entry.name) && !entry.name.startsWith(".")) await walk(root, relative, found)
    } else if (entry.isFile()) {
      found.push(relative)
    }
  }
  return found
}

// A git checkout is listed by git (it knows what is ignored); any other folder is walked.
export async function listWorkspaceFiles(workspace: string): Promise<string[]> {
  const files = (await gitFiles(workspace)) ?? (await walk(workspace))
  return files.filter(isOffered).slice(0, MAX_FILES).sort()
}

export interface Mention {
  // Where the "@" is and where the typed word ends.
  start: number
  end: number
  query: string
}

// The `@word` the caret is in or right after, when the "@" starts a word.
export function mentionAt(text: string, caret: number): Mention | null {
  const before = text.slice(0, caret)
  const match = /(^|\s)@(\S*)$/.exec(before)
  if (!match) return null
  const start = caret - match[2]!.length - 1
  return { start, end: caret, query: match[2]! }
}
