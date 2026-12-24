// Plays the landing page's demonstration (src/demo.mjs). The page arrives with the first work finished; a pressed tab replays
// its run: the task is typed, the steps come with the run's own clock sped up, then the result. Nothing here is needed to
// read the page. Untouched, it goes through the tabs once by itself and stops.
const TYPE_MS = 1100;
const WORK_MS = 4200;
const HOLD_MS = 6500;
const SLIDE_MS = 1900;

const demo = document.querySelector("[data-demo]");
const still = matchMedia("(prefers-reduced-motion: reduce)");
const clock = (seconds) => `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;

function start() {
  const tabs = [...demo.querySelectorAll("[role=tab]")];
  const runs = tabs.map((tab) => document.getElementById(tab.getAttribute("aria-controls")));
  let playing = 0; // a new play makes the one before it stop at its next frame
  let slides = 0;
  let touched = false;
  let auto = 0;

  function showSlide(run, index) {
    run.querySelectorAll(".demo-slide").forEach((slide, i) => slide.classList.toggle("on", i === index));
    run.querySelectorAll("[data-slide]").forEach((thumb, i) => thumb.classList.toggle("on", i === index));
  }

  function turnSlides(run) {
    clearInterval(slides);
    const count = run.querySelectorAll(".demo-slide").length;
    if (count < 2 || still.matches) return;
    let index = 0;
    slides = setInterval(() => {
      if (document.hidden) return;
      index += 1;
      showSlide(run, index % count);
      if (index === count) clearInterval(slides);
    }, SLIDE_MS);
  }

  function select(index) {
    tabs.forEach((tab, i) => {
      tab.setAttribute("aria-selected", String(i === index));
      tab.tabIndex = i === index ? 0 : -1;
    });
    runs.forEach((run, i) => (run.hidden = i !== index));
    showSlide(runs[index], 0);
  }

  function play(index) {
    playing += 1;
    const mine = playing;
    const run = runs[index];
    clearInterval(slides);
    select(index);
    if (still.matches) return;
    const task = run.querySelector(".demo-task");
    const words = task.dataset.words ??= task.textContent;
    const steps = [...run.querySelectorAll("li")];
    const time = run.querySelector(".demo-clock b");
    const total = Number(run.dataset.seconds);
    run.classList.remove("seen");
    run.classList.add("working");
    const began = performance.now();
    const frame = (now) => {
      if (mine !== playing) return finish(run, task, words, steps, time, total);
      const typed = Math.min(1, (now - began) / TYPE_MS);
      task.textContent = words.slice(0, Math.ceil(words.length * typed));
      const worked = Math.min(1, Math.max(0, (now - began - TYPE_MS) / WORK_MS));
      const second = worked * total;
      time.textContent = clock(second);
      run.classList.toggle("seen", second >= Number(run.dataset.seen));
      steps.forEach((step, i) => {
        step.classList.toggle("later", typed < 1 || Number(step.dataset.at) > second);
        step.classList.toggle("now", worked < 1 && Number(step.dataset.at) <= second && !(Number(steps[i + 1]?.dataset.at) <= second));
      });
      if (worked < 1) return requestAnimationFrame(frame);
      finish(run, task, words, steps, time, total);
      turnSlides(run);
      return next(index);
    };
    requestAnimationFrame(frame);
  }

  function finish(run, task, words, steps, time, total) {
    run.classList.remove("working", "seen");
    task.textContent = words;
    time.textContent = clock(total);
    steps.forEach((step) => step.classList.remove("later", "now"));
  }

  function next(index) {
    clearTimeout(auto);
    if (!touched && index + 1 < runs.length) auto = setTimeout(() => !touched && play(index + 1), HOLD_MS);
  }

  const take = () => {
    touched = true;
    clearTimeout(auto);
  };
  demo.addEventListener("pointerdown", take);
  tabs.forEach((tab, index) => {
    tab.addEventListener("click", () => {
      take();
      play(index);
    });
    tab.addEventListener("keydown", (event) => {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
      if (!step) return;
      take();
      const to = (index + step + tabs.length) % tabs.length;
      play(to);
      tabs[to].focus();
    });
  });
  demo.addEventListener("click", (event) => {
    const thumb = event.target.closest("[data-slide]");
    if (!thumb) return;
    clearInterval(slides);
    showSlide(thumb.closest(".demo-run"), Number(thumb.dataset.slide));
  });
  turnSlides(runs[0]);
  if (!still.matches) next(0);
}

if (demo) start();
