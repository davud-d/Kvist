// What stays on the terminal after the claude skin exits: as in Claude Code, only how to come back, dim.
// A session nothing happened in has nothing to come back to, and then nothing is printed.
const DIM = "\x1b[2m"
const RESET = "\x1b[0m"

// The exit code with which a frontend asks the launcher to start something again (a switch, `/restart`).
export const SWITCH_EXIT_CODE = 64

// A switch or restart carries on at once: a way back would be printed between two screens of the same run.
export function farewellFor(exitCode: number | string | null | undefined, session: string | null, russian = false): string {
  return Number(exitCode) === SWITCH_EXIT_CODE ? "" : farewellText(session, russian)
}

// `session` is the session to come back to, or null when there is none worth resuming.
export function farewellText(session: string | null, russian = false): string {
  if (!session) return ""
  const lead = russian ? "Продолжить эту сессию:" : "Resume this session with:"
  return `${DIM}${lead}${RESET}\n${DIM}kvist --resume ${session}${RESET}\n`
}
