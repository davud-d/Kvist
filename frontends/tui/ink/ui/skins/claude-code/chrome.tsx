// What surrounds the input box: the footer with the permission mode, the line above the box (the effort, a
// notice), the `?` shortcuts, and the menus of `/` and `@`.
import { Box, Text } from "ink"
import { useContext, type ReactNode } from "react"
import stringWidth from "string-width"

import { contextLabel } from "../../../format.js"
import type { SlashCommand } from "../../../commands.js"
import { ViewContext } from "../../context.js"
import { wrapSpans } from "./markdown.js"
import { cc } from "./palette.js"

export type Mode = "manual" | "accept_edits" | "auto"

// manual → accept edits → auto → manual.
export function nextMode(mode: Mode): Mode {
  return mode === "manual" ? "accept_edits" : mode === "accept_edits" ? "auto" : "manual"
}

export function modeOf(info: { autoApproval?: boolean; editMode?: string }): Mode {
  if (info.autoApproval) return "auto"
  return info.editMode === "accept_edits" ? "accept_edits" : "manual"
}

const PREFIX = "  "

export interface FooterProps {
  mode: Mode
  running: boolean
  // Running background jobs.
  jobs: number
  // Other sessions in this workspace, in words; empty when there are none.
  nearby: string
  // The key of a first Ctrl+C / Ctrl+D that waits for its second press.
  exitWarning: "C" | "D" | null
  russian: boolean
}

export function ClaudeFooter({ mode, running, jobs, nearby, exitWarning, russian }: FooterProps) {
  if (exitWarning) return <Text color={cc.dim}>{PREFIX}{russian ? `Нажми Ctrl-${exitWarning} ещё раз, чтобы выйти` : `Press Ctrl-${exitWarning} again to exit`}</Text>
  const label =
    mode === "manual"
      ? { glyph: "⏸", text: russian ? "ручной режим" : "manual mode on", tone: cc.dim, cycle: false }
      : mode === "accept_edits"
        ? { glyph: "⏵⏵", text: russian ? "правки без вопросов" : "accept edits on", tone: cc.edits, cycle: true }
        : { glyph: "⏵⏵", text: russian ? "авто-режим" : "auto mode on", tone: cc.auto, cycle: true }
  const tail = [
    running ? (russian ? "esc — прервать" : "esc to interrupt") : mode === "manual" ? (russian ? "? — подсказки" : "? for shortcuts") : "",
    jobs > 0 ? (russian ? `фоновых задач: ${jobs}` : `${jobs} ${jobs === 1 ? "job" : "jobs"}`) : "",
    nearby,
  ].filter(Boolean)
  const cycle = label.cycle ? ` (shift+tab ${russian ? "— режим" : "to cycle"})` : ""
  return (
    <Text wrap="truncate-end">
      {PREFIX}
      <Text color={label.tone}>{label.glyph} {label.text}</Text>
      <Text color={cc.dim}>{cycle}{tail.length ? ` · ${tail.join(" · ")}` : ""}</Text>
    </Text>
  )
}

export function ShellFooter({ russian }: { russian: boolean }) {
  return <Text color={cc.shell}>{PREFIX}{russian ? "! — режим shell" : "! for shell mode"}</Text>
}

const EFFORT_GLYPH: Record<string, string> = { false: "○", low: "◔", medium: "◐", high: "◕", xhigh: "●", max: "●", persistent: "●" }

// The single row above the box: right-aligned, two cells from the edge. A notice wins over the effort.
export function NoticeLine({ notice, effort, usage, columns, russian }: { notice: { text: string; level: "info" | "warn" | "error" } | null; effort: string; usage: { context: number; limit: number }; columns: number; russian: boolean }) {
  const full = usage.limit > 0 ? usage.context / usage.limit : 0
  const context = full >= 0.8 ? { text: `${russian ? "Контекст заполнен на" : "Context"} ${Math.round(full * 100)}%${russian ? "" : " full"} (${contextLabel(usage.context, usage.limit)}) · /context`, level: full >= 0.95 ? ("error" as const) : ("warn" as const) } : null
  const shown = notice ?? context
  const effortText = effort ? `${EFFORT_GLYPH[effort] ?? "◐"} ${effort === "false" ? (russian ? "без рассуждений" : "no reasoning") : effort} · /effort` : ""
  const text = shown?.text ?? effortText
  const tone = shown ? (shown.level === "error" ? cc.err : shown.level === "warn" ? cc.auto : cc.dim) : cc.dim
  if (!text) return <Text> </Text>
  const room = Math.max(10, columns - 4)
  const fitted = stringWidth(text) > room ? `${[...text].slice(0, room - 1).join("")}…` : text
  return (
    <Box justifyContent="flex-end" paddingRight={2}>
      <Text color={tone}>{fitted}</Text>
    </Box>
  )
}

const COLUMN = 30

// `?` under the box: three columns of the keys that do something here.
export function ShortcutsPanel({ russian }: { russian: boolean }) {
  const rows: string[][] = russian
    ? [
        ["! — режим shell", "/ — команды", "esc — прервать запуск"],
        ["@ — пути к файлам", "shift+tab — режим", "esc esc — откат (/revert)"],
        ["ctrl+o — полный журнал", "ctrl+c — стоп; дважды — выход", "\\ + enter — новая строка"],
        ["shift+↑/↓ — усилие"],
      ]
    : [
        ["! for shell mode", "/ for commands", "esc to interrupt a run"],
        ["@ for file paths", "shift+tab to cycle mode", "esc esc to undo changes (/revert)"],
        ["ctrl+o detailed transcript", "ctrl+c stop · twice to exit", "\\ + enter for a new line"],
        ["shift+↑/↓ to change effort"],
      ]
  return (
    <Box flexDirection="column">
      {rows.map((row, i) => (
        <Text key={i} color={cc.dim}>{PREFIX}{row.map((cell) => cell.padEnd(COLUMN)).join("").trimEnd()}</Text>
      ))}
    </Box>
  )
}

// A fragment of a text in bold: the letters the person typed, where they occur.
function Marked({ text, fragment, tone }: { text: string; fragment: string; tone: string }) {
  if (!fragment) return <Text color={tone}>{text}</Text>
  const at = text.toLowerCase().indexOf(fragment.toLowerCase())
  if (at < 0) return <Text color={tone}>{text}</Text>
  return (
    <Text color={tone}>
      {text.slice(0, at)}
      <Text bold>{text.slice(at, at + fragment.length)}</Text>
      {text.slice(at + fragment.length)}
    </Text>
  )
}

export const MENU_ROWS = 5
const NAME_COLUMN = 35

// The command menu above the box: `❯` on the chosen row, the name in a column of its own, the description
// wrapped once under itself and cut with "…" when it is longer than that.
export function SlashMenu({ commands, picked, first, fragment, columns }: { commands: readonly SlashCommand[]; picked: number; first: number; fragment: string; columns: number }) {
  const room = Math.max(10, columns - 4 - NAME_COLUMN - 1)
  return (
    <Box flexDirection="column">
      {commands.slice(first, first + MENU_ROWS).map((command, offset) => {
        const chosen = first + offset === picked
        const tone = chosen ? cc.accent : cc.dim
        const lines = wrapSpans([{ text: command.hint }], room)
        const second = lines.length > 2 ? `${lines[1]!.map((s) => s.text).join("").slice(0, Math.max(0, room - 1)).trimEnd()}…` : (lines[1]?.map((s) => s.text).join("") ?? "")
        const name = `/${command.name}`
        return (
          <Box key={command.name} flexDirection="column">
            <Text wrap="truncate-end">
              <Text color={tone}>{chosen ? "  ❯ " : "    "}</Text>
              <Marked text={name} fragment={fragment} tone={tone} />
              <Text>{" ".repeat(Math.max(1, NAME_COLUMN - stringWidth(name)))}</Text>
              <Marked text={lines[0]?.map((s) => s.text).join("") ?? ""} fragment={fragment} tone={tone} />
            </Text>
            {second ? <Text color={tone} wrap="truncate-end">{" ".repeat(4 + NAME_COLUMN)}{second}</Text> : null}
          </Box>
        )
      })}
    </Box>
  )
}

// `@`: workspace paths, a "+" before each, folders ending with "/".
export function PathMenu({ paths, picked, first }: { paths: readonly string[]; picked: number; first: number }) {
  return (
    <Box flexDirection="column">
      {paths.slice(first, first + MENU_ROWS).map((path, offset) => {
        const chosen = first + offset === picked
        return (
          <Text key={path} color={chosen ? cc.accent : cc.dim} wrap="truncate-start">
            {"  "}+ {path}
          </Text>
        )
      })}
    </Box>
  )
}

export function useRussian(): boolean {
  return useContext(ViewContext).russian === true
}

export type { ReactNode }
