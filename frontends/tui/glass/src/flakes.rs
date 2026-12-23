// The falling snow: icy flakes painted into the backdrop picture before it is blurred, so behind the glass
// they are frosted like everything else there and never cross the text. A flake that comes down on a card
// stays on its snow; none falls through the glass.

use std::f32::consts::TAU;
use std::sync::OnceLock;
use std::time::Instant;

use image::RgbImage;

use crate::backdrop::par_rows;

/// The height the sizes and speeds below are given for: the backdrop's own.
const REFERENCE: f32 = 540.0;

#[derive(Clone, Copy)]
enum Shape {
    /// ✻: six bare arms, for flakes too small to show more.
    Star,
    /// ❄: arms with a pair of twigs. More of them would run together at this size.
    Crystal,
}

struct Layer {
    count: usize,
    shape: Shape,
    /// Length of an arm in backdrop pixels.
    radius: f32,
    /// Half the thickness of an arm, and how far its edge is smeared.
    thick: f32,
    blur: f32,
    /// Heights of the picture a second.
    speed: f32,
    /// Sideways swing, in backdrop pixels.
    sway: f32,
    light: f32,
}

/// From the far trees to right before the lens; the nearest are out of focus: large and faint.
const LAYERS: [Layer; 4] = [
    Layer { count: 58, shape: Shape::Star, radius: 3.4, thick: 0.25, blur: 0.9, speed: 0.045, sway: 4.0, light: 0.50 },
    Layer { count: 30, shape: Shape::Crystal, radius: 7.0, thick: 0.20, blur: 0.95, speed: 0.070, sway: 9.0, light: 0.52 },
    Layer { count: 13, shape: Shape::Crystal, radius: 11.5, thick: 0.40, blur: 1.5, speed: 0.105, sway: 15.0, light: 0.46 },
    Layer { count: 4, shape: Shape::Crystal, radius: 22.0, thick: 0.9, blur: 3.8, speed: 0.160, sway: 26.0, light: 0.22 },
];
/// Ice, not paper: a blue white.
const ICE: [f32; 3] = [190.0, 220.0, 255.0];
/// The cold glow around a flake, as a share of its own light.
const GLOW: f32 = 0.16;

/// How long a flake lies on the snow before it is a part of it, and how long one takes to come into sight, in seconds.
const MELT: f32 = 1.6;
const APPEAR: f32 = 1.5;
/// The longest stretch moved at once, after a pause.
const MAX_STEP: f32 = 0.1;

/// A fixed number in 0..1 for `n`.
pub fn chance(n: u32) -> f32 {
    let mut h = n.wrapping_mul(0x9E37_79B9) ^ 0x5BF0_3635;
    h = (h ^ (h >> 15)).wrapping_mul(0x85EB_CA6B);
    h = (h ^ (h >> 13)).wrapping_mul(0xC2B2_AE35);
    ((h ^ (h >> 16)) >> 8) as f32 / 16_777_216.0
}

/// Seconds on the clock the wind blows by: one for the falling snow and for the powder off the cards.
pub fn clock(now: Instant) -> f32 {
    static START: OnceLock<Instant> = OnceLock::new();
    now.saturating_duration_since(*START.get_or_init(|| now)).as_secs_f32()
}

/// Slow gusts that never quite repeat: (angular speed, strength, phase).
const GUSTS: [(f32, f32, f32); 3] = [(0.21, 0.55, 0.0), (0.37, 0.30, 1.3), (0.93, 0.15, 4.0)];

/// The wind now, -1..1.
pub fn wind(seconds: f32) -> f32 {
    GUSTS.iter().map(|(speed, strength, phase)| strength * (seconds * speed + phase).sin()).sum()
}

/// A card in the way of the snow. Lengths are in heights of the screen.
#[derive(Clone, Debug, PartialEq)]
pub struct Ledge {
    pub slot: u32,
    pub left: f32,
    pub right: f32,
    pub top: f32,
    pub bottom: f32,
    /// The height of the snow lying on it, from left to right; empty for none.
    pub crest: Vec<f32>,
}

impl Ledge {
    /// Where the snow's surface is at `x`.
    fn surface(&self, x: f32) -> f32 {
        let at = (x - self.left) / (self.right - self.left).max(1e-6) * self.crest.len() as f32;
        self.top - self.crest.get(at.max(0.0) as usize).copied().unwrap_or(0.0)
    }

    fn spans(&self, x: f32) -> bool {
        (self.left..self.right).contains(&x)
    }
}

/// A flake came down on a card, at a share of its width.
#[derive(Clone, Copy, Debug)]
pub struct Landing {
    pub slot: u32,
    pub at: f32,
    /// The flake's size, in heights of the screen.
    pub radius: f32,
}

struct Flake {
    layer: usize,
    x: f32,
    y: f32,
    radius: f32,
    speed: f32,
    /// Where it is in its glide from side to side, and how fast it goes through it.
    phase: f32,
    rate: f32,
    turn: f32,
    spin: f32,
    age: f32,
    /// Came into sight in the open, not over the upper edge.
    faded_in: bool,
    /// How long it has been lying on a card.
    lying: Option<f32>,
}

pub struct Sky {
    /// The width of the screen, in its heights.
    aspect: f32,
    flakes: Vec<Flake>,
    seed: u32,
}

impl Sky {
    pub fn new(aspect: f32) -> Self {
        let mut sky = Sky { aspect, flakes: Vec::new(), seed: 0 };
        for (layer, of) in LAYERS.iter().enumerate() {
            for _ in 0..of.count {
                let mut flake = sky.flake(layer);
                flake.y = sky.luck();
                sky.flakes.push(flake);
            }
        }
        sky
    }

    fn luck(&mut self) -> f32 {
        self.seed = self.seed.wrapping_add(1);
        chance(self.seed)
    }

    /// A new flake, just above the screen.
    fn flake(&mut self, layer: usize) -> Flake {
        let of = &LAYERS[layer];
        let radius = of.radius / REFERENCE * (0.8 + 0.4 * self.luck());
        Flake {
            layer,
            x: self.luck() * self.aspect,
            y: -2.0 * radius - 0.1 * self.luck(),
            radius,
            speed: of.speed * (0.8 + 0.4 * self.luck()),
            phase: self.luck() * TAU,
            rate: 0.5 + 0.5 * self.luck(),
            turn: self.luck() * TAU,
            spin: (self.luck() - 0.5) * 0.4,
            age: 0.0,
            faded_in: false,
            lying: None,
        }
    }

    /// Moves the snow by `passed` seconds. What came down on a card is told in `landed`.
    pub fn fall(&mut self, passed: f32, aspect: f32, ledges: &[Ledge], landed: &mut Vec<Landing>) {
        let step = passed.min(MAX_STEP);
        let wind = wind(clock(Instant::now()));
        self.aspect = aspect;
        let mut flakes = std::mem::take(&mut self.flakes);
        for flake in &mut flakes {
            flake.age += step;
            if let Some(lying) = &mut flake.lying {
                *lying += step;
                if *lying > MELT {
                    *flake = self.next(flake, ledges);
                }
                continue;
            }
            let (x, y) = (flake.x, flake.y);
            // A flake glides from side to side like a leaf, and falls slowest at the ends of the swing,
            // where it lies flattest on the air. The near ones, falling faster, are also carried faster.
            let sway = LAYERS[flake.layer].sway / REFERENCE;
            flake.phase += flake.rate * step;
            flake.turn += (flake.spin - 0.5 * flake.rate * flake.phase.sin()) * step;
            flake.x += (sway * flake.rate * flake.phase.cos() + wind * flake.speed * 0.9) * step;
            flake.y += (flake.speed + 0.44 * sway * flake.rate * (2.0 * flake.phase).cos()).max(0.0) * step;
            let margin = 2.0 * flake.radius;
            if flake.x < -margin {
                flake.x += aspect + 2.0 * margin;
            } else if flake.x > aspect + margin {
                flake.x -= aspect + 2.0 * margin;
            }
            if flake.y > 1.0 + margin {
                *flake = self.flake(flake.layer);
                continue;
            }
            let Some(ledge) = ledges.iter().find(|ledge| ledge.spans(flake.x) && flake.y < ledge.bottom && flake.y >= ledge.surface(flake.x)) else {
                continue;
            };
            if y <= ledge.surface(x.clamp(ledge.left, ledge.right)) + 0.01 {
                flake.y = ledge.surface(flake.x) - 0.35 * flake.radius;
                flake.lying = Some(0.0);
                landed.push(Landing { slot: ledge.slot, at: (flake.x - ledge.left) / (ledge.right - ledge.left), radius: flake.radius });
            } else if !ledge.spans(x) {
                // Blown against the side of the card, it slides down along it.
                flake.x = x;
            } else {
                // The card moved over it: out of sight behind the glass, it can begin anew.
                *flake = self.flake(flake.layer);
            }
        }
        self.flakes = flakes;
    }

    /// What a flake that melted on a card becomes. As much snow as would have fallen past the card comes
    /// into sight below it, or the card would leave an empty stripe under itself.
    fn next(&mut self, old: &Flake, ledges: &[Ledge]) -> Flake {
        let mut flake = self.flake(old.layer);
        let under = ledges.iter().filter(|ledge| ledge.spans(old.x)).map(|ledge| ledge.bottom).fold(0.0, f32::max);
        if self.luck() < 1.0 - under {
            let y = under + flake.radius + self.luck() * (1.0 - under);
            if !ledges.iter().any(|ledge| ledge.spans(old.x) && (ledge.top..ledge.bottom).contains(&y)) {
                (flake.x, flake.y, flake.faded_in) = (old.x, y, true);
            }
        }
        flake
    }

    /// Paints the snow over the picture, in bands on several threads.
    pub fn paint(&self, image: &mut RgbImage) {
        let (width, height) = image.dimensions();
        let row = width as usize * 3;
        par_rows(image, row, |first, band| {
            for flake in &self.flakes {
                paint(band, (first, row), flake, height as f32);
            }
        });
    }
}

fn paint(band: &mut [u8], (first, row): (usize, usize), flake: &Flake, height: f32) {
    let layer = &LAYERS[flake.layer];
    let scale = height / REFERENCE;
    let (x, y, radius) = (flake.x * height, flake.y * height, (flake.radius * height).max(1.0));
    let (thick, blur) = (layer.thick * scale, (layer.blur * scale).max(0.7));
    let reach = radius * 1.35 + blur;
    let rows = (band.len() / row) as i32;
    let top = ((y - reach).floor() as i32 - first as i32).max(0);
    let bottom = ((y + reach).ceil() as i32 - first as i32).min(rows);
    if top >= bottom {
        return;
    }
    let melting = flake.lying.map_or(1.0, |lying| 1.0 - lying / MELT);
    let appearing = if flake.faded_in { (flake.age / APPEAR).min(1.0) } else { 1.0 };
    let light = layer.light * melting * appearing;
    let (sin, cos) = flake.turn.sin_cos();
    // Seen at an angle, the flake is narrower across its tilt.
    let tilt = 0.80 + 0.20 * (flake.phase * 0.7).sin();
    let (left, right) = (((x - reach).floor().max(0.0) as usize) * 3, ((x + reach).ceil().max(0.0) as usize * 3).min(row));
    for py in top..bottom {
        let line = &mut band[py as usize * row..(py as usize + 1) * row];
        let dy = (py + first as i32) as f32 + 0.5 - y;
        for (i, pixel) in line.get_mut(left..right).unwrap_or_default().chunks_exact_mut(3).enumerate() {
            let dx = (left / 3 + i) as f32 + 0.5 - x;
            let away = dx * dx + dy * dy;
            if away > reach * reach {
                continue;
            }
            let (u, v) = ((dx * cos + dy * sin) / tilt, dy * cos - dx * sin);
            let ice = 1.0 - ((distance(layer.shape, u, v, radius) - thick) / blur).clamp(0.0, 1.0);
            let glow = (1.0 - away.sqrt() / reach) * GLOW;
            let cover = (ice * ice * (3.0 - 2.0 * ice) + glow).min(1.0) * light;
            for (channel, cold) in pixel.iter_mut().zip(ICE) {
                *channel = (*channel as f32 + (cold - *channel as f32).max(0.0) * cover) as u8;
            }
        }
    }
}

/// How far a point (relative to the centre, unturned) is from the lines of a flake with arms `radius` long.
fn distance(shape: Shape, x: f32, y: f32, radius: f32) -> f32 {
    use std::f32::consts::FRAC_PI_3;
    // Every arm is the same, and so are its two sides: fold the plane into half a sixth of it.
    let angle = y.atan2(x);
    let folded = (angle - (angle / FRAC_PI_3).round() * FRAC_PI_3).abs();
    let length = x.hypot(y);
    let (along, off) = (length * folded.cos(), length * folded.sin());
    let arm = segment(along, off, 0.0, radius, (1.0, 0.0));
    match shape {
        Shape::Star => arm,
        Shape::Crystal => {
            let twig = |at: f32, reach: f32| segment(along - radius * at, off, 0.0, radius * reach, (0.5, 0.866));
            arm.min(twig(0.52, 0.38))
        }
    }
}

/// The distance to a stretch of a line through the origin.
fn segment(x: f32, y: f32, from: f32, to: f32, direction: (f32, f32)) -> f32 {
    let t = (x * direction.0 + y * direction.1).clamp(from, to);
    (x - direction.0 * t).hypot(y - direction.1 * t)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ledge() -> Ledge {
        Ledge { slot: 6, left: 0.5, right: 1.3, top: 0.5, bottom: 0.6, crest: vec![0.01; 40] }
    }

    #[test]
    fn snow_only_lightens_the_picture_moves_and_fits_any_size() {
        let night = RgbImage::from_pixel(320, 180, image::Rgb([10, 14, 24]));
        let mut sky = Sky::new(320.0 / 180.0);
        let shown = |sky: &Sky| {
            let mut picture = night.clone();
            sky.paint(&mut picture);
            picture
        };
        let before = shown(&sky);
        sky.fall(0.1, 320.0 / 180.0, &[], &mut Vec::new());
        assert!(before != night && before != shown(&sky));
        assert!(before.pixels().zip(night.pixels()).all(|(snow, dark)| snow.0[0] >= dark.0[0]));
        sky.paint(&mut RgbImage::new(1, 1));
    }

    #[test]
    fn no_flake_falls_through_a_card_and_those_that_land_are_told() {
        let mut sky = Sky::new(1.8);
        let (card, mut landed) = (ledge(), Vec::new());
        let inside = |flake: &Flake| card.spans(flake.x) && flake.y > card.top + 0.011 && flake.y < card.bottom;
        for _ in 0..3000 {
            let was: Vec<(f32, f32)> = sky.flakes.iter().map(|flake| (flake.x, flake.y)).collect();
            sky.fall(0.04, 1.8, std::slice::from_ref(&card), &mut landed);
            for (flake, (_, y)) in sky.flakes.iter().zip(was) {
                assert!(!inside(flake), "behind the glass at {} {}", flake.x, flake.y);
                assert!(!(card.spans(flake.x) && y < card.top && flake.y > card.bottom && !flake.faded_in), "went through");
            }
        }
        assert!(landed.len() > 30);
        assert!(landed.iter().all(|landing| landing.slot == 6 && (0.0..=1.0).contains(&landing.at)));
        let below = sky.flakes.iter().filter(|flake| card.spans(flake.x) && flake.y > card.bottom).count();
        assert!(below > 3, "and it still snows under the card: {below}");
    }

    #[test]
    fn a_flake_lies_on_the_snow_and_then_melts_into_it() {
        let mut sky = Sky::new(1.8);
        let (card, mut landed) = (ledge(), Vec::new());
        sky.flakes.truncate(1);
        (sky.flakes[0].x, sky.flakes[0].y) = (0.9, 0.48);
        for _ in 0..40 {
            sky.fall(0.04, 1.8, std::slice::from_ref(&card), &mut landed);
            if !landed.is_empty() {
                break;
            }
        }
        let lying = &sky.flakes[0];
        assert!(lying.lying.is_some() && lying.y < card.top - 0.01, "on the snow, not on the glass");
        (0..60).for_each(|_| sky.fall(0.04, 1.8, std::slice::from_ref(&card), &mut landed));
        assert_eq!((landed.len(), sky.flakes[0].lying), (1, None));
    }

    #[test]
    fn a_flake_has_six_equal_arms_and_only_a_crystal_has_twigs() {
        let around = |shape, angle: f32, length: f32| distance(shape, angle.cos() * length, angle.sin() * length, 10.0);
        for arm in 0..6 {
            let angle = arm as f32 * std::f32::consts::FRAC_PI_3;
            assert!(around(Shape::Star, angle, 9.0) < 0.01);
            assert!(around(Shape::Star, angle + std::f32::consts::FRAC_PI_6, 9.0) > 4.0);
        }
        let twig = (5.2 + 1.8, 3.12);
        assert!(distance(Shape::Crystal, twig.0, twig.1, 10.0) < 0.1 && distance(Shape::Star, twig.0, twig.1, 10.0) > 2.0);
    }
}
