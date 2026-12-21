// The questions of the core as Claude Code asks them: a permission dialog that hangs from a rule in the accent
// colour, and pickers under a "▔" line. They take the place of the input box and the footer.
import { Box, Text, useInput, usePaste } from "ink"
import { useEffect, useMemo, useReducer, useRef, type ReactNode } from "react"
import stringWidth from "string-width"

import { approvalOptions, initialApproval, stepApproval, subjectOf, type ApprovalOption } from "../../../approval.js"
import { DIALOG_ROWS, choiceWindow, countdown, filterOptions, initialChoice, pasteChoice, pasteLine, stepChoice, stepConfirm, stepLine } from "../../../dialog.js"
import { parseUnifiedDiff } from "../../../diff.js"
import { emptyEditor } from "../../../editor.js"
import type { InputRequest } from "../../../protocol.js"
import { Line } from "../../input.js"
import { useDialogState } from "../../prompts.js"
import { isLongLabel, roomFor, Scroll, textRows, visibleLine, wrapRows } from "../../scroll.js"
import { useWindowSize } from "../../window-size.js"
import { approvalDiffRows } from "./diff.js"
import { cc } from "./palette.js"
import { WidthContext } from "./items.js"

type Answer = boolean | string | null | { approved: boolean; remember: boolean }

export interface PromptProps {
  request: InputRequest
  onAnswer: (answer: Answer) => void
  // The person chose to switch the edit mode along with a "yes".
  onMode?: (mode: "accept_edits") => void
  // What the model said the command or edit is for (the step's description).
  description?: string
  russian: boolean
}

// Rows the rest of the screen keeps while a picker is open.
const CHROME_ROWS = 10
// Rows of the live part and the notice above a dialog.
const OUTSIDE_ROWS = 3

function Rule({ glyph, tone }: { glyph: string; tone?: string }) {
  const { columns } = useWindowSize()
  return <Text color={tone}>{glyph.repeat(columns)}</Text>
}

function Remaining({ seconds, russian }: { seconds: number; russian: boolean }) {
  const started = useRef(Date.now())
  const [, redraw] = useReducer((n: number) => n + 1, 0)
  useEffect(() => {
    const timer = setInterval(redraw, 1000)
    // Never the reason a process stays alive (tests render dialogs without unmounting them).
    timer.unref()
    return () => clearInterval(timer)
  }, [])
  const left = countdown(seconds, Date.now() - started.current, russian)
  return <Text color={left.urgent ? cc.err : cc.dim}> · {left.text}</Text>
}

function Hint({ children, seconds, russian }: { children: string; seconds?: number | null; russian: boolean }) {
  return (
    <Text color={cc.dim}>
      {children}
      {seconds ? <Remaining seconds={seconds} russian={russian} /> : null}
    </Text>
  )
}

interface Choice {
  label: ReactNode
  decision: ApprovalOption["decision"]
  // Answer yes, and move the edit mode along.
  mode?: "accept_edits"
}

// A question that needs a yes: a command to run or a file to overwrite.
function Approval({ request, onAnswer, onMode, description, russian }: PromptProps) {
  const { columns, rows: height } = useWindowSize()
  const subject = subjectOf(request)!
  const base = approvalOptions(request)
  const edit = subject.kind === "overwrite"
  // The text stands one cell in, and one stays spare.
  const width = columns - 2
  const answerWidth = columns - 8
  // A rule too long for its answer is listed with the command, where it can be scrolled.
  const longRule = base.some((option) => option.decision === "remember" && isLongLabel(option.label, answerWidth))
  const choices: Choice[] = base.map((option) => ({
    label: longRule && option.decision === "remember" ? (russian ? "Да, и больше не спрашивать для этой команды" : "Yes, and don't ask again for this command") : option.label,
    decision: option.decision,
  }))
  if (edit) choices.splice(1, 0, { label: <>{russian ? "Да, и переключиться на " : "Yes, and switch to "}<Text bold>{russian ? "правки без вопросов" : "accept edits"}</Text>{russian ? " на эту сессию " : " for this session "}<Text bold>(shift+tab)</Text></>, decision: "yes", mode: "accept_edits" })
  const options: ApprovalOption[] = choices.map((choice) => ({ decision: choice.decision, label: "" }))
  const dialog = useDialogState(() => initialApproval(Date.now()))
  const model = dialog.get()

  useInput((input, key) => {
    const step = stepApproval(model, options, input, key, Date.now())
    dialog.set(step.model)
    if (!step.decision) return
    const choice = choices[step.model.selected]
    if (step.decision === "no") return dialog.settle(false, onAnswer)
    if (choice?.mode) onMode?.(choice.mode)
    dialog.settle(step.decision === "remember" ? { approved: true, remember: true } : true, onAnswer)
  })

  const title = edit ? (russian ? "Правка файла" : "Edit file") : russian ? "Команда shell" : "Bash command"
  const purpose = !edit && description ? `${russian ? "Пояснение агента: " : "Agent's note: "}${visibleLine(description)}` : ""
  const rule = <Rule glyph="╌" tone={cc.dash} />
  const change = useMemo(
    () => (subject.kind === "overwrite" ? approvalDiffRows(parseUnifiedDiff(subject.diff), subject.path, columns) : textRows(subject.command, width, undefined, " ")),
    [request, columns],
  )
  const head = subject.kind === "overwrite" ? subject.path : subject.reason
  const lines = [
    ...(head ? textRows(head, width, cc.dim, " ") : []),
    ...(request.body.trim() ? textRows(request.body, width, cc.dim, " ") : []),
    ...(purpose ? textRows(purpose, width, cc.dim, " ") : []),
    <Text> </Text>,
    rule,
    ...change,
    rule,
    ...(longRule ? textRows(`${russian ? "Правило для сохранения: " : "Rule to save: "}${String(request.remember_pattern)}`, width, cc.dim, " ") : []),
  ]
  const question = subject.kind === "overwrite"
    ? <>{russian ? "Внести эту правку в " : "Do you want to make this edit to "}<Text bold>{subject.path}</Text>?</>
    : russian ? "Выполнить?" : "Do you want to proceed?"
  const answerRows = base.reduce((sum, option) => sum + (longRule && option.decision === "remember" ? 1 : wrapRows(option.label, answerWidth).length), edit ? 2 : 0)
  const questionRows = subject.kind === "overwrite" ? wrapRows(`Do you want to make this edit to ${subject.path}?`, width).length : 1
  // The rule, the title, the hint and the blank lines around the question and the answers.
  const room = roomFor(height, 6 + questionRows + answerRows + OUTSIDE_ROWS)
  return (
    <WidthContext.Provider value={columns}>
      <Box flexDirection="column">
        <Rule glyph="─" tone={cc.accent} />
        <Text bold color={cc.accent}> {title}</Text>
        <Scroll lines={lines} room={room} russian={russian} />
        <Text> </Text>
        <Text> {question}</Text>
        {choices.map((choice, i) => {
          const selected = model.selected === i
          return (
            <Box key={i}>
              <Text color={cc.accent}>{selected ? " ❯ " : "   "}</Text>
              <Text color={cc.dim}>{i + 1}. </Text>
              <Box flexShrink={1}>
                <Text color={selected ? cc.accent : undefined}>{choice.label}</Text>
              </Box>
            </Box>
          )
        })}
        <Text> </Text>
        <Text> <Hint seconds={request.timeout_seconds} russian={russian}>{russian ? "Esc — отмена" : "Esc to cancel"}</Hint></Text>
      </Box>
    </WidthContext.Provider>
  )
}

// The rows a picker's or field's body may take, and the body wrapped to the window.
function bodyOf(request: PromptProps["request"], columns: number, height: number, taken: number) {
  const lines = request.body.trim() ? textRows(request.body, columns - 4, cc.dim) : []
  const help = request.help_text ? wrapRows(request.help_text, columns - 2).length : 0
  return { lines, room: roomFor(height, taken + help + wrapRows(request.title, columns - 2).length) }
}

// A plain yes or no: only `y` allows.
function Confirm({ request, onAnswer, russian }: PromptProps) {
  const { columns, rows } = useWindowSize()
  // The rule, the blank lines and the hint.
  const body = bodyOf(request, columns, rows, 4 + OUTSIDE_ROWS)
  const answered = useRef(false)
  useInput((input, key) => {
    const answer = stepConfirm(input, key)
    if (answer === null || answered.current) return
    answered.current = true
    onAnswer(answer)
  })
  return (
    <Frame title={request.title || (russian ? "Нужно подтверждение" : "Approval required")} body={body} help={request.help_text} footer={russian ? "y — разрешить один раз · n / enter / esc — отказать" : "y to allow once · n / enter / esc to deny"} seconds={request.timeout_seconds} russian={russian} />
  )
}

function Frame({ title, body, help, footer, seconds, russian, children }: { title: string; body: { lines: ReactNode[]; room: number }; help: string; footer: string; seconds?: number | null; russian: boolean; children?: ReactNode }) {
  return (
    <Box flexDirection="column">
      <Rule glyph="▔" />
      <Box paddingLeft={2}><Text bold>{title}</Text></Box>
      {help ? <Box paddingLeft={2}><Text color={cc.dim}>{help}</Text></Box> : null}
      {body.lines.length ? (
        <Box marginTop={1} paddingLeft={2}>
          <Scroll lines={body.lines} room={body.room} russian={russian} />
        </Box>
      ) : null}
      {children}
      <Text> </Text>
      <Text>  <Hint seconds={seconds} russian={russian}>{footer}</Hint></Text>
    </Box>
  )
}

function Picker({ request, onAnswer, russian }: PromptProps) {
  const options = request.options ?? []
  const { columns, rows } = useWindowSize()
  // The list keeps at least three rows.
  const body = bodyOf(request, columns, rows, CHROME_ROWS + 3)
  const scrolls = body.lines.length > body.room
  const size = Math.max(3, Math.min(DIALOG_ROWS, rows - CHROME_ROWS - Math.min(body.room, body.lines.length)))
  const dialog = useDialogState(() => initialChoice(options, request.current_value))
  const model = dialog.get()
  const apply = (next: ReturnType<typeof stepChoice>) => {
    dialog.set(next.model)
    if (next.done) dialog.settle(next.done.value, onAnswer)
  }
  useInput((input, key) => {
    // PgUp/PgDn move the text above when it does not fit.
    if (scrolls && (key.pageUp || key.pageDown)) return
    apply(stepChoice(dialog.get(), options, size, input, key))
  })
  usePaste((text) => dialog.set(pasteChoice(dialog.get(), text)))

  const shown = filterOptions(options, model.query.text)
  const selected = Math.min(model.selected, Math.max(0, shown.length - 1))
  const { start, end } = choiceWindow(shown.length, selected, size)
  const labelWidth = Math.min(34, Math.max(0, ...options.map((option) => stringWidth(option.label))))
  const searching = options.length > 7 || model.query.text !== ""
  return (
    <Frame title={request.title} body={body} help={request.help_text} footer={russian ? "↑/↓ — выбор · Enter — подтвердить · Esc — отмена" : "↑/↓ to navigate · Enter to select · Esc to cancel"} seconds={request.timeout_seconds} russian={russian}>
      {searching ? (
        <Box marginTop={1} paddingLeft={2}>
          <Text color={cc.dim}>⌕ </Text>
          {model.query.text ? <Line editor={model.query} mask={false} active /> : <Text color={cc.dim}>{russian ? "начни печатать для поиска" : "type to search"}</Text>}
        </Box>
      ) : null}
      <Box flexDirection="column" marginTop={1}>
        {shown.length === 0 ? <Text color={cc.dim}>    {russian ? "Ничего не найдено" : "No matches"}</Text> : null}
        {shown.slice(start, end).map((option, i) => {
          const picked = start + i === selected
          const current = option.value === request.current_value
          const label = option.label.padEnd(Math.max(0, labelWidth - stringWidth(option.label) + option.label.length))
          return (
            <Text key={option.value} wrap="truncate-end">
              <Text color={cc.accent}>{picked ? "  ❯ " : "    "}</Text>
              <Text color={cc.dim}>{start + i + 1}.  </Text>
              <Text color={picked ? cc.accent : undefined}>{label}</Text>
              {current ? <Text color={cc.ok}> ✔</Text> : <Text> </Text>}
              {option.description ? <Text color={cc.dim}> {option.description}</Text> : null}
            </Text>
          )
        })}
        {shown.length > end ? <Text color={cc.dim}>    ▾ {shown.length - end}</Text> : null}
      </Box>
    </Frame>
  )
}

function Field({ request, onAnswer, secret, russian }: PromptProps & { secret: boolean }) {
  const { columns, rows } = useWindowSize()
  // The rule, the field, the blank lines and the hint.
  const body = bodyOf(request, columns, rows, 6 + OUTSIDE_ROWS)
  const fallback = secret ? "" : request.current_value
  const dialog = useDialogState(() => emptyEditor)
  useInput((input, key) => {
    const next = stepLine(dialog.get(), fallback, input, key)
    dialog.set(next.editor)
    if (next.done) dialog.settle(next.done.value, onAnswer)
  })
  usePaste((text) => dialog.set(pasteLine(dialog.get(), text)))
  const editor = dialog.get()
  return (
    <Frame title={request.title} body={body} help={request.help_text} footer={russian ? "Enter — подтвердить · Esc — отмена" : "Enter to confirm · Esc to cancel"} seconds={request.timeout_seconds} russian={russian}>
      <Box marginTop={1} paddingLeft={2}>
        <Text color={cc.accent}>❯ </Text>
        {editor.text || secret || !fallback ? <Line editor={editor} mask={secret} active /> : (
          <Text>
            <Text inverse>{fallback.slice(0, 1)}</Text>
            <Text dimColor>{fallback.slice(1)}</Text>
          </Text>
        )}
      </Box>
    </Frame>
  )
}

export function ClaudePrompt(props: PromptProps) {
  switch (props.request.kind) {
    case "confirm":
      return subjectOf(props.request) ? <Approval {...props} /> : <Confirm {...props} />
    case "choice":
      return <Picker {...props} />
    case "secret":
      return <Field {...props} secret />
    case "text":
      return <Field {...props} secret={false} />
  }
}

