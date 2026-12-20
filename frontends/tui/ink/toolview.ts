import type { ToolView } from "./protocol.js"

export const toolName = (tool: Pick<ToolView, "name">, russian: boolean): string => (russian ? tool.name.ru : tool.name.en)

// "Browser · Open page": a skill's call says whose it is before its own name.
export function toolLabel(tool: ToolView, russian: boolean): string {
  const name = toolName(tool, russian)
  if (!tool.skill) return name
  return `${russian ? tool.skill.ru : tool.skill.en} · ${name}`
}

// The label and what it touches on one line, as every call is shown.
export function toolLine(tool: ToolView, russian: boolean): string {
  return [toolLabel(tool, russian), tool.target].filter(Boolean).join(" ")
}

export function inputText(tool: ToolView, key: string): string {
  const value = tool.input?.[key]
  return typeof value === "string" ? value : ""
}
