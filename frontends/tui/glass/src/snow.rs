// Snow in the forest. The flakes fall inside the backdrop picture, before it is blurred, so behind the
// glass they are frosted like everything else there and never cross the text. What has fallen lies on
// the upper edge of the cards as a slowly growing drift.

use image::{RgbImage, RgbaImage};

/// The height the sizes and speeds below are given for: the backdrop's own.
const REFERENCE: f32 = 540.0;

struct Layer {
    count: usize,
    /// Radius in backdrop pixels.
    radius: f32,
    /// Heights of the picture a second.
    speed: f32,
    /// Sideways swing, in backdrop pixels.
    sway: f32,
    light: f32,
}

/// From the far trees to right before the lens; the nearest are out of focus: large and faint.
const LAYERS: [Layer; 4] = [
    Layer { count: 150, radius: 0.9, speed: 0.045, sway: 4.0, light: 0.42 },
    Layer { count: 80, radius: 1.5, speed: 0.075, sway: 8.0, light: 0.62 },
    Layer { count: 34, radius: 2.5, speed: 0.12, sway: 14.0, light: 0.72 },
    Layer { count: 9, radius: 7.0, speed: 0.19, sway: 26.0, light: 0.20 },
];
/// Moonlit, not paper white.
const FLAKE: [f32; 3] = [226.0, 234.0, 248.0];

/// A fixed number in 0..1 for flake `n`: the whole sky is a function of time and keeps no state.
fn chance(n: u32) -> f32 {
    let mut h = n.wrapping_mul(0x9E37_79B9) ^ 0x5BF0_3635;
    h = (h ^ (h >> 15)).wrapping_mul(0x85EB_CA6B);
    h = (h ^ (h >> 13)).wrapping_mul(0xC2B2_AE35);
    ((h ^ (h >> 16)) >> 8) as f32 / 16_777_216.0
}

/// Paints the snow of the moment `seconds` over the picture.
pub fn fall(image: &mut RgbImage, seconds: f32) {
    let (width, height) = (image.width() as f32, image.height() as f32);
    let scale = height / REFERENCE;
    for (depth, layer) in LAYERS.iter().enumerate() {
        for i in 0..layer.count {
            let seed = (depth * 10_000 + i * 6) as u32;
            let radius = (layer.radius * scale * (0.75 + 0.5 * chance(seed))).max(0.6);
            let speed = layer.speed * (0.8 + 0.4 * chance(seed + 1));
            // Past both edges, so a flake neither pops up nor vanishes.
            let y = (chance(seed + 2) + seconds * speed).fract() * (height + 4.0 * radius) - 2.0 * radius;
            let swing = (seconds * (0.35 + 0.4 * chance(seed + 3)) + chance(seed + 4) * std::f32::consts::TAU).sin();
            let x = chance(seed + 5) * width + swing * layer.sway * scale;
            flake(image, x, y, radius, layer.light);
        }
    }
}

/// One soft round flake, mixed in by its light.
fn flake(image: &mut RgbImage, x: f32, y: f32, radius: f32, light: f32) {
    let (width, height) = (image.width() as i32, image.height() as i32);
    let reach = radius + 1.0;
    for py in ((y - reach).floor() as i32).max(0)..((y + reach).ceil() as i32).min(height) {
        for px in ((x - reach).floor() as i32).max(0)..((x + reach).ceil() as i32).min(width) {
            let distance = ((px as f32 + 0.5 - x).powi(2) + (py as f32 + 0.5 - y).powi(2)).sqrt();
            let cover = ((reach - distance) / (0.6 * radius + 1.0)).clamp(0.0, 1.0) * light;
            for (channel, white) in image.get_pixel_mut(px as u32, py as u32).0.iter_mut().zip(FLAKE) {
                *channel = (*channel as f32 + (white - *channel as f32) * cover) as u8;
            }
        }
    }
}

/// How long a drift grows, in seconds.
const DRIFT_TIME: f32 = 240.0;
/// The full height of a drift, as a share of a cell's.
const DRIFT_HEIGHT: f32 = 0.42;

/// Rows a card's picture gains above the card, for the drift to stand in.
pub fn drift_room(cell_height: u32) -> u32 {
    (cell_height as f32 * DRIFT_HEIGHT).ceil() as u32
}

/// The height of the drift at pixel `x` of a card, `age` seconds after the card appeared: nothing at
/// the corners, uneven in between, quick at first and then ever slower.
fn drift(x: f32, width: f32, cell_height: f32, age: f32) -> f32 {
    let grown = 1.0 - (1.0 - (age / DRIFT_TIME).clamp(0.0, 1.0)).powi(2);
    let shoulder = (x.min(width - x) / (cell_height * 2.5)).clamp(0.0, 1.0);
    let hills = 0.66 + 0.2 * (x / (cell_height * 2.9)).sin() + 0.14 * (x / (cell_height * 1.13) + 1.7).sin();
    cell_height * DRIFT_HEIGHT * grown * hills * shoulder * (2.0 - shoulder)
}

/// The card with its drift lying on the upper edge, `drift_room` rows taller than the card alone.
pub fn cover(card: &RgbaImage, cell_height: u32, radius: f32, age: f32) -> RgbaImage {
    let (width, height) = card.dimensions();
    let room = drift_room(cell_height);
    let mut out = RgbaImage::new(width, height + room);
    out.as_mut()[(room * width * 4) as usize..].copy_from_slice(card.as_raw());
    for x in 0..width {
        let middle = x as f32 + 0.5;
        let depth = drift(middle, width as f32, cell_height as f32, age);
        if depth < 0.05 {
            continue;
        }
        // Where the card's rounded edge is in this column.
        let inset = (radius - middle.min(width as f32 - middle)).max(0.0);
        let edge = room as f32 + radius - (radius * radius - inset * inset).max(0.0).sqrt();
        let crest = edge - depth;
        for y in crest.floor() as u32..((edge + 1.0).ceil() as u32).min(height + room) {
            // One pixel past the edge, so no seam shows between the snow and the glass.
            let cover = (y as f32 + 1.0 - crest).min(edge + 1.0 - y as f32).clamp(0.0, 1.0);
            // Moonlight comes from above: bright at the crest, blue in the shade below.
            let shade = ((y as f32 - crest) / (cell_height as f32 * DRIFT_HEIGHT)).clamp(0.0, 1.0);
            lay(&mut out.get_pixel_mut(x, y).0, [224.0 - 84.0 * shade, 232.0 - 74.0 * shade, 246.0 - 50.0 * shade], cover);
        }
    }
    out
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
    fn a_drift_grows_to_its_height_and_leaves_the_corners_bare() {
        let middle = |age: f32| drift(300.0, 600.0, 20.0, age);
        assert_eq!(middle(0.0), 0.0);
        assert!(middle(20.0) < middle(100.0) && middle(100.0) < middle(DRIFT_TIME));
        assert_eq!(middle(DRIFT_TIME), middle(DRIFT_TIME * 10.0));
        assert!((0..600).all(|x| (0.0..=20.0 * DRIFT_HEIGHT).contains(&drift(x as f32, 600.0, 20.0, 1e6))));
        assert_eq!(drift(0.0, 600.0, 20.0, 1e6), 0.0);
    }

    #[test]
    fn a_covered_card_keeps_its_own_picture_under_the_snow() {
        let card = RgbaImage::from_pixel(200, 60, image::Rgba([12, 20, 36, 255]));
        let bare = cover(&card, 20, 12.0, 0.0);
        let room = drift_room(20);
        assert_eq!(bare.dimensions(), (200, 60 + room));
        assert_eq!(bare.get_pixel(100, 0).0[3], 0, "above the card there is nothing until snow lies there");
        let snowy = cover(&card, 20, 12.0, 1e6);
        assert!(snowy.get_pixel(100, room - 1).0[0] > 120, "snow stands on the edge");
        assert_eq!(snowy.get_pixel(100, room + 3).0, [12, 20, 36, 255], "and not on the text");
    }
}
