// Which of Kvist's questions are still questions: the deadline, a session that stopped, its own question.
import assert from "node:assert/strict";
import test from "node:test";

import { nextEnd, stillOpen, takesWords } from "../js/questions.js";

const approval = { request_id: "a", kind: "confirm", timeout_seconds: 120, since: 1_000_000 };
const question = { request_id: "q", kind: "choice", purpose: "question", since: 1_000_000 };

test("an approval leaves the screen when its two minutes are over; Kvist's own question waits", () => {
  const within = 1_000_000 + 119_000;
  const after = 1_000_000 + 130_000;
  assert.deepEqual(stillOpen([approval, question], "waiting_for_user", within), [approval, question]);
  assert.deepEqual(stillOpen([approval, question], "waiting_for_user", after), [question]);
  assert.ok(nextEnd([question, approval], within) > 0);
  assert.equal(nextEnd([question], within), null);
});

test("a session that stopped asks nothing, whatever its history says", () => {
  for (const status of ["done", "failed", "cancelled", "paused"]) assert.deepEqual(stillOpen([question], status), [], status);
});

test("only Kvist's own question takes the person's words", () => {
  assert.equal(takesWords(question), true);
  assert.equal(takesWords(approval), false);
  assert.equal(takesWords(undefined), false);
});
