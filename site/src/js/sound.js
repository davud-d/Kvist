/**
 * sound.js — the film's few sounds, synthesised with Web Audio: nothing is
 * downloaded and nothing plays until the reader turns sound on (browsers allow
 * audio only after a gesture anyway).
 *
 * Three kinds, kept quiet so they accompany rather than cut: a rising
 * pick-pick-PICK when the camera goes somewhere new, a single soft pick on a
 * click, and a plain looping tune while the run works, ending in a short chord.
 */

const NOTE = (n) => 440 * 2 ** ((n - 69) / 12); // MIDI number to Hz

/* The working tune: one bar of eighths in C major pentatonic over a soft root. */
const TEMPO = 104;
const EIGHTH = 60 / TEMPO / 2;
const TUNE = [72, 76, 79, 76, 74, 79, 81, 79, 72, 76, 79, 84, 81, 79, 76, 74];
const ROOTS = [48, 48, 45, 43];

export function createSound() {
  let ctx = null;
  let out = null;
  let on = false;
  let bed = null;

  function ensure() {
    if (ctx) return;
    ctx = new AudioContext();
    out = ctx.createGain();
    out.gain.value = 0.16;
    const soften = ctx.createBiquadFilter();
    soften.type = "lowpass";
    soften.frequency.value = 3400;
    out.connect(soften).connect(ctx.destination);
  }

  /** One plucked note: a fast attack and an exponential fall. */
  function tone(midi, at, length, level, type = "triangle") {
    const osc = ctx.createOscillator();
    const amp = ctx.createGain();
    osc.type = type;
    osc.frequency.value = NOTE(midi);
    amp.gain.setValueAtTime(0.0001, at);
    amp.gain.exponentialRampToValueAtTime(level, at + 0.012);
    amp.gain.exponentialRampToValueAtTime(0.0001, at + length);
    osc.connect(amp).connect(out);
    osc.start(at);
    osc.stop(at + length + 0.05);
  }

  const now = () => ctx.currentTime + 0.01;

  return {
    get on() {
      return on;
    },
    set(value) {
      on = value;
      if (on) {
        ensure();
        ctx.resume();
      } else {
        this.stopTune();
        ctx?.suspend();
      }
    },
    /** The camera went somewhere new: pick, pick, PICK. */
    move() {
      if (!on) return;
      const t = now();
      tone(76, t, 0.09, 0.35);
      tone(79, t + 0.1, 0.09, 0.4);
      tone(84, t + 0.2, 0.2, 0.75);
    },
    click() {
      if (!on) return;
      tone(88, now(), 0.06, 0.25, "sine");
    },
    done() {
      if (!on) return;
      const t = now();
      for (const n of [72, 76, 79, 84]) tone(n, t, 0.9, 0.3, "sine");
    },
    /** The steady tune while the run works, scheduled a little ahead of the clock. */
    startTune() {
      if (!on || bed) return;
      let step = 0;
      let next = now();
      bed = setInterval(() => {
        while (next < ctx.currentTime + 0.3) {
          tone(TUNE[step % TUNE.length], next, EIGHTH * 1.6, 0.16);
          if (step % 8 === 0) tone(ROOTS[(step / 8) % ROOTS.length], next, EIGHTH * 7, 0.22, "sine");
          step += 1;
          next += EIGHTH;
        }
      }, 80);
    },
    stopTune() {
      clearInterval(bed);
      bed = null;
    },
    pause() {
      if (ctx && on) ctx.suspend();
    },
    resume() {
      if (ctx && on) ctx.resume();
    },
  };
}
