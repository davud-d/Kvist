import type { Skin } from "./ui/theme.js"
import { TURN_COMMANDS } from "./turn-commands.js"

// Where a command runs: here in the UI, in the core process over the
// `command` message (UI_API.md §8c), only in the classic terminal, or as a
// goal: the core expands `/name request` itself (kernel/agent/prompt_commands.py),
// so the whole line travels as an ordinary request. "turn" is a command that is a turn of the
// agent (UI_API.md §8c): it travels as a `command` message, and the answer is the turn's events,
// `turn_end`, then `command_result`. "side" is a `command` message the core takes at any moment and
// that keeps nothing busy (`/btw`): the whole rest of the line is its one argument.
export type Route = "local" | "core" | "classic" | "goal" | "turn" | "side"

export interface SlashCommand {
  name: string
  hint: string
  route: Route
  // Running it bare would only print a usage line, so Enter completes it instead.
  needsArgument?: boolean
}

export const COMMANDS: readonly SlashCommand[] = [
  { name: "help", route: "local", hint: "Show commands and keys" },
  { name: "new", route: "core", hint: "Start a new session (the current one is kept)" },
  { name: "neighbors", route: "core", hint: "Show active Kvist tasks in overlapping workspaces" },
  { name: "session", route: "core", hint: "Pick a session, or /session <name> to switch" },
  { name: "export", route: "core", hint: "Import sessions from Claude Code, Codex, OpenCode, Cursor and others" },
  { name: "rename", route: "core", hint: "Set the active session's title by hand", needsArgument: true },
  { name: "role", route: "core", hint: "Agent role: auto, coder, reader, devops, chat, universal" },
  { name: "effort", route: "core", hint: "Reasoning effort: false … max" },
  { name: "models", route: "core", hint: "Pick the fast and smart models" },
  { name: "mode", route: "core", hint: "File edits: manual asks first, accept_edits does not" },
  { name: "web-search-provider", route: "core", hint: "Web search provider and its API key" },
  { name: "image-model", route: "core", hint: "Provider and model the agent draws pictures with" },
  { name: "style", route: "core", hint: "Working style of the agent and the chat" },
  { name: "name", route: "core", hint: "What Kvist calls you: /name, /name <name>, /name clear" },
  { name: "verbose", route: "core", hint: "Toggle verbose mode (on | off)" },
  { name: "changes", route: "core", hint: "Files the agent changed, across sessions" },
  { name: "context", route: "core", hint: "Context size of the model and how much is used" },
  { name: "btw", route: "side", hint: "Ask how the work goes without stopping it: /btw <question>", needsArgument: true },
  { name: "memory", route: "core", hint: "What Kvist remembers: inspect, why <id>, forget <id>, remember <text>, pause" },
  { name: "skills", route: "core", hint: "Take skills and MCP servers from Claude Code, Codex, OpenCode and follow them" },
  { name: "feedback", route: "core", hint: "Read the feedback Kvist drafted: send it as a GitHub issue, keep it or discard it" },
  { name: "rate", route: "core", hint: "Mark this session as a good or a bad training example" },
  { name: "doctor", route: "core", hint: "Check modules, frontends, provider, API keys and settings" },
  { name: "update", route: "core", hint: "Install the newest Kvist build now (then /restart)" },
  { name: "restart", route: "core", hint: "Start Kvist again in this session, on the newest installed version" },
  { name: "permissions", route: "core", hint: "Command rules (allow | host | ask | deny | remove | check) and auto mode (not safe)" },
  { name: "website", route: "goal", hint: "Build a website: Kvist interviews you, builds it and checks it" },
  { name: "food", route: "core", hint: "Sign in to Yandex Eda once; then just tell Kvist what to order" },
  { name: "gmail", route: "core", hint: "Sign in to Gmail once and save the token" },
  { name: "telegram", route: "core", hint: "Sign in to Telegram once and save the session" },
  { name: "revert", route: "core", hint: "Undo the agent's changes" },
  { name: "resume", route: "core", hint: "Continue an interrupted run" },
  { name: "provider", route: "core", hint: "Switch or configure the provider" },
  { name: "change-api", route: "core", hint: "Change the API key of the provider" },
  { name: "settings-api", route: "core", hint: "Request pacing, timeouts, retries" },
  { name: "strime", route: "core", hint: "Streaming for a custom provider (on | off)" },
  { name: "headers", route: "core", hint: "Extra HTTP headers the provider requires (set | remove | clear)" },
  { name: "del-provider", route: "core", hint: "Delete the active custom provider" },
  { name: "full-reset", route: "core", hint: "Erase every saved provider and key" },
  { name: "copy", route: "local", hint: "Copy the last answer to the clipboard (/copy N for older)" },
  { name: "tui", route: "local", hint: "Choose the terminal interface" },
  { name: "snow", route: "local", hint: "Snow on the empty screen: on or off (falls by itself in winter)" },
  { name: "machines", route: "core", hint: "Saved machines: add one, choose where to work, open a session on another" },
  { name: "remote", route: "core", hint: "Work on a server over ssh: /remote user@host /folder, or /remote off" },
  { name: "debug", route: "local", hint: "Show or hide debug events" },
  { name: "clear", route: "local", hint: "Clear the screen" },
  { name: "quit", route: "local", hint: "Exit (also /exit, /bye)" },
]

// Every command an interface offers: the ones above and the turns (turn-commands.ts).
export const ALL_COMMANDS: readonly SlashCommand[] = [...COMMANDS, ...TURN_COMMANDS]

export const NAME_WIDTH = Math.max(...ALL_COMMANDS.map((command) => command.name.length))

export const EFFORTS = ["false", "low", "medium", "high", "xhigh", "max", "persistent"] as const

// The terminal interfaces a user can switch between; add one here and to the
// launcher (kernel/main.py) when a new one exists. `value` is what the launcher saves.
export const FRONTENDS = [
  { value: "tui", label: "Ink terminal", description: "Panels and a boxed input" },
  { value: "claude", label: "Claude-style terminal", description: "The Claude Code look: ● calls, ⎿ results, ruled input" },
  { value: "claude-full", label: "Claude-style full screen", description: "The Claude Code look full screen: scrolled with the wheel, selected with the mouse" },
  { value: "opencode", label: "OpenCode terminal", description: "OpenCode's interface on Kvist: tool blocks, diffs, themes (needs Bun)" },
  { value: "codex", label: "Codex CLI", description: "Any terminal; the conversation stays in the scrollback" },
  { value: "codex-full", label: "Codex CLI full screen", description: "Full screen, scrolled with the wheel (kitty, Ghostty)" },
  { value: "space", label: "Space", description: "A chat over moving stars with a side panel (any terminal, the Linux console)" },
  { value: "glass", label: "Classic", description: "Over a photograph, glass cards and a live browser (kitty, Ghostty)" },
  { value: "voice", label: "Voice", description: "Talk to Kvist: an orb, a microphone and a voice (kitty, Ghostty)" },
  { value: "terminal", label: "Classic Legacy", description: "The original prompt_toolkit interface" },
] as const

// The saved `frontend` value of the interface a skin belongs to.
export function frontendOf(skin: Skin): string {
  return skin === "claude" ? "claude" : "tui"
}

export const FRONTEND_REQUEST_ID = "local:frontend"

export const CLASSIC_COMMAND = "python -m kernel --frontend terminal"

// Plain plugins (docs/PLUGINS.md): the core lists them in its manifest; each is a "goal" the core expands.
let pluginCommands: SlashCommand[] = []

export function setPluginCommands(plugins: readonly { name: string; description: string }[]): void {
  const builtIn = new Set(ALL_COMMANDS.map((command) => command.name))
  pluginCommands = plugins
    .filter((plugin) => !builtIn.has(plugin.name))
    .map((plugin) => ({ name: plugin.name, route: "goal", hint: plugin.description || "Plugin" }))
}

// The plugin problems a manifest names that were not shown yet. Behind the native gateway a second manifest can
// follow the first (docs/UI_API.md, "The native gateway"); the same problem is then not said twice.
export function newPluginProblems(problems: readonly string[] | undefined, shown: Set<string>): string[] {
  const fresh = (problems ?? []).filter((problem) => !shown.has(problem))
  for (const problem of fresh) shown.add(problem)
  return fresh
}

export function offeredCommands(): readonly SlashCommand[] {
  return pluginCommands.length ? [...ALL_COMMANDS, ...pluginCommands] : ALL_COMMANDS
}

export function routeOf(name: string): Route | null {
  return offeredCommands().find((command) => command.name === name)?.route ?? null
}

// The core takes `switch|new|delete [NAME]`; a bare name means switch.
export function sessionArgs(args: string[]): string[] {
  const [head = ""] = args
  if (["switch", "new", "delete"].includes(head.toLowerCase())) return args
  return args.length ? ["switch", ...args.slice(0, 1)] : []
}

let connectedServices = new Set<string>()

export function setConnectedServices(names: readonly string[]): void {
  connectedServices = new Set(names)
}

// `anywhere`: a command whose name or hint merely contains the typed letters is offered too, after the ones that start with them.
export function suggest(text: string, commands: readonly SlashCommand[] = offeredCommands(), anywhere = false): SlashCommand[] {
  if (!text.startsWith("/") || text.includes(" ")) return []
  const prefix = text.slice(1).toLowerCase()
  const open = commands.filter((command) => !connectedServices.has(command.name))
  const starts = open.filter((command) => command.name.startsWith(prefix))
  if (!anywhere || !prefix) return starts
  const inside = open.filter((command) => !command.name.startsWith(prefix) && (command.name.includes(prefix) || command.hint.toLowerCase().includes(prefix)))
  return [...starts, ...inside]
}

export interface Parsed {
  name: string
  args: string[]
}

export function parseSlash(text: string): Parsed | null {
  if (!text.startsWith("/")) return null
  const [head = "", ...args] = text.slice(1).trim().split(/\s+/)
  const name = head.toLowerCase()
  const alias = name === "exit" || name === "bye" ? "quit" : name
  return { name: alias, args }
}

// The question of a `/btw` line, line breaks included.
export function sideQuestion(text: string): string {
  return text.trim().replace(/^\/\S+\s*/, "")
}

// First row of a `size`-row window over `count` items that keeps `selected` visible.
export function windowStart(count: number, selected: number, size: number): number {
  if (count <= size) return 0
  return Math.min(Math.max(0, selected - size + 1), count - size)
}

// The bordered input box (2 borders around its content), its caption line, the
// footer below it and the counter line the suggestion list adds once it is
// capped are always on screen alongside the suggestions themselves. Ink
// redraws this whole live region in place by moving the cursor up by the
// *previous* frame's height; once that height reaches the terminal's row
// count, some of it has already scrolled off, so the next redraw can't erase
// it and Ink falls back to a full-screen clear (which also wipes scrollback)
// that keeps repeating on later frames even as the content shrinks back down.
// Both things that grow the frame are capped against the row count so it stays
// safely under it rather than flush with it: how many suggestions are listed,
// and how many rows of a pasted line the box shows.
export const MAX_VISIBLE_SUGGESTIONS = 6
export const MAX_BOX_ROWS = 4
const CHROME_ROWS = 5
const SAFETY_MARGIN = 2

export function visibleSuggestionCount(rows: number): number {
  return Math.max(1, Math.min(MAX_VISIBLE_SUGGESTIONS, rows - CHROME_ROWS - SAFETY_MARGIN - 1))
}

export function visibleBoxRows(rows: number): number {
  return Math.max(1, Math.min(MAX_BOX_ROWS, rows - CHROME_ROWS - SAFETY_MARGIN - visibleSuggestionCount(rows)))
}

export type EnterAction = { kind: "submit"; text: string } | { kind: "fill"; text: string }

// What Enter does for the text in the box while the suggestion list is open.
export function resolveEnter(text: string, selected: number, commands: readonly SlashCommand[] = offeredCommands(), anywhere = false): EnterAction {
  const command = suggest(text, commands, anywhere)[selected]
  if (!command) return { kind: "submit", text }
  if (command.needsArgument) return { kind: "fill", text: `/${command.name} ` }
  return { kind: "submit", text: `/${command.name}` }
}
