// The ring beside the task in progress. Nothing of its motion is prepared: it
// picks a mood by chance (glide, rush, rest, turn back) and how long to keep it,
// and the arc follows with inertia. Speed heats its colour; at rest it breathes,
// then sets off again.

use std::time::Instant;

use ratatui::buffer::Buffer;
use ratatui::style::Style;

use crate::glyphs::glyphs;
use crate::palette::Palette;
use crate::view::put;

/// Turns per second. Faster than this the arc would skip places at the winter backdrop's beat.
const FASTEST: f32 = 2.05;
/// Seconds in which the speed covers most of the way to a new one: the arc's weight.
const INERTIA: f32 = 0.22;
/// Seconds of one breath at rest.
const BREATH: f32 = 0.9;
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
            (way * self.rng.between(0.8, 1.6), self.rng.between(0.8, 2.6))
        } else if chance < 0.65 {
            (way * self.rng.between(1.6, FASTEST), self.rng.between(0.5, 1.5))
        } else if chance < 0.85 && !rested {
            (0.0, self.rng.between(0.5, 1.4))
        } else {
            (-way * self.rng.between(0.8, 1.8), self.rng.between(0.7, 2.0))
        };
    }

    /// The arc's place among `places` of the ring.
    fn at(&self, places: usize) -> usize {
        ((self.head * places as f32) as usize).min(places - 1)
    }

    /// 0 an ember, 1 full orange: the speed's heat, or the breath of an arc that has almost stopped.
    fn heat(&self) -> f32 {
        let moving = (self.speed.abs() / FASTEST).min(1.0);
        let breathing = 0.5 + 0.5 * (self.breath * std::f32::consts::TAU).cos();
        (moving * 1.4 + (1.0 - moving) * (0.25 + 0.6 * breathing)).min(1.0)
    }

    pub fn draw(&self, buf: &mut Buffer, x: u16, y: u16, palette: &Palette) {
        let places = glyphs().ring;
        put(buf, x, y, places[self.at(places.len())], 1, Style::default().fg(palette.glow(self.heat())));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    // The winter backdrop's beat, the slowest one the ring is drawn at.
    const FRAME: f32 = 0.08;

    /// A minute of motion: (speed, head, place) of every frame.
    fn minute(seed: u64) -> Vec<(f32, f32, usize)> {
        let mut ring = Ring::new(seed);
        (0..900)
            .map(|_| {
                ring.step(FRAME);
                (ring.speed, ring.head, ring.at(6))
            })
            .collect()
    }

    #[test]
    fn it_rushes_rests_and_turns_back_and_never_the_same_way_twice() {
        for seed in 1..40 {
            let frames = minute(seed * 7919);
            assert!(frames.iter().any(|f| f.0.abs() > 1.4), "seed {seed}: it never rushed");
            assert!(frames.iter().any(|f| f.0.abs() < 0.05), "seed {seed}: it never rested");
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
                assert!((still as f32) * FRAME < 2.5, "seed {seed}: still for too long");
                assert!((pair[1].0 - pair[0].0).abs() < 1.2, "seed {seed}: the speed jumped");
                let moved = (pair[1].1 - pair[0].1).abs();
                assert!(moved.min(1.0 - moved) <= 1.0 / 6.0, "seed {seed}: a place was skipped");
            }
        }
    }
}
