// The backdrop: small stars falling like snow in three layers, the far ones
// slow and faint, the near ones faster and brighter (parallax), each swaying
// and twinkling on its own beat, and now and then a shooting star. Everything is
// ordinary text cells, so it shows in any terminal; anything drawn later
// covers it.

use ratatui::buffer::Buffer;
use ratatui::layout::Rect;

use crate::glyphs::glyphs;
use crate::palette::Palette;

struct Layer {
    /// Stars per cell of the screen.
    density: f32,
    /// Rows per second downwards.
    speed: f32,
    /// How far a star sways sideways, in cells.
    sway: f32,
    /// Brightness range, 0..=255.
    low: u8,
    high: u8,
}

const LAYERS: [Layer; 3] = [
    Layer { density: 0.011, speed: 0.45, sway: 0.8, low: 60, high: 110 },
    Layer { density: 0.006, speed: 0.9, sway: 1.4, low: 110, high: 180 },
    Layer { density: 0.0025, speed: 1.6, sway: 2.2, low: 170, high: 245 },
];

fn layer_glyphs(layer: usize) -> &'static [&'static str] {
    let g = glyphs();
    match layer {
        0 => g.star_far,
        1 => g.star_mid,
        _ => g.star_near,
    }
}

/// Seconds between falling stars, and how long one takes to cross.
const METEOR_EVERY: f32 = 14.0;
const METEOR_TIME: f32 = 1.1;
const METEOR_TAIL: usize = 6;

struct Star {
    x: f32,
    y: f32,
    layer: usize,
    glyph: &'static str,
    base: f32,
    phase: f32,
    rate: f32,
}

pub struct Field {
    size: (u16, u16),
    stars: Vec<Star>,
    seed: u64,
}

/// A small xorshift generator: the field only has to look random.
struct Rng(u64);

impl Rng {
    fn next(&mut self) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        self.0
    }

    fn unit(&mut self) -> f32 {
        (self.next() % 1_000_000) as f32 / 1_000_000.0
    }
}

impl Field {
    pub fn new(seed: u64) -> Field {
        Field { size: (0, 0), stars: Vec::new(), seed: seed | 1 }
    }

    fn scatter(&mut self, width: u16, height: u16) {
        let mut rng = Rng(self.seed);
        let cells = f32::from(width) * f32::from(height);
        self.stars.clear();
        for (index, layer) in LAYERS.iter().enumerate() {
            let count = (cells * layer.density).round() as usize;
            for _ in 0..count {
                self.stars.push(Star {
                    x: rng.unit() * f32::from(width),
                    y: rng.unit() * f32::from(height.max(1)),
                    layer: index,
                    glyph: pick(&mut rng, layer_glyphs(index)),
                    base: rng.unit(),
                    phase: rng.unit() * std::f32::consts::TAU,
                    rate: 0.6 + rng.unit() * 1.8,
                });
            }
        }
        self.size = (width, height);
    }

    /// Paints the whole `area` black with the stars at time `t` (seconds).
    #[cfg(test)]
    pub fn draw(&mut self, buf: &mut Buffer, area: Rect, t: f32, palette: &Palette) {
        self.draw_on(buf, area, t, palette, 1.0);
    }

    /// Paints the whole `area` black with the stars dimmed by `alpha` (0..=1).
    pub fn draw_on(&mut self, buf: &mut Buffer, area: Rect, t: f32, palette: &Palette, alpha: f32) {
        if self.size != (area.width, area.height) {
            self.scatter(area.width, area.height);
        }
        for y in area.top()..area.bottom() {
            for x in area.left()..area.right() {
                if let Some(cell) = buf.cell_mut((x, y)) {
                    cell.reset();
                    cell.set_bg(palette.black);
                }
            }
        }
        let alpha = alpha.clamp(0.0, 1.0);
        if alpha <= 0.0 {
            return;
        }
        let width = f32::from(area.width.max(1));
        let height = f32::from(area.height.max(1));
        for star in &self.stars {
            let layer = &LAYERS[star.layer];
            // Down like snow, swaying from side to side; a star that leaves the bottom comes back at the top.
            let y = (star.y + layer.speed * t).rem_euclid(height) as u16;
            let x = (star.x + layer.sway * (t * 0.5 * star.rate + star.phase).sin()).rem_euclid(width) as u16;
            let twinkle = 0.5 + 0.5 * (t * 2.0 * star.rate + star.phase).sin();
            let level = f32::from(mix(layer.low, layer.high, 0.3 * star.base + 0.7 * twinkle)) * alpha;
            put(buf, area.x + x.min(area.width - 1), area.y + y.min(area.height - 1), star.glyph, palette.grey(level.round() as u8), palette);
        }
        self.meteor(buf, area, t, palette, alpha);
    }

    /// One falling star every METEOR_EVERY seconds, from a place picked by its number.
    fn meteor(&self, buf: &mut Buffer, area: Rect, t: f32, palette: &Palette, alpha: f32) {
        let number = (t / METEOR_EVERY) as u64;
        let progress = (t - number as f32 * METEOR_EVERY) / METEOR_TIME;
        if !(0.0..1.0).contains(&progress) || area.width < 20 || area.height < 8 {
            return;
        }
        let mut rng = Rng(self.seed ^ (number.wrapping_mul(0x9E37_79B9_7F4A_7C15) | 1));
        let start_x = f32::from(area.width) * (0.3 + 0.7 * rng.unit());
        let start_y = f32::from(area.height) * 0.4 * rng.unit();
        let length = f32::from(area.width.min(area.height * 2)) * 0.6;
        // Down and to the left, two cells across for each one down (cells are tall).
        let head = progress * length;
        for step in 0..METEOR_TAIL {
            let along = head - step as f32 * 1.5;
            if along < 0.0 {
                break;
            }
            let x = start_x - along;
            let y = start_y + along / 2.0;
            if x < 0.0 || y >= f32::from(area.height) {
                continue;
            }
            let fade = 1.0 - step as f32 / METEOR_TAIL as f32;
            let glyph = if step == 0 { glyphs().meteor } else { glyphs().meteor_tail };
            let level = (f32::from(mix(60, 250, fade)) * alpha).round() as u8;
            put(buf, area.x + x as u16, area.y + y as u16, glyph, palette.grey(level), palette);
        }
    }
}

fn pick(rng: &mut Rng, from: &'static [&'static str]) -> &'static str {
    from[(rng.next() % from.len() as u64) as usize]
}

fn mix(low: u8, high: u8, amount: f32) -> u8 {
    (f32::from(low) + (f32::from(high) - f32::from(low)) * amount.clamp(0.0, 1.0)) as u8
}

fn put(buf: &mut Buffer, x: u16, y: u16, glyph: &str, fg: ratatui::style::Color, palette: &Palette) {
    if let Some(cell) = buf.cell_mut((x, y)) {
        cell.set_symbol(glyph);
        cell.set_fg(fg);
        cell.set_bg(palette.black);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::palette::Depth;

    fn lit(buf: &Buffer) -> Vec<(u16, u16)> {
        let area = buf.area;
        let mut out = Vec::new();
        for y in 0..area.height {
            for x in 0..area.width {
                if buf[(x, y)].symbol() != " " {
                    out.push((x, y));
                }
            }
        }
        out
    }

    #[test]
    fn the_field_fills_the_screen_and_drifts() {
        let palette = Palette::new(Depth::True);
        let area = Rect::new(0, 0, 120, 40);
        let mut field = Field::new(7);
        let mut first = Buffer::empty(area);
        field.draw(&mut first, area, 0.5, &palette);
        let mut later = Buffer::empty(area);
        field.draw(&mut later, area, 6.5, &palette);
        assert!(lit(&first).len() > 50, "a sky, not a few dots");
        assert_ne!(lit(&first), lit(&later), "the stars move");
        assert_eq!(first[(0, 0)].bg, palette.black);
    }
}
