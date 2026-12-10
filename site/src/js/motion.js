/**
 * motion.js — the start page's moving parts: the hero's screen, the film that
 * follows the scroll, the installer tour, and things rising into place.
 *
 * Everything starts after the page has loaded and only while it is on screen;
 * under reduced motion nothing plays by itself and the camera cuts instead of
 * moving. A visitor on a metered connection (Save-Data) gets posters, not video.
 */

/* Metered or slow connections get the posters, not the video. */
const saveData = () => {
  const link = navigator.connection;
  return Boolean(link && (link.saveData || /(^|-)2g$|^3g$/.test(link.effectiveType || "")));
};

/* Posters are set after the page has loaded: the first paint is the words and
   the install command, and a poster must not be what the page waits for. */
function posters() {
  for (const video of document.querySelectorAll("video[data-poster]")) video.poster = video.dataset.poster;
}

function load(video) {
  if (!video.src && video.dataset.src) {
    video.src = video.dataset.src;
    video.preload = "auto";
  }
}

/** Calls back once the element comes near the screen. */
function whenNear(element, callback, margin = "300px") {
  const watcher = new IntersectionObserver((entries) => {
    if (!entries.some((entry) => entry.isIntersecting)) return;
    watcher.disconnect();
    callback();
  }, { rootMargin: margin });
  watcher.observe(element);
}

/* -- the hero's screen ---------------------------------------------------- */

function mountScreen(figure, reduced) {
  const clips = [...figure.querySelectorAll("[data-screen-clip]")];
  const tabs = [...figure.querySelectorAll("[data-screen-tab]")];
  const autoplay = !reduced() && !saveData();
  const show = (id) => {
    for (const clip of clips) {
      const chosen = clip.dataset.screenClip === id;
      clip.classList.toggle("on", chosen);
      if (chosen && autoplay) {
        load(clip);
        clip.currentTime = 0;
        clip.play().catch(() => {});
      } else if (!chosen) {
        clip.pause();
      }
    }
    for (const tab of tabs) tab.setAttribute("aria-pressed", String(tab.dataset.screenTab === id));
  };
  for (const tab of tabs) tab.addEventListener("click", () => show(tab.dataset.screenTab));
  if (autoplay) {
    const start = () => show(tabs[0].dataset.screenTab);
    if (document.readyState === "complete") setTimeout(start, 300);
    else addEventListener("load", () => setTimeout(start, 300), { once: true });
  }

  // A small tilt toward the pointer, only with a mouse, only without reduced motion.
  const tilt = figure.querySelector("[data-tilt]");
  if (!tilt || reduced() || !matchMedia("(hover: hover) and (pointer: fine)").matches) return;
  addEventListener("pointermove", (event) => {
    const x = event.clientX / innerWidth - 0.5;
    const y = event.clientY / innerHeight - 0.5;
    tilt.style.setProperty("--ry", `${(-4 + x * 6).toFixed(2)}deg`);
    tilt.style.setProperty("--rx", `${(2 - y * 4).toFixed(2)}deg`);
  }, { passive: true });
}

/* -- the film --------------------------------------------------------------- */

const LEAD_S = 1; // how much of the recording plays before a scene's moment

function mountFilm(section, reduced) {
  const video = section.querySelector("[data-film-video]");
  const steps = [...section.querySelectorAll("[data-scene]")];
  const caption = section.querySelector("[data-film-caption]");
  let current = -1;
  let timer = 0;

  const aim = (step) => {
    const z = Number(step.dataset.z);
    const x = Number(step.dataset.x);
    const y = Number(step.dataset.y);
    // Bring (x, y) to the centre, but never past the frame's edge.
    const room = (z - 1) / 2;
    const tx = Math.max(-room, Math.min(room, z * (0.5 - x)));
    const ty = Math.max(-room, Math.min(room, z * (0.5 - y)));
    video.style.setProperty("--z", String(z));
    video.style.setProperty("--tx", `${(tx * 100).toFixed(2)}%`);
    video.style.setProperty("--ty", `${(ty * 100).toFixed(2)}%`);
  };

  const play = (index) => {
    if (index === current) return;
    current = index;
    const step = steps[index];
    for (const other of steps) other.classList.toggle("on", other === step);
    caption.textContent = step.querySelector("h3").textContent;
    aim(step);
    clearTimeout(timer);
    const at = Number(step.dataset.t);
    // A short run-up, then the frame the scene talks about, held still: the
    // dialogs in the recording are on screen for a moment only.
    const go = () => {
      if (reduced() || saveData()) {
        video.currentTime = at;
        return;
      }
      video.currentTime = Math.max(0, at - LEAD_S);
      video.play().catch(() => {});
      timer = setTimeout(() => {
        video.pause();
        video.currentTime = at;
      }, LEAD_S * 1000);
    };
    if (video.readyState >= 1) go();
    else video.addEventListener("loadedmetadata", go, { once: true });
  };

  whenNear(section, () => load(video), "150px");
  const watcher = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (entry.isIntersecting) play(steps.indexOf(entry.target));
    }
  }, { rootMargin: "-45% 0px -45% 0px" });
  for (const step of steps) watcher.observe(step);
}

/* -- the installer tour ------------------------------------------------------ */

const SLIDE_MS = 4500;

function mountTour(section, reduced) {
  const slides = [...section.querySelectorAll("[data-slide]")];
  const nav = section.querySelector("[data-tour-nav]");
  const dots = [...nav.querySelectorAll("[data-tour-go]")];
  let index = 0;
  let timer = 0;
  let visible = false;

  const show = (next) => {
    index = (next + slides.length) % slides.length;
    for (const slide of slides) slide.classList.toggle("on", Number(slide.dataset.slide) === index);
    for (const dot of dots) dot.setAttribute("aria-current", String(Number(dot.dataset.tourGo) === index));
  };
  const schedule = () => {
    clearTimeout(timer);
    if (!visible || reduced()) return;
    timer = setTimeout(() => {
      show(index + 1);
      schedule();
    }, SLIDE_MS);
  };
  const step = (next) => {
    show(next);
    schedule();
  };
  nav.hidden = false;
  nav.querySelector("[data-tour-prev]").addEventListener("click", () => step(index - 1));
  nav.querySelector("[data-tour-next]").addEventListener("click", () => step(index + 1));
  for (const dot of dots) dot.addEventListener("click", () => step(Number(dot.dataset.tourGo)));
  show(0);

  new IntersectionObserver((entries) => {
    visible = entries.some((entry) => entry.isIntersecting);
    schedule();
  }, { threshold: 0.3 }).observe(section);
}

/* -- rising into place --------------------------------------------------------- */

function mountRise() {
  const groups = document.querySelectorAll(".rise");
  const watcher = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      entry.target.classList.add("seen");
      watcher.unobserve(entry.target);
    }
  }, { rootMargin: "0px 0px -10% 0px" });
  for (const group of groups) {
    [...group.children].forEach((child, i) => child.style.setProperty("--i", String(i)));
    watcher.observe(group);
  }
}

export function mountMotion({ reducedMotion }) {
  if (document.readyState === "complete") posters();
  else addEventListener("load", posters, { once: true });
  const screen = document.querySelector("[data-screen]");
  if (screen) mountScreen(screen, reducedMotion);
  const filmSection = document.querySelector("[data-film]");
  if (filmSection) mountFilm(filmSection, reducedMotion);
  const tourSection = document.querySelector("[data-tour]");
  if (tourSection) mountTour(tourSection, reducedMotion);
  mountRise();
}
