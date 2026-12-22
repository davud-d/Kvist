// What `/snow` chose: a one-word file beside the config, read by every interface of this computer (Rust twin:
// frontends/tui/glass/src/season.rs). Without the file the season decides, so it snows in winter by itself.
import { mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs"
import { homedir } from "node:os"
import { dirname, join } from "node:path"

import { isWinter } from "./ui/skins/claude-code/winter.js"

export function snowFile(env: NodeJS.ProcessEnv = process.env): string {
  return join(env.KVIST_CONFIG_DIR || join(homedir(), ".kvist"), "snow")
}

export function snowWanted(file = snowFile(), winter = isWinter()): boolean {
  let choice = ""
  try {
    choice = readFileSync(file, "utf8").trim()
  } catch {
    // No file (or one that cannot be read): nobody chose, the season decides.
  }
  return choice === "on" ? true : choice === "off" ? false : winter
}

// The season's own answer is kept as no choice at all: snow turned back on in December must not fall in July.
export function saveSnow(on: boolean, file = snowFile(), winter = isWinter()): void {
  if (on === winter) return rmSync(file, { force: true })
  mkdirSync(dirname(file), { recursive: true })
  writeFileSync(file, on ? "on\n" : "off\n", "utf8")
}
