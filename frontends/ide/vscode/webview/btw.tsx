import { useEffect, useState } from "preact/hooks"

import { isRussian, type Btw } from "../../../tui/ink/state"
import { Markdown } from "./markdown"
import { copy } from "./transcript"

// A `/btw` question and its answer, docked above the composer. It is not part of the conversation.
export function BtwCard({ btw, close }: { btw: Btw; close: () => void }) {
  const russian = isRussian(btw.question)
  const [copied, setCopied] = useState(false)
  useEffect(() => setCopied(false), [btw.id])

  return (
    <section class="btw" aria-label="/btw">
      <div class="btw-question"><span>/btw</span><span class="hint" title={btw.question}>{btw.question}</span></div>
      <div class="btw-answer" aria-live="polite">
        {btw.state === "failed" ? <div class="note error">{btw.text}</div>
          : btw.text ? <Markdown text={btw.text} />
          : btw.state === "answering" ? <span class="shimmer">{russian ? "Думаю…" : "Thinking…"}</span> : null}
        {btw.state === "stopped" ? <div class="help">{russian ? "Остановлено" : "Stopped"}</div> : null}
      </div>
      <div class="btw-actions">
        {btw.state === "done" ? <button class="btn" onClick={() => void copy(btw.text).then(setCopied)}>{copied ? (russian ? "Скопировано" : "Copied") : russian ? "Скопировать" : "Copy"}</button> : null}
        <button class="btn" title="Esc" onClick={close}>{russian ? "Закрыть" : "Close"}</button>
      </div>
    </section>
  )
}
