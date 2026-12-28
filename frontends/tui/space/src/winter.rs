// The original winter picture: as terminal cells for any terminal, or as one
// real picture under the text in kitty, which draws images itself.
use std::io::{self, Write};
use std::sync::OnceLock;
use std::time::{Duration, Instant};

use image::codecs::png::{CompressionType, FilterType as PngFilter, PngEncoder};
use image::{ExtendedColorType, ImageEncoder};
use ratatui::buffer::{Buffer, Cell};
use ratatui::layout::{Position, Rect};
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

/// How dark the picture gets behind the conversation.
const SHADE: f64 = 0.88;
/// The shade reaches this far past the conversation, then fades out; in rows of height.
const SHADE_FULL: f64 = 0.5;
const SHADE_FADE: f64 = 5.0;
/// It comes in over this long when the conversation opens.
const SHADE_IN: Duration = Duration::from_millis(1600);
/// How long the backdrop takes to cross-fade when Shift+Tab switches it.
pub const SWITCH_FADE: Duration = Duration::from_millis(600);
/// A frame every thirty milliseconds while switching: about twenty over the fade.
const SWITCH_STEP: Duration = Duration::from_millis(30);
/// Pixels of the shade's own image per cell; the terminal smooths between them.
const SHADE_PIXELS: (u16, u16) = (2, 4);

/// A z-index below -2^30: kitty draws the picture under the text and under
/// cells whose background is not the terminal's default, so panels stay solid
/// and text drawn with no background lies over the picture.
const UNDER_CELLS: i32 = -1_073_741_825;
/// This program's images: one per frame, so a frame is sent once per size.
const IMAGE_ID_BASE: u32 = 0x4B_57_00;
const PLACEMENT: u32 = 1;
const SHADE_ID: u32 = 0x4B_58_00;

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

fn is_landscape(mode: Mode) -> bool {
    matches!(mode, Mode::Animated | Mode::Static)
}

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

/// The picture the terminal itself draws: its frames are PNGs made when first needed,
/// one image id each, so a cycle sends every frame once per window size.
#[derive(Default)]
struct Native {
    pngs: Vec<Option<String>>,
    sent: Vec<bool>,
    /// The window this set of frames was made for: cells, and the cell's shape.
    key: Option<(u16, u16, u64)>,
    placed: Option<usize>,
    /// The shade on screen, the window it was made for, and the veil over the picture.
    shade: Option<(Shade, u8, (u16, u16, u64))>,
}

/// A switch between two backdrops, cross-fading over SWITCH_FADE.
#[derive(Clone, Copy)]
struct Fade {
    from: Mode,
    start: Option<Instant>,
}

pub struct Winter {
    pub mode: Mode,
    look: Look,
    animation: Option<&'static Animation>,
    colors: Option<Colors>,
    source: Vec<u8>,
    frame: usize,
    projection: Option<Projection>,
    native: Option<Native>,
    /// Whether this terminal can draw the picture itself, kept when the mode changes.
    native_ok: bool,
    /// What this frame darkens, and since when the conversation has been open.
    shaded: Option<Shade>,
    shaded_since: Option<Instant>,
    // Time is counted only while the scene is running, including any late draws.
    elapsed: Duration,
    running_since: Option<Instant>,
    /// The backdrop being left while the switch into `mode` is fading.
    fade: Option<Fade>,
    /// This frame's fade: the mode left and the eased progress 0..1.
    switching: Option<(Mode, f32)>,
}

impl Winter {
    pub fn from_env(palette: &Palette) -> Self {
        let term = std::env::var("TERM").unwrap_or_default();
        let choice = std::env::var("KVIST_SPACE_BACKGROUND").ok();
        let glyph = std::env::var("KVIST_SPACE_WINTER_GLYPHS").ok();
        let no_color = std::env::var_os("NO_COLOR").is_some_and(|v| !v.is_empty());
        let locale = ["LC_ALL", "LC_CTYPE", "LANG"].iter()
            .find_map(|key| std::env::var(key).ok().filter(|v| !v.is_empty()));
        let mode = Mode::pick(choice.as_deref(), crate::season::snow_wanted(), &term);
        let look = Look::pick(palette.depth, &term, glyph.as_deref(), no_color, locale.as_deref());
        Self::with_native(mode, look, native_supported())
    }

    /// No backdrop of its own: a conversation drawn inside another window's frame.
    pub fn off() -> Self {
        Self::with_native(Mode::Off, Look::Basic, false)
    }

    #[cfg(test)]
    fn new(mode: Mode, look: Look) -> Self {
        Self::with_native(mode, look, false)
    }

    fn with_native(mode: Mode, look: Look, native_ok: bool) -> Self {
        let animation = matches!(mode, Mode::Animated | Mode::Static).then(Animation::embedded);
        let native = native_ok && animation.is_some();
        Self { mode, look, animation, colors: animation.map(|a| Colors::new(a, look)),
            source: animation.map_or_else(Vec::new, |a| a.first.clone()), frame: 0,
            projection: None, native: native.then(Native::default), native_ok,
            shaded: None, shaded_since: None,
            elapsed: Duration::ZERO, running_since: None,
            fade: None, switching: None }
    }

    /// Switches the backdrop while running: stars or off instead of the picture,
    /// or the picture back as it was, cross-fading over SWITCH_FADE.
    #[cfg(test)]
    pub fn set_mode(&mut self, mode: Mode) {
        self.set_mode_at(mode, None);
    }

    /// Like `set_mode`, with the moment the key was pressed. A press that
    /// reverses a fade in progress continues from the point it had reached.
    pub fn set_mode_at(&mut self, mode: Mode, at: Option<Instant>) {
        if self.mode == mode { return; }
        let old = self.mode;
        let mut start = at;
        if let Some(fade) = self.fade
            && fade.from == mode
            && let (Some(from_start), Some(now)) = (fade.start, at)
        {
            let remaining = SWITCH_FADE.saturating_sub(now.saturating_duration_since(from_start));
            start = Some(now.checked_sub(remaining).unwrap_or(now));
        }
        self.mode = mode;
        self.fade = Some(Fade { from: old, start });
        self.switching = None;
        let (was, now_landscape) = (is_landscape(old), is_landscape(mode));
        // A reverse mid-fade still has the picture, so only a fresh start (from
        // stars or a finished fade) initialises it; the frame keeps playing.
        if !was && now_landscape && self.animation.is_none() {
            // Coming in from the stars: the picture starts at its first frame.
            let animation = Animation::embedded();
            self.animation = Some(animation);
            self.colors = Some(Colors::new(animation, self.look));
            self.source = animation.first.clone();
            self.frame = 0;
            self.projection = None;
            self.shaded = None;
            self.shaded_since = None;
            self.elapsed = Duration::ZERO;
            self.running_since = None;
            // Kitty draws the picture during the fade too, dark under the veil.
            if self.native.is_none() && self.native_ok {
                self.native = Some(Native::default());
            }
        }
        // Leaving the picture keeps its state (and kitty's) until the fade has
        // dimmed it out, so the animation keeps running while it goes.
    }

    /// Advances the switch, if any, for the frame at `now`.
    fn step(&mut self, now: Instant) {
        let Some(fade) = self.fade else {
            self.switching = None;
            return;
        };
        let start = match fade.start {
            Some(start) => start,
            None => {
                self.fade = Some(Fade { start: Some(now), ..fade });
                now
            }
        };
        let elapsed = now.saturating_duration_since(start);
        if elapsed >= SWITCH_FADE {
            self.fade = None;
            self.switching = None;
            self.finish_switch();
            return;
        }
        let progress = smooth(elapsed.as_secs_f64() / SWITCH_FADE.as_secs_f64()) as f32;
        self.switching = Some((fade.from, progress));
    }

    fn finish_switch(&mut self) {
        if !is_landscape(self.mode) && self.animation.is_some() {
            // The picture has faded out. `native` stays for one paint so kitty
            // removes what it still shows, as before.
            self.animation = None;
            self.colors = None;
            self.source = Vec::new();
            self.frame = 0;
            self.projection = None;
            self.shaded = None;
            self.shaded_since = None;
            self.elapsed = Duration::ZERO;
            self.running_since = None;
        }
    }

    /// How much of the landscape and of the stars this frame shows (0..=1).
    /// A switch fades through black: first the old backdrop dims out, then the
    /// new one brightens in, so neither is drawn as dark glyphs over the other.
    fn weights(&self) -> (f32, f32) {
        let Some((from, progress)) = self.switching else {
            let landscape = f32::from(is_landscape(self.mode));
            let stars = f32::from(self.mode == Mode::Stars);
            return (landscape, stars);
        };
        if progress < 0.5 {
            let alpha = 1.0 - 2.0 * progress;
            let landscape = if is_landscape(from) { alpha } else { 0.0 };
            let stars = if from == Mode::Stars { alpha } else { 0.0 };
            (landscape, stars)
        } else {
            let alpha = 2.0 * progress - 1.0;
            let landscape = if is_landscape(self.mode) { alpha } else { 0.0 };
            let stars = if self.mode == Mode::Stars { alpha } else { 0.0 };
            (landscape, stars)
        }
    }

    /// The landscape mode in play, including one that is fading out.
    fn landscape_mode(&self) -> Option<Mode> {
        if is_landscape(self.mode) {
            Some(self.mode)
        } else {
            self.fade.and_then(|fade| is_landscape(fade.from).then_some(fade.from))
        }
    }

    /// How black the veil over the terminal-drawn picture is this frame.
    fn veil(&self) -> f32 {
        if self.animation.is_some() {
            (1.0 - self.weights().0).clamp(0.0, 1.0)
        } else {
            0.0
        }
    }

    pub fn has_landscape(&self) -> bool { self.animation.is_some() }

    /// True when the landscape is actually visible this frame: not in the stars
    /// half of a switch, where only the stars are coming in.
    pub fn shows_landscape(&self) -> bool {
        self.has_landscape() && self.weights().0 > 0.0
    }

    /// True when kitty draws the picture and the screen keeps its own background empty.
    pub fn native(&self) -> bool { self.native.is_some() && self.animation.is_some() }

    fn play_time(&self, now: Instant) -> Duration {
        self.elapsed + self.running_since.map_or(Duration::ZERO, |start| now.saturating_duration_since(start))
    }

    pub fn pause(&mut self, now: Instant) {
        self.elapsed = self.play_time(now);
        self.running_since = None;
    }

    pub fn next_frame(&self, now: Instant) -> Option<Instant> {
        if self.fade.is_some() {
            return Some(now + SWITCH_STEP);
        }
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

    #[cfg(test)]
    pub fn draw(&mut self, buf: &mut Buffer, now: Instant, black: Color, focused: bool) {
        self.step(now);
        self.draw_landscape(buf, now, black, focused, 1.0);
    }

    /// Paints the whole backdrop for this frame: the landscape, the stars, or
    /// the switch between them fading through black. `t` is the star field's clock.
    #[allow(clippy::too_many_arguments)]
    pub fn draw_backdrop(
        &mut self,
        buf: &mut Buffer,
        area: Rect,
        now: Instant,
        palette: &Palette,
        field: &mut crate::stars::Field,
        t: f32,
        focused: bool,
    ) {
        self.step(now);
        let (landscape, stars) = self.weights();
        if self.native() {
            // Kitty draws the picture itself under the cells (with the veil while
            // it fades); the cells only hold the stars, on their own black sky.
            if stars > 0.0 {
                field.draw_on(buf, area, t, palette, stars);
            }
            return;
        }
        let landscape = if self.animation.is_some() { landscape } else { 0.0 };
        if landscape > 0.0 {
            self.draw_landscape(buf, now, palette.black, focused, landscape);
        } else if stars > 0.0 {
            field.draw_on(buf, area, t, palette, stars);
        } else {
            for cell in &mut buf.content {
                cell.reset();
                cell.set_bg(palette.black);
            }
        }
    }

    fn draw_landscape(&mut self, buf: &mut Buffer, now: Instant, black: Color, focused: bool, dim: f32) {
        if self.native.is_some() {
            return;
        }
        let Some(animation) = self.animation else {
            for cell in &mut buf.content { cell.set_bg(black); }
            return;
        };
        let size = (usize::from(buf.area.width), usize::from(buf.area.height));
        let mut changed = false;
        if focused && self.landscape_mode() == Some(Mode::Animated) && size.0 >= 20 && size.1 >= 8 {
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
        if new_size || changed || projection.dim != dim {
            projection.dim = dim;
            projection.refresh(&self.source, self.colors.as_ref().unwrap(), self.look, dim);
        }
        buf.content.clone_from_slice(&projection.cells);
    }

    /// No conversation on this frame: the next one opens with the shade coming in again.
    pub fn unshade(&mut self) {
        self.shaded = None;
        self.shaded_since = None;
    }

    /// Darkens the picture behind the conversation in `area`, whatever it holds.
    /// Call before the text is written: cells are darkened here, a native
    /// picture in `paint_native`.
    pub fn shade(&mut self, buf: &mut Buffer, area: Rect, now: Instant) {
        if !self.has_landscape() || self.weights().0 <= 0.0 {
            self.shaded = None;
            return;
        }
        let since = *self.shaded_since.get_or_insert(now);
        // A still picture has no frames to come in over.
        let come = if self.landscape_mode() == Some(Mode::Animated) {
            (now.saturating_duration_since(since).as_secs_f64() / SHADE_IN.as_secs_f64()).min(1.0)
        } else {
            1.0
        };
        let shade = Shade { area, peak: (SHADE * smooth(come) * 255.0).round() as u8 };
        self.shaded = Some(shade);
        if self.native.is_some() {
            return;
        }
        let aspect = self.projection.as_ref().map_or(0.5, |p| p.aspect);
        let screen = buf.area;
        for y in screen.top()..screen.bottom() {
            for x in screen.left()..screen.right() {
                let at = |half: f64| shade.at(f64::from(x) + 0.5, f64::from(y) + half, aspect);
                let (top, middle, bottom) = (at(0.25), at(0.5), at(0.75));
                if top == 0.0 && bottom == 0.0 {
                    continue;
                }
                let cell = &mut buf[(x, y)];
                match self.look {
                    Look::True | Look::Indexed => {
                        if cell.symbol() == "▀" {
                            cell.fg = darken(cell.fg, top);
                            cell.bg = darken(cell.bg, bottom);
                        } else {
                            cell.fg = darken(cell.fg, middle);
                            cell.bg = darken(cell.bg, middle);
                        }
                    }
                    // Too few colours to fade: black where the shade is mostly there.
                    // Indexed(0), not Black, which `show_through` would undo.
                    Look::Basic | Look::Legacy if middle > SHADE / 2.0 => {
                        cell.set_symbol(" ").set_bg(Color::Indexed(0));
                    }
                    Look::Mono if middle > SHADE / 2.0 => { cell.set_symbol(" "); }
                    _ => {}
                }
            }
        }
    }

    /// Run after the interface is drawn: wherever it painted its black, the
    /// picture shows instead, so no panel or popup is a dark hole in the scene.
    pub fn show_through(&self, buf: &mut Buffer, black: Color) {
        if !self.has_landscape() || self.weights().0 <= 0.0 {
            return;
        }
        // No projection means the terminal draws the picture under default-coloured cells.
        let cells = self.projection.as_ref().map(|p| &p.cells);
        for (index, cell) in buf.content.iter_mut().enumerate() {
            if cell.bg != black {
                continue;
            }
            match cells.and_then(|cells| cells.get(index)) {
                Some(under) if cell.symbol() == " " && self.look != Look::Mono => *cell = under.clone(),
                Some(under) => { cell.set_bg(under.bg); }
                None => { cell.set_bg(Color::Reset); }
            }
        }
    }

    /// `show_through` around the text cursor. A terminal may draw its cursor in
    /// the colour of the cell it stands on (cool-retro-term does), and a blank
    /// cell taken from the picture has the picture's dark colour: the cursor
    /// vanishes on a space and after the text. Such a cell stays blank, in `ink`.
    pub fn show_through_at_cursor(&self, buf: &mut Buffer, black: Color, cursor: Option<Position>, ink: Color) {
        let blank = cursor.filter(|&at| buf.cell(at).is_some_and(|cell| cell.symbol() == " " && cell.bg == black));
        self.show_through(buf, black);
        if let Some(cell) = blank.and_then(|at| buf.cell_mut(at)) {
            cell.set_symbol(" ").set_fg(ink);
        }
    }

    /// After a frame is drawn: hands kitty the picture for this moment, under
    /// everything the interface painted. Nothing at all happens in other terminals.
    pub fn paint_native(&mut self, out: &mut impl Write, area: Rect, now: Instant, focused: bool) -> io::Result<()> {
        self.step(now);
        let Some(mut native) = self.native.take() else { return Ok(()) };
        let veil = (self.veil() * 255.0).round() as u8;
        let result = if self.animation.is_some() {
            self.paint_image(&mut native, out, area, now, focused)
                .and_then(|()| paint_shade(&mut native, self.shaded, veil, out, area))
        } else {
            // Stars or a plain background: take what kitty still shows off the screen.
            for (index, sent) in native.sent.iter().enumerate() {
                if *sent {
                    write!(out, "\x1b_Ga=d,d=I,i={},q=2\x1b\\", IMAGE_ID_BASE + index as u32)?;
                }
            }
            if native.shade.is_some() {
                write!(out, "\x1b_Ga=d,d=I,i={SHADE_ID},q=2\x1b\\")?;
            }
            out.flush()
        };
        if self.animation.is_some() {
            self.native = Some(native);
        }
        result
    }

    fn paint_image(&mut self, native: &mut Native, out: &mut impl Write, area: Rect, now: Instant, focused: bool) -> io::Result<()> {
        let Some(animation) = self.animation else { return Ok(()) };
        let running = focused && self.landscape_mode() == Some(Mode::Animated) && area.width >= 20 && area.height >= 8;
        if running {
            self.running_since.get_or_insert(now);
        } else {
            self.pause(now);
        }
        let target = if running {
            ((self.play_time(now).as_millis() / TICK_MS) % animation.deltas.len() as u128) as usize
        } else {
            self.frame
        };
        let key = (area.width, area.height, cell_aspect().to_bits());
        if native.key != Some(key) {
            native.key = Some(key);
            native.pngs = vec![None; animation.deltas.len()];
            native.sent = vec![false; animation.deltas.len()];
            native.placed = None;
        }
        if area.width == 0 || area.height == 0 || native.placed == Some(target) {
            return Ok(());
        }
        self.seek(animation, target);
        let png = match &native.pngs[target] {
            Some(png) => png.clone(),
            None => {
                let png = encode_frame(animation, &self.source, area, cell_aspect())?;
                native.pngs[target] = Some(png.clone());
                png
            }
        };
        let id = IMAGE_ID_BASE + target as u32;
        if !native.sent[target] {
            transmit(out, id, &png)?;
            native.sent[target] = true;
        }
        let previous = native.placed;
        write!(out, "\x1b7\x1b[H")?;
        write!(out, "\x1b_Ga=p,i={id},p={PLACEMENT},x=0,y=0,c={},r={},z={},q=2,C=1\x1b\\", area.width, area.height, UNDER_CELLS - 1)?;
        if let Some(old) = previous {
            write!(out, "\x1b_Ga=d,d=i,i={},p={PLACEMENT},q=2\x1b\\", IMAGE_ID_BASE + old as u32)?;
        }
        write!(out, "\x1b8")?;
        out.flush()?;
        native.placed = Some(target);
        Ok(())
    }

    /// Removes this program's pictures from the terminal.
    pub fn forget(&self, out: &mut impl Write) -> io::Result<()> {
        let Some(native) = &self.native else { return Ok(()) };
        for (index, sent) in native.sent.iter().enumerate() {
            if *sent {
                write!(out, "\x1b_Ga=d,d=I,i={},q=2\x1b\\", IMAGE_ID_BASE + index as u32)?;
            }
        }
        if native.shade.is_some() {
            write!(out, "\x1b_Ga=d,d=I,i={SHADE_ID},q=2\x1b\\")?;
        }
        out.flush()
    }
}

/// The darkening behind the conversation: its area, and how strong it is there now.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Shade { area: Rect, peak: u8 }

impl Shade {
    /// How much of the picture is taken at a point, in cells: 0 far from the area.
    fn at(&self, x: f64, y: f64, aspect: f64) -> f64 {
        let outside = |v: f64, from: u16, to: u16| (f64::from(from) - v).max(v - f64::from(to)).max(0.0);
        let away = (outside(x, self.area.left(), self.area.right()) * aspect)
            .hypot(outside(y, self.area.top(), self.area.bottom()));
        f64::from(self.peak) / 255.0 * smooth(1.0 - (away - SHADE_FULL) / SHADE_FADE)
    }
}

/// 0 to 1 with soft ends.
fn smooth(v: f64) -> f64 {
    let v = v.clamp(0.0, 1.0);
    v * v * (3.0 - 2.0 * v)
}

fn xterm_table() -> &'static [(u8, u8, u8)] {
    static TABLE: OnceLock<Vec<(u8, u8, u8)>> = OnceLock::new();
    TABLE.get_or_init(|| (17..=255).map(xterm_color).collect())
}

fn darken(color: Color, shade: f64) -> Color {
    let dim = |v: u8| (f64::from(v) * (1.0 - shade)) as u8;
    match color {
        // Never pure black, which `show_through` takes for a panel.
        Color::Rgb(r, g, b) => Color::Rgb(dim(r), dim(g), dim(b).max(1)),
        Color::Indexed(i) if i >= 16 => {
            let (r, g, b) = xterm_color(i);
            let rgb = (dim(r), dim(g), dim(b));
            Color::Indexed(17 + nearest(rgb, xterm_table()) as u8)
        }
        other => other,
    }
}

/// Scales a colour towards black for the cross-fade.
fn fade_color(color: Color, dim: f32) -> Color {
    let dim = dim.clamp(0.0, 1.0);
    if dim >= 1.0 { return color; }
    let scale = |v: u8| (f32::from(v) * dim).round() as u8;
    match color {
        Color::Rgb(r, g, b) => Color::Rgb(scale(r), scale(g), scale(b)),
        Color::Indexed(i) if i >= 16 => {
            let (r, g, b) = xterm_color(i);
            let rgb = (scale(r), scale(g), scale(b));
            Color::Indexed(17 + nearest(rgb, xterm_table()) as u8)
        }
        other => other,
    }
}

/// Dims one landscape cell for the cross-fade. Palettes too small to blend
/// switch to black once the fade passes its middle.
fn fade_cell(cell: &mut Cell, dim: f32, look: Look) {
    if dim >= 1.0 { return; }
    match look {
        Look::True | Look::Indexed => {
            cell.fg = fade_color(cell.fg, dim);
            cell.bg = fade_color(cell.bg, dim);
        }
        Look::Basic | Look::Legacy if dim < 0.5 => {
            cell.set_symbol(" ").set_bg(Color::Indexed(0));
        }
        Look::Mono if dim < 0.5 => { cell.set_symbol(" "); }
        _ => {}
    }
}

/// The shade as a see-through picture between the scene and the text, sent
/// again only when it, the veil over the picture, or the window changes.
fn paint_shade(native: &mut Native, shade: Option<Shade>, veil: u8, out: &mut impl Write, area: Rect) -> io::Result<()> {
    let aspect = cell_aspect();
    let key = (area.width, area.height, aspect.to_bits());
    // While switching, the veil covers the whole screen even with no conversation.
    let shade = shade.or((veil > 0).then(|| Shade { area: Rect::new(0, 0, 0, 0), peak: 0 }));
    let wanted = shade.filter(|_| !area.is_empty()).map(|shade| (shade, veil, key));
    if native.shade == wanted {
        return Ok(());
    }
    if native.shade.is_some() {
        write!(out, "\x1b_Ga=d,d=I,i={SHADE_ID},q=2\x1b\\")?;
    }
    if let Some((shade, veil, _)) = wanted {
        transmit(out, SHADE_ID, &encode_shade(shade, veil, area, aspect)?)?;
        write!(out, "\x1b7\x1b[H\x1b_Ga=p,i={SHADE_ID},p={PLACEMENT},c={},r={},z={UNDER_CELLS},q=2,C=1\x1b\\\x1b8", area.width, area.height)?;
    }
    out.flush()?;
    native.shade = wanted;
    Ok(())
}

fn encode_shade(shade: Shade, veil: u8, area: Rect, aspect: f64) -> io::Result<String> {
    let (per_x, per_y) = SHADE_PIXELS;
    let width = u32::from(area.width) * u32::from(per_x);
    let height = u32::from(area.height) * u32::from(per_y);
    let mut rgba = vec![0u8; (width * height * 4) as usize];
    let veil = f64::from(veil) / 255.0;
    for (n, pixel) in rgba.chunks_exact_mut(4).enumerate() {
        let x = ((n as u32 % width) as f64 + 0.5) / f64::from(per_x);
        let y = ((n as u32 / width) as f64 + 0.5) / f64::from(per_y);
        let covered = shade.at(x, y, aspect);
        // The conversation's shade and the veil are two black layers over the picture.
        pixel[3] = ((1.0 - (1.0 - covered) * (1.0 - veil)) * 255.0) as u8;
    }
    let mut png = Vec::new();
    PngEncoder::new_with_quality(&mut png, CompressionType::Fast, PngFilter::Sub)
        .write_image(&rgba, width, height, ExtendedColorType::Rgba8)
        .map_err(io::Error::other)?;
    Ok(crate::term::base64(&png))
}

/// Kitty's graphics protocol (kitty, Ghostty), but not through a multiplexer, which needs passthrough.
/// `KVIST_SPACE_WINTER_NATIVE=1` or `0` decides by hand.
fn native_supported() -> bool {
    let forced = std::env::var("KVIST_SPACE_WINTER_NATIVE").ok();
    let term = std::env::var("TERM").unwrap_or_default();
    let own_window = ["KITTY_WINDOW_ID", "GHOSTTY_RESOURCES_DIR"].iter().any(|name| std::env::var_os(name).is_some());
    let multiplexed = std::env::var_os("TMUX").is_some() || term.starts_with("screen") || term.starts_with("tmux");
    native_enabled(forced.as_deref(), &term, own_window, multiplexed)
}

fn native_enabled(forced: Option<&str>, term: &str, own_window: bool, multiplexed: bool) -> bool {
    match forced {
        Some("0") => return false,
        Some("1") => return !multiplexed,
        _ => {}
    }
    !multiplexed && (matches!(term, "xterm-kitty" | "xterm-ghostty") || own_window)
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

/// One frame as a PNG: the scene cropped to the window's shape and dimmed in
/// the middle, the way the cells are, at the picture's own resolution.
fn encode_frame(animation: &Animation, source: &[u8], area: Rect, aspect: f64) -> io::Result<String> {
    let width = f64::from(area.width.max(1));
    let height = f64::from(area.height.max(1));
    let viewport = width * aspect / height;
    let image = animation.width as f64 / animation.height as f64;
    let (crop_w, crop_h) = if viewport >= image {
        (animation.width as f64, animation.width as f64 / viewport)
    } else {
        (animation.height as f64 * viewport, animation.height as f64)
    };
    let left = (animation.width as f64 - crop_w) / 2.0;
    let top = (animation.height as f64 - crop_h) / 2.0;
    let out_w = (crop_w.round() as usize).max(1);
    let out_h = (crop_h.round() as usize).max(1);
    let mut rgb = vec![0u8; out_w * out_h * 3];
    for y in 0..out_h {
        let sy = ((top + (y as f64 + 0.5) * crop_h / out_h as f64) as usize).min(animation.height - 1);
        let dy = ((y as f64 + 0.5) / out_h as f64 - 0.52).abs();
        for x in 0..out_w {
            let sx = ((left + (x as f64 + 0.5) * crop_w / out_w as f64) as usize).min(animation.width - 1);
            let dx = ((x as f64 + 0.5) / out_w as f64 - 0.5).abs();
            let distance = (dx / 0.40).max(dy / 0.43).min(1.0);
            let tone = (distance * (TONES - 1) as f64).round() as usize;
            let scale = 58 + tone as u32 * 5;
            let (r, g, b) = animation.colors[usize::from(source[sy * animation.width + sx])];
            let at = (y * out_w + x) * 3;
            let dim = |v: u8| (u32::from(v) * scale / 100) as u8;
            rgb[at] = dim(r);
            rgb[at + 1] = dim(g);
            rgb[at + 2] = dim(b);
        }
    }
    let mut png = Vec::new();
    PngEncoder::new_with_quality(&mut png, CompressionType::Fast, PngFilter::NoFilter)
        .write_image(&rgb, out_w as u32, out_h as u32, ExtendedColorType::Rgb8)
        .map_err(io::Error::other)?;
    Ok(crate::term::base64(&png))
}

/// Sends one PNG to kitty, in chunks of the protocol's size, and keeps it under `id`.
fn transmit(out: &mut impl Write, id: u32, png: &str) -> io::Result<()> {
    let chunks: Vec<&[u8]> = png.as_bytes().chunks(4096).collect();
    for (n, chunk) in chunks.iter().enumerate() {
        let more = u8::from(n + 1 < chunks.len());
        let chunk = std::str::from_utf8(chunk).unwrap_or_default();
        if n == 0 {
            write!(out, "\x1b_Ga=t,f=100,i={id},q=2,m={more};{chunk}\x1b\\")?;
        } else {
            write!(out, "\x1b_Gm={more};{chunk}\x1b\\")?;
        }
    }
    Ok(())
}

#[derive(Clone, Copy)]
struct Sample { top: usize, bottom: usize, tone: usize }

struct Projection {
    size: (usize, usize),
    cells: Vec<Cell>,
    samples: Vec<Sample>,
    aspect: f64,
    /// Brightness the cells were last made for (1 while no switch is fading).
    dim: f32,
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
        Self { size, cells: vec![blank; width * height], samples, aspect, dim: 1.0 }
    }

    fn refresh(&mut self, source: &[u8], colors: &Colors, look: Look, dim: f32) {
        for (cell, sample) in self.cells.iter_mut().zip(&self.samples) {
            *cell = colors.cell(look, source[sample.top], source[sample.bottom], sample.tone);
            fade_cell(cell, dim, look);
        }
        // No glyph in the physical corner, so terminals which wrap there at once
        // do not scroll; the cell keeps the picture's colour.
        if let Some(last) = self.cells.last_mut() {
            last.set_symbol(" ");
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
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
    fn a_native_frame_is_a_png_of_the_dimmed_crop() {
        let anim = Animation::embedded();
        let area = Rect::new(0, 0, 160, 45);
        let png = encode_frame(anim, &anim.first, area, 0.5).expect("a PNG");
        let bytes = crate::term::base64_decode(&png).expect("base64");
        let picture = image::load_from_memory(&bytes).expect("an image").to_rgb8();
        let (w, h) = picture.dimensions();
        assert!(w > 200 && h > 100, "{w}x{h}");
        // The middle is dimmed, the edges keep the art's own colours.
        let middle = picture.get_pixel(w / 2, h / 2).0;
        let edge = picture.get_pixel(1, h / 2).0;
        assert!(u32::from(middle.iter().sum::<u8>()) <= u32::from(edge.iter().sum::<u8>()), "{middle:?} vs {edge:?}");
    }

    #[test]
    fn black_panels_let_the_picture_through() {
        let area = Rect::new(0, 0, 80, 24);
        let black = Color::Rgb(0, 0, 0);
        let mut winter = Winter::new(Mode::Animated, Look::True);
        let mut screen = Buffer::empty(area);
        winter.draw(&mut screen, Instant::now(), black, true);
        let scene = screen.clone();
        for cell in &mut screen.content { cell.reset(); cell.set_bg(black); }
        screen[(1, 1)].set_symbol("a");
        winter.show_through(&mut screen, black);
        assert_eq!(screen[(0, 0)], scene[(0, 0)]);
        assert_eq!((screen[(1, 1)].symbol(), screen[(1, 1)].bg), ("a", scene[(1, 1)].bg));

        let native = Winter::with_native(Mode::Animated, Look::True, true);
        let mut screen = Buffer::empty(area);
        screen[(0, 0)].set_bg(black);
        native.show_through(&mut screen, black);
        assert_eq!(screen[(0, 0)].bg, Color::Reset);
    }

    #[test]
    fn the_cursor_keeps_its_colour_on_a_blank_cell() {
        let area = Rect::new(0, 0, 80, 24);
        let (black, ink) = (Color::Rgb(0, 0, 0), Color::Rgb(240, 240, 240));
        let mut winter = Winter::new(Mode::Animated, Look::True);
        let mut screen = Buffer::empty(area);
        winter.draw(&mut screen, Instant::now(), black, true);
        let scene = screen.clone();
        for cell in &mut screen.content { cell.reset(); cell.set_bg(black); }
        screen[(2, 2)].set_symbol("a");
        let mut typed = screen.clone();
        winter.show_through_at_cursor(&mut screen, black, Some(Position::new(1, 1)), ink);
        assert_eq!((screen[(1, 1)].symbol(), screen[(1, 1)].fg, screen[(1, 1)].bg), (" ", ink, scene[(1, 1)].bg));
        assert_eq!(screen[(0, 0)], scene[(0, 0)], "the rest is the picture as before");
        // A letter under the cursor keeps its own colour.
        winter.show_through_at_cursor(&mut typed, black, Some(Position::new(2, 2)), ink);
        assert_eq!((typed[(2, 2)].symbol(), typed[(2, 2)].fg), ("a", Color::Reset));
    }

    #[test]
    fn the_picture_darkens_behind_the_conversation_gradually() {
        let chat = Rect::new(0, 0, 40, 12);
        let full = Shade { area: chat, peak: 255 };
        assert_eq!(full.at(15.0, 6.0, 0.5), 1.0);
        let near = full.at(15.0, 15.0, 0.5);
        assert!(near > 0.0 && near < 1.0, "{near}");
        assert_eq!(full.at(70.0, 22.0, 0.5), 0.0);

        let mut winter = Winter::new(Mode::Animated, Look::True);
        let now = Instant::now();
        let mut scene = Buffer::empty(Rect::new(0, 0, 80, 24));
        winter.draw(&mut scene, now, Color::Rgb(0, 0, 0), true);
        let light = |c: Color| match c { Color::Rgb(r, g, b) => u32::from(r) + u32::from(g) + u32::from(b), _ => 0 };
        let mut after = |wait| {
            let mut screen = scene.clone();
            winter.shade(&mut screen, chat, now + wait);
            light(screen[(15, 6)].bg)
        };
        let (start, half, end) = (after(Duration::ZERO), after(SHADE_IN / 2), after(SHADE_IN));
        assert_eq!(start, light(scene[(15, 6)].bg));
        assert!(half < start && end < half && end * 4 < start, "{start} {half} {end}");
    }

    #[test]
    fn kitty_and_ghostty_draw_the_picture_themselves() {
        assert!(native_enabled(None, "xterm-kitty", false, false));
        assert!(native_enabled(None, "xterm-256color", true, false));
        assert!(!native_enabled(None, "xterm-256color", false, false));
        assert!(!native_enabled(None, "xterm-kitty", false, true), "tmux needs passthrough");
        assert!(!native_enabled(Some("0"), "xterm-kitty", true, false));
        assert!(native_enabled(None, "xterm-ghostty", false, false));
        assert!(native_enabled(Some("1"), "xterm-256color", false, false));
    }

    #[test]
    fn switching_to_stars_clears_the_native_picture_and_back_starts_again() {
        let mut winter = Winter::with_native(Mode::Animated, Look::True, true);
        let area = Rect::new(0, 0, 80, 24);
        let now = Instant::now();
        assert!(winter.native());
        let mut out = Vec::new();
        winter.paint_native(&mut out, area, now, true).expect("a frame");
        assert!(!out.is_empty());
        winter.set_mode_at(Mode::Stars, Some(now));
        assert_eq!(winter.mode, Mode::Stars);
        // Mid-fade the picture is still there, under a partly black veil.
        let mut out = Vec::new();
        winter.paint_native(&mut out, area, now + Duration::from_millis(150), true).expect("fading");
        assert!(winter.has_landscape() && winter.native());
        assert!(!String::from_utf8_lossy(&out).contains("a=d,d=I"), "not cleared before the fade ends");
        let veil = winter.native.as_ref().and_then(|native| native.shade).map(|(_, veil, _)| veil).unwrap_or(0);
        assert!(veil > 1 && veil < 254, "the veil is mid-way: {veil}");
        let later = now + SWITCH_FADE;
        let mut out = Vec::new();
        winter.paint_native(&mut out, area, later, true).expect("cleared");
        assert!(!winter.has_landscape() && !winter.native());
        assert!(String::from_utf8_lossy(&out).contains("a=d,d=I"), "kitty keeps no old picture");
        assert!(winter.native.is_none(), "nothing left to clear");
        winter.set_mode_at(Mode::Animated, Some(later));
        assert_eq!(winter.mode, Mode::Animated);
        assert!(winter.has_landscape() && winter.native());
        let mut out = Vec::new();
        winter.paint_native(&mut out, area, later + Duration::from_millis(1), true).expect("back");
        assert!(!out.is_empty());
    }

    #[test]
    fn shift_tab_cross_fades_the_backdrops_over_six_hundred_milliseconds() {
        let palette = Palette::new(Depth::True);
        let area = Rect::new(0, 0, 80, 24);
        let mut winter = Winter::new(Mode::Animated, Look::True);
        let mut field = crate::stars::Field::new(7);
        let mut screen = Buffer::empty(area);
        let now = Instant::now();
        let light = |buf: &Buffer| -> u32 {
            let sum = |colour: Color| match colour {
                Color::Rgb(r, g, b) => u32::from(r) + u32::from(g) + u32::from(b),
                _ => 0,
            };
            buf.content.iter().map(|cell| sum(cell.fg) + sum(cell.bg)).sum()
        };
        winter.draw_backdrop(&mut screen, area, now, &palette, &mut field, 0.0, true);
        let full = light(&screen);
        winter.set_mode_at(Mode::Stars, Some(now));
        assert_eq!(winter.next_frame(now), Some(now + SWITCH_STEP));
        // At the start of the fade it is still the winter scene.
        winter.draw_backdrop(&mut screen, area, now, &palette, &mut field, 0.0, true);
        assert_eq!(light(&screen), full);
        // The first half fades the landscape down; no stars yet.
        winter.draw_backdrop(&mut screen, area, now + Duration::from_millis(150), &palette, &mut field, 0.0, true);
        let dimming = light(&screen);
        assert!(dimming > 0 && dimming < full, "{dimming} vs {full}");
        assert!(screen.content.iter().all(|cell| cell.symbol() == " " || cell.symbol() == "▀"));
        // Halfway the screen is black, and then the stars fade in.
        winter.draw_backdrop(&mut screen, area, now + Duration::from_millis(300), &palette, &mut field, 0.0, true);
        assert_eq!(light(&screen), 0);
        winter.draw_backdrop(&mut screen, area, now + Duration::from_millis(450), &palette, &mut field, 0.0, true);
        let appearing = light(&screen);
        assert!(appearing > 0 && appearing < full, "{appearing} vs {full}");
        assert!(winter.has_landscape());
        assert!(screen.content.iter().any(|cell| cell.symbol() != " " && cell.symbol() != "▀"), "stars are visible");
        screen[(0, 0)].set_symbol(" ").set_bg(palette.black);
        winter.show_through(&mut screen, palette.black);
        assert_eq!(screen[(0, 0)].bg, palette.black, "the faded landscape does not leak behind panels");
        // After six hundred milliseconds only the stars remain.
        winter.draw_backdrop(&mut screen, area, now + SWITCH_FADE, &palette, &mut field, 0.0, true);
        assert_eq!(winter.mode, Mode::Stars);
        assert!(!winter.has_landscape());
        assert!(light(&screen) < full);
        assert!(winter.next_frame(now + SWITCH_FADE).is_none(), "the fade has ended");
    }

    #[test]
    fn pressing_shift_tab_again_mid_fade_reverses_from_the_same_frame() {
        let palette = Palette::new(Depth::True);
        let area = Rect::new(0, 0, 80, 24);
        let mut winter = Winter::new(Mode::Animated, Look::True);
        let mut field = crate::stars::Field::new(7);
        let mut screen = Buffer::empty(area);
        let now = Instant::now();
        winter.draw_backdrop(&mut screen, area, now, &palette, &mut field, 0.0, true);
        winter.set_mode_at(Mode::Stars, Some(now));
        let turn = now + Duration::from_millis(150);
        winter.draw_backdrop(&mut screen, area, turn, &palette, &mut field, 0.0, true);
        let before = screen.clone();
        winter.set_mode_at(Mode::Animated, Some(turn));
        assert_eq!(winter.mode, Mode::Animated);
        winter.draw_backdrop(&mut screen, area, turn, &palette, &mut field, 0.0, true);
        assert_eq!(before.diff(&screen).len(), 0, "reversing continues from the same mix");
        winter.draw_backdrop(&mut screen, area, now + SWITCH_FADE, &palette, &mut field, 0.0, true);
        assert!(winter.has_landscape());
        assert!(winter.fade.is_none(), "the reversed fade ended one fade length after the first press");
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
