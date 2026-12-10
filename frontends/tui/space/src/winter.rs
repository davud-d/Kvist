// The supplied winter landscape, as cells rather than terminal escape sequences.
// Ratatui owns the terminal and diffs the final composition, including overlays.
use std::sync::OnceLock;
use std::time::{Duration, Instant};

use ratatui::buffer::{Buffer, Cell};
use ratatui::style::Color;
use serde_json::Value;

use crate::palette::{self, Depth, Palette};

const WIDTH: usize = 100;
const HEIGHT: usize = 30;
const TICK_MS: u128 = 80;

type Delta = Vec<(usize, Cell)>;

struct Animation {
    first: Vec<Cell>,
    deltas: Vec<Delta>,
    loop_delta: Delta,
}

impl Animation {
    fn parse(data: &str, look: Look) -> Self {
        let root: Value = serde_json::from_str(data).expect("embedded winter JSON");
        assert_eq!(root["version"].as_u64(), Some(1));
        assert_eq!(root["cols"].as_u64(), Some(WIDTH as u64));
        assert_eq!(root["rows"].as_u64(), Some(HEIGHT as u64));
        let frames = root["frames"].as_array().expect("winter frames");
        assert!(
            frames
                .iter()
                .all(|f| f["duration_ms"].as_u64() == Some(TICK_MS as u64))
        );
        let first: Vec<_> = frames[0]["cells"]
            .as_array()
            .expect("winter cells")
            .iter()
            .map(|v| look.cell(tuple(v)))
            .collect();
        assert_eq!(first.len(), WIDTH * HEIGHT);
        let decode_delta = |v: &Value| -> Delta {
            tuple(v)
                .iter()
                .map(|v| {
                    let entry = tuple(v);
                    let index =
                        usize::try_from(entry[0].as_u64().expect("winter cell index")).unwrap();
                    assert!(index < first.len());
                    (index, look.cell(&entry[1..]))
                })
                .collect()
        };
        Self {
            deltas: frames[1..]
                .iter()
                .map(|f| decode_delta(&f["changes"]))
                .collect(),
            loop_delta: decode_delta(&root["loop_changes"]),
            first,
        }
    }

    fn len(&self) -> usize {
        self.deltas.len() + 1
    }
}

fn tuple(v: &Value) -> &[Value] {
    v.as_array().expect("winter cell tuple")
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Mode {
    Stars,
    Animated,
    Static,
    Off,
}

impl Mode {
    fn pick(choice: Option<&str>, winter: bool, term: &str) -> Self {
        if term == "dumb" {
            return Self::Off;
        }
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
enum Look {
    Basic,
    Indexed,
    True,
    Legacy,
    Mono,
}

impl Look {
    fn pick(
        depth: Depth,
        term: &str,
        glyph: Option<&str>,
        no_color: bool,
        locale: Option<&str>,
    ) -> Self {
        if no_color || glyph == Some("ascii") {
            return Self::Mono;
        }
        if glyph == Some("cell") || glyph != Some("half") && matches!(locale, Some("C" | "POSIX")) {
            return Self::Legacy;
        }
        match (term, depth) {
            ("linux", _) | (_, Depth::Basic) => Self::Basic,
            (_, Depth::True) => Self::True,
            (_, Depth::Indexed) => Self::Indexed,
        }
    }

    fn animation(self) -> &'static Animation {
        static BASIC: OnceLock<Animation> = OnceLock::new();
        static INDEXED: OnceLock<Animation> = OnceLock::new();
        static TRUE: OnceLock<Animation> = OnceLock::new();
        static LEGACY: OnceLock<Animation> = OnceLock::new();
        static MONO: OnceLock<Animation> = OnceLock::new();
        let (cache, data) = match self {
            Self::Basic => (&BASIC, include_str!("../assets/100x30-16.json")),
            Self::Indexed => (&INDEXED, include_str!("../assets/100x30-256.json")),
            Self::True => (&TRUE, include_str!("../assets/100x30-256.json")),
            Self::Legacy => (&LEGACY, include_str!("../assets/100x30-legacy.json")),
            Self::Mono => (&MONO, include_str!("../assets/100x30-mono.json")),
        };
        cache.get_or_init(|| Animation::parse(data, self))
    }

    fn cell(self, v: &[Value]) -> Cell {
        let symbol = v[0].as_str().expect("winter glyph");
        assert!(matches!(
            symbol,
            " " | "▀" | "▄" | "█" | "." | "-" | ":" | "=" | "+" | "*" | "#" | "%" | "@"
        ));
        let color = |value: &Value, foreground| {
            if value.is_null() {
                return Color::Reset;
            }
            let i = u8::try_from(value.as_u64().expect("winter colour index")).unwrap();
            match self {
                Self::Basic | Self::Legacy => {
                    assert!(i < if foreground { 16 } else { 8 });
                    palette::named(i)
                }
                Self::Indexed => Color::Indexed(i),
                Self::True => xterm_rgb(i),
                Self::Mono => unreachable!("monochrome winter asset has no colours"),
            }
        };
        let mut cell = Cell::EMPTY;
        cell.set_symbol(symbol)
            .set_fg(color(&v[1], true))
            .set_bg(color(&v[2], false));
        cell
    }
}

// The fixed part of xterm-256, not the 16 user-configurable colours. Shelve the
// finest shades a little further back on terminals that can express them.
fn xterm_rgb(i: u8) -> Color {
    assert!(i >= 16);
    let (r, g, b) = if i >= 232 {
        let gray = 8 + (i - 232) * 10;
        (gray, gray, gray)
    } else {
        const CUBE: [u8; 6] = [0, 95, 135, 175, 215, 255];
        let i = usize::from(i - 16);
        (CUBE[i / 36], CUBE[i / 6 % 6], CUBE[i % 6])
    };
    let dim = |v| (u16::from(v) * 4 / 5) as u8;
    Color::Rgb(dim(r), dim(g), dim(b))
}

pub struct Winter {
    pub mode: Mode,
    animation: Option<&'static Animation>,
    source: Vec<Cell>,
    frame: usize,
    projection: Option<Projection>,
    // Time is counted only while the scene is running, including any late draws.
    elapsed: Duration,
    running_since: Option<Instant>,
}

impl Winter {
    pub fn from_env(palette: &Palette) -> Self {
        let term = std::env::var("TERM").unwrap_or_default();
        let choice = std::env::var("KVIST_SPACE_BACKGROUND").ok();
        let glyph = std::env::var("KVIST_SPACE_WINTER_GLYPHS").ok();
        let no_color = std::env::var_os("NO_COLOR").is_some_and(|v| !v.is_empty());
        let locale = ["LC_ALL", "LC_CTYPE", "LANG"]
            .iter()
            .find_map(|key| std::env::var(key).ok().filter(|v| !v.is_empty()));
        let mode = Mode::pick(choice.as_deref(), crate::mascot::winter(), &term);
        Self::new(
            mode,
            Look::pick(
                palette.depth,
                &term,
                glyph.as_deref(),
                no_color,
                locale.as_deref(),
            ),
        )
    }

    fn new(mode: Mode, look: Look) -> Self {
        let animation = matches!(mode, Mode::Animated | Mode::Static).then(|| look.animation());
        Self {
            mode,
            animation,
            source: animation.map_or_else(Vec::new, |a| a.first.clone()),
            frame: 0,
            projection: None,
            elapsed: Duration::ZERO,
            running_since: None,
        }
    }

    pub fn has_landscape(&self) -> bool {
        self.animation.is_some()
    }

    fn play_time(&self, now: Instant) -> Duration {
        self.elapsed
            + self
                .running_since
                .map_or(Duration::ZERO, |start| now.saturating_duration_since(start))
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

    fn seek(&mut self, animation: &Animation, target: usize) {
        // Complete cycles have no effect. Catch up to the current frame without
        // drawing any intervening frame, even after a long stall.
        while self.frame != target {
            let delta = animation
                .deltas
                .get(self.frame)
                .unwrap_or(&animation.loop_delta);
            for (index, cell) in delta {
                self.source[*index].clone_from(cell);
                if let Some(projection) = &mut self.projection {
                    projection.update(*index, cell);
                }
            }
            self.frame = (self.frame + 1) % animation.len();
        }
    }

    pub fn draw(&mut self, buf: &mut Buffer, now: Instant, black: Color, focused: bool) {
        let Some(animation) = self.animation else {
            // Ratatui's current buffer is empty at the start of composition.
            for cell in &mut buf.content {
                cell.set_bg(black);
            }
            return;
        };
        let size = (usize::from(buf.area.width), usize::from(buf.area.height));
        if focused && self.mode == Mode::Animated && size.0 >= 20 && size.1 >= 8 {
            self.running_since.get_or_insert(now);
            let target =
                ((self.play_time(now).as_millis() / TICK_MS) % animation.len() as u128) as usize;
            self.seek(animation, target);
        } else {
            self.pause(now);
        }
        let projection = self
            .projection
            .take()
            .filter(|p| p.size == size)
            .unwrap_or_else(|| Projection::new(size, &self.source, black));
        buf.content.clone_from_slice(&projection.cells);
        self.projection = Some(projection);
    }
}

struct Projection {
    size: (usize, usize),
    cells: Vec<Cell>,
    // Inverse nearest-neighbour map: each source cell owns a rectangle of
    // destination cells, possibly empty. Compute it only on resize.
    xs: [usize; WIDTH + 1],
    ys: [usize; HEIGHT + 1],
}

impl Projection {
    fn new(size: (usize, usize), source: &[Cell], black: Color) -> Self {
        let (width, height) = size;
        // Fit the scene without distorting it on wide or tall windows. Keep the
        // cabin and trees in view; the extra edges use Space's usual ground.
        let w = width.min((height * WIDTH / HEIGHT).max(1));
        let h = height.min((width * HEIGHT / WIDTH).max(1));
        let mut blank = Cell::EMPTY;
        blank.set_bg(black);
        let mut projection = Self {
            size,
            cells: vec![blank; width * height],
            xs: std::array::from_fn(|i| (width - w) / 2 + (i * w).div_ceil(WIDTH)),
            ys: std::array::from_fn(|i| (height - h) / 2 + (i * h).div_ceil(HEIGHT)),
        };
        for (i, cell) in source.iter().enumerate() {
            projection.update(i, cell);
        }
        projection
    }

    fn update(&mut self, index: usize, cell: &Cell) {
        let (x, y) = (index % WIDTH, index / WIDTH);
        let (left, right) = (self.xs[x], self.xs[x + 1]);
        let (width, height) = self.size;
        if left == right {
            return;
        }
        for row in self.ys[y]..self.ys[y + 1] {
            // Don't paint the physical bottom-right cell with scenery: writing
            // a glyph there can scroll consoles that wrap immediately.
            let right = if row + 1 == height {
                right.min(width - 1)
            } else {
                right
            };
            let start = row * width;
            self.cells[start + left..start + right].fill(cell.clone());
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use ratatui::layout::Rect;
    use unicode_width::UnicodeWidthStr;

    #[test]
    fn all_palettes_decode_and_the_last_delta_restores_the_first_frame() {
        for look in [
            Look::Basic,
            Look::Indexed,
            Look::True,
            Look::Legacy,
            Look::Mono,
        ] {
            let anim = look.animation();
            assert_eq!(anim.len(), 120);
            assert!(
                anim.first
                    .iter()
                    .chain(anim.deltas.iter().flatten().map(|(_, c)| c))
                    .all(|c| c.symbol().width() == 1)
            );
            let mut winter = Winter::new(Mode::Animated, look);
            winter.seek(anim, 119);
            assert_ne!(winter.source, anim.first);
            winter.seek(anim, 0);
            assert_eq!(winter.source, anim.first);
        }
    }

    #[test]
    fn only_changed_cells_are_projected_and_the_clock_survives_resize_and_pause() {
        let mut winter = Winter::new(Mode::Animated, Look::Basic);
        let mut a = Buffer::empty(Rect::new(0, 0, 100, 30));
        let now = Instant::now();
        winter.draw(&mut a, now, Color::Black, true);
        let first = a.clone();
        assert_eq!(
            winter.next_frame(now),
            Some(now + Duration::from_millis(80))
        );
        winter.draw(&mut a, now + Duration::from_millis(80), Color::Black, true);
        let changed = first.diff(&a);
        assert_eq!(changed.len(), Look::Basic.animation().deltas[0].len());
        assert_eq!(a[(99, 29)].symbol(), " ");
        winter.pause(now + Duration::from_millis(90));
        assert_eq!(winter.next_frame(now), None);
        let mut b = Buffer::empty(Rect::new(3, 4, 80, 24));
        let resumed = now + Duration::from_secs(60);
        winter.draw(&mut b, resumed, Color::Black, true);
        assert_eq!(winter.frame, 1);
        assert_eq!(
            winter.next_frame(resumed),
            Some(resumed + Duration::from_millis(70))
        );
        winter.draw(
            &mut b,
            resumed + Duration::from_millis(80 * 119),
            Color::Black,
            true,
        );
        assert_eq!(winter.frame, 0);
        let mut small = Buffer::empty(Rect::new(0, 0, 10, 5));
        winter.draw(
            &mut small,
            resumed + Duration::from_secs(10),
            Color::Black,
            true,
        );
        assert_eq!(winter.next_frame(resumed + Duration::from_secs(10)), None);
    }

    #[test]
    fn seasonal_override_and_terminal_fallbacks() {
        assert_eq!(Mode::pick(None, true, "linux"), Mode::Animated);
        assert_eq!(Mode::pick(None, false, "linux"), Mode::Stars);
        assert_eq!(Mode::pick(Some("static"), true, "xterm"), Mode::Static);
        assert_eq!(Mode::pick(Some("winter"), true, "dumb"), Mode::Off);
        assert_eq!(
            Look::pick(Depth::True, "linux", None, false, None),
            Look::Basic
        );
        assert_eq!(
            Look::pick(Depth::True, "xterm", None, true, None),
            Look::Mono
        );
        assert_eq!(
            Look::pick(Depth::True, "linux", None, false, Some("C")),
            Look::Legacy
        );
    }
}
