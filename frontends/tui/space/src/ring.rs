// The ring beside the task in progress. Nothing of its motion is prepared: it
// picks a mood by chance (glide, rush, rest, turn back) and how long to keep it,
// and a heavy arc follows with inertia. Speed stretches the arc and heats its
// colour; at rest it draws in to one dot that breathes, then sets off again.

use std::time::Instant;

use ratatui::buffer::Buffer;
use ratatui::style::Style;

use crate::glyphs::glyphs;
use crate::palette::Palette;
use crate::view::put;

/// Turns per second. Faster than this the eye loses the direction at the backdrop's frame rate.
const FASTEST: f32 = 1.4;
/// Seconds in which the speed covers most of the way to a new one: the arc's weight.
const INERTIA: f32 = 0.38;
/// The share of the ring lit at full speed.
const LONGEST: f32 = 0.72;
/// Seconds of one breath at rest.
const BREATH: f32 = 1.6;
/// A longer gap between frames (a stopped terminal) does not count as motion.
const LONGEST_STEP: f32 = 0.3;

struct Rng(u64);

impl Rng {
    fn unit(&mut self) -> f32 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        (self.0 % 1_000_000) as f32 / 1_000_000.0
    }

    fn between(&mut self, low: f32, high: f32) -> f32 {
        low + (high - low) * self.unit()
    }
}

pub struct Ring {
    rng: Rng,
    drawn: Option<Instant>,
    /// Where the arc's head is, in turns clockwise from the top, 0..1.
    head: f32,
    /// Turns per second; below zero it runs counterclockwise.
    speed: f32,
    /// What the speed is drawn to, and for how many seconds more.
    wanted: f32,
    left: f32,
    breath: f32,
}

impl Ring {
    pub fn new(seed: u64) -> Ring {
        // It sets off at once: the first mood is chosen on the first step.
        Ring { rng: Rng(seed | 1), drawn: None, head: 0.0, speed: 0.0, wanted: 0.0, left: 0.0, breath: 0.0 }
    }

    pub fn advance(&mut self, now: Instant) {
        let passed = self.drawn.map_or(0.0, |at| now.saturating_duration_since(at).as_secs_f32());
        self.drawn = Some(now);
        self.step(passed.min(LONGEST_STEP));
    }

    fn step(&mut self, seconds: f32) {
        self.left -= seconds;
        if self.left <= 0.0 {
            self.choose();
        }
        self.speed += (self.wanted - self.speed) * (1.0 - (-seconds / INERTIA).exp());
        self.head = (self.head + self.speed * seconds).rem_euclid(1.0);
        self.breath = (self.breath + seconds / BREATH).fract();
    }

    /// The next mood. A rest is always followed by motion, so the ring never looks stuck.
    fn choose(&mut self) {
        let way = if self.wanted == 0.0 {
            if self.rng.unit() < 0.7 { 1.0 } else { -1.0 }
        } else {
            self.wanted.signum()
        };
        let rested = self.wanted == 0.0;
        let chance = self.rng.unit();
        (self.wanted, self.left) = if chance < 0.4 {
            (way * self.rng.between(0.35, 0.9), self.rng.between(1.2, 4.0))
        } else if chance < 0.65 {
            (way * self.rng.between(1.05, FASTEST), self.rng.between(0.6, 1.8))
        } else if chance < 0.85 && !rested {
            (0.0, self.rng.between(0.9, 2.8))
        } else {
            (-way * self.rng.between(0.4, 1.1), self.rng.between(1.0, 3.0))
        };
    }

    /// The lit dots of a ring of `dots`, bit 0 at the top left and on clockwise: the head's and those behind it.
    fn lit(&self, dots: u32) -> u8 {
        let head = self.at(dots);
        let share = LONGEST * (self.speed.abs() / FASTEST).min(1.0);
        let length = ((share * dots as f32).round() as u32).max(1);
        (0..length).fold(0, |mask, back| {
            let dot = if self.speed < 0.0 { head + back } else { head + dots - back };
            mask | 1 << (dot % dots)
        })
    }

    fn at(&self, dots: u32) -> u32 {
        ((self.head * dots as f32) as u32).min(dots - 1)
    }

    /// 0 an ember, 1 full orange: the speed's heat, or the breath of an arc that has almost stopped.
    fn heat(&self) -> f32 {
        let moving = (self.speed.abs() / FASTEST).min(1.0);
        let breathing = 0.5 + 0.5 * (self.breath * std::f32::consts::TAU).cos();
        (moving * 1.4 + (1.0 - moving) * (0.25 + 0.6 * breathing)).min(1.0)
    }

    /// Two cells at (`x`, `y`); the one with the head is the brighter.
    pub fn draw(&self, buf: &mut Buffer, x: u16, y: u16, palette: &Palette) {
        let g = glyphs();
        let (left, right) = (g.ring)(self.lit(g.ring_dots));
        // Clockwise from the top left, the right cell holds the first half of the dots after that one.
        let head_right = (1..=g.ring_dots / 2).contains(&self.at(g.ring_dots));
        let heat = self.heat();
        for (at, cell, bright) in [(x, left, !head_right), (x + 1, right, head_right)] {
            let color = palette.glow(if bright { heat } else { heat * 0.45 });
            put(buf, at, y, cell.encode_utf8(&mut [0; 4]), 1, Style::default().fg(color));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const FRAME: f32 = 0.066;

    /// A minute of motion: (speed, head, lit dots) of every frame.
    fn minute(seed: u64) -> Vec<(f32, f32, u8)> {
        let mut ring = Ring::new(seed);
        (0..900)
            .map(|_| {
                ring.step(FRAME);
                (ring.speed, ring.head, ring.lit(8))
            })
            .collect()
    }

    #[test]
    fn it_rushes_rests_and_turns_back_and_never_the_same_way_twice() {
        for seed in 1..40 {
            let frames = minute(seed * 7919);
            assert!(frames.iter().any(|f| f.0.abs() > 0.9), "seed {seed}: it never rushed");
            assert!(frames.iter().any(|f| f.2.count_ones() == 1), "seed {seed}: it never came to a dot");
            assert!(frames.iter().any(|f| f.0 > 0.2) && frames.iter().any(|f| f.0 < -0.2), "seed {seed}: one way only");
        }
        assert_ne!(minute(11), minute(13));
    }

    #[test]
    fn it_never_looks_stuck_or_jumps() {
        for seed in 1..40 {
            let frames = minute(seed * 104_729);
            let mut still = 0;
            for pair in frames.windows(2) {
                still = if pair[1].2 == pair[0].2 { still + 1 } else { 0 };
                assert!((still as f32) * FRAME < 5.0, "seed {seed}: still for five seconds");
                assert!((pair[1].0 - pair[0].0).abs() < 0.5, "seed {seed}: the speed jumped");
                let moved = (pair[1].1 - pair[0].1).abs();
                assert!(moved.min(1.0 - moved) <= 0.125, "seed {seed}: a dot was skipped");
            }
        }
    }

    #[test]
    fn the_arc_trails_behind_its_head_either_way() {
        let mut ring = Ring::new(1);
        (ring.head, ring.speed) = (0.51, FASTEST);
        assert_eq!(ring.lit(8), 0b1001_1111);
        ring.speed = -FASTEST;
        assert_eq!(ring.lit(8), 0b1111_0011);
        ring.speed = 0.0;
        assert_eq!(ring.lit(8), 0b0001_0000);
    }
}
