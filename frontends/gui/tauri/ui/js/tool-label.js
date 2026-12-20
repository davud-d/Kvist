// How a core `tool` object (docs/TOOL_VIEW.md) reads to the person: its name in the interface's language, then what
// it touches; a skill's call is `skill · name target`. Never built from anything but the object.

import { lang } from "./i18n.js";

const inLang = (pair) => pair?.[lang.current] || pair?.en || "";

/** "Edit src/app.py", "Browser · Open page https://a.b"; a command shows its purpose when it has one. */
export function toolLabel(tool) {
  if (!tool) return "";
  const skill = inLang(tool.skill);
  const name = inLang(tool.name);
  const what = tool.kind === "terminal" && tool.purpose ? tool.purpose : tool.target;
  return [skill ? `${skill} · ${name}` : name, what].filter(Boolean).join(" ");
}
