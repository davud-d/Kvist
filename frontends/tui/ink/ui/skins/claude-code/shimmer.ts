// The spinner's verb is the brand colour with a three-letter highlight that sweeps over it from left to right and
// rests a moment past the end before it starts again.
import { cc } from "./palette.js"

const WIDTH = 3
// Characters the highlight travels per second, and how many steps it waits off the end of the word.
const STEPS_PER_SECOND = 12
const REST_STEPS = 6

// The first highlighted character of a word `length` characters long at `nowMs`; the window starts off the left
// edge (partly out of the word) and leaves past the right one.
export function sweepStart(length: number, nowMs: number): number {
  const cycle = length + WIDTH + REST_STEPS
  return (Math.floor((nowMs / 1000) * STEPS_PER_SECOND) % cycle) - WIDTH
}

export function sweepColor(length: number, nowMs: number, index: number): string {
  const start = sweepStart(length, nowMs)
  return index >= start && index < start + WIDTH ? cc.shimmer : cc.brand
}
