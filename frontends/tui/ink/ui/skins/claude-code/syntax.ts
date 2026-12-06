// The colours of highlighted code, by highlight.js scope (src/highlight.ts): Monokai in diffs and file
// previews, the terminal's own 16 colours in the code blocks of an answer.
import { monokai } from "./palette.js"

const DEFINITIONS = new Set(["def", "class", "function", "fn", "func", "fun", "interface", "struct", "enum", "trait", "impl", "type"])

// `text` tells a definition keyword (def, class) from the other keywords: they are one scope to highlight.js.
export function syntaxColor(scope: string | null, text = ""): string | undefined {
  if (!scope) return undefined
  const kind = scope.split(".")[0] ?? ""
  switch (kind) {
    case "keyword":
      return DEFINITIONS.has(text.trim()) ? monokai.definition : monokai.keyword
    case "selector-tag":
    case "doctag":
    case "meta":
    case "tag":
    case "name":
      return monokai.keyword
    case "literal":
    case "number":
    case "symbol":
    case "bullet":
      return monokai.number
    case "built_in":
    case "attr":
    case "attribute":
    case "property":
      return monokai.function
    case "string":
    case "regexp":
    case "template-string":
    case "addition":
      return monokai.string
    case "comment":
    case "quote":
      return monokai.comment
    case "params":
      return monokai.params
    case "title":
      return monokai.function
    case "type":
    case "selector-class":
    case "selector-id":
      return monokai.definition
    default:
      return undefined
  }
}

// An answer's code block: comments and numbers green, built-ins and names cyan, strings yellow.
export function ansiSyntaxColor(scope: string | null): string | undefined {
  if (!scope) return undefined
  const kind = scope.split(".")[0] ?? ""
  switch (kind) {
    case "comment":
    case "quote":
    case "number":
    case "literal":
      return "green"
    case "built_in":
    case "title":
    case "type":
    case "attr":
    case "attribute":
      return "cyan"
    case "string":
    case "regexp":
    case "template-string":
      return "yellow"
    case "keyword":
    case "meta":
    case "tag":
    case "selector-tag":
      return "magenta"
    default:
      return undefined
  }
}
