"use strict"

// A project folder's `.kvist` that Kvist did not make on this computer (it came with a cloned project, or predates
// the check) is asked about before anything reads it (docs/UI_API.md, `--state-op`). The runs here use `--frontend
// stdio`, which cannot ask, so this asks in the app's own dialog and carries the answer out with `--state-op`.
// Closing the dialog is not an answer: nothing runs, the folder stays as it was, and the next try asks again.

class StateNotDecided extends Error {
  constructor() {
    super(
      "Kvist has not read this folder's history yet: it did not come from Kvist on this computer. Answer the question first. / "
      + "Kvist ещё не читала историю этой папки: она пришла не из Kvist на этом компьютере. Сначала ответьте на вопрос.",
    )
    this.name = "StateNotDecided"
  }
}

// `status(folder)` -> "owned" | "absent" | "foreign"; `ask(folder)` -> "trust" | "set-aside" | null (dismissed);
// `settle(folder, answer)` carries the answer out.
function createStateGate({ status, ask, settle }) {
  const decided = new Set()
  const asking = new Map()

  async function decide(folder) {
    if ((await status(folder)) !== "foreign") {
      decided.add(folder)
      return
    }
    const answer = await ask(folder)
    if (answer !== "trust" && answer !== "set-aside") throw new StateNotDecided()
    await settle(folder, answer)
    decided.add(folder)
  }

  // Concurrent callers (the sidebar and a goal at once) share one question.
  function ensure(folder) {
    if (decided.has(folder)) return Promise.resolve()
    if (!asking.has(folder)) {
      asking.set(folder, decide(folder).finally(() => asking.delete(folder)))
    }
    return asking.get(folder)
  }

  return { ensure }
}

module.exports = { createStateGate, StateNotDecided }
