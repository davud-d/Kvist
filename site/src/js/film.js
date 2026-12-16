/**
 * film.js — the hero's film: each recorded run plays inside a desktop window,
 * a Mac pointer clicks into the request, the camera follows it, the run is
 * shown sped up, and the file it made opens in a window of its own. The
 * typing is shown as it was recorded, at a person's pace; a caption under the
 * window says in words what is happening and keeps the run's real clock.
 *
 * The desktop (.desk) is drawn in its own 1600×1000 pixels. Every frame the
 * camera's position and zoom become one transform on it, so the pointer, the
 * windows and the recording move together. Scene timings are seconds into the
 * clip (from src/showcase.json), and the clip is the clock: the pointer clicks
 * when the recording starts typing, not when a timer guesses it does.
 */

const W = 1600;
const H = 1000;
/* The recording inside the terminal window, in desk pixels (see .win-term). */
const SCREEN = { x: 160, y: 64 + 36, w: 1280, h: 800 };
const OFFSTAGE = { x: 1720, y: 1120 };

class Cancelled extends Error {}

const ease = (t) => (t < 0.5 ? 4 * t * t * t : 1 - (-2 * t + 2) ** 3 / 2);
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

export function mountFilm(root, { reducedMotion, sound }) {
  const view = root.querySelector(".stage-view");
  const desk = root.querySelector("[data-desk]");
  const video = root.querySelector("[data-clip]");
  const termTitle = root.querySelector("[data-term] .win-title");
  const resWin = root.querySelector("[data-res]");
  const resBody = root.querySelector("[data-res-body]");
  const resTitle = resWin.querySelector(".win-title");
  const pointerEl = root.querySelector("[data-pointer]");
  const ripple = root.querySelector("[data-ripple]");
  const keycap = root.querySelector("[data-keycap]");
  const cap = root.querySelector("[data-cap]");
  const capSay = root.querySelector("[data-cap-say]");
  const capClock = root.querySelector("[data-cap-clock]");
  const capNote = root.querySelector("[data-cap-note]");
  const capBar = root.querySelector("[data-cap-bar]");
  const payoff = root.querySelector("[data-payoff]");
  const tabs = [...root.querySelectorAll("[data-tab]")];
  const words = [...document.querySelectorAll("[data-word]")];
  const scenes = JSON.parse(root.querySelector("[data-film-data]").textContent);
  const say = root.dataset;

  root.classList.add("film-live");

  /* -- camera and pointer, advanced once per animation frame -------------- */

  const cam = { x: W / 2, y: H / 2, z: 1, tx: W / 2, ty: H / 2, tz: 1, rate: 3 };
  const ptr = { x: OFFSTAGE.x, y: OFFSTAGE.y, tween: null, follow: false };
  let base = 1;
  let viewW = 0;
  let viewH = 0;

  const measure = () => {
    viewW = view.clientWidth;
    viewH = view.clientHeight;
    base = Math.max(viewW / W, viewH / H);
  };
  measure();
  new ResizeObserver(measure).observe(view);

  /** A tall view (a phone) shows a narrow slice of the desk; the same zoom would
      cut the request off mid-line, so it zooms less, never below the whole desk. */
  function aim(x, y, z, rate = 3) {
    const fit = Math.min(1, viewW / viewH / (W / H));
    cam.tx = x;
    cam.ty = y;
    cam.tz = Math.max(1, z * fit);
    cam.rate = rate;
  }

  let lastDesk = "";
  let lastPtr = "";
  function render(dt) {
    if (ptr.tween) {
      const tw = ptr.tween;
      tw.t = Math.min(1, tw.t + dt / tw.ms);
      const k = ease(tw.t);
      const inv = 1 - k;
      // A quadratic arc through a control point pushed off the straight line.
      ptr.x = inv * inv * tw.x0 + 2 * inv * k * tw.cx + k * k * tw.x1;
      ptr.y = inv * inv * tw.y0 + 2 * inv * k * tw.cy + k * k * tw.y1;
      if (tw.t >= 1) {
        ptr.tween = null;
        tw.done();
      }
    }
    if (ptr.follow) {
      cam.tx = ptr.x;
      cam.ty = ptr.y - 60;
    }
    const a = 1 - Math.exp((-dt / 1000) * cam.rate);
    cam.x += (cam.tx - cam.x) * a;
    cam.y += (cam.ty - cam.y) * a;
    cam.z += (cam.tz - cam.z) * a;

    const s = base * cam.z;
    const halfW = viewW / (2 * s);
    const halfH = viewH / (2 * s);
    const x = halfW >= W / 2 ? W / 2 : clamp(cam.x, halfW, W - halfW);
    const y = halfH >= H / 2 ? H / 2 : clamp(cam.y, halfH, H - halfH);
    // A camera at rest writes nothing: an unchanged transform would still be composited anew
    // every frame, which a slow machine feels as stutter in the recording under it.
    const deskT = `translate3d(${(viewW / 2 - x * s).toFixed(1)}px, ${(viewH / 2 - y * s).toFixed(1)}px, 0) scale(${s.toFixed(4)})`;
    if (deskT !== lastDesk) desk.style.transform = lastDesk = deskT;
    const ptrT = `translate3d(${ptr.x.toFixed(1)}px, ${ptr.y.toFixed(1)}px, 0)`;
    if (ptrT !== lastPtr) pointerEl.style.transform = lastPtr = ptrT;
  }

  let last = performance.now();
  let paused = false;
  const waiters = new Set();
  function frame(now) {
    const dt = Math.min(64, now - last);
    last = now;
    if (!paused) {
      render(dt);
      for (const waiter of waiters) waiter(dt);
    }
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);

  /* -- awaitable steps, all cancelled together when the scene changes ----- */

  let token = 0;
  const guard = (mine) => {
    if (mine !== token) throw new Cancelled();
  };

  /** Resolves after `ms` of unpaused time. */
  function sleep(mine, ms) {
    return new Promise((resolve, reject) => {
      let left = ms;
      const tick = (dt) => {
        if (mine !== token) {
          waiters.delete(tick);
          reject(new Cancelled());
          return;
        }
        left -= dt;
        if (left <= 0) {
          waiters.delete(tick);
          resolve();
        }
      };
      waiters.add(tick);
    });
  }

  /** Resolves when the recording reaches `t` seconds (or ends). A recording that stops
      moving for STALL ms of unpaused time counts as ended: a browser that cannot play it
      must see the scene go on over the poster, not a film frozen at its first step. */
  const STALL = 5000;
  function at(mine, t) {
    let seen = video.currentTime;
    let still = 0;
    return new Promise((resolve, reject) => {
      const tick = (dt) => {
        if (mine !== token) {
          waiters.delete(tick);
          reject(new Cancelled());
          return;
        }
        still = video.currentTime === seen ? still + dt : 0;
        seen = video.currentTime;
        if (video.currentTime >= t || video.ended || still > STALL) {
          waiters.delete(tick);
          resolve();
        }
      };
      waiters.add(tick);
    });
  }

  function move(mine, x, y, ms = 900) {
    guard(mine);
    return new Promise((resolve) => {
      const dx = x - ptr.x;
      const dy = y - ptr.y;
      const bend = 0.18;
      ptr.tween = {
        t: 0, ms, x0: ptr.x, y0: ptr.y, x1: x, y1: y,
        cx: ptr.x + dx / 2 - dy * bend, cy: ptr.y + dy / 2 + dx * bend,
        done: resolve,
      };
    });
  }

  function pulse(el, x, y) {
    el.style.left = `${x}px`;
    el.style.top = `${y}px`;
    el.classList.remove("go");
    void el.offsetWidth; // restart the animation
    el.classList.add("go");
  }

  async function click(mine) {
    sound.click();
    pointerEl.classList.add("down");
    pulse(ripple, ptr.x, ptr.y);
    await sleep(mine, 140);
    pointerEl.classList.remove("down");
  }

  /** Where an element inside the desk sits, in desk pixels. */
  function deskPoint(el, fx = 0.5, fy = 0.5) {
    const d = desk.getBoundingClientRect();
    const r = el.getBoundingClientRect();
    const s = d.width / W;
    return { x: (r.left + r.width * fx - d.left) / s, y: (r.top + r.height * fy - d.top) / s };
  }

  const onScreen = ([fx, fy]) => ({ x: SCREEN.x + fx * SCREEN.w, y: SCREEN.y + fy * SCREEN.h });

  /* -- the caption: what is happening, in words, with the run's real clock -- */

  const clockText = (seconds) => {
    const s = Math.round(seconds);
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  };

  /** One phase of the caption; `progress(t)` maps the clip's time to 0..1 of the bar,
      `clock(k)` writes the clock for that share, `note(t)` the line under it. Runs until
      the next phase replaces it; the first line may change meanwhile (say()). */
  let phase = 0;
  function caption(mine, text, note, progress, clock) {
    phase += 1;
    const mePhase = phase;
    const noteAt = typeof note === "function" ? note : () => note;
    capSay.textContent = text;
    capNote.textContent = noteAt(video.currentTime);
    capClock.textContent = "";
    cap.classList.remove("done");
    cap.classList.add("on");
    const tick = () => {
      if (mine !== token || mePhase !== phase) {
        waiters.delete(tick);
        return;
      }
      const k = clamp(progress(video.currentTime), 0, 1);
      capBar.style.width = `${k * 100}%`;
      if (clock) capClock.textContent = clock(k);
      const line = noteAt(video.currentTime);
      if (capNote.textContent !== line) capNote.textContent = line;
    };
    waiters.add(tick);
  }

  /* -- the story on the left: the run's key moments, with their real time ---- */

  const story = document.querySelector("[data-story]");
  const STORY_LINES = 4;
  function tell(time, text, cls = "") {
    if (!story) return;
    const item = document.createElement("li");
    item.className = cls;
    const when = document.createElement("time");
    when.textContent = time;
    const what = document.createElement("span");
    what.textContent = text;
    item.append(when, what);
    story.append(item);
    story.hidden = false;
    while (story.children.length > STORY_LINES) story.firstElementChild.remove();
    requestAnimationFrame(() => item.classList.add("in"));
  }

  /* -- the result window ---------------------------------------------------- */

  function openResult(index, from) {
    resBody.replaceChildren(root.querySelector(`[data-res-tpl="${index}"]`).content.cloneNode(true));
    for (const image of resBody.querySelectorAll("img")) image.loading = "eager";
    resTitle.textContent = scenes[index].file;
    const left = 360;
    const top = 110;
    resWin.style.setProperty("--ox", `${from.x - left}px`);
    resWin.style.setProperty("--oy", `${from.y - top}px`);
    resWin.hidden = false;
    resWin.classList.remove("closing");
    resWin.classList.add("opening");
  }

  const swap = (list, index) => list.forEach((el, i) => el.classList.toggle("on", i === index));

  async function beat(mine, kind) {
    if (kind === "slides") {
      const thumbs = [...resBody.querySelectorAll(".res-thumbs li")];
      const slides = [...resBody.querySelectorAll(".res-stage img")];
      for (let i = 1; i < Math.min(thumbs.length, 4); i += 1) {
        const p = deskPoint(thumbs[i]);
        await move(mine, p.x, p.y, 600);
        await click(mine);
        swap(thumbs, i);
        swap(slides, i);
        await sleep(mine, 1100);
      }
      return;
    }
    if (kind === "sheet") {
      const tabsEls = [...resBody.querySelectorAll(".res-tabs li")];
      const sheets = [...resBody.querySelectorAll(".res-stage img")];
      await sleep(mine, 1200);
      for (let i = 1; i < tabsEls.length; i += 1) {
        const p = deskPoint(tabsEls[i]);
        await move(mine, p.x, p.y, 650);
        await click(mine);
        swap(tabsEls, i);
        swap(sheets, i);
        aim(W / 2 + 80, H / 2, 1.35, 2.2);
        await sleep(mine, 1500);
      }
      return;
    }
    if (kind === "papers") {
      const table = resBody.querySelector(".res-table");
      const late = [...resBody.querySelectorAll("tr.late")];
      const p = deskPoint(table, 0.5, 0.3);
      aim(p.x, p.y + 80, 1.5, 2.2);
      await move(mine, p.x - 120, p.y + 40, 800);
      await sleep(mine, 500);
      for (const row of late) row.classList.add("flash");
      if (late[0]) {
        const r = deskPoint(late[0], 0.2, 0.5);
        await move(mine, r.x, r.y, 600);
      }
      await sleep(mine, 2200);
      return;
    }
    const page = resBody.querySelector(".res-page");
    const shot = resBody.querySelector(".res-page-img");
    const phone = resBody.querySelector(".res-phone");
    const p = deskPoint(page, 0.6, 0.6);
    await move(mine, p.x, p.y, 700);
    await sleep(mine, 300);
    // clientHeight is in the desk's own pixels, so is the translate.
    const travel = Math.max(0, shot.clientHeight - page.clientHeight);
    shot.style.transform = `translateY(-${travel}px)`;
    await sleep(mine, 2600);
    phone.classList.add("in");
    const q = deskPoint(phone);
    aim(q.x - 120, q.y, 1.4, 2);
    await sleep(mine, 2200);
  }

  /* -- following the typing ---------------------------------------------------- */

  /** Where each character of the request lands in the field: word-wrapped at the field's
      columns, as the interfaces wrap it. [line, column] per typed character. */
  function layout(text, columns) {
    const spots = [];
    let line = 0;
    let column = 0;
    for (const word of text.split(/(?<= )/)) {
      if (column && column + word.trimEnd().length > columns) {
        line += 1;
        column = 0;
      }
      for (let i = 0; i < word.length; i += 1) spots.push([line, column + i]);
      column += word.length;
    }
    return spots;
  }

  /** The camera rides along the line being typed at the zoom it has, keeping the caret in
      view; the share of the typing time stands for the share of the request typed. */
  function followCaret(mine, scene) {
    const { typeAt, enterAt, text } = scene.clip;
    if (!text || !scene.prompt) return;
    const [left, top, charW, lineH, columns] = text;
    const spots = layout(scene.prompt, columns);
    const lineWidth = columns * charW * SCREEN.w;
    // As close as the typing zoom goes, and on a narrow phone as close as a whole line allows.
    cam.tz = Math.max(cam.tz, Math.min(1.85, viewW / (base * (lineWidth + 60))));
    const tick = () => {
      if (mine !== token || video.currentTime >= enterAt) {
        waiters.delete(tick);
        return;
      }
      const k = clamp((video.currentTime - typeAt) / (enterAt - typeAt), 0, 1);
      const [line, column] = spots[Math.min(spots.length - 1, Math.floor(k * spots.length))] ?? [0, 0];
      const caret = onScreen([left + column * charW, top + line * lineH]);
      const half = viewW / (2 * base * cam.tz);
      const start = onScreen([left, 0]).x;
      // A line that fits the view is centred whole; a longer one is followed, the caret a
      // little right of centre and the line's start in view while it can be.
      cam.tx = lineWidth + 60 <= 2 * half
        ? start + lineWidth / 2
        : Math.max(caret.x - half * 0.3, start + half - 30);
      cam.ty = caret.y;
      cam.rate = 2.4;
    };
    waiters.add(tick);
  }

  /* -- one scene -------------------------------------------------------------- */

  let current = 0;

  function show(index) {
    current = index;
    tabs.forEach((tab, i) => {
      tab.setAttribute("aria-selected", String(i === index));
      tab.classList.toggle("done", i < index);
      const bar = tab.querySelector("b");
      bar.style.transition = "none";
      bar.style.width = i < index ? "100%" : "0";
    });
    // The line that leaves goes up and out while the new one rises into place.
    words.forEach((word, i) => {
      const leaving = word.classList.contains("on") && i !== index;
      word.classList.toggle("out", leaving);
      word.classList.toggle("on", i === index);
    });
    termTitle.textContent = `kvist — ${scenes[index].folder ?? ""}`.replace(/ — $/, "");
    root.dispatchEvent(new CustomEvent("film:scene", { detail: { index } }));
  }

  function reset() {
    cap.classList.remove("on", "done");
    phase += 1;
    capBar.style.width = "0";
    story?.replaceChildren();
    sound.stopTune();
    payoff.classList.remove("on");
    for (const bar of payoff.querySelectorAll("b")) bar.style.width = "0";
    resWin.classList.remove("opening", "closing");
    resWin.hidden = true;
    ptr.follow = false;
    ptr.tween = null;
  }

  /** The clip in a format this browser plays: VP9 where it can, H.264 otherwise. */
  const webm = video.canPlayType('video/webm; codecs="vp9"') !== "";
  const pick = (clip) => new URL(webm && clip.webm ? clip.webm : clip.src, location.href).href;

  function load(scene) {
    const want = pick(scene.clip);
    if (video.currentSrc !== want && video.dataset.src !== want) {
      video.dataset.src = want;
      video.poster = scene.clip.poster;
      video.src = want;
    }
    if (video.readyState >= 3) return Promise.resolve();
    return new Promise((resolve) => {
      const done = () => {
        video.removeEventListener("canplay", done);
        resolve();
      };
      video.addEventListener("canplay", done);
      setTimeout(done, 6000);
    });
  }

  async function play(index) {
    token += 1;
    const mine = token;
    const scene = scenes[index];
    show(index);
    reset();
    if (reducedMotion()) {
      video.poster = scene.clip.poster;
      openResult(index, { x: W / 2, y: H / 2 });
      return;
    }
    aim(W / 2, H / 2, 1, 2.5);
    ptr.x = OFFSTAGE.x;
    ptr.y = OFFSTAGE.y;
    video.pause();
    await load(scene);
    guard(mine);
    video.currentTime = 0;
    video.playbackRate = 1;
    video.play().catch(() => {});

    const bar = tabs[index].querySelector("b");
    const span = scene.clip.duration + 9;
    requestAnimationFrame(() => {
      bar.style.transition = `width ${span}s linear`;
      bar.style.width = "100%";
    });

    // The pointer comes in and clicks into the field just as typing starts.
    const { typeAt, enterAt, doneAt } = scene.clip;
    const input = onScreen(scene.clip.input);
    await sleep(mine, 250);
    aim(input.x, input.y - 90, 1.85, 2.2);
    await move(mine, input.x - 40, input.y + 6, 1000);
    await at(mine, Math.max(0, typeAt - 0.2));
    await click(mine);
    caption(mine, say.sayTyping, "", (t) => (t - typeAt) / (enterAt - typeAt));
    followCaret(mine, scene);
    await move(mine, input.x + 260, input.y + 70, 900);

    // Enter: the run starts. The film is a tour of its key moments, each shown slowly,
    // with a fast-forward between; the caption keeps the run's real clock throughout.
    await at(mine, enterAt);
    pulse(keycap, input.x + 260, input.y + 70);
    tell(clockText(0), say.saySent);
    const map = scene.clip.clock ?? [[enterAt, doneAt, 0, scene.seconds]];
    const segment = (t) => map.find(([, b]) => t <= b) ?? map[map.length - 1];
    const realAt = (t) => {
      const [a, b, r0, r1] = segment(t);
      return r0 + (r1 - r0) * clamp((t - a) / (b - a), 0, 1);
    };
    const runTime = clockText(scene.seconds);
    sound.move();
    sound.startTune();
    caption(
      mine, say.sayWorking, "",
      (t) => realAt(t) / scene.seconds,
      (k) => `${clockText(k * scene.seconds)} / ${runTime}`,
    );
    const work = onScreen(scene.clip.work ?? [0.5, 0.45]);
    const latest = onScreen(scene.clip.latest ?? scene.clip.work ?? [0.5, 0.75]);
    const files = onScreen(scene.clip.answer);
    aim(work.x, work.y, 1.3, 1.2);
    const beats = scene.clip.beats ?? [];
    if (!beats.length) await move(mine, work.x + 380, work.y + 260, 1600);
    // Like a guide in a room: to each moment as it happens, a word on what it is.
    for (const beat of beats) {
      await at(mine, Math.max(enterAt, beat.at - 0.6));
      const spot = beat.kind === "write_file" ? files : latest;
      aim(spot.x + 160, spot.y - 60, 1.45, 2.6);
      move(mine, spot.x + 24, spot.y + 22, 650).catch(ignore);
      capSay.textContent = beat.label;
      tell(clockText(beat.t), beat.label);
      sound.move();
    }

    // Done: point at what she made and open it.
    await at(mine, doneAt);
    sound.stopTune();
    sound.done();
    caption(mine, say.sayDone.replace("{time}", scene.realTime), "", () => 1);
    tell(clockText(scene.seconds), say.sayReady.replace("{file}", scene.file), "done");
    cap.classList.add("done");
    const answer = onScreen(scene.clip.answer);
    aim(answer.x, answer.y, 1.7, 2.4);
    await sleep(mine, 700);
    await move(mine, answer.x, answer.y, 900);
    await sleep(mine, 250);
    await click(mine);
    openResult(index, answer);
    aim(360 + 570, 110 + 395, 1.18, 2);
    await sleep(mine, 700);
    await beat(mine, scene.kind);

    // The payoff: what it would have cost by hand.
    aim(W / 2, H / 2, 1, 1.6);
    await move(mine, OFFSTAGE.x - 200, OFFSTAGE.y - 160, 900);
    cap.classList.remove("on");
    payoff.querySelector("[data-pay-hand]").textContent = scene.manual;
    payoff.querySelector("[data-pay-kvist]").textContent = scene.realTime;
    payoff.classList.add("on");
    requestAnimationFrame(() => {
      payoff.querySelector(".payoff-hand b").style.width = "100%";
      payoff.querySelector(".payoff-kvist b").style.width = `${Math.max(1.5, (scene.seconds / (scene.manualHours * 3600)) * 100)}%`;
    });
    await sleep(mine, 3400);
    resWin.classList.add("closing");
    await sleep(mine, 380);
    play((index + 1) % scenes.length).catch(ignore);
  }

  const ignore = (error) => {
    if (!(error instanceof Cancelled)) throw error;
  };
  const start = (index) => play(index).catch(ignore);

  for (const tab of tabs) tab.addEventListener("click", () => start(Number(tab.dataset.tab)));

  /* Pause the whole film, recording included, when nobody can see it. */
  const setPaused = (value) => {
    paused = value;
    if (value) {
      video.pause();
      sound.pause();
    } else {
      sound.resume();
      if (video.currentSrc && !video.ended) video.play().catch(() => {});
    }
    last = performance.now();
  };
  let visible = false;
  let started = false;
  new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    if (visible && !started) {
      started = true;
      start(0);
      return;
    }
    setPaused(!visible || document.hidden);
  }, { threshold: 0.25 }).observe(view);
  document.addEventListener("visibilitychange", () => setPaused(!visible || document.hidden));
  window.addEventListener("kvist:motion", () => start(current));

  return { pause: () => setPaused(true), resume: () => setPaused(!visible || document.hidden), current: () => current };
}
