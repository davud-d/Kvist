// The snow lying on the cards, and the broom that sweeps it: a stroke for every key pressed, or the mouse with
// its button held. It is a layer of its own above the glass, simulated and drawn on its own thread at the
// interface's full frame rate, whatever the backdrop's video is doing.

use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, RecvTimeoutError, Sender};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use image::RgbaImage;

use crate::flakes::{chance, clock, wind};

/// A card snow lies on, in pixels.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Card {
    pub slot: u32,
    pub width: u32,
    pub cell: u32,
    pub radius: f32,
}

pub enum Order {
    /// The cards on the screen now.
    Cards(Vec<Card>),
    Strokes(u32, usize),
    Sweep(u32, f32, f32),
    Shake(u32),
    /// A flake came down: the card, the share of its width, the radius in pixels.
    Land(u32, f32, f32),
}

/// The snow of one card, ready to be shown.
pub struct Layer {
    pub card: Card,
    pub image: RgbaImage,
    /// The height of the snow from left to right, in pixels.
    pub crest: Vec<f32>,
}

/// While nothing moves, the snow only gathers: this often is enough.
const CALM_FRAME: Duration = Duration::from_millis(250);

/// The thread the snow lives on.
pub struct Snow {
    orders: Sender<Order>,
    /// The newest layers not yet shown.
    layers: Arc<Mutex<HashMap<u32, Layer>>>,
    moving: Arc<AtomicBool>,
}

impl Snow {
    pub fn start(period: Duration) -> Self {
        let (orders, inbox) = mpsc::channel();
        let layers = Arc::new(Mutex::new(HashMap::new()));
        let moving = Arc::new(AtomicBool::new(false));
        let (ready, busy) = (Arc::clone(&layers), Arc::clone(&moving));
        thread::spawn(move || {
            let mut drifts: Vec<(Card, Drift)> = Vec::new();
            let mut drawn = Instant::now();
            loop {
                let due = drawn + if busy.load(Ordering::Relaxed) { period } else { CALM_FRAME };
                match inbox.recv_timeout(due.saturating_duration_since(Instant::now())) {
                    Ok(order) => {
                        obey(&mut drifts, order);
                        inbox.try_iter().for_each(|order| obey(&mut drifts, order));
                        // An order starts something: the next frame is a period after the last, not a calm one.
                        busy.store(true, Ordering::Relaxed);
                        if drawn + period > Instant::now() {
                            continue;
                        }
                    }
                    Err(RecvTimeoutError::Timeout) => {}
                    Err(RecvTimeoutError::Disconnected) => return,
                }
                drawn = Instant::now();
                let made: Vec<Layer> = thread::scope(|scope| {
                    let tasks: Vec<_> = drifts.iter_mut().map(|(card, drift)| scope.spawn(|| drift.layer(*card, drawn))).collect();
                    tasks.into_iter().map(|task| task.join().expect("drawing snow does not panic")).collect()
                });
                busy.store(drifts.iter().any(|(_, drift)| drift.moving()), Ordering::Relaxed);
                let mut ready = ready.lock().expect("snow layers lock");
                ready.extend(made.into_iter().map(|layer| (layer.card.slot, layer)));
            }
        });
        Snow { orders, layers, moving }
    }

    pub fn order(&self, order: Order) {
        // The thread ends only with this handle.
        let _ = self.orders.send(order);
    }

    /// The layers drawn since the last call.
    pub fn take(&self) -> Vec<Layer> {
        self.layers.lock().expect("snow layers lock").drain().map(|(_, layer)| layer).collect()
    }

    pub fn moving(&self) -> bool {
        self.moving.load(Ordering::Relaxed)
    }
}

fn obey(drifts: &mut Vec<(Card, Drift)>, order: Order) {
    let mut on = |slot: u32, act: &mut dyn FnMut(&mut Drift, Card)| {
        if let Some((card, drift)) = drifts.iter_mut().find(|(card, _)| card.slot == slot) {
            act(drift, *card);
        }
    };
    match order {
        Order::Cards(cards) => {
            drifts.retain(|(old, _)| cards.iter().any(|card| card.slot == old.slot));
            for card in cards {
                match drifts.iter_mut().find(|(old, _)| old.slot == card.slot) {
                    Some((old, _)) => *old = card,
                    None => drifts.push((card, Drift::new(card.width as f32 / card.cell as f32, Instant::now()))),
                }
            }
        }
        Order::Strokes(slot, count) => on(slot, &mut |drift, _| (0..count).for_each(|_| drift.stroke())),
        Order::Sweep(slot, from, to) => on(slot, &mut |drift, _| drift.sweep(from, to)),
        Order::Shake(slot) => on(slot, &mut |drift, _| drift.shake()),
        Order::Land(slot, at, radius) => on(slot, &mut |drift, card| drift.land(at, radius / card.cell as f32)),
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
/// How far below the edge the falling snow is seen before it is gone.
const ROOM_BELOW: f32 = 6.0;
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
/// After the broom has stopped the heaps still slide for this long.
const UNREST: f32 = 1.2;
/// How much of a flake's round is snow on the card.
const FLAKE_SNOW: f32 = 0.10;

/// How far a card's layer of snow reaches beyond its upper corners, in pixels: to each side, and up.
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
    /// Seconds since something last disturbed the snow.
    rest: f32,
    seed: u32,
}

impl Drift {
    pub fn new(across: f32, now: Instant) -> Self {
        let columns = vec![0.0; Self::count(across)];
        Drift { across, columns, grains: Vec::new(), broom: 0.0, goal: 0.0, broom_speed: 0.0, hand: None, wall: None, played: now, rest: UNREST, seed: 0 }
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

    /// Something in it moves faster than snow gathers.
    fn moving(&self) -> bool {
        self.rest < UNREST || !self.grains.is_empty() || self.hand.is_some() || self.goal - self.broom > 1e-3
    }

    /// A flake with this radius became a part of the snow: a low mound as wide as itself.
    fn land(&mut self, at: f32, radius: f32) {
        let last = self.columns.len() as i32 - 1;
        let middle = (at * last as f32).round() as i32;
        let half = ((radius * PER_CELL).round() as i32).max(1);
        let share = std::f32::consts::PI * radius * radius * FLAKE_SNOW * PER_CELL / ((half + 1) * (half + 1)) as f32;
        for away in -half..=half {
            self.columns[(middle + away).clamp(0, last) as usize] += share * (half + 1 - away.abs()) as f32;
        }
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
        self.rest = 0.0;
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
        self.rest += passed;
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
            grain.age < GRAIN_LIFE && grain.y > -ROOM_BELOW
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

    /// The snow of `card` a moment later, as a see-through picture around the card's upper edge (see `drift_room`).
    fn layer(&mut self, card: Card, now: Instant) -> Layer {
        let Card { width, cell: cell_height, radius, .. } = card;
        let (beside, above) = drift_room(cell_height);
        let cell = cell_height as f32;
        self.resize(width as f32 / cell);
        self.play(now);
        let mut out = RgbaImage::new(width + 2 * beside, above + (cell * ROOM_BELOW) as u32);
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
            for y in crest as u32..((edge + 1.0).ceil() as u32).min(out.height()) {
                // One pixel past the edge, so no seam shows between the snow and the glass.
                let cover = (y as f32 + 1.0 - crest).min(edge + 1.0 - y as f32).clamp(0.0, 1.0);
                // Moonlight comes from above: bright at the crest, blue in the shade below.
                let shade = ((y as f32 - crest) / (cell * DRIFT_HEIGHT)).clamp(0.0, 1.0);
                lay(&mut out.get_pixel_mut(beside + x, y).0, [224.0 - 84.0 * shade, 232.0 - 74.0 * shade, 246.0 - 50.0 * shade], cover);
            }
        }
        for grain in &self.grains {
            let fade = (2.0 * (1.0 - grain.age / GRAIN_LIFE)).min((grain.y + ROOM_BELOW) / 2.0).clamp(0.0, 1.0);
            // Powder is a loose cloud: larger and thinner than the snow in it.
            let size = (grain.snow / std::f32::consts::PI).sqrt() * cell * 1.4;
            pinch(&mut out, beside as f32 + grain.x * cell, above as f32 - grain.y * cell, size, 0.7 * fade);
        }
        Layer { card, image: out, crest: self.columns.iter().map(|column| column * cell).collect() }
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

    const CARD: Card = Card { slot: 6, width: 600, cell: 20, radius: 12.0 };

    #[test]
    fn the_layer_holds_the_snow_on_the_edge_and_leaves_the_card_clear() {
        let start = Instant::now();
        let mut drift = Drift::new(30.0, start);
        let (beside, above) = drift_room(20);
        let bare = drift.layer(CARD, start).image;
        assert_eq!(bare.width(), 600 + 2 * beside);
        assert_eq!(bare.get_pixel(300, above - 2).0[3], 0, "nothing until snow lies there");
        let snowy = drift.layer(CARD, start + LONG);
        assert!(snowy.image.get_pixel(300, above - 1).0[3] > 200, "snow stands on the edge");
        assert_eq!(snowy.image.get_pixel(300, above + 3).0[3], 0, "and not on the text");
        assert!(snowy.crest.iter().any(|height| *height > 4.0));
    }

    #[test]
    fn a_flake_adds_a_mound_where_it_came_down() {
        let (mut drift, _) = deep();
        let (before, middle) = (lying(&drift), drift.columns[60]);
        drift.land(0.5, 0.5);
        assert!(drift.columns[60] > middle && lying(&drift) > before);
        drift.land(1.0, 0.5);
        drift.land(0.0, 0.5);
    }

    #[test]
    fn the_thread_draws_fast_while_the_snow_moves_and_rests_after() {
        let snow = Snow::start(Duration::from_millis(10));
        snow.order(Order::Cards(vec![CARD]));
        snow.order(Order::Land(6, 0.5, 40.0));
        snow.order(Order::Sweep(6, 0.3, 0.6));
        thread::sleep(Duration::from_millis(120));
        assert!(snow.moving());
        assert_eq!(snow.take().len(), 1, "only the newest layer of a card is kept");
        thread::sleep(Duration::from_secs(4));
        assert!(!snow.moving());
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
