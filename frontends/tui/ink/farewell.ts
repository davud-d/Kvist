// What stays on the terminal after the claude skin exits: as in Claude Code, only how to come back, dim.
// A session nothing happened in has nothing to come back to, and then nothing is printed.
const DIM = "\x1b[2m"
const RESET = "\x1b[0m"

// `session` is the session to come back to, or null when there is none worth resuming.
export function farewellText(session: string | null, russian = false): string {
  if (!session) return ""
  const lead = russian ? "Продолжить эту сессию:" : "Resume this session with:"
  return `${DIM}${lead}${RESET}\n${DIM}kvist --resume ${session}${RESET}\n`
}
