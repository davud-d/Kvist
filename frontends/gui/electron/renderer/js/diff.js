"use strict"
// Unified-diff parsing (pure, unit-tested in node) and its DOM rendering.

;(function defineDiff(root) {
  const K = (root.K = root.K || {})

  const HUNK = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)$/
  const MAX_RENDERED_LINES = 600

  const HEADER = "diff --git "
  const ESCAPED = { a: 7, b: 8, t: 9, n: 10, v: 11, f: 12, r: 13 }

  // git writes a name with a quote, a backslash or a control character in quotes, as C does, bytes in octal.
  function unquoted(name) {
    if (!name.startsWith('"')) return name
    const bytes = name.slice(1, -1).split(/(\\(?:[0-7]{3}|.))/).flatMap((part) => {
      const code = part.startsWith("\\") ? part.slice(1) : ""
      if (code.length === 3) return [parseInt(code, 8)]
      return code in ESCAPED ? [ESCAPED[code]] : [...new TextEncoder().encode(code || part)]
    })
    return new TextDecoder().decode(new Uint8Array(bytes))
  }

  // The name both sides of a header give: the second half, whatever " b/" stands inside it. "" for a moved file,
  // which its `rename to` names, and for a header that is none of git's.
  function headerName(line) {
    const sides = line.slice(HEADER.length)
    const side = unquoted(sides.slice((sides.length + 1) / 2))
    return side.startsWith("b/") ? side.slice(2) : ""
  }

  const movedName = (line) => unquoted(line.replace(/^(?:rename|copy) (?:from|to) /, ""))

  // The name of one file's section of a patch.
  function sectionName(lines) {
    const moved = lines.find((line) => /^(?:rename|copy) to /.test(line))
    return moved ? movedName(moved) : headerName(lines[0])
  }

  function stripPrefix(value) {
    if (value === "/dev/null") return value
    return unquoted(value.replace(/\t.*$/, "")).replace(/^[ab]\//, "")
  }

  // Parses both `git diff` output (several files, "diff --git" headers) and the
  // bare single-file patches Kvist attaches to an action_result ("--- a/x").
  function parseUnifiedDiff(text) {
    const files = []
    let file = null
    let hunk = null
    // The header or a move has named the file already; a bare patch is named by its "---" and "+++" lines.
    let named = false
    let oldNo = 0
    let newNo = 0

    function startFile(path) {
      file = { path, oldPath: path, status: "modified", added: 0, removed: 0, hunks: [], binary: false }
      files.push(file)
      hunk = null
    }

    for (const raw of String(text || "").split("\n")) {
      if (raw.startsWith(HEADER)) {
        startFile(headerName(raw))
        named = file.path !== ""
        continue
      }
      if (raw.startsWith("--- ") && !hunk) {
        const path = stripPrefix(raw.slice(4))
        if (!file) startFile(path === "/dev/null" ? "" : path)
        if (path === "/dev/null") file.status = "added"
        else if (!named) file.oldPath = path
        continue
      }
      if (raw.startsWith("+++ ") && file && !hunk) {
        const path = stripPrefix(raw.slice(4))
        if (path === "/dev/null") file.status = "deleted"
        else if (!named) file.path = path
        continue
      }
      if (!file) continue
      if (raw.startsWith("new file mode")) { file.status = "added"; continue }
      if (raw.startsWith("deleted file mode")) { file.status = "deleted"; continue }
      if (raw.startsWith("rename from ")) { file.status = "renamed"; file.oldPath = movedName(raw); continue }
      if (!hunk && /^(?:rename|copy) to /.test(raw)) { file.path = movedName(raw); named = true; continue }
      if (raw.startsWith("Binary files") || raw.startsWith("GIT binary patch")) { file.binary = true; continue }

      const header = HUNK.exec(raw)
      if (header) {
        hunk = { header: raw, lines: [] }
        file.hunks.push(hunk)
        oldNo = Number(header[1])
        newNo = Number(header[2])
        continue
      }
      if (!hunk) continue
      if (raw.startsWith("\\")) {
        hunk.lines.push({ type: "meta", text: raw })
      } else if (raw.startsWith("+")) {
        hunk.lines.push({ type: "add", text: raw.slice(1), newNo })
        newNo += 1
        file.added += 1
      } else if (raw.startsWith("-")) {
        hunk.lines.push({ type: "del", text: raw.slice(1), oldNo })
        oldNo += 1
        file.removed += 1
      } else if (raw.startsWith(" ")) {
        hunk.lines.push({ type: "ctx", text: raw.slice(1), oldNo, newNo })
        oldNo += 1
        newNo += 1
      }
    }
    return files.filter((item) => item.path || item.hunks.length)
  }

  function statusLabel(status) {
    return {
      added: "new",
      deleted: "deleted",
      renamed: "renamed",
    }[status] || ""
  }

  function counts(file) {
    return K.h(
      "span",
      { class: "diff-counts" },
      K.h("span", { class: "plus" }, `+${file.added}`),
      K.h("span", { class: "minus" }, `−${file.removed}`),
    )
  }

  function renderLines(file) {
    const body = K.h("div", { class: "diff-body" })
    let rendered = 0
    for (const hunk of file.hunks) {
      body.append(K.h("div", { class: "dl hunk" }, K.h("span", { class: "ln" }), K.h("span", { class: "ln" }), K.h("span", { class: "code" }, hunk.header)))
      for (const line of hunk.lines) {
        if (rendered >= MAX_RENDERED_LINES) {
          const more = K.h("button", { class: "diff-more", type: "button" }, "Show the rest of this file")
          more.addEventListener("click", () => {
            const full = renderLines({ ...file, __all: true })
            body.replaceWith(full)
          })
          if (!file.__all) {
            body.append(more)
            return body
          }
        }
        const sign = line.type === "add" ? "+" : line.type === "del" ? "−" : " "
        body.append(K.h(
          "div",
          { class: `dl ${line.type}` },
          K.h("span", { class: "ln" }, line.oldNo ?? ""),
          K.h("span", { class: "ln" }, line.newNo ?? ""),
          K.h("span", { class: "sign" }, line.type === "meta" ? "" : sign),
          K.h("span", { class: "code" }, line.text),
        ))
        rendered += 1
      }
    }
    return body
  }

  function renderBody(file) {
    if (file.binary) return K.h("div", { class: "diff-note" }, "Binary file")
    if (!file.hunks.length) return K.h("div", { class: "diff-note" }, "No textual changes")
    return renderLines(file)
  }

  // A collapsible card for one file. `open` decides the initial state.
  function renderDiffFile(file, { open = true, extra = null } = {}) {
    const card = K.h("section", { class: `diff-file${open ? " is-open" : ""}`, "data-path": file.path })
    const head = K.h(
      "button",
      { class: "diff-head", type: "button", "aria-expanded": String(open) },
      K.icon("chevronRight", 14),
      K.h("span", { class: "diff-path", title: file.path }, file.path),
      statusLabel(file.status) ? K.h("span", { class: "tag" }, statusLabel(file.status)) : null,
      counts(file),
    )
    let bodyNode = null
    const ensureBody = () => {
      if (bodyNode) return
      bodyNode = renderBody(file)
      card.append(bodyNode)
    }
    head.addEventListener("click", () => {
      const next = !card.classList.contains("is-open")
      card.classList.toggle("is-open", next)
      head.setAttribute("aria-expanded", String(next))
      if (next) ensureBody()
    })
    card.append(extra ? K.h("div", { class: "diff-head-row" }, head, extra) : head)
    if (open) ensureBody()
    return card
  }

  K.diff = { parseUnifiedDiff, renderDiffFile, renderBody, counts }

  if (typeof module === "object" && module.exports) module.exports = { parseUnifiedDiff, sectionName }
})(typeof window !== "undefined" ? window : globalThis)
