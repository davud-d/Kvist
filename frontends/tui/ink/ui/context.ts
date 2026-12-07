import { createContext } from "react"

import type { Pointer } from "../pointer.js"
import type { State } from "../state.js"

// What an item cannot read from its own data: the banner shows the workspace
// and the model that answered `hello`.
export interface ViewContextValue {
  workspace: string
  info: State["info"]
  effort: string
  // Steps of the calls the person turned down, for the card that says "Denied".
  denied?: ReadonlySet<number>
  // The request on screen is Russian: words of cards that carry no language of their own. Absent means English.
  russian?: boolean
  // `claude-full`: the painter that owns the screen, which also places the terminal's cursor.
  pointer?: Pointer | null
}

export const ViewContext = createContext<ViewContextValue>({ workspace: "", info: { provider: "", model: "", role: "", session: "" }, effort: "" })
