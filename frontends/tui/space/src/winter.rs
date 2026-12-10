// The original winter picture, sampled to the actual terminal grid. Ratatui
// still composes the interface and sends only the final changed cells.
use std::sync::OnceLock;
use std::time::{Duration, Instant};

use ratatui::buffer::{Buffer, Cell};
use ratatui::style::Color;

use crate::palette::{self, Depth, Palette};

const TICK_MS: u128 = 80;
const TONES: usize = 8;
const VGA: [(u8, u8, u8); 16] = [
    (0, 0, 0), (170, 0, 0), (0, 170, 0), (170, 85, 0),
    (0, 0, 170), (170, 0, 170), (0, 170, 170), (170, 170, 170),
    (85, 85, 85), (255, 85, 85), (85, 255, 85), (255, 255, 85),
    (85, 85, 255), (255, 85, 255), (85, 255, 255), (255, 255, 255),
];

type Delta = Vec<(usize, u8)>;

struct Animation {
    width: usize,
    height: usize,
    colors: Vec<(u8, u8, u8)>,
    first: Vec<u8>,
    deltas: Vec<Delta>,
}

impl Animation {
    fn embedded() -> &'static Self {
        static ANIMATION: OnceLock<Animation> = OnceLock::new();
        ANIMATION.get_or_init(|| Self::parse(include_bytes!("../assets/winter.kvw")))
    }

    fn parse(data: &[u8]) -> Self {
        struct Reader<'a> { bytes: &'a [u8], pos: usize }
        impl<'a> Reader<'a> {
            fn take(&mut self, len: usize) -> &'a [u8] {
                let end = self.pos.checked_add(len).expect("winter asset size");
                let part = self.bytes.get(self.pos..end).expect("complete winter asset");
                self.pos = end;
                part
            }
            fn u16(&mut self) -> usize {
                usize::from(u16::from_le_bytes(self.take(2).try_into().unwrap()))
            }
            fn u32(&mut self) -> usize {
                u32::from_le_bytes(self.take(4).try_into().unwrap()) as usize
            }
        }
        let mut r = Reader { bytes: data, pos: 0 };
        assert_eq!(r.take(4), b"KVW1");
        let width = r.u16();
        let height = r.u16();
        let frame_count = r.u16();
        assert_eq!(r.u16(), TICK_MS as usize);
        let color_count = r.u16();
        assert!(width > 0 && height > 0 && frame_count > 1 && (1..=256).contains(&color_count));
        let colors = (0..color_count).map(|_| {
            let rgb = r.take(3);
            (rgb[0], rgb[1], rgb[2])
        }).collect();
        let first = r.take(width * height).to_vec();
        assert!(first.iter().all(|&i| usize::from(i) < color_count));
        // A delta follows each frame, including the last-to-first transition.
        let deltas = (0..frame_count).map(|_| {
            let count = r.u16();
            (0..count).map(|_| {
                let index = r.u32();
                let value = r.take(1)[0];
                assert!(index < first.len() && usize::from(value) < color_count);
                (index, value)
            }).collect()
        }).collect();
        assert_eq!(r.pos, data.len());
        Self { width, height, colors, first, deltas }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Mode { Stars, Animated, Static, Off }

impl Mode {
    fn pick(choice: Option<&str>, winter: bool, term: &str) -> Self {
        if term == "dumb" { return Self::Off; }
        match choice {
            Some("stars") => Self::Stars,
            Some("winter") => Self::Animated,
            Some("static") => Self::Static,
            Some("off") => Self::Off,
            _ if winter => Self::Animated,
            _ => Self::Stars,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Look { Basic, Indexed, True, Legacy, Mono }

impl Look {
    fn pick(depth: Depth, term: &str, glyph: Option<&str>, no_color: bool, locale: Option<&str>) -> Self {
        if no_color || glyph == Some("ascii") { return Self::Mono; }
        if glyph == Some("cell") || glyph != Some("half") && matches!(locale, Some("C" | "POSIX")) {
            return Self::Legacy;
        }
        match (term, depth) {
            ("linux", _) | (_, Depth::Basic) => Self::Basic,
            (_, Depth::True) => Self::True,
            (_, Depth::Indexed) => Self::Indexed,
        }
    }
}

fn distance(a: (u8, u8, u8), b: (u8, u8, u8)) -> u32 {
    let square = |x: u8, y: u8| (i32::from(x) - i32::from(y)).unsigned_abs().pow(2);
    3 * square(a.0, b.0) + 6 * square(a.1, b.1) + square(a.2, b.2)
}

fn nearest(rgb: (u8, u8, u8), colors: &[(u8, u8, u8)]) -> usize {
    colors.iter().enumerate().min_by_key(|(_, color)| distance(rgb, **color)).map_or(0, |(i, _)| i)
}

fn xterm_color(i: u8) -> (u8, u8, u8) {
    if i >= 232 {
        let value = 8 + (i - 232) * 10;
        (value, value, value)
    } else {
        let i = usize::from(i - 16);
        let steps = [0, 95, 135, 175, 215, 255];
        (steps[i / 36], steps[i / 6 % 6], steps[i % 6])
    }
}

#[derive(Clone, Copy)]
struct Mapped {
    color: Color,
    basic_fg: u8,
    basic_bg: u8,
    fg_error: u32,
    bg_error: u32,
    ascii: char,
}

// Map the small original palette once, not every pixel of every frame.
struct Colors { entries: Vec<Vec<Mapped>> }

impl Colors {
    fn new(animation: &Animation, look: Look) -> Self {
        let xterm: Vec<_> = (16..=255).map(xterm_color).collect();
        let entries = (0..TONES).map(|tone| animation.colors.iter().map(|&(r, g, b)| {
            // Darker in the middle behind the first-screen controls; the edges
            // retain the warm window, trees and snowfall of the original art.
            let scale = 58 + tone as u16 * 5;
            let dim = |v: u8| (u16::from(v) * scale / 100) as u8;
            let rgb = (dim(r), dim(g), dim(b));
            let fg = nearest(rgb, &VGA);
            let bg = nearest(rgb, &VGA[..8]);
            let color = match look {
                Look::True => Color::Rgb(rgb.0, rgb.1, rgb.2),
                Look::Indexed => Color::Indexed(16 + nearest(rgb, &xterm) as u8),
                _ => Color::Reset,
            };
            let light = (u32::from(rgb.0) * 2126 + u32::from(rgb.1) * 7152 + u32::from(rgb.2) * 722) / 10000;
            let ramp = b" .:-=+*#%@";
            Mapped { color, basic_fg: fg as u8, basic_bg: bg as u8,
                fg_error: distance(rgb, VGA[fg]), bg_error: distance(rgb, VGA[bg]),
                ascii: ramp[(light as usize * (ramp.len() - 1) + 127) / 255] as char }
        }).collect()).collect();
        Self { entries }
    }

    fn cell(&self, look: Look, top: u8, bottom: u8, tone: usize) -> Cell {
        let a = self.entries[tone][usize::from(top)];
        let b = self.entries[tone][usize::from(bottom)];
        let mut cell = Cell::EMPTY;
        match look {
            Look::True | Look::Indexed => {
                if a.color == b.color {
                    cell.set_symbol(" ").set_bg(b.color);
                } else {
                    cell.set_symbol("▀").set_fg(a.color).set_bg(b.color);
                }
            }
            Look::Basic => {
                let top_foreground = a.fg_error + b.bg_error <= a.bg_error + b.fg_error;
                let (symbol, fg, bg) = if top_foreground {
                    ("▀", a.basic_fg, b.basic_bg)
                } else {
                    ("▄", b.basic_fg, a.basic_bg)
                };
                if fg == bg {
                    cell.set_symbol(" ").set_bg(palette::named(bg));
                } else {
                    cell.set_symbol(symbol).set_fg(palette::named(fg)).set_bg(palette::named(bg));
                }
            }
            Look::Legacy => { cell.set_bg(palette::named(a.basic_bg)); }
            Look::Mono => {
                let mut utf8 = [0; 4];
                cell.set_symbol(a.ascii.encode_utf8(&mut utf8));
            }
        }
        cell
    }
}

pub struct Winter {
    pub mode: Mode,
    look: Look,
    animation: Option<&'static Animation>,
    colors: Option<Colors>,
    source: Vec<u8>,
    frame: usize,
    projection: Option<Projection>,
    elapsed: Duration,
    running_since: Option<Instant>,
}

impl Winter {
    pub fn from_env(palette: &Palette) -> Self {
        let term = std::env::var("TERM").unwrap_or_default();
        let choice = std::env::var("KVIST_SPACE_BACKGROUND").ok();
        let glyph = std::env::var("KVIST_SPACE_WINTER_GLYPHS").ok();
        let no_color = std::env::var_os("NO_COLOR").is_some_and(|v| !v.is_empty());
        let locale = ["LC_ALL", "LC_CTYPE", "LANG"].iter()
            .find_map(|key| std::env::var(key).ok().filter(|v| !v.is_empty()));
        Self::new(Mode::pick(choice.as_deref(), crate::mascot::winter(), &term),
            Look::pick(palette.depth, &term, glyph.as_deref(), no_color, locale.as_deref()))
    }

    fn new(mode: Mode, look: Look) -> Self {
        let animation = matches!(mode, Mode::Animated | Mode::Static).then(Animation::embedded);
        Self { mode, look, animation, colors: animation.map(|a| Colors::new(a, look)),
            source: animation.map_or_else(Vec::new, |a| a.first.clone()), frame: 0,
            projection: None, elapsed: Duration::ZERO, running_since: None }
    }

    pub fn has_landscape(&self) -> bool { self.animation.is_some() }

    fn play_time(&self, now: Instant) -> Duration {
        self.elapsed + self.running_since.map_or(Duration::ZERO, |start| now.saturating_duration_since(start))
    }

    pub fn pause(&mut self, now: Instant) {
        self.elapsed = self.play_time(now);
        self.running_since = None;
    }

    pub fn next_frame(&self, now: Instant) -> Option<Instant> {
        self.running_since.map(|_| {
            let phase = self.play_time(now).as_nanos() % (TICK_MS * 1_000_000);
            now + Duration::from_nanos((TICK_MS * 1_000_000 - phase) as u64)
        })
    }

    fn seek(&mut self, animation: &Animation, target: usize) -> bool {
        if self.frame == target { return false; }
        while self.frame != target {
            for &(index, value) in &animation.deltas[self.frame] { self.source[index] = value; }
            self.frame = (self.frame + 1) % animation.deltas.len();
        }
        true
    }

    pub fn draw(&mut self, buf: &mut Buffer, now: Instant, black: Color, focused: bool) {
        let Some(animation) = self.animation else {
            for cell in &mut buf.content { cell.set_bg(black); }
            return;
        };
        let size = (usize::from(buf.area.width), usize::from(buf.area.height));
        let mut changed = false;
        if focused && self.mode == Mode::Animated && size.0 >= 20 && size.1 >= 8 {
            self.running_since.get_or_insert(now);
            let target = ((self.play_time(now).as_millis() / TICK_MS) % animation.deltas.len() as u128) as usize;
            changed = self.seek(animation, target);
        } else {
            self.pause(now);
        }
        let new_size = self.projection.as_ref().is_none_or(|p| p.size != size);
        if new_size {
            self.projection = Some(Projection::new(size, animation, cell_aspect(), black));
        }
        let projection = self.projection.as_mut().unwrap();
        if new_size || changed {
            projection.refresh(&self.source, self.colors.as_ref().unwrap(), self.look);
        }
        buf.content.clone_from_slice(&projection.cells);
    }
}

/// Physical cell width / height, if the terminal reports its pixel size.
fn cell_aspect() -> f64 {
    crossterm::terminal::window_size().ok().and_then(|window| {
        if window.columns == 0 || window.rows == 0 || window.width == 0 || window.height == 0 {
            return None;
        }
        let ratio = (f64::from(window.width) / f64::from(window.columns))
            / (f64::from(window.height) / f64::from(window.rows));
        (0.2..=1.0).contains(&ratio).then_some(ratio)
    }).unwrap_or(0.5)
}

#[derive(Clone, Copy)]
struct Sample { top: usize, bottom: usize, tone: usize }

struct Projection {
    size: (usize, usize),
    cells: Vec<Cell>,
    samples: Vec<Sample>,
    black: Color,
}

impl Projection {
    fn new(size: (usize, usize), animation: &Animation, aspect: f64, black: Color) -> Self {
        let (width, height) = size;
        let mut samples = Vec::with_capacity(width * height);
        if width > 0 && height > 0 {
            let viewport = width as f64 * aspect / height as f64;
            let image = animation.width as f64 / animation.height as f64;
            // Cover the window without distortion. A narrow window crops the
            // sides; a wide one crops the top/bottom instead of adding bars.
            let (crop_w, crop_h) = if viewport >= image {
                (animation.width as f64, animation.width as f64 / viewport)
            } else {
                (animation.height as f64 * viewport, animation.height as f64)
            };
            let left = (animation.width as f64 - crop_w) / 2.0;
            let top = (animation.height as f64 - crop_h) / 2.0;
            for y in 0..height {
                for x in 0..width {
                    let sx = (left + (x as f64 + 0.5) * crop_w / width as f64) as usize;
                    let sy = |half: f64| (top + (y as f64 + half) * crop_h / height as f64) as usize;
                    let index = |row: usize| row.min(animation.height - 1) * animation.width + sx.min(animation.width - 1);
                    let dx = ((x as f64 + 0.5) / width as f64 - 0.5).abs();
                    let dy = ((y as f64 + 0.5) / height as f64 - 0.52).abs();
                    let distance = (dx / 0.40).max(dy / 0.43).min(1.0);
                    let tone = (distance * (TONES - 1) as f64).round() as usize;
                    samples.push(Sample { top: index(sy(0.25)), bottom: index(sy(0.75)), tone });
                }
            }
        }
        let mut blank = Cell::EMPTY;
        blank.set_bg(black);
        Self { size, cells: vec![blank; width * height], samples, black }
    }

    fn refresh(&mut self, source: &[u8], colors: &Colors, look: Look) {
        for (cell, sample) in self.cells.iter_mut().zip(&self.samples) {
            *cell = colors.cell(look, source[sample.top], source[sample.bottom], sample.tone);
        }
        // Avoid scrolling terminals which wrap immediately at the physical corner.
        if let Some(last) = self.cells.last_mut() {
            last.reset();
            last.set_bg(self.black);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use ratatui::layout::Rect;
    use unicode_width::UnicodeWidthStr;

    #[test]
    fn original_frames_decode_and_close_the_loop() {
        let anim = Animation::embedded();
        assert_eq!((anim.width, anim.height, anim.deltas.len(), anim.colors.len()), (413, 231, 120, 56));
        let mut winter = Winter::new(Mode::Animated, Look::True);
        winter.seek(anim, 119);
        assert_ne!(winter.source, anim.first);
        winter.seek(anim, 0);
        assert_eq!(winter.source, anim.first);
        winter.seek(anim, 35);
        let jumped = winter.source.clone();
        let mut sequential = Winter::new(Mode::Animated, Look::True);
        for frame in 1..=35 { sequential.seek(anim, frame); }
        assert_eq!(jumped, sequential.source);
    }

    #[test]
    fn samples_keep_physical_proportions_and_fill_wide_windows() {
        let anim = Animation::embedded();
        for (width, height, aspect) in [(160, 45, 0.5), (80, 24, 0.5), (200, 40, 0.5), (40, 40, 0.5)] {
            let p = Projection::new((width, height), anim, aspect, Color::Black);
            assert_eq!(p.samples.len(), width * height);
            assert!(p.samples.iter().all(|s| s.top < anim.first.len() && s.bottom < anim.first.len()));
            let first = p.samples[0];
            let last = p.samples[width * height - 1];
            let x_span = (last.top % anim.width) as f64 - (first.top % anim.width) as f64;
            let y_span = (last.bottom / anim.width) as f64 - (first.top / anim.width) as f64;
            assert!(x_span > 0.0 && y_span > 0.0);
            let sampled = x_span / y_span;
            let physical = width as f64 * aspect / height as f64;
            assert!((sampled / physical - 1.0).abs() < 0.08, "{width}x{height}: {sampled} vs {physical}");
            if physical > 1.7 { assert!(first.top % anim.width < 4 && last.top % anim.width > anim.width - 5); }
        }
        assert!(Projection::new((0, 10), anim, 0.5, Color::Black).samples.is_empty());
    }

    #[test]
    fn all_terminal_palettes_animate_and_pause_without_full_redraws() {
        for look in [Look::Basic, Look::Indexed, Look::True, Look::Legacy, Look::Mono] {
            let mut winter = Winter::new(Mode::Animated, look);
            let mut screen = Buffer::empty(Rect::new(0, 0, 160, 45));
            let now = Instant::now();
            winter.draw(&mut screen, now, Color::Black, true);
            let first = screen.clone();
            assert_eq!(winter.next_frame(now), Some(now + Duration::from_millis(80)));
            winter.draw(&mut screen, now + Duration::from_millis(80), Color::Black, true);
            assert_eq!(winter.frame, 1);
            assert!(first.diff(&screen).len() < 500);
            assert!(screen.content.iter().all(|c| c.symbol().width() == 1));
            if look == Look::Basic || look == Look::Legacy {
                assert!(screen.content.iter().all(|c| !matches!(c.bg, Color::DarkGray | Color::LightRed | Color::LightGreen | Color::LightYellow | Color::LightBlue | Color::LightMagenta | Color::LightCyan | Color::White)));
            }
            winter.pause(now + Duration::from_millis(90));
            let mut resized = Buffer::empty(Rect::new(3, 4, 80, 24));
            let resumed = now + Duration::from_secs(60);
            winter.draw(&mut resized, resumed, Color::Black, true);
            assert_eq!(winter.frame, 1);
            assert_eq!(winter.next_frame(resumed), Some(resumed + Duration::from_millis(70)));
            winter.draw(&mut resized, resumed + Duration::from_millis(80 * 119), Color::Black, true);
            assert_eq!(winter.frame, 0);
            let mut small = Buffer::empty(Rect::new(0, 0, 10, 5));
            winter.draw(&mut small, resumed + Duration::from_secs(10), Color::Black, true);
            assert_eq!(winter.next_frame(resumed + Duration::from_secs(10)), None);
        }
    }

    #[test]
    fn seasonal_override_and_terminal_fallbacks() {
        assert_eq!(Mode::pick(None, true, "linux"), Mode::Animated);
        assert_eq!(Mode::pick(None, false, "linux"), Mode::Stars);
        assert_eq!(Mode::pick(Some("static"), true, "xterm"), Mode::Static);
        assert_eq!(Mode::pick(Some("winter"), true, "dumb"), Mode::Off);
        assert_eq!(Look::pick(Depth::True, "linux", None, false, None), Look::Basic);
        assert_eq!(Look::pick(Depth::True, "xterm", None, true, None), Look::Mono);
        assert_eq!(Look::pick(Depth::True, "linux", None, false, Some("C")), Look::Legacy);
    }
}
