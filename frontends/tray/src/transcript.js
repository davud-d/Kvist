"use strict"

const { marked } = require("marked")
const sanitizeHtml = require("sanitize-html")

const ALLOWED_TAGS = [
  "p", "br", "strong", "em", "code", "pre", "ul", "ol", "li", "blockquote",
  "h1", "h2", "h3", "h4", "a", "table", "thead", "tbody", "tr", "th", "td", "hr", "del",
]

function renderMarkdown(text) {
  return sanitizeHtml(marked.parse(text, { async: false }), {
    allowedTags: ALLOWED_TAGS,
    allowedAttributes: { a: ["href"] },
    allowedSchemes: ["http", "https", "mailto"],
    transformTags: { a: sanitizeHtml.simpleTransform("a", { rel: "noreferrer" }) },
  })
}

// A command shows why it runs; any other call is its name and what it touches.
function stepLine(tool, lang) {
  if (tool.purpose) return tool.purpose
  const name = (tool.name && (tool.name[lang] || tool.name.en)) || ""
  const label = tool.skill ? `${tool.skill[lang] || tool.skill.en} · ${name}` : name
  return tool.target ? `${label} ${tool.target}` : label
}

/**
 * Turn `--session-op history` events into display items for the read-only chat.
 *
 * Items: `user` and `error` carry plain `text`; `assistant` carries sanitized
 * `html`; `step` is one muted line. Thinking, usage and status events are not
 * shown. An answer that repeats the previous one (a streamed reply followed by
 * its `final`) is shown once.
 */
function buildTranscript(entries, lang = "en") {
  const items = []
  let lastAnswer = ""
  const answer = (text) => {
    if (!text || text === lastAnswer) return
    lastAnswer = text
    items.push({ kind: "assistant", html: renderMarkdown(text) })
  }
  for (const { event } of entries) {
    switch (event.type) {
      case "user":
        items.push({ kind: "user", text: event.resumed ? "(resumed)" : event.text })
        break
      case "step":
        answer(event.user_message)
        // A step without `tool` is only the model's words, already shown above.
        if (event.tool) items.push({ kind: "step", text: stepLine(event.tool, lang) })
        break
      case "action_result":
        if (!event.ok) items.push({ kind: "error", text: event.summary })
        break
      case "stream_commit":
        answer(event.text)
        break
      case "message":
        answer(event.markdown)
        break
      case "plan":
        answer(event.markdown)
        break
      case "final":
        if (!event.shown) answer(event.message)
        break
      case "error":
        items.push({ kind: "error", text: event.message })
        break
      default:
        break
    }
  }
  return items
}

module.exports = { buildTranscript, renderMarkdown }
