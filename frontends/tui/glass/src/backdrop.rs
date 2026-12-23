// Everything drawn in pixels: the photograph fitted to the window, its blurred
// versions, and the glass cards. A card is a crop of the blurred photograph
// under it, tinted night blue, with rounded anti-aliased corners and a thin
// rim of light along the edge, which cells alone cannot draw.

use image::imageops::{self, FilterType};
use std::sync::OnceLock;

use image::{RgbImage, RgbaImage};

use crate::flakes::Sky;

pub const PHOTO: &[u8] = include_bytes!("../assets/backdrop-night-forest.png");

/// How many steps the backdrop takes from sharp to fully blurred.
pub const LEVELS: usize = 4;

pub struct Canvas {
    pub width: u32,
    pub height: u32,
    /// The photograph, untouched apart from fitting the window.
    pub photo: RgbImage,
    /// The photograph darkened towards the top and bottom edges, so text over
    /// it stays readable.
    pub sharp: RgbImage,
    /// What glass shows through: the sharp backdrop, heavily blurred.
    pub frost: RgbImage,
    /// Progressively blurred and darker, for an opened dialog or browser. Made on first use:
    /// most frames of a live backdrop never show them.
    levels: OnceLock<Vec<RgbImage>>,
    /// The small source the levels are blurred from.
    soft: RgbImage,
    /// The photograph rising from black, for the first seconds.
    pub rise: Vec<RgbImage>,
    /// Average colour of the backdrop's border: the terminal's padding around
    /// the cells is painted with it, so the picture has no frame.
    pub edge: [u8; 3],
}

/// Runs `work(first_row, rows)` over horizontal bands of `buf` on several threads, so the load
/// spreads over the cores instead of heating one. Bands are disjoint, so the result is the same
/// as a single pass.
pub(crate) fn par_rows(buf: &mut [u8], row_len: usize, work: impl Fn(usize, &mut [u8]) + Sync) {
    let rows = buf.len() / row_len.max(1);
    let threads = std::thread::available_parallelism().map_or(1, |n| n.get()).clamp(1, 8).min(rows.max(1));
    if threads == 1 {
        return work(0, buf);
    }
    let band = rows.div_ceil(threads);
    std::thread::scope(|scope| {
        for (index, chunk) in buf.chunks_mut(band * row_len).enumerate() {
            let work = &work;
            scope.spawn(move || work(index * band, chunk));
        }
    });
}

impl Canvas {
    /// Blur step `index` (`0..LEVELS`): 0 is the lightest.
    pub fn level(&self, index: usize) -> &RgbImage {
        let levels = self.levels.get_or_init(|| {
            let steps = [(1, 2, 0.93), (1, 3, 0.84), (2, 2, 0.75), (3, 3, 0.66)];
            std::thread::scope(|scope| {
                let tasks: Vec<_> = steps
                    .iter()
                    .map(|&(divisor, radius, light)| {
                        scope.spawn(move || brightness(&blur(&self.soft, divisor, radius), light))
                    })
                    .collect();
                tasks.into_iter().map(|t| t.join().expect("a blur step does not panic")).collect()
            })
        });
        &levels[index]
    }
}

pub fn decode_photo() -> RgbImage {
    image::load_from_memory(PHOTO).expect("the bundled photograph decodes").to_rgb8()
}

/// `snow`: the snowfall to paint, `None` for a clear night.
pub fn build(source: &RgbImage, width: u32, height: u32, with_rise: bool, snow: Option<&Sky>) -> Canvas {
    // Let the terminal scale the textures instead of rebuilding full-window blurs 24 times a second.
    let scale = (960.0 / width as f32).min(540.0 / height as f32).min(1.0);
    let mut photo = cover(source, (width as f32 * scale).round().max(1.0) as u32,
        (height as f32 * scale).round().max(1.0) as u32);
    if let Some(sky) = snow {
        sky.paint(&mut photo);
    }
    let sharp = vignette(&photo);
    // Frosted textures have no fine detail; keeping them small avoids five redundant upscales per frame.
    let soft = imageops::resize(&sharp, (sharp.width() / 4).max(1), (sharp.height() / 4).max(1), FilterType::Triangle);
    let frost = blur(&soft, 2, 2);
    let rise = if with_rise {
        [0.08, 0.22, 0.40, 0.60, 0.80, 0.93].iter().map(|&light| brightness(&photo, light)).collect()
    } else {
        Vec::new()
    };
    let edge = edge_color(&sharp);
    Canvas { width, height, photo, sharp, frost, levels: OnceLock::new(), soft, rise, edge }
}

fn edge_color(image: &RgbImage) -> [u8; 3] {
    const BAND: u32 = 4;
    let (w, h) = image.dimensions();
    let mut sum = [0u64; 3];
    let mut count = 0u64;
    for (x, y, pixel) in image.enumerate_pixels() {
        if x >= BAND && x + BAND < w && y >= BAND && y + BAND < h {
            continue;
        }
        for (c, total) in sum.iter_mut().enumerate() {
            *total += pixel.0[c] as u64;
        }
        count += 1;
    }
    let count = count.max(1);
    [(sum[0] / count) as u8, (sum[1] / count) as u8, (sum[2] / count) as u8]
}

/// Scales the picture to cover the whole area and crops the overflow evenly.
pub fn cover(source: &RgbImage, width: u32, height: u32) -> RgbImage {
    let scale = (width as f32 / source.width() as f32).max(height as f32 / source.height() as f32);
    let scaled_w = ((source.width() as f32 * scale).ceil() as u32).max(width);
    let scaled_h = ((source.height() as f32 * scale).ceil() as u32).max(height);
    // The video is already scaled to the window's grid; resampling at 1:1 only costs time.
    if (scaled_w, scaled_h) == source.dimensions() {
        return imageops::crop_imm(source, (scaled_w - width) / 2, (scaled_h - height) / 2, width, height).to_image();
    }
    let scaled = imageops::resize(source, scaled_w, scaled_h, FilterType::Lanczos3);
    imageops::crop_imm(&scaled, (scaled_w - width) / 2, (scaled_h - height) / 2, width, height).to_image()
}

fn vignette(photo: &RgbImage) -> RgbImage {
    let height = photo.height() as f32;
    let mut out = photo.clone();
    let row_len = photo.width() as usize * 3;
    par_rows(&mut out, row_len, |first, band| {
        for (i, row) in band.chunks_exact_mut(row_len).enumerate() {
            // The light depends only on the row.
            let v = (first + i) as f32 / height;
            let light = 1.0 - 0.42 * smoothstep(0.70, 1.0, v) - 0.22 * smoothstep(0.22, 0.0, v);
            for channel in row.iter_mut() {
                *channel = (*channel as f32 * light) as u8;
            }
        }
    });
    out
}

/// A soft blur: shrink, box-blur three times (close to a gaussian), enlarge.
pub fn blur(image: &RgbImage, divisor: u32, radius: u32) -> RgbImage {
    let small_w = (image.width() / divisor).max(1);
    let small_h = (image.height() / divisor).max(1);
    let mut small = imageops::resize(image, small_w, small_h, FilterType::Triangle);
    for _ in 0..3 {
        box_blur(&mut small, radius);
    }
    imageops::resize(&small, image.width(), image.height(), FilterType::Triangle)
}

fn box_blur(image: &mut RgbImage, radius: u32) {
    let (width, height) = image.dimensions();
    let r = radius as i64;
    let window = (2 * r + 1) as u32;
    let mut line = vec![[0u8; 3]; width.max(height) as usize];
    // Rows are independent: blur them in bands on several threads.
    let row_len = width as usize * 3;
    par_rows(image, row_len, |_, band| {
        let mut row_line = vec![[0u8; 3]; width as usize];
        for row in band.chunks_exact_mut(row_len) {
            for (x, pixel) in row.chunks_exact(3).enumerate() {
                row_line[x] = [pixel[0], pixel[1], pixel[2]];
            }
            running_average(&row_line, r, window, |x, value| {
                row[x as usize * 3..x as usize * 3 + 3].copy_from_slice(&value);
            });
        }
    });
    for x in 0..width {
        for y in 0..height {
            line[y as usize] = image.get_pixel(x, y).0;
        }
        running_average(&line[..height as usize], r, window, |y, value| image.put_pixel(x, y, image::Rgb(value)));
    }
}

fn running_average(line: &[[u8; 3]], r: i64, window: u32, mut put: impl FnMut(u32, [u8; 3])) {
    let last = line.len() as i64 - 1;
    let at = |i: i64| line[i.clamp(0, last) as usize];
    let mut sum = [0u32; 3];
    for i in -r..=r {
        let p = at(i);
        for c in 0..3 {
            sum[c] += p[c] as u32;
        }
    }
    for i in 0..line.len() as i64 {
        put(i as u32, [(sum[0] / window) as u8, (sum[1] / window) as u8, (sum[2] / window) as u8]);
        let (add, drop) = (at(i + r + 1), at(i - r));
        for c in 0..3 {
            sum[c] = sum[c] + add[c] as u32 - drop[c] as u32;
        }
    }
}

pub fn brightness(image: &RgbImage, light: f32) -> RgbImage {
    let mut out = image.clone();
    let row_len = image.width() as usize * 3;
    par_rows(&mut out, row_len, |_, band| {
        for channel in band.iter_mut() {
            *channel = (*channel as f32 * light) as u8;
        }
    });
    out
}

fn smoothstep(edge0: f32, edge1: f32, x: f32) -> f32 {
    let t = ((x - edge0) / (edge1 - edge0)).clamp(0.0, 1.0);
    t * t * (3.0 - 2.0 * t)
}

#[derive(Clone, Copy, Debug)]
pub struct Glass {
    pub tint: [u8; 3],
    /// How much of the tint covers the frosted photograph.
    pub alpha: f32,
    pub radius: f32,
    /// Strength of the light along the top edge.
    pub rim: f32,
}

/// A glass card of `width`×`height` pixels whose top-left corner sits at
/// (`x`, `y`) on `source`. Returns RGBA; the corners are transparent.
pub fn card(source: &RgbImage, x: i64, y: i64, width: u32, height: u32, glass: &Glass, scale: (f32, f32)) -> RgbaImage {
    let mut out = RgbaImage::new(width, height);
    let (sw, sh) = (source.width() as i64, source.height() as i64);
    let half_w = width as f32 / 2.0;
    let half_h = height as f32 / 2.0;
    let radius = glass.radius.min(half_w).min(half_h);
    par_rows(&mut out, width as usize * 4, |first, band| {
    for (i, row) in band.chunks_exact_mut(width as usize * 4).enumerate() {
    let py = (first + i) as u32;
    for (px, pixel) in row.chunks_exact_mut(4).enumerate() {
        let px = px as u32;
        let d = rounded_rect_distance(px as f32 + 0.5 - half_w, py as f32 + 0.5 - half_h, half_w, half_h, radius);
        let coverage = (0.5 - d).clamp(0.0, 1.0);
        if coverage <= 0.0 {
            continue;
        }
        let sx = ((x + px as i64) as f32 * scale.0) as i64;
        let sy = ((y + py as i64) as f32 * scale.1) as i64;
        let under = source.get_pixel(sx.clamp(0, sw - 1) as u32, sy.clamp(0, sh - 1) as u32).0;
        let ring = (1.0 - (d + 1.0).abs()).clamp(0.0, 1.0);
        let fall = 1.0 - 0.8 * (py as f32 / height as f32);
        let light = ring * glass.rim * fall * 255.0;
        let grain = grain(px, py);
        let mut rgba = [0u8; 4];
        for c in 0..3 {
            let mixed = under[c] as f32 + (glass.tint[c] as f32 - under[c] as f32) * glass.alpha;
            rgba[c] = (mixed + light + grain).clamp(0.0, 255.0) as u8;
        }
        rgba[3] = (coverage * 255.0) as u8;
        pixel.copy_from_slice(&rgba);
    }
    }
    });
    out
}

/// Signed distance from a point (relative to the centre) to a rounded
/// rectangle: negative inside, positive outside.
fn rounded_rect_distance(x: f32, y: f32, half_w: f32, half_h: f32, radius: f32) -> f32 {
    let qx = x.abs() - (half_w - radius);
    let qy = y.abs() - (half_h - radius);
    let outside = (qx.max(0.0).powi(2) + qy.max(0.0).powi(2)).sqrt();
    outside + qx.max(qy).min(0.0) - radius
}

/// A faint fixed noise: frosted glass is never perfectly flat.
fn grain(x: u32, y: u32) -> f32 {
    let mut h = x.wrapping_mul(374_761_393) ^ y.wrapping_mul(668_265_263);
    h = (h ^ (h >> 13)).wrapping_mul(1_274_126_177);
    ((h >> 24) as f32 / 255.0 - 0.5) * 3.0
}

/// Gives a picture rounded transparent corners.
///
/// Only the four corners are not opaque, so the distance is worked out there alone and every other pixel is a
/// plain copy: a live screen is made into one of these 60 times a second.
pub fn rounded(image: &RgbImage, radius: f32) -> RgbaImage {
    let (width, height) = image.dimensions();
    let (half_w, half_h) = (width as f32 / 2.0, height as f32 / 2.0);
    let reach = (radius.ceil() as u32 + 1).min(width).min(height);
    let mut out = RgbaImage::new(width, height);
    let (source, target) = (image.as_raw(), out.as_mut());
    for y in 0..height {
        let from = &source[(y * width * 3) as usize..((y + 1) * width * 3) as usize];
        let to = &mut target[(y * width * 4) as usize..((y + 1) * width * 4) as usize];
        for (pixel, rgb) in to.chunks_exact_mut(4).zip(from.chunks_exact(3)) {
            pixel[..3].copy_from_slice(rgb);
            pixel[3] = 255;
        }
        if y >= reach && y + reach < height {
            continue;
        }
        for x in (0..reach).chain(width - reach..width) {
            let d = rounded_rect_distance(x as f32 + 0.5 - half_w, y as f32 + 0.5 - half_h, half_w, half_h, radius);
            to[(x * 4 + 3) as usize] = ((0.5 - d).clamp(0.0, 1.0) * 255.0) as u8;
        }
    }
    out
}

/// One frame of the agent's browser: sharp, and two blurred steps (made when
/// asked for) it sharpens through while it opens. `version` grows with every new frame.
pub struct WebFrame {
    pub raw: RgbImage,
    pub sharp: RgbaImage,
    soft: OnceLock<RgbaImage>,
    softer: OnceLock<RgbaImage>,
    pub version: u64,
}

impl WebFrame {
    /// The blurred steps are only needed while the picture opens, so a live
    /// feed of thirty frames a second does not pay for them on every frame.
    pub fn soft(&self) -> &RgbaImage {
        self.soft.get_or_init(|| rounded(&blur(&self.raw, 3, 2), self.radius()))
    }

    pub fn softer(&self) -> &RgbaImage {
        self.softer.get_or_init(|| rounded(&blur(&self.raw, 6, 3), self.radius()))
    }

    fn radius(&self) -> f32 {
        self.raw.width() as f32 / 90.0
    }
}

pub fn web_frame(raw: RgbImage, version: u64) -> WebFrame {
    let radius = raw.width() as f32 / 90.0;
    WebFrame { sharp: rounded(&raw, radius), soft: OnceLock::new(), softer: OnceLock::new(), raw, version }
}

/// A screenshot reduced to thumbnail size with a high-quality filter (the
/// terminal's own scaling would alias the page's text).
pub fn thumbnail(frame: &RgbImage, width: u32, height: u32, light: f32) -> RgbaImage {
    rounded(&brightness(&cover(frame, width, height), light), 7.0)
}

/// A picture part-way through developing: blurred and dark at step 0,
/// sharp and in full light at `steps`.
pub fn developing_thumbnail(frame: &RgbImage, width: u32, height: u32, light: f32, step: u8, steps: u8) -> RgbaImage {
    let left = 1.0 - f32::from(step) / f32::from(steps);
    let fitted = cover(frame, width, height);
    let radius = (left * width.max(height) as f32 / 14.0).round() as u32;
    let softened = if radius == 0 { fitted } else { blur(&fitted, 2, radius) };
    rounded(&brightness(&softened, light * (0.25 + 0.75 * (1.0 - left))), 7.0)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Not a check: prints what one 1920x1080 frame of a live screen costs at each step.
    #[test]
    #[ignore]
    fn frame_cost_at_full_hd() {
        use std::time::Instant;
        let raw = RgbImage::from_fn(1920, 1080, |x, y| image::Rgb([(x * 7 % 251) as u8, (y * 3 % 241) as u8, ((x ^ y) % 255) as u8]));
        let mut jpeg = std::io::Cursor::new(Vec::new());
        image::codecs::jpeg::JpegEncoder::new_with_quality(&mut jpeg, 90).encode_image(&raw).unwrap();
        let jpeg = jpeg.into_inner();
        let time = |label: &str, mut work: Box<dyn FnMut()>| {
            work();
            let start = Instant::now();
            for _ in 0..20 {
                work();
            }
            println!("{label:28} {:6.1} ms", start.elapsed().as_secs_f64() * 1000.0 / 20.0);
        };
        time("jpeg decode", Box::new(|| drop(image::load_from_memory(&jpeg).unwrap().to_rgb8())));
        let decoded = image::load_from_memory(&jpeg).unwrap().to_rgb8();
        let for_rounded = decoded.clone();
        time("rounded (web_frame)", Box::new(move || drop(rounded(&for_rounded, 21.0))));
        let rgba = rounded(&decoded, 21.0);
        time("write 8 MB (upload file)", Box::new(move || std::fs::write("/dev/shm/kvist-bench-frame", rgba.as_raw()).unwrap()));
        std::fs::remove_file("/dev/shm/kvist-bench-frame").ok();
        let for_thumb = decoded.clone();
        time("thumbnail 560x350 (Lanczos3)", Box::new(move || drop(thumbnail(&for_thumb, 560, 350, 1.0))));
        let for_fast = decoded.clone();
        time("imageops::thumbnail (area)", Box::new(move || drop(imageops::thumbnail(&for_fast, 560, 315))));
        let for_tri = decoded;
        time("resize Triangle", Box::new(move || drop(imageops::resize(&for_tri, 560, 315, FilterType::Triangle))));
    }

    #[test]
    fn rounding_only_the_corners_gives_the_same_picture_as_working_out_every_pixel() {
        let source = RgbImage::from_fn(97, 61, |x, y| image::Rgb([(x * 5) as u8, (y * 9) as u8, (x + y) as u8]));
        for radius in [0.0, 3.0, 8.5, 25.0] {
            let (half_w, half_h) = (97.0 / 2.0, 61.0 / 2.0);
            let every_pixel = RgbaImage::from_fn(97, 61, |x, y| {
                let d = rounded_rect_distance(x as f32 + 0.5 - half_w, y as f32 + 0.5 - half_h, half_w, half_h, radius);
                let p = source.get_pixel(x, y).0;
                image::Rgba([p[0], p[1], p[2], ((0.5 - d).clamp(0.0, 1.0) * 255.0) as u8])
            });
            assert_eq!(rounded(&source, radius), every_pixel, "radius {radius}");
        }
    }

    #[test]
    fn cover_fills_the_area_exactly() {
        let source = RgbImage::from_pixel(160, 90, image::Rgb([10, 20, 30]));
        for (w, h) in [(300, 100), (100, 300), (160, 90)] {
            assert_eq!(cover(&source, w, h).dimensions(), (w, h));
        }
    }

    #[test]
    fn card_corners_are_transparent_and_middle_is_opaque() {
        let source = RgbImage::from_pixel(200, 100, image::Rgb([200, 200, 200]));
        let glass = Glass { tint: [0, 0, 0], alpha: 0.5, radius: 12.0, rim: 0.0 };
        let card = card(&source, 10, 10, 120, 60, &glass, (1.0, 1.0));
        assert_eq!(card.get_pixel(0, 0).0[3], 0);
        let middle = card.get_pixel(60, 30).0;
        assert_eq!(middle[3], 255);
        assert!((middle[0] as i32 - 100).abs() <= 2);
    }

    #[test]
    fn the_edge_colour_ignores_the_middle() {
        let mut image = RgbImage::from_pixel(40, 40, image::Rgb([10, 20, 30]));
        for x in 10..30 {
            for y in 10..30 {
                image.put_pixel(x, y, image::Rgb([255, 255, 255]));
            }
        }
        assert_eq!(edge_color(&image), [10, 20, 30]);
    }

    #[test]
    fn blur_keeps_a_flat_colour_flat() {
        let flat = RgbImage::from_pixel(64, 48, image::Rgb([90, 120, 150]));
        let blurred = blur(&flat, 4, 2);
        assert_eq!(blurred.dimensions(), (64, 48));
        assert!(blurred.pixels().all(|p| p.0.iter().zip([90, 120, 150]).all(|(&a, b)| (a as i32 - b).abs() <= 1)));
    }

    #[test]
    fn a_picture_develops_from_dark_and_blurred_to_the_finished_one() {
        let stripes = RgbImage::from_fn(64, 64, |x, _| if x % 2 == 0 { image::Rgb([240, 240, 240]) } else { image::Rgb([10, 10, 10]) });
        let first = developing_thumbnail(&stripes, 64, 64, 1.0, 0, 8);
        let last = developing_thumbnail(&stripes, 64, 64, 1.0, 8, 8);
        let sum = |picture: &RgbaImage| picture.pixels().map(|p| u64::from(p.0[0])).sum::<u64>();
        assert!(sum(&first) < sum(&last) / 3, "the first step is much darker");
        let contrast = |picture: &RgbaImage| (picture.get_pixel(32, 32).0[0] as i32 - picture.get_pixel(33, 32).0[0] as i32).abs();
        assert!(contrast(&first) < contrast(&last) / 4, "and blurred");
    }
}
