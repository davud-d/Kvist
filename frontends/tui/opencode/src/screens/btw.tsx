// `/btw`: a question asked beside the work and its answer. It stands in the prompt's place, in the prompt's
// frame like an approval, and is never part of the transcript. OpenCode has no such panel; the look is its own
// raised block with a bar.

import { type BoxRenderable, type ScrollBoxRenderable } from "@opentui/core"
import { useKeyboard, useTerminalDimensions } from "@opentui/solid"
import { createEffect, createSignal, on, Show } from "solid-js"

import { isRussian, type Btw } from "../../../ink/state"
import { Spinner } from "../oc/tui/component/spinner"
import { useTheme, useThemes } from "../oc/tui/context/theme"
import { SplitBorder } from "../oc/tui/ui/border"

export function BtwPanel(props: { btw: Btw; active: boolean; onClose: () => void; copy: (text: string) => Promise<void>; onFailure: (message: string) => void }) {
  const theme = useTheme()
  const syntax = useThemes().currentSyntax
  const dimensions = useTerminalDimensions()
  const [copied, setCopied] = createSignal(false)
  let scroll: ScrollBoxRenderable | undefined
  const russian = () => isRussian(props.btw.question)
  // A scrollbox takes all the height it may, so it is told how tall its content came out.
  const [needed, setNeeded] = createSignal(1)
  // About half the window at most: a long answer scrolls inside.
  const room = () => Math.max(1, Math.floor(dimensions().height / 2) - 4)
  createEffect(on(() => props.btw.id, () => setCopied(false)))

  useKeyboard((event) => {
    if (!props.active) return
    if (event.name === "escape") {
      event.preventDefault()
      return props.onClose()
    }
    // The same key on the Russian layout types a Cyrillic letter.
    if ((event.name === "c" || event.sequence === "с") && !event.ctrl && !event.meta && props.btw.state === "done") {
      event.preventDefault()
      void props.copy(props.btw.text).then(
        () => setCopied(true),
        (error: Error) => props.onFailure(error.message),
      )
      return
    }
    const page = Math.max(1, room() - 1)
    const step = ({ up: -1, down: 1, pageup: -page, pagedown: page } as Record<string, number>)[event.name]
    if (step === undefined) return
    event.preventDefault()
    scroll?.scrollBy(step)
  })

  const keys = () => {
    const copy = copied() ? (russian() ? "скопировано" : "copied") : props.btw.state === "done" ? (russian() ? "c — скопировать" : "c to copy") : ""
    const move = needed() > room() ? (russian() ? "↑↓ — прокрутка" : "↑↓ to scroll") : ""
    return [copy, move, russian() ? "esc — закрыть" : "esc to close"].filter(Boolean).join(" · ")
  }

  return (
    <box
      border={["left"]}
      borderColor={theme.border.base}
      customBorderChars={SplitBorder.customBorderChars}
      backgroundColor={theme.decrease(theme.background.raised.base)}
      paddingLeft={2}
      paddingRight={2}
      paddingTop={1}
      paddingBottom={1}
      gap={1}
      flexShrink={0}
      flexDirection="column"
    >
      <text wrapMode="none" truncate flexShrink={0}>
        <span style={{ fg: theme.text.base }}>/btw </span>
        <span style={{ fg: theme.text.muted }}>{props.btw.question.replace(/\s+/g, " ")}</span>
      </text>
      <scrollbox ref={(element: ScrollBoxRenderable) => (scroll = element)} height={Math.min(needed(), room())} flexShrink={0} scrollbarOptions={{ visible: false }}>
        <box flexShrink={0} onSizeChange={function (this: BoxRenderable) { setNeeded(Math.max(1, this.height)) }}>
          <Show when={props.btw.state === "failed"}>
            <text fg={theme.text.feedback.error.base} wrapMode="word">{props.btw.text}</text>
          </Show>
          <Show when={props.btw.state !== "failed" && props.btw.text}>
            <markdown
              syntaxStyle={syntax()}
              content={props.btw.text.trim()}
              streaming={props.btw.state === "answering"}
              internalBlockMode="top-level"
              tableOptions={{ style: "grid", cellPaddingX: 1 }}
              conceal={true}
              fg={theme.markdown.text}
            />
          </Show>
          <Show when={props.btw.state === "answering" && !props.btw.text}>
            <Spinner>{russian() ? "думаю…" : "thinking…"}</Spinner>
          </Show>
          <Show when={props.btw.state === "stopped"}>
            <text fg={theme.text.muted}>{russian() ? "остановлено" : "stopped"}</text>
          </Show>
        </box>
      </scrollbox>
      <text fg={theme.text.muted} wrapMode="none" truncate flexShrink={0}>{keys()}</text>
    </box>
  )
}
