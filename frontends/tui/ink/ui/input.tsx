import { clipboardImage, pathImage, packImages, type ImageAttachment } from "../images.js"
import { Box, Text, useCursor, useInput, usePaste, type DOMElement } from "ink"
import stringWidth from "string-width"
import { useWindowSize } from "./window-size.js"
import { useContext, useEffect, useLayoutEffect, useReducer, useRef, useState, type MutableRefObject, type ReactNode } from "react"
import { ViewContext } from "./context.js"

import { NAME_WIDTH, resolveEnter, suggest, visibleBoxRows, visibleSuggestionCount, windowStart } from "../commands.js"
import { atFragment, matchPaths, workspacePaths } from "../files.js"
import { MENU_ROWS, PathMenu, ShortcutsPanel, ShellFooter, SlashMenu } from "./skins/claude-code/chrome.js"
import { cc } from "./skins/claude-code/palette.js"
import { applyKey, cursorRow, emptyEditor, insert, moveRow, wrapRows, type Editor } from "../editor.js"
import type { Starters } from "../starters.js"
import { collapsePaste, emptyPasteStore, expandPastes, findRepeatedLabel, isLargePaste, labelLengthBefore } from "../paste.js"
import { color, currentSkin } from "./theme.js"
import { entersShell, joinShell, leavesShell, SHELL_MARK, splitShell } from "../shell.js"

interface Props {
  mentions?: string[]
  active: boolean
  history: readonly string[]
  placeholder?: string
  mask?: boolean
  // Requests offered while the box is empty, for a person who has not sent one yet.
  starters?: Starters | null
  // Shown directly under the frame, above the command suggestions.
  caption?: ReactNode
  // False keeps the line in the box instead of sending it.
  accepts?: (text: string) => boolean
  // `shown` is the line as typed, with paste labels; `text` has the pasted text put back.
  onSubmit: (text: string, shown: string) => void
  // The claude skin: the workspace `@` lists paths of, and what the box lets the app do with its text and keys.
  workspace?: string
  russian?: boolean
  // A turn is running: the box stays open (what is sent now is queued) and Esc belongs to the run.
  running?: boolean
  // Up on an empty box takes back the newest queued message.
  recallQueued?: () => string | null
  // Esc on an empty box (twice in a row opens the undo list).
  onEscapeEmpty?: () => void
  // The app reads the text and clears it (Ctrl+C with text in the box clears it).
  controlRef?: MutableRefObject<{ text: string; clear: () => void } | null>
  // Told whether the box is untouched: nothing typed, no shell mode, no shortcuts open.
  onEmpty?: (empty: boolean) => void
  // Drawn above the box (and its menu): the claude skin's one row for the effort and notices.
  above?: ReactNode
}

// The box prefix and the frame's borders and padding leave columns - 6 cells
// for the line, one of them kept for the cursor at the end of a full row.
export function lineCells(columns: number, claude = false): number {
  // The claude box has no side borders: only its "❯ " takes room.
  return claude ? Math.max(8, columns - 2) - 1 : Math.max(8, columns - 6) - 1
}

// Where a laid-out node stands in Ink's output: the sum of its own and its ancestors' offsets.
function origin(node: DOMElement): { x: number; y: number } {
  let x = 0
  let y = 0
  for (let at: DOMElement | undefined = node; at; at = at.parentNode) {
    x += at.yogaNode?.getComputedLeft() ?? 0
    y += at.yogaNode?.getComputedTop() ?? 0
  }
  return { x, y }
}

// The claude skin shows the terminal's own cursor, as Claude Code does, not a painted block: it takes the shape
// the person set (a bar, a block). The row is measured after Ink has laid it out; `cells` is how far into it the
// cursor stands. In full screen the pointer places the cursor, since it paints the frames itself.
function CursorAnchor({ active, cells, children }: { active: boolean; cells: number; children: ReactNode }) {
  const row = useRef<DOMElement>(null)
  const [at, setAt] = useState<{ x: number; y: number } | null>(null)
  const { setCursorPosition } = useCursor()
  const { pointer } = useContext(ViewContext)
  useLayoutEffect(() => {
    const node = row.current
    const next = active && node ? { ...origin(node), x: origin(node).x + cells } : null
    if (next?.x !== at?.x || next?.y !== at?.y) setAt(next)
  })
  useEffect(() => {
    pointer?.setCursor(at)
  }, [pointer, at])
  useEffect(() => () => pointer?.setCursor(null), [pointer])
  setCursorPosition(pointer ? undefined : (at ?? undefined))
  return <Box ref={row}>{children}</Box>
}

// The text wrapped to the box width; `maxRows` bounds how many rows show, scrolled to keep the cursor row in view.
export function Line({ editor, mask, active, maxRows = 1 }: { editor: Editor; mask: boolean; active: boolean; maxRows?: number }) {
  const { columns } = useWindowSize()
  const shown = mask ? { text: "•".repeat(editor.text.length), cursor: editor.cursor } : editor
  const rows = wrapRows(shown.text, lineCells(columns, currentSkin() === "claude"))
  const row = cursorRow(rows, shown.cursor)
  const visible = Math.max(1, maxRows)
  const first = Math.min(Math.max(0, row - Math.floor(visible / 2)), Math.max(0, rows.length - visible))
  return (
    <Box flexDirection="column" flexGrow={1}>
      {rows.slice(first, first + visible).map((span, i) => {
        const text = shown.text.slice(span.start, span.end)
        if (first + i !== row) return <Text key={first + i}>{text || " "}</Text>
        const column = shown.cursor - span.start
        if (currentSkin() === "claude") {
          return (
            <CursorAnchor key={first + i} active={active} cells={stringWidth(text.slice(0, column))}>
              <Text>{text || " "}</Text>
            </CursorAnchor>
          )
        }
        return (
          <Text key={first + i}>
            {text.slice(0, column)}
            {active ? <Text inverse>{text.slice(column, column + 1) || " "}</Text> : text.slice(column, column + 1)}
            {text.slice(column + 1)}
          </Text>
        )
      })}
    </Box>
  )
}

interface Model {
  editor: Editor
  recall: number
  pick: number
  // What was typed when history recall began; Down at the newest entry brings it back.
  draft: string
  // The box holds a command the person runs themselves; the text has no leading "!".
  shell: boolean
  // `?` on the empty box shows the shortcuts instead of the footer until the next key.
  help: boolean
}

export function InputBox({ mentions = [], active, history, placeholder, mask = false, starters = null, caption, accepts, onSubmit, workspace = "", russian = false, running = false, recallQueued, onEscapeEmpty, controlRef, onEmpty, above }: Props) {
  // Several keys can arrive in one stdin chunk and are handled before React
  // re-renders, so the source of truth is a ref, not the render's closure.
  const model = useRef<Model>({ editor: emptyEditor, recall: -1, pick: 0, draft: "", shell: false, help: false })
  const claudeSkin = currentSkin() === "claude"
  // The paths `@` offers, read once from the workspace.
  const [paths, setPaths] = useState<readonly string[]>([])
  useEffect(() => {
    if (!claudeSkin || !workspace) return
    void workspacePaths(workspace).then(setPaths)
  }, [claudeSkin, workspace])
  const pastes = useRef(emptyPasteStore())
  const images = useRef(new Map<number, ImageAttachment>())
  const imageError = useRef("")
  const nextImage = useRef(1)
  const [, redraw] = useReducer((n: number) => n + 1, 0)
  const update = (patch: Partial<Model>) => {
    Object.assign(model.current, patch)
    redraw()
  }

  const { rows, columns } = useWindowSize()
  const visible = visibleSuggestionCount(rows)
  const boxRows = visibleBoxRows(rows)

  const { editor, pick, shell, help } = model.current
  const empty = !editor.text && !shell && !help
  useEffect(() => onEmpty?.(empty), [onEmpty, empty])
  const at = !mask && !shell ? atFragment(editor.text, editor.cursor) : null
  const matches = (query: string) => {
    const items = mentions.filter((item) => item.toLowerCase().startsWith("@" + query.toLowerCase())).map((item) => item.slice(1))
    const local = matchPaths(paths, query.replace(/^file:/, "")).map((name) => "file:" + (/\s/.test(name) ? `"${name}"` : name))
    return [...new Set([...items, ...local])]
  }
  const pathOptions = at ? matches(at.fragment) : []
  const options = mask || shell || at ? [] : suggest(editor.text, undefined, claudeSkin)
  const chosen = Math.min(pick, Math.max(0, options.length - 1))
  const first = windowStart(options.length, chosen, claudeSkin ? MENU_ROWS : visible)
  const chosenPath = Math.min(pick, Math.max(0, pathOptions.length - 1))
  const firstPath = windowStart(pathOptions.length, chosenPath, MENU_ROWS)

  // Editing a recalled entry makes it the new text; the next Up starts from the newest entry again.
  const change = (edited: Editor) => {
    // Text that comes to start with "!" by any edit (the letter before it erased, a "!" typed at the start) is a
    // command for the core, so the box says so: as in Claude Code, the mode takes the "!".
    const absorbed = !mask && !model.current.shell && edited.text.startsWith(SHELL_MARK)
    const next = absorbed ? { text: edited.text.slice(SHELL_MARK.length), cursor: Math.max(0, edited.cursor - SHELL_MARK.length) } : edited
    update({ editor: next, pick: 0, recall: edited.text === model.current.editor.text ? model.current.recall : -1, ...(absorbed ? { shell: true } : {}) })
  }

  if (controlRef) controlRef.current = { text: editor.text, clear: () => update({ editor: emptyEditor, shell: false, recall: -1, pick: 0 }) }
  // A box that left the screen has no text for Ctrl+C to clear.
  useEffect(() => () => void (controlRef && (controlRef.current = null)), [controlRef])

  const attach = (getImage: () => ImageAttachment | null): boolean => {
    try {
      const item = getImage()
      if (!item) return false
      const retained = new Set([...model.current.editor.text.matchAll(/\[Image #(\d+)\]/g)].map(match => Number(match[1])))
      for (const id of images.current.keys()) if (!retained.has(id)) images.current.delete(id)
      if (images.current.size >= 8) throw new Error("Up to 8 images / Не больше 8 изображений")
      const id = nextImage.current++
      images.current.set(id, item)
      imageError.current = ""
      change(insert(model.current.editor, `[Image #${id}]`, true))
    } catch (error) { imageError.current = String(error); redraw() }
    return true
  }

  const submit = (typed: string) => {
    const text = joinShell({ shell: model.current.shell, text: typed })
    if (accepts && !accepts(text)) return update({ editor: { text: typed, cursor: typed.length } })
    update({ editor: emptyEditor, recall: -1, pick: 0, draft: "", shell: false, help: false })
    const expanded = expandPastes(pastes.current, text)
    pastes.current = emptyPasteStore()
    const payload = packImages(expanded, images.current)
    images.current.clear()
    nextImage.current = 1
    imageError.current = ""
    onSubmit(payload, text)
  }

  const enter = (text: string, selected: number) => {
    if (mask || model.current.shell) return submit(text)
    if (text.startsWith("/image ")) {
      const path = text.slice(7)
      change(emptyEditor)
      attach(() => { const result = pathImage(path); if (!result) throw new Error("Expected an image file / Укажите файл изображения"); return result })
      return
    }
    const action = resolveEnter(text, selected, undefined, claudeSkin)
    if (action.kind === "fill") return change({ text: action.text, cursor: action.text.length })
    submit(action.text)
  }

  usePaste(
    (text) => {
      const current = model.current.editor
      if (!mask && attach(() => pathImage(text))) return
      if (!mask && !model.current.shell && entersShell(current.text, text.slice(0, 1))) {
        update({ shell: true })
        return change(insert(current, text.slice(1), true))
      }
      if (mask || !isLargePaste(text)) return change(insert(current, text, !mask))
      // The same text pasted again replaces its label with the text.
      const repeated = findRepeatedLabel(pastes.current, current.text, text)
      if (!repeated) return change(insert(current, collapsePaste(pastes.current, text)))
      const rest = { text: current.text.slice(0, repeated.start) + current.text.slice(repeated.end), cursor: repeated.start }
      change(insert(rest, text, true))
    },
    { isActive: active },
  )

  useInput(
    (input, key) => {
      // Ink strips ESC from unrecognised sequences, including late replies to
      // its kitty keyboard query. These are terminal reports, not typed text.
      if (/^\[\?\d+u$/.test(input)) return
      if (!mask && key.ctrl && input === "v") { attach(clipboardImage); return }
      const { editor: current, recall, pick: picked } = model.current
      const fragment = !mask && !model.current.shell ? atFragment(current.text, current.cursor) : null
      const found = fragment ? matches(fragment.fragment) : []
      const shown = mask || model.current.shell || fragment ? [] : suggest(current.text, undefined, claudeSkin)
      if (claudeSkin && !mask) {
        // The shortcuts panel stays until the next key; "?" on the empty box opens it.
        if (model.current.help) model.current.help = false
        if (input === "?" && current.text === "" && !model.current.shell) return update({ help: true })
        if (key.tab && key.shift) return
        // Shift+↑/↓ change the effort (the app handles them), not the history.
        if (key.shift && (key.upArrow || key.downArrow)) return
        if (key.escape && !running) {
          if (model.current.shell) return update({ shell: false })
          if (current.text) return change(emptyEditor)
          return onEscapeEmpty?.()
        }
        if (key.ctrl && input === "c") return current.text || model.current.shell ? update({ editor: emptyEditor, shell: false, pick: 0, recall: -1 }) : undefined
      }
      if (!mask && !model.current.shell && entersShell(current.text, input)) return update({ shell: true, pick: 0 })
      if (model.current.shell && leavesShell(current.text, input, key)) return update({ shell: false })
      const selected = Math.min(picked, Math.max(0, shown.length - 1))
      if (fragment && found.length) {
        const index = Math.min(picked, found.length - 1)
        if (key.upArrow || key.downArrow) return update({ pick: (index + (key.upArrow ? -1 : 1) + found.length) % found.length })
        if (key.tab || key.return) {
          const path = found[index]!
          const text = `${current.text.slice(0, fragment.start)}@${path} ${current.text.slice(current.cursor)}`
          const cursor = fragment.start + 1 + path.length + 1
          return change({ text, cursor })
        }
      }
      // Shift+Enter needs a terminal that reports it (kitty keyboard protocol); Alt+Enter arrives as ESC CR everywhere.
      if (key.return && (key.shift || key.meta) && !mask) return change(insert(current, "\n", true))
      // An empty box with requests on offer: the arrows choose, Tab or Enter puts the choice in the
      // box (and a second Enter sends it, so it can be edited first).
      const offer = !mask && !model.current.shell && !current.text && starters && !claudeSkin ? starters.prompts : []
      if (offer.length) {
        if (key.upArrow || key.downArrow) return update({ pick: (Math.min(picked, offer.length - 1) + (key.upArrow ? -1 : 1) + offer.length) % offer.length })
        if (key.tab || key.return) {
          const text = offer[Math.min(picked, offer.length - 1)]!
          return change({ text, cursor: text.length })
        }
      }
      if (key.return) return enter(current.text, selected)
      // Keystrokes coalesced by a slow link arrive as "text\r" in one chunk.
      if (input.length > 1 && /[\r\n]$/.test(input)) return enter(insert(current, input.replace(/[\r\n]+$/, ""), true).text, selected)
      if (key.tab && !key.shift && shown[selected]) {
        const text = `/${shown[selected].name} `
        return change({ text, cursor: text.length })
      }
      if (key.upArrow || key.downArrow) {
        const up = key.upArrow
        // The command menu is for typing a command; a recalled one keeps walking the history.
        if (shown.length && recall < 0) return update({ pick: (selected + (up ? -1 : 1) + shown.length) % shown.length })
        // The message waiting behind a running turn comes back into the box to be edited.
        if (up && !current.text && recallQueued) {
          const queued = recallQueued()
          if (queued !== null) return change({ text: queued, cursor: queued.length })
        }
        const moved = moveRow(current, lineCells(columns, claudeSkin), up ? -1 : 1)
        if (moved) return update({ editor: moved })
        // On the first or last row the arrow goes to the text's start or end; only the next one recalls history.
        if (recall < 0 && current.text) {
          const edge = up ? 0 : current.text.length
          if (current.cursor !== edge) return update({ editor: { text: current.text, cursor: edge } })
          if (!up) return
        }
        const next = Math.min(history.length - 1, Math.max(-1, recall + (up ? 1 : -1)))
        if (next === recall) return
        const draft = recall < 0 ? joinShell({ shell: model.current.shell, text: current.text }) : model.current.draft
        const line = splitShell(next < 0 ? draft : (history[history.length - 1 - next] ?? ""))
        return update({ recall: next, draft, shell: line.shell, editor: { text: line.text, cursor: line.text.length } })
      }
      const label = key.backspace ? (/\[Image #\d+\]$/.exec(current.text.slice(0, current.cursor))?.[0].length || labelLengthBefore(current.text, current.cursor)) : 0
      if (label) {
        const start = current.cursor - label
        return change({ text: current.text.slice(0, start) + current.text.slice(current.cursor), cursor: start })
      }
      const next = applyKey(current, input, key)
      if (next) change(next)
    },
    { isActive: active },
  )

  const claude = claudeSkin
  const hint = claude && !starters ? placeholder : claude && starters ? `Try "${starters.prompts[0] ?? ""}"` : placeholder
  const line = editor.text || shell || !hint ? (
    <Line editor={editor} mask={mask} active={active} maxRows={boxRows} />
  ) : claude ? (
    <CursorAnchor active={active} cells={0}>
      <Text wrap="truncate-end" dimColor>{hint}</Text>
    </CursorAnchor>
  ) : (
    <Text wrap="truncate-end">
      {active ? <Text inverse> </Text> : null}
      <Text color={color.faint}>{hint}</Text>
    </Text>
  )

  const shellHint = shell ? <Text color={color.shell}>  ! for shell mode</Text> : null

  const pasteHint = imageError.current ? <Text color={color.faint}>{imageError.current}</Text> : !mask && active && /\[Pasted text #\d+ /.test(editor.text) ? (
    <Text color={color.faint}>  paste again to expand</Text>
  ) : null

  const suggestions = (
    <>
      {options.slice(first, first + visible).map((command, i) => {
        const picked = first + i === chosen
        return (
          <Text key={command.name} color={picked ? color.accent : command.route === "classic" ? color.faint : color.dim} wrap="truncate-end">
            {"  "}
            {picked ? "▸" : " "} /{command.name.padEnd(NAME_WIDTH)}
            <Text color={color.faint}> {command.hint}</Text>
          </Text>
        )
      })}
      {options.length > visible ? (
        <Text color={color.faint} wrap="truncate-end">  {chosen + 1}/{options.length} · ↑↓ select · tab complete</Text>
      ) : null}
    </>
  )

  const offered = !mask && !editor.text && starters ? starters.prompts.slice(0, visible) : []
  const startersPick = Math.min(pick, Math.max(0, offered.length - 1))
  const starterRows =
    offered.length > 0 && starters ? (
      <>
        {visible > offered.length ? (
          <Text color={color.faint} wrap="truncate-end">  {starters.title}</Text>
        ) : null}
        {offered.map((prompt, i) => (
          <Text key={prompt} color={i === startersPick ? (claude ? color.select : color.accent) : color.dim} wrap="truncate-end">
            {"  "}{i === startersPick ? "▸" : " "} {prompt}
          </Text>
        ))}
        {visible > offered.length ? (
          <Text color={color.faint} wrap="truncate-end">  {starters.hint}</Text>
        ) : null}
      </>
    ) : null

  // Claude Code lists the commands (or the paths of `@`) above the input, which stays where it is.
  if (claude) {
    return (
      <Box flexDirection="column">
        {above}
        {pathOptions.length ? <PathMenu paths={pathOptions} picked={chosenPath} first={firstPath} /> : options.length ? <SlashMenu commands={options} picked={chosen} first={first} fragment={editor.text.slice(1)} columns={columns} /> : null}
        <Box borderStyle="single" borderColor={shell ? cc.shell : cc.rule} borderLeft={false} borderRight={false}>
          {shell ? <Text color={cc.shell}>! </Text> : <Text color={running ? cc.dim : undefined}>❯ </Text>}
          {line}
        </Box>
        {pasteHint}
        {help ? <ShortcutsPanel russian={russian} /> : shell ? <ShellFooter russian={russian} /> : caption}
      </Box>
    )
  }

  return (
    <Box flexDirection="column">
      <Box borderStyle="round" borderColor={shell ? color.shell : active ? color.accent : color.faint} paddingX={1}>
        <Text color={shell ? color.shell : active ? color.accent : color.faint}>{shell ? "! " : "❯ "}</Text>
        {line}
      </Box>
      {shellHint}
      {pasteHint}
      {caption}
      {pathOptions.length ? <PathMenu paths={pathOptions} picked={chosenPath} first={firstPath} /> : suggestions}
      {starterRows}
    </Box>
  )
}

interface NoticeBarProps {
  // The core's `closed_notice`; the bar has no words of its own.
  notice: string
  active: boolean
  caption?: ReactNode
  onEnter: () => void
}

// What stands in for the input when the person cannot write: a session end_session closed, a core
// on a server that another frontend is driving, a server link that is down. The notice sits in
// the input's frame, one row tall like it. A calm stop, not an error: muted text, no alarm
// colour. Enter is the only key it takes (the closed session opens a new one, an observer takes
// over), and it has no editor, so nothing typed or pasted can reach the session.
export function NoticeBar({ notice, active, caption, onEnter }: NoticeBarProps) {
  useInput(
    (_input, key) => {
      if (key.return) onEnter()
    },
    { isActive: active },
  )
  const text = <Text color={color.dim} wrap="truncate-end">{notice}</Text>
  if (currentSkin() === "claude") {
    return (
      <Box flexDirection="column">
        <Box borderStyle="single" borderColor={cc.rule} borderLeft={false} borderRight={false}>
          {text}
        </Box>
        {caption}
      </Box>
    )
  }
  return (
    <Box flexDirection="column">
      <Box borderStyle="round" borderColor={color.faint} paddingX={1}>
        {text}
      </Box>
      {caption}
    </Box>
  )
}
