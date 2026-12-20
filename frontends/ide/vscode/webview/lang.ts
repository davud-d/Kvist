import { createContext } from "preact"
import { useContext } from "preact/hooks"

// The language of the conversation on screen (the person's latest request); the words of a call come in both.
export const RussianContext = createContext(false)

export const useRussian = (): boolean => useContext(RussianContext)
