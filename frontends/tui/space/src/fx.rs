// The moving things beyond the stars: a spinner that changes its step every few
// seconds, a band of light running across a line of text, a breath on the input's
// frame and a burst of sparks when a turn ends.
//
// Everything here is drawn into ordinary text cells, and the terminal gets what
// it always gets from this program: characters, SGR colour escapes and cursor
// moves (ratatui writes them). No sixel, no kitty protocol, no OSC — so the
// effects work over ssh, in tmux, on the Linux console and on Windows, and the
// glyph sets have stand-ins wherever the font is poor (`glyphs.rs`).

use std::time::{Duration, Instant};

use ratatui::buffer::Buffer;

use crate::glyphs::glyphs;
use crate::palette::Palette;

/// How long one frame of a spinner stays.
const TICK: Duration = Duration::from_millis(80);
/// How long one family of spinner frames turns before the next one.
const FAMILY: f32 = 5.0;
/// The light band's half-width in cells, and how fast it travels, in cells a second.
const BAND: f32 = 7.0;
const BAND_SPEED: f32 = 18.0;

/// The spinner for this moment: its family changes every few seconds, and within a
/// family the frame turns every TICK.
pub fn spinner(now: Instant, start: Instant) -> &'static str {
    let families = glyphs().spinners;
    let Some(first) = families.first() else { return "" };
    let elapsed = now.saturating_duration_since(start);
    let family = ((elapsed.as_secs_f32() / FAMILY) as usize) % families.len();
    let frames = families.get(family).unwrap_or(first);
    let tick = (elapsed.as_millis() / TICK.as_millis()) as usize;
    frames[tick % frames.len()]
}

/// How bright the band of light is at column `x` of a `width`-wide line at `t` seconds: 0..=1.
pub fn shimmer(x: u16, width: u16, t: f32) -> f32 {
    let span = f32::from(width.max(1)) + BAND * 2.0;
    let head = (t * BAND_SPEED).rem_euclid(span) - BAND;
    (1.0 - (f32::from(x) - head).abs() / BAND).clamp(0.0, 1.0)
}

/// The grey of the input's frame while a turn runs: it breathes between faint and grey.
pub fn breath(t: f32) -> u8 {
    (108.0 + 26.0 * (t * 1.8).sin()) as u8
}

/// How long a spark lives, the spread of the start over which they leave, and the pull downwards.
const SPARK_LIFE: f32 = 1.15;
const SPARK_SPREAD: f32 = 0.14;
const GRAVITY: f32 = 30.0;

struct Spark {
    x: f32,
    y: f32,
    vx: f32,
    vy: f32,
    delay: f32,
    glyph: &'static str,
}

/// A small xorshift generator: the burst only has to look scattered.
struct Rng(u64);

impl Rng {
    fn next(&mut self) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        self.0
    }

    fn between(&mut self, low: f32, high: f32) -> f32 {
        low + (self.next() % 1_000_000) as f32 / 1_000_000.0 * (high - low)
    }
}

/// The sparks of one turn's end, falling back over the screen after rising from the status line.
pub struct Sparks {
    sparks: Vec<Spark>,
    born: Instant,
}

impl Sparks {
    /// A fountain rising from row `y`, spread across `width` columns from `x`.
    pub fn burst(born: Instant, x: u16, y: u16, width: u16, seed: u64) -> Sparks {
        let mut rng = Rng(seed | 1);
        let glyphs = glyphs();
        let count = (usize::from(width) / 3).clamp(10, 48);
        let sparks = (0..count)
            .map(|_| {
                let glyph = glyphs.spark[(rng.next() % glyphs.spark.len() as u64) as usize];
                Spark {
                    x: f32::from(x) + rng.between(0.0, f32::from(width.max(1))),
                    y: f32::from(y),
                    vx: rng.between(-12.0, 12.0),
                    vy: rng.between(-26.0, -9.0),
                    delay: rng.between(0.0, SPARK_SPREAD),
                    glyph,
                }
            })
            .collect();
        Sparks { sparks, born }
    }

    /// Whether any spark can still be seen.
    pub fn alive(&self, now: Instant) -> bool {
        now.saturating_duration_since(self.born).as_secs_f32() < SPARK_LIFE + SPARK_SPREAD
    }

    /// Draws the sparks where they are `now`; whatever is under them is covered for that one cell.
    pub fn draw(&self, buf: &mut Buffer, now: Instant, palette: &Palette) {
        let elapsed = now.saturating_duration_since(self.born).as_secs_f32();
        let area = buf.area;
        for spark in &self.sparks {
            let local = elapsed - spark.delay;
            if local <= 0.0 || local > SPARK_LIFE {
                continue;
            }
            let x = spark.x + spark.vx * local;
            let y = spark.y + spark.vy * local + 0.5 * GRAVITY * local * local;
            if x < 0.0 || y < 0.0 {
                continue;
            }
            let (x, y) = (x as u16, y as u16);
            if x >= area.right() || y >= area.bottom() {
                continue;
            }
            let left = 1.0 - local / SPARK_LIFE;
            let color = if left > 0.66 {
                palette.white
            } else if left > 0.33 {
                palette.inline_code
            } else {
                palette.gray
            };
            if let Some(cell) = buf.cell_mut((x, y)) {
                cell.set_symbol(spark.glyph);
                cell.set_fg(color);
                cell.set_bg(palette.black);
            }
        }
    }

    /// The count of sparks, for the tests.
    #[cfg(test)]
    fn len(&self) -> usize {
        self.sparks.len()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::palette::Depth;

    #[test]
    fn the_spinner_turns_and_changes_its_family() {
        let start = Instant::now();
        let a = spinner(start, start);
        let b = spinner(start + Duration::from_millis(80), start);
        assert_ne!(a, b, "the frame turns");
        let later = spinner(start + Duration::from_secs(6), start);
        assert!(!later.is_empty());
        // Every frame of every family is a single character.
        for family in glyphs().spinners {
            assert!(family.iter().all(|frame| frame.chars().count() == 1));
        }
    }

    #[test]
    fn the_band_of_light_travels_and_fades_at_its_edges() {
        let width = 40;
        let peak = |t: f32| (0..width).max_by(|a, b| shimmer(*a, width, t).total_cmp(&shimmer(*b, width, t))).unwrap();
        let first = peak(0.2);
        let later = peak(1.0);
        assert_ne!(first, later, "the band moves");
        assert!(shimmer(first, width, 0.2) > 0.5, "the middle of the band is bright");
        let far = (first + width / 2) % width;
        assert!(shimmer(far, width, 0.2) < 0.1, "a cell across the line is dark");
        assert_eq!(shimmer(0, width, 100.0), 0.0, "off the line nothing is lit");
    }

    #[test]
    fn the_breath_stays_grey() {
        for step in 0..40 {
            let level = breath(step as f32 * 0.4);
            assert!((82..=134).contains(&level), "{level}");
        }
    }

    #[test]
    fn a_burst_scatters_and_goes_out() {
        let now = Instant::now();
        let palette = Palette::new(Depth::True);
        let mut buf = Buffer::empty(ratatui::layout::Rect::new(0, 0, 80, 30));
        let sparks = Sparks::burst(now, 10, 20, 50, 9);
        assert!(sparks.len() >= 10);
        assert!(sparks.alive(now + Duration::from_millis(400)));
        sparks.draw(&mut buf, now + Duration::from_millis(300), &palette);
        assert!(buf.content.iter().any(|cell| cell.symbol() != " "), "the burst shows");
        assert!(!sparks.alive(now + Duration::from_secs(3)));
    }
}
