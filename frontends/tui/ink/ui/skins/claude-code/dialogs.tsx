// The questions of the core as Claude Code asks them: a permission dialog that hangs from a rule in the accent
// colour, and pickers under a "▔" line. They take the place of the input box and the footer.
import { Box, Text, useInput, usePaste } from "ink"
import { useEffect, useReducer, useRef, type ReactNode } from "react"
import stringWidth from "string-width"

import { approvalOptions, initialApproval, stepApproval, subjectOf, type ApprovalOption } from "../../../approval.js"
import { DIALOG_ROWS, choiceWindow, countdown, filterOptions, initialChoice, pasteChoice, pasteLine, stepChoice, stepConfirm, stepLine } from "../../../dialog.js"
import { parseUnifiedDiff } from "../../../diff.js"
import { emptyEditor } from "../../../editor.js"
import type { InputRequest } from "../../../protocol.js"
import { Line } from "../../input.js"
import { useDialogState } from "../../prompts.js"
import { useWindowSize } from "../../window-size.js"
import { DiffRows } from "./diff.js"
import { markdownRows, RowText } from "./markdown.js"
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

const BODY_LINES = 14
const COMMAND_LINES = 12
// Rows the rest of the screen keeps while a picker is open.
const CHROME_ROWS = 10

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

function Body({ text }: { text: string }) {
  const { columns } = useWindowSize()
  if (!text.trim()) return null
  const rows = markdownRows(text, Math.max(10, columns - 4))
  const shown = rows.slice(0, BODY_LINES)
  return (
    <Box flexDirection="column" marginTop={1}>
      {shown.map((row, index) => (
        <Box key={index} paddingLeft={2}>
          <RowText row={row.map((span) => ({ ...span, color: span.color ?? cc.dim }))} />
        </Box>
      ))}
      {rows.length > shown.length ? <Box paddingLeft={2}><Text color={cc.dim}>… +{rows.length - shown.length}</Text></Box> : null}
    </Box>
  )
}

// A question that needs a yes: a command to run or a file to overwrite.
function Approval({ request, onAnswer, onMode, description, russian }: PromptProps) {
  const { columns } = useWindowSize()
  const subject = subjectOf(request)
  const base = approvalOptions(request)
  const edit = subject?.kind === "overwrite"
  const choices: Choice[] = base.map((option) => ({ label: option.label, decision: option.decision }))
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

  const title = subject?.kind === "command" ? (russian ? "Команда shell" : "Bash command") : edit ? (russian ? "Правка файла" : "Edit file") : request.title || (russian ? "Нужно подтверждение" : "Approval required")
  const command = subject?.kind === "command" ? subject.command.split("\n") : []
  const note = subject?.kind === "command" ? (description || request.body || subject.reason) : edit ? (subject.path) : description || request.body
  const rows = edit ? parseUnifiedDiff(subject.diff) : []
  const question = edit
    ? <>{russian ? "Внести эту правку в " : "Do you want to make this edit to "}<Text bold>{subject.path}</Text>?</>
    : russian ? "Выполнить?" : "Do you want to proceed?"
  return (
    <WidthContext.Provider value={columns}>
      <Box flexDirection="column">
        <Rule glyph="─" tone={cc.accent} />
        <Text bold color={cc.accent}> {title}</Text>
        {note ? <Text color={cc.dim}> {note}</Text> : null}
        {command.length || rows.length ? (
          <>
            <Text> </Text>
            <Rule glyph="╌" tone={cc.dash} />
            {command.slice(0, COMMAND_LINES).map((line, index) => <Text key={index} wrap="truncate-end"> {line || " "}</Text>)}
            {command.length > COMMAND_LINES ? <Text color={cc.dim}> … +{command.length - COMMAND_LINES} {russian ? "строк" : "lines"}</Text> : null}
            {rows.length ? <DiffRows rows={rows} path={subject?.kind === "overwrite" ? subject.path : ""} width={columns} /> : null}
            <Rule glyph="╌" tone={cc.dash} />
          </>
        ) : request.body.trim() ? <Body text={request.body} /> : null}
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

// A plain yes or no: only `y` allows.
function Confirm({ request, onAnswer, russian }: PromptProps) {
  const answered = useRef(false)
  useInput((input, key) => {
    const answer = stepConfirm(input, key)
    if (answer === null || answered.current) return
    answered.current = true
    onAnswer(answer)
  })
  return (
    <Frame title={request.title || (russian ? "Нужно подтверждение" : "Approval required")} body={request.body} help={request.help_text} footer={russian ? "y — разрешить один раз · n / enter / esc — отказать" : "y to allow once · n / enter / esc to deny"} seconds={request.timeout_seconds} russian={russian} />
  )
}

function Frame({ title, body, help, footer, seconds, russian, children }: { title: string; body: string; help: string; footer: string; seconds?: number | null; russian: boolean; children?: ReactNode }) {
  return (
    <Box flexDirection="column">
      <Rule glyph="▔" />
      <Box paddingLeft={2}><Text bold>{title}</Text></Box>
      {help ? <Box paddingLeft={2}><Text color={cc.dim}>{help}</Text></Box> : null}
      <Body text={body} />
      {children}
      <Text> </Text>
      <Text>  <Hint seconds={seconds} russian={russian}>{footer}</Hint></Text>
    </Box>
  )
}

function Picker({ request, onAnswer, russian }: PromptProps) {
  const options = request.options ?? []
  const { rows } = useWindowSize()
  const size = Math.max(3, Math.min(DIALOG_ROWS, (rows || 24) - CHROME_ROWS - Math.min(BODY_LINES, request.body.split("\n").length)))
  const dialog = useDialogState(() => initialChoice(options, request.current_value))
  const model = dialog.get()
  const apply = (next: ReturnType<typeof stepChoice>) => {
    dialog.set(next.model)
    if (next.done) dialog.settle(next.done.value, onAnswer)
  }
  useInput((input, key) => apply(stepChoice(dialog.get(), options, size, input, key)))
  usePaste((text) => dialog.set(pasteChoice(dialog.get(), text)))

  const shown = filterOptions(options, model.query.text)
  const selected = Math.min(model.selected, Math.max(0, shown.length - 1))
  const { start, end } = choiceWindow(shown.length, selected, size)
  const labelWidth = Math.min(34, Math.max(0, ...options.map((option) => stringWidth(option.label))))
  const searching = options.length > 7 || model.query.text !== ""
  return (
    <Frame title={request.title} body={request.body} help={request.help_text} footer={russian ? "↑/↓ — выбор · Enter — подтвердить · Esc — отмена" : "↑/↓ to navigate · Enter to select · Esc to cancel"} seconds={request.timeout_seconds} russian={russian}>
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
    <Frame title={request.title} body={request.body} help={request.help_text} footer={russian ? "Enter — подтвердить · Esc — отмена" : "Enter to confirm · Esc to cancel"} seconds={request.timeout_seconds} russian={russian}>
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

