// Snow in the forest. The flakes fall inside the backdrop picture, before it is blurred, so behind the
// glass they are frosted like everything else there and never cross the text. What has fallen lies on
// the upper edge of the cards as a slowly growing drift, which a broom sweeps off: a stroke for every
// key pressed, or the mouse with its button held.

use std::sync::OnceLock;
use std::time::Instant;

use image::{RgbImage, RgbaImage};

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

/// A fixed number in 0..1 for flake `n`: the whole sky is a function of time and keeps no state.
fn chance(n: u32) -> f32 {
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
fn wind(seconds: f32) -> f32 {
    GUSTS.iter().map(|(speed, strength, phase)| strength * (seconds * speed + phase).sin()).sum()
}

/// How far that wind has carried a flake by now: its integral.
fn carried(seconds: f32) -> f32 {
    GUSTS.iter().map(|(speed, strength, phase)| -strength / speed * (seconds * speed + phase).cos()).sum()
}

/// Paints the snow of the moment `seconds` over the picture.
pub fn fall(image: &mut RgbImage, seconds: f32) {
    let (width, height) = (image.width() as f32, image.height() as f32);
    let scale = height / REFERENCE;
    for (depth, layer) in LAYERS.iter().enumerate() {
        for i in 0..layer.count {
            let seed = (depth * 10_000 + i * 8) as u32;
            let radius = (layer.radius * scale * (0.8 + 0.4 * chance(seed))).max(1.0);
            let speed = layer.speed * (0.8 + 0.4 * chance(seed + 1));
            // A flake glides from side to side like a leaf, and falls slowest at the ends of the swing,
            // where it lies flattest on the air.
            let phase = seconds * (0.5 + 0.5 * chance(seed + 3)) + chance(seed + 4) * std::f32::consts::TAU;
            let glide = layer.sway * scale * phase.sin();
            let lift = layer.sway * scale * 0.22 * (2.0 * phase).sin();
            // Past both edges, so a flake neither pops up nor vanishes; the near ones feel the wind more, as they fall faster.
            let (across, down) = (width + 6.0 * radius, height + 6.0 * radius);
            let y = (chance(seed + 2) * down + seconds * speed * height + lift).rem_euclid(down) - 3.0 * radius;
            let x = (chance(seed + 5) * across + glide + carried(seconds) * speed * height * 0.9).rem_euclid(across) - 3.0 * radius;
            let turn = chance(seed + 6) * std::f32::consts::TAU + 0.5 * phase.cos() + seconds * (chance(seed + 7) - 0.5) * 0.4;
            let tilt = 0.80 + 0.20 * (phase * 0.7 + chance(seed + 1) * 9.0).sin();
            flake(image, (x, y), radius, (turn, tilt), layer, scale);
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

fn flake(image: &mut RgbImage, (x, y): (f32, f32), radius: f32, (turn, tilt): (f32, f32), layer: &Layer, scale: f32) {
    let (width, height) = (image.width() as i32, image.height() as i32);
    let (sin, cos) = turn.sin_cos();
    let (thick, blur) = (layer.thick * scale, (layer.blur * scale).max(0.7));
    let reach = radius * 1.35 + blur;
    for py in ((y - reach).floor() as i32).max(0)..((y + reach).ceil() as i32).min(height) {
        for px in ((x - reach).floor() as i32).max(0)..((x + reach).ceil() as i32).min(width) {
            let (dx, dy) = (px as f32 + 0.5 - x, py as f32 + 0.5 - y);
            // Seen at an angle, the flake is narrower across its tilt.
            let (u, v) = ((dx * cos + dy * sin) / tilt, dy * cos - dx * sin);
            let ice = 1.0 - ((distance(layer.shape, u, v, radius) - thick) / blur).clamp(0.0, 1.0);
            let glow = (1.0 - dx.hypot(dy) / reach).max(0.0) * GLOW;
            let cover = (ice * ice * (3.0 - 2.0 * ice) + glow).min(1.0) * layer.light;
            for (channel, cold) in image.get_pixel_mut(px as u32, py as u32).0.iter_mut().zip(ICE) {
                *channel = (*channel as f32 + (cold - *channel as f32).max(0.0) * cover) as u8;
            }
        }
    }
}

/// Lengths below are in cells of the screen, times in seconds.
/// The full height of a drift.
const DRIFT_HEIGHT: f32 = 0.42;
/// How fast it gathers towards its full height, and how fast a heap above that settles.
const GATHER_TIME: f32 = 100.0;
const SETTLE_TIME: f32 = 25.0;
/// Room above a card and at its sides: for the drift and for the snow the broom throws.
const ROOM_ABOVE: f32 = 2.2;
const ROOM_BESIDE: f32 = 2.0;
/// The drift is a row of columns of snow, this many to a cell.
const PER_CELL: f32 = 4.0;
/// The steepest slope snow holds; anything steeper slides.
const REPOSE: f32 = 0.8;
/// The share of a column the broom throws up; the rest it pushes on.
const THROWN: f32 = 0.10;
/// The share of the thrown snow that goes off the card, before the glass; the rest may settle on it again.
const SWEPT_OFF: f32 = 0.8;
/// How far one key press moves the broom, as a share of the card, and how many cells a second it can go.
const STROKE: f32 = 0.09;
const BROOM_SPEED: f32 = 34.0;
/// Strokes waiting for the broom, at most: fast typing must not leave it sweeping for long after.
const STROKES_AHEAD: f32 = 0.5;
/// A mouse still for this long has lifted its broom.
const HAND_REST: f32 = 0.25;
const GRAVITY: f32 = 15.0;
const STEP: f32 = 1.0 / 120.0;
/// The longest stretch played through after a pause.
const MAX_CATCH_UP: f32 = 0.25;
const GRAIN: f32 = 0.005;
const GRAIN_LIFE: f32 = 2.4;
const MAX_GRAINS: usize = 900;

/// Pixels a card's picture gains at each side and above the card.
pub fn drift_room(cell_height: u32) -> (u32, u32) {
    ((cell_height as f32 * ROOM_BESIDE).ceil() as u32, (cell_height as f32 * ROOM_ABOVE).ceil() as u32)
}

/// The height snow gathers to at `x` on a card `across` wide: none at the corners, uneven in between.
fn full_height(x: f32, across: f32) -> f32 {
    let shoulder = (x.min(across - x) / 2.5).clamp(0.0, 1.0);
    let hills = 0.66 + 0.2 * (x / 2.9).sin() + 0.14 * (x / 1.13 + 1.7).sin();
    DRIFT_HEIGHT * hills * shoulder * (2.0 - shoulder)
}

/// A pinch of snow in the air. Its size decides how it flies: powder hangs and goes with the wind, a clump drops.
struct Grain {
    x: f32,
    /// Above the card's upper edge.
    y: f32,
    speed: (f32, f32),
    /// Its area on the picture, which is also how much snow it is.
    snow: f32,
    age: f32,
    /// Thrown towards the viewer: falls before the glass instead of back on the edge.
    front: bool,
}

struct Hand {
    at: f32,
    goal: f32,
    rested: f32,
}

/// The snow lying on one card, and what the broom has put in the air.
pub struct Drift {
    /// The card's width.
    across: f32,
    columns: Vec<f32>,
    grains: Vec<Grain>,
    /// Where the broom of the keys is and where it is going, in card widths. It walks to the right edge
    /// and back, so both only grow, and `place` folds them onto the card.
    broom: f32,
    goal: f32,
    broom_speed: f32,
    /// The mouse's broom while its button is held: where it is, where the hand is, and since when it rests.
    hand: Option<Hand>,
    /// The column the broom stands in and the way it goes: a wall the heap before it cannot slide back through.
    wall: Option<(usize, i32)>,
    played: Instant,
    seed: u32,
}

impl Drift {
    pub fn new(across: f32, now: Instant) -> Self {
        let columns = vec![0.0; Self::count(across)];
        Drift { across, columns, grains: Vec::new(), broom: 0.0, goal: 0.0, broom_speed: 0.0, hand: None, wall: None, played: now, seed: 0 }
    }

    fn count(across: f32) -> usize {
        ((across * PER_CELL).round() as usize).max(4)
    }

    fn luck(&mut self) -> f32 {
        self.seed = self.seed.wrapping_add(1);
        chance(self.seed)
    }

    /// The card changed its width: the same snow over the new one.
    fn resize(&mut self, across: f32) {
        let count = Self::count(across);
        if count != self.columns.len() {
            let last = (self.columns.len() - 1) as f32;
            self.columns = (0..count).map(|i| self.columns[(i as f32 / (count - 1) as f32 * last).round() as usize]).collect();
        }
        self.across = across;
    }

    /// A key was pressed: one more stroke of the broom.
    pub fn stroke(&mut self) {
        self.goal = (self.goal + STROKE).min(self.broom + STROKES_AHEAD);
    }

    /// The mouse went from one place to another (0..1 of the card's width) with its button held. The
    /// broom follows the hand between frames, so a quick move sweeps all it passed.
    pub fn sweep(&mut self, from: f32, to: f32) {
        match &mut self.hand {
            Some(hand) if (hand.goal - from).abs() * self.across < 4.0 => (hand.goal, hand.rested) = (to, 0.0),
            _ => self.hand = Some(Hand { at: from, goal: to, rested: 0.0 }),
        }
    }

    /// The card was thrown down from under its snow: most of it stays in the air.
    pub fn shake(&mut self) {
        for i in 0..self.columns.len() {
            let snow = self.columns[i] * 0.85;
            self.columns[i] -= snow;
            self.throw(i, snow / PER_CELL, 0.0, 9.0);
        }
    }

    /// The broom goes over the columns: a part of each flies up, the rest is pushed onto the next one,
    /// so a heap grows before the broom, and over the end of the card it falls.
    fn brush(&mut self, from: f32, to: f32, speed: f32) {
        let last = self.columns.len() as i32 - 1;
        let column = |at: f32| ((at * (last + 1) as f32).floor() as i32).clamp(0, last);
        let (mut i, end) = (column(from), column(to));
        let way = match self.wall {
            _ if to < from => -1,
            _ if to > from => 1,
            Some((_, way)) => way,
            None => 1,
        };
        loop {
            let snow = std::mem::take(&mut self.columns[i as usize]);
            let next = i + way;
            let off = !(0..=last).contains(&next);
            // A fast broom throws more, and a tall heap crumbles.
            let thrown = snow * (THROWN * (0.5 + speed / BROOM_SPEED) + 0.12 * snow.min(1.5));
            self.throw(i as usize, thrown / PER_CELL, way as f32 * speed, speed * 0.35);
            if off {
                self.drop_off(way as f32, (snow - thrown) / PER_CELL, speed);
            } else {
                self.columns[next as usize] += snow - thrown;
            }
            if i == end || off {
                break;
            }
            i = next;
        }
        self.wall = Some((i as usize, way));
    }

    /// Puts snow of a column in the air, split into grains.
    fn throw(&mut self, column: usize, snow: f32, along: f32, up: f32) {
        if snow < GRAIN * 0.04 {
            return;
        }
        let pieces = (snow / GRAIN).ceil().min(7.0);
        let mut share = 0.5;
        for thrown in 0..pieces as usize {
            if self.grains.len() >= MAX_GRAINS {
                // The air is full: the rest stays where it lay.
                self.columns[column] += snow * (1.0 - thrown as f32 / pieces) * PER_CELL;
                return;
            }
            let x = (column as f32 + self.luck()) / PER_CELL;
            let y = self.columns[column] + 0.15 * self.luck();
            let speed = (along * (0.15 + 0.6 * self.luck()) + self.luck() - 0.5, 0.6 + up * self.luck().powi(2) * 1.3);
            let front = self.luck() < SWEPT_OFF;
            // Uneven pinches of the same whole: each pair shares its snow its own way.
            if thrown % 2 == 0 {
                share = 0.15 + 0.7 * self.luck();
            }
            let part = if thrown + 1 == pieces as usize && thrown % 2 == 0 { 1.0 } else if thrown % 2 == 0 { 2.0 * share } else { 2.0 * (1.0 - share) };
            self.grains.push(Grain { x, y, speed, snow: snow / pieces * part, age: 0.0, front });
        }
    }

    /// Clumps pushed over the end of the card.
    fn drop_off(&mut self, way: f32, snow: f32, speed: f32) {
        let mut left = snow;
        while left > GRAIN * 0.2 && self.grains.len() < MAX_GRAINS {
            let piece = left.min(GRAIN * (1.0 + 5.0 * self.luck()));
            left -= piece;
            let x = if way > 0.0 { self.across } else { 0.0 };
            let speed = (way * speed.min(12.0) * (0.15 + 0.35 * self.luck()), 0.6 * self.luck());
            let y = 0.25 * self.luck();
            self.grains.push(Grain { x, y, speed, snow: piece, age: 0.0, front: false });
        }
    }

    /// Plays the time since the last frame.
    fn play(&mut self, now: Instant) {
        let passed = now.saturating_duration_since(self.played).as_secs_f32();
        self.played = now;
        let (gathered, settled) = (1.0 - (-passed / GATHER_TIME).exp(), 1.0 - (-passed / SETTLE_TIME).exp());
        for (i, column) in self.columns.iter_mut().enumerate() {
            let full = full_height((i as f32 + 0.5) / PER_CELL, self.across);
            *column += (full - *column) * if *column < full { gathered } else { settled };
        }
        let wind = wind(clock(now)) * 3.0;
        for _ in 0..(passed.min(MAX_CATCH_UP) / STEP).round() as usize {
            self.wall = None;
            self.walk_broom();
            self.follow_hand();
            self.slide();
            self.fly(wind);
        }
    }

    /// The broom starts and stops softly: an arm moves it.
    fn walk_broom(&mut self) {
        let left = (self.goal - self.broom) * self.across;
        let wanted = (left * 9.0).min(BROOM_SPEED);
        self.broom_speed += (wanted - self.broom_speed) * (STEP * 22.0);
        let next = (self.broom + self.broom_speed.max(0.0) * STEP / self.across).min(self.goal);
        if next - self.broom < 1e-5 {
            return;
        }
        let speed = self.broom_speed.max(3.0);
        if next.floor() > self.broom.floor() {
            // At the turn both halves are swept.
            let edge = place(next.floor());
            self.brush(place(self.broom), edge, speed);
            self.brush(edge, place(next), speed);
        } else {
            self.brush(place(self.broom), place(next), speed);
        }
        self.broom = next;
    }

    fn follow_hand(&mut self) {
        let Some(hand) = &mut self.hand else { return };
        let left = hand.goal - hand.at;
        let speed = (left.abs() * self.across * 30.0).clamp(4.0, 140.0);
        let step = (speed * STEP / self.across).min(left.abs()) * left.signum();
        let from = hand.at;
        hand.at += step;
        hand.rested += STEP;
        let (to, lifted) = (hand.at, hand.rested > HAND_REST);
        // A hand that stopped still holds the broom against the heap, for a moment.
        self.brush(from, to, speed.min(BROOM_SPEED));
        if lifted {
            self.hand = None;
        }
    }

    /// Snow steeper than it can stand slides to the lower side; at the ends of the card, off it.
    fn slide(&mut self) {
        let steepest = REPOSE / PER_CELL;
        // The pair of columns the broom stands between.
        let wall = self.wall.map(|(column, way)| if way > 0 { column } else { column.wrapping_sub(1) });
        for _ in 0..4 {
            for i in 0..self.columns.len() - 1 {
                if wall == Some(i) {
                    continue;
                }
                let step = self.columns[i] - self.columns[i + 1];
                let moved = (step.abs() - steepest).max(0.0) * 0.4 * step.signum();
                self.columns[i] -= moved;
                self.columns[i + 1] += moved;
            }
        }
        for (i, way) in [(0, -1.0), (self.columns.len() - 1, 1.0)] {
            let over = (self.columns[i] - steepest).max(0.0) * 0.4;
            self.columns[i] -= over;
            self.drop_off(way, over / PER_CELL, 2.0);
        }
    }

    fn fly(&mut self, wind: f32) {
        let mut grains = std::mem::take(&mut self.grains);
        grains.retain_mut(|grain| {
            // The smaller the grain, the more the air holds it: it ends up falling at gravity / hold.
            let hold = (0.36 / grain.snow.sqrt()).clamp(2.2, 11.0);
            grain.speed.0 += (wind - grain.speed.0) * hold * STEP;
            grain.speed.1 -= (GRAVITY + grain.speed.1 * hold) * STEP;
            grain.x += grain.speed.0 * STEP;
            grain.y += grain.speed.1 * STEP;
            grain.age += STEP;
            let over = !grain.front && (0.0..self.across).contains(&grain.x);
            if over && grain.speed.1 < 0.0 {
                let column = ((grain.x * PER_CELL) as usize).min(self.columns.len() - 1);
                if grain.y <= self.columns[column] {
                    // A pinch falls apart on landing.
                    let last = self.columns.len() - 1;
                    for (at, part) in [(column.saturating_sub(1), 0.3), (column, 0.4), ((column + 1).min(last), 0.3)] {
                        self.columns[at] += grain.snow * PER_CELL * part;
                    }
                    return false;
                }
            }
            grain.age < GRAIN_LIFE
        });
        self.grains = grains;
    }

    /// The height at pixel `x`, between the columns too.
    fn depth(&self, x: f32, cell: f32) -> f32 {
        let last = (self.columns.len() - 1) as f32;
        let at = (x / cell * PER_CELL - 0.5).clamp(0.0, last);
        let (left, share) = (at as usize, at.fract());
        let right = (left + 1).min(self.columns.len() - 1);
        (self.columns[left] * (1.0 - share) + self.columns[right] * share) * cell
    }

    /// The card with its snow: `drift_room` wider at each side and taller above than the card alone.
    pub fn cover(&mut self, card: &RgbaImage, cell_height: u32, radius: f32, now: Instant) -> RgbaImage {
        let (width, height) = card.dimensions();
        let (beside, above) = drift_room(cell_height);
        let cell = cell_height as f32;
        self.resize(width as f32 / cell);
        self.play(now);
        let mut out = RgbaImage::new(width + 2 * beside, height + above);
        let row = out.width() as usize * 4;
        for (y, from) in card.as_raw().chunks_exact(width as usize * 4).enumerate() {
            let start = (above as usize + y) * row + beside as usize * 4;
            out.as_mut()[start..start + from.len()].copy_from_slice(from);
        }
        for x in 0..width {
            let middle = x as f32 + 0.5;
            let depth = self.depth(middle, cell);
            if depth < 0.05 {
                continue;
            }
            // Where the card's rounded edge is in this column.
            let inset = (radius - middle.min(width as f32 - middle)).max(0.0);
            let edge = above as f32 + radius - (radius * radius - inset * inset).max(0.0).sqrt();
            let crest = (edge - depth).max(0.0);
            for y in crest as u32..((edge + 1.0).ceil() as u32).min(height + above) {
                // One pixel past the edge, so no seam shows between the snow and the glass.
                let cover = (y as f32 + 1.0 - crest).min(edge + 1.0 - y as f32).clamp(0.0, 1.0);
                // Moonlight comes from above: bright at the crest, blue in the shade below.
                let shade = ((y as f32 - crest) / (cell * DRIFT_HEIGHT)).clamp(0.0, 1.0);
                lay(&mut out.get_pixel_mut(beside + x, y).0, [224.0 - 84.0 * shade, 232.0 - 74.0 * shade, 246.0 - 50.0 * shade], cover);
            }
        }
        for grain in &self.grains {
            let fade = (2.0 * (1.0 - grain.age / GRAIN_LIFE)).min(1.0);
            // Powder is a loose cloud: larger and thinner than the snow in it.
            let size = (grain.snow / std::f32::consts::PI).sqrt() * cell * 1.4;
            pinch(&mut out, beside as f32 + grain.x * cell, above as f32 - grain.y * cell, size, 0.7 * fade);
        }
        out
    }
}

/// The broom's walk folded onto the card: 0 to 1 and back again.
fn place(walk: f32) -> f32 {
    1.0 - (walk.rem_euclid(2.0) - 1.0).abs()
}

fn pinch(image: &mut RgbaImage, x: f32, y: f32, radius: f32, light: f32) {
    let reach = radius + 1.0;
    let (width, height) = (image.width() as i32, image.height() as i32);
    for py in ((y - reach).floor() as i32).max(0)..((y + reach).ceil() as i32).min(height) {
        for px in ((x - reach).floor() as i32).max(0)..((x + reach).ceil() as i32).min(width) {
            let away = (px as f32 + 0.5 - x).hypot(py as f32 + 0.5 - y);
            lay(&mut image.get_pixel_mut(px as u32, py as u32).0, [214.0, 230.0, 252.0], (1.0 - away / reach).max(0.0) * light);
        }
    }
}

/// Puts an opaque colour over a pixel that may itself be see-through.
fn lay(pixel: &mut [u8; 4], colour: [f32; 3], cover: f32) {
    let under = pixel[3] as f32 / 255.0 * (1.0 - cover);
    let alpha = cover + under;
    if alpha <= 0.0 {
        return;
    }
    for (channel, new) in pixel.iter_mut().zip(colour) {
        *channel = ((new * cover + *channel as f32 * under) / alpha) as u8;
    }
    pixel[3] = (alpha * 255.0) as u8;
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Duration;

    const LONG: Duration = Duration::from_secs(1000);
    const FRAME: Duration = Duration::from_millis(40);

    /// A card 30 cells wide with all the snow it gathers.
    fn deep() -> (Drift, Instant) {
        let start = Instant::now();
        let mut drift = Drift::new(30.0, start);
        drift.play(start + LONG);
        (drift, start + LONG)
    }

    fn lying(drift: &Drift) -> f32 {
        drift.columns.iter().sum::<f32>() / PER_CELL
    }

    fn flying(drift: &Drift) -> f32 {
        drift.grains.iter().map(|grain| grain.snow).sum()
    }

    #[test]
    fn snow_lights_the_picture_moves_and_fits_any_size() {
        let night = RgbImage::from_pixel(320, 180, image::Rgb([10, 14, 24]));
        let at = |seconds: f32| {
            let mut picture = night.clone();
            fall(&mut picture, seconds);
            picture
        };
        assert_ne!(at(0.0), night);
        assert_ne!(at(0.0), at(0.5));
        assert_eq!(at(3.0), at(3.0));
        assert!(at(1.0).pixels().zip(night.pixels()).all(|(snow, dark)| snow.0[0] >= dark.0[0]), "snow only lightens the night");
        fall(&mut RgbImage::new(1, 1), 100_000.0);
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

    #[test]
    fn a_drift_gathers_to_its_height_and_leaves_the_corners_bare() {
        let start = Instant::now();
        let mut drift = Drift::new(30.0, start);
        assert_eq!(lying(&drift), 0.0);
        drift.play(start + Duration::from_secs(20));
        let early = lying(&drift);
        drift.play(start + LONG);
        assert!(early > 0.0 && lying(&drift) > 3.0 * early);
        assert!(drift.columns.iter().all(|column| (0.0..=DRIFT_HEIGHT).contains(column)));
        assert!(drift.columns[0] < 0.1);
    }

    #[test]
    fn a_covered_card_keeps_its_own_picture_under_the_snow() {
        let card = RgbaImage::from_pixel(600, 60, image::Rgba([12, 20, 36, 255]));
        let start = Instant::now();
        let mut drift = Drift::new(30.0, start);
        let bare = drift.cover(&card, 20, 12.0, start);
        let (beside, above) = drift_room(20);
        assert_eq!(bare.dimensions(), (600 + 2 * beside, 60 + above));
        assert_eq!(bare.get_pixel(300, above - 2).0[3], 0, "above the card there is nothing until snow lies there");
        let snowy = drift.cover(&card, 20, 12.0, start + LONG);
        assert!(snowy.get_pixel(300, above - 1).0[0] > 120, "snow stands on the edge");
        assert_eq!(snowy.get_pixel(300, above + 3).0, [12, 20, 36, 255], "and not on the text");
    }

    #[test]
    fn the_broom_pushes_a_heap_throws_powder_and_loses_no_snow() {
        let (mut drift, _) = deep();
        let before = lying(&drift);
        drift.brush(0.3, 0.6, 20.0);
        let at = |drift: &Drift, share: f32| drift.columns[(share * drift.columns.len() as f32) as usize];
        assert_eq!(at(&drift, 0.45), 0.0);
        assert!(at(&drift, 0.61) > 1.5 * DRIFT_HEIGHT, "what was swept is a heap before the broom");
        assert!(drift.grains.iter().filter(|grain| grain.speed.0 > 0.0).count() * 2 > drift.grains.len(), "powder flies the way the broom goes");
        assert!((lying(&drift) + flying(&drift) - before).abs() < 0.01 * before);
    }

    #[test]
    fn the_hand_leaves_a_clean_edge_behind_however_the_mouse_reports_it() {
        let (mut drift, mut now) = deep();
        for step in 0..10 {
            let at = 0.2 + step as f32 * 0.05;
            drift.sweep(at, at + 0.05);
            now += FRAME;
            drift.play(now);
        }
        let count = drift.columns.len() as f32;
        let behind = &drift.columns[(0.25 * count) as usize..(0.55 * count) as usize];
        // Powder comes down there too, so it is not bare to the last grain.
        assert!(behind.iter().sum::<f32>() / (behind.len() as f32) < 0.15 * DRIFT_HEIGHT, "{behind:?}");
        assert!(drift.columns.iter().copied().fold(0.0, f32::max) > DRIFT_HEIGHT, "the heap stands before the broom");
        (0..10).for_each(|_| {
            now += FRAME;
            drift.play(now);
        });
        assert!(drift.hand.is_none(), "a resting hand lifts the broom");
    }

    #[test]
    fn a_heap_slides_until_it_can_stand() {
        let (mut drift, _) = deep();
        drift.brush(0.3, 0.6, 20.0);
        drift.wall = None;
        let (before, highest) = (lying(&drift), drift.columns.iter().copied().fold(0.0, f32::max));
        (0..240).for_each(|_| drift.slide());
        assert!(drift.columns.iter().copied().fold(0.0, f32::max) < 0.7 * highest);
        assert!(drift.columns.windows(2).all(|pair| (pair[0] - pair[1]).abs() < 1.1 * REPOSE / PER_CELL));
        assert!((lying(&drift) - before).abs() < 0.01 * before);
    }

    #[test]
    fn snow_pushed_over_the_end_falls_and_powder_comes_down_slower_than_a_clump() {
        let (mut drift, _) = deep();
        drift.brush(0.5, 1.0, 20.0);
        assert!(drift.grains.iter().any(|grain| grain.x >= drift.across), "over the edge");
        let grain = |snow| Grain { x: 40.0, y: 5.0, speed: (0.0, 0.0), snow, age: 0.0, front: false };
        drift.grains = vec![grain(0.001), grain(0.02)];
        (0..60).for_each(|_| drift.fly(0.0));
        assert!(drift.grains[1].y < drift.grains[0].y && drift.grains[0].y < 5.0);
        (0..600).for_each(|_| drift.fly(0.0));
        assert!(drift.grains.is_empty());
    }

    #[test]
    fn every_key_is_a_stroke_and_the_broom_walks_to_the_edge_and_back() {
        let (mut drift, mut now) = deep();
        drift.stroke();
        for _ in 0..40 {
            now += FRAME;
            drift.play(now);
        }
        assert!((drift.broom - STROKE).abs() < 0.01, "{}", drift.broom);
        assert!(drift.columns[4] < 0.1 && drift.columns[60] > 0.15);
        (0..200).for_each(|_| drift.stroke());
        assert!(drift.goal <= drift.broom + STROKES_AHEAD, "fast typing does not pile strokes up");
        assert_eq!([place(0.0), place(1.0), place(1.75), place(2.0)], [0.0, 1.0, 0.25, 0.0]);
    }

    #[test]
    fn a_shaken_card_throws_its_snow_into_the_air() {
        let (mut drift, _) = deep();
        let before = lying(&drift);
        drift.shake();
        assert!(lying(&drift) < 0.2 * before && flying(&drift) > 0.5 * before);
    }
}
