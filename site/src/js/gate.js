/**
 * gate.js — Fig. 1, the approval. The reader answers it, and a stamp lands with
 * the answer and the real time it was given. Nothing runs: this is the dialog,
 * not the agent. The third case is never a question, so it stamps itself.
 */

const REFUSAL_DELAY_MS = 700;

function clock() {
  return new Date().toLocaleTimeString(document.documentElement.lang, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
}

export function mountGate(figure, { reducedMotion }) {
  const cases = [...figure.querySelectorAll("[data-case]")];
  const answers = figure.querySelector("[data-answers]");
  const buttons = [...answers.querySelectorAll("[data-answer]")];
  const stamp = figure.querySelector("[data-stamp]");
  const caption = figure.querySelector("[data-caption]");
  const outcome = figure.querySelector("[data-outcome]");
  const step = figure.querySelector("[data-step]");
  const next = figure.querySelector("[data-next]");
  const count = figure.querySelector("[data-count]");
  const stamps = JSON.parse(figure.dataset.stamps);
  const outcomes = JSON.parse(figure.dataset.outcomes);
  const at = figure.dataset.at;
  const nextLabel = next.textContent;
  let current = 0;
  let timer = 0;

  const press = (key) => {
    stamp.querySelector("[data-stamp-word]").textContent = stamps[key];
    stamp.querySelector("[data-stamp-time]").textContent = at.replace("{time}", clock());
    stamp.hidden = false;
    stamp.classList.remove("pressed");
    if (!reducedMotion()) {
      void stamp.offsetWidth; // restart the animation for a second answer
      stamp.classList.add("pressed");
    }
    outcome.textContent = outcomes[key];
  };

  const show = (index) => {
    clearTimeout(timer);
    current = index;
    const shown = cases[index];
    for (const item of cases) item.hidden = item !== shown;
    const allowed = shown.dataset.caseAnswers.split(" ").filter(Boolean);
    for (const button of buttons) {
      button.hidden = !allowed.includes(button.dataset.answer);
      button.disabled = false;
      button.setAttribute("aria-pressed", "false");
    }
    answers.hidden = allowed.length === 0;
    stamp.hidden = true;
    outcome.textContent = "";
    caption.textContent = shown.dataset.caseCaption;
    count.textContent = `${index + 1} / ${cases.length}`;
    const last = index === cases.length - 1;
    next.textContent = last ? `${next.dataset.again} ↺` : nextLabel;
    if (!allowed.length) timer = setTimeout(() => press("rule"), reducedMotion() ? 0 : REFUSAL_DELAY_MS);
  };

  for (const button of buttons) {
    button.addEventListener("click", () => {
      for (const other of buttons) {
        other.disabled = other !== button;
        other.setAttribute("aria-pressed", String(other === button));
      }
      press(button.dataset.answer);
    });
  }
  next.addEventListener("click", () => show((current + 1) % cases.length));

  step.hidden = false;
  show(0);
}
