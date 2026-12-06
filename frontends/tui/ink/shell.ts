// Shell mode of the input, as in Claude Code: "!" typed into the empty box switches the box to a
// command the person runs themselves. The core runs a message that starts with "!" in their own
// shell and shows it as a command card; the box only marks the mode and keeps the "!" out of the text.
export const SHELL_MARK = "!"

export interface ShellLine {
  shell: boolean
  text: string
}

export interface ShellKey {
  backspace?: boolean
  delete?: boolean
  escape?: boolean
  ctrl?: boolean
}

// A history entry or a paste comes back in the mode it was sent in.
export function splitShell(text: string): ShellLine {
  return text.startsWith(SHELL_MARK) ? { shell: true, text: text.slice(SHELL_MARK.length) } : { shell: false, text }
}

export function joinShell(line: ShellLine): string {
  return line.shell ? SHELL_MARK + line.text : line.text
}

export function entersShell(text: string, input: string): boolean {
  return text === "" && input === SHELL_MARK
}

// Backspace, Escape or Ctrl+U on the empty box leave the mode, the way they would erase a typed "!".
// Terminals differ on which code Backspace sends, so Ink may name it either key.
export function leavesShell(text: string, input: string, key: ShellKey): boolean {
  if (text !== "") return false
  return Boolean(key.backspace || key.delete || key.escape || (key.ctrl && input === "u"))
}

// A message of the feed that was a shell-mode command.
export function isShell(text: string): boolean {
  return text.startsWith(SHELL_MARK) && text.slice(SHELL_MARK.length).trim() !== ""
}
