// The squirrel of the Claude-style skin (frontends/tui/ink/ui/skins/claude-code:
// mascot.tsx, heist.ts, winter.ts, idle-thoughts.ts) in the lower right corner of
// the side panel, with every habit it has there:
//
// - it greets with six frames at two a second and stays on the last one;
// - from December to the end of February it then sits in a plaid blanket with a
//   mug and keeps going (130 ms a frame); KVIST_WINTER=1/0 forces it on or off;
// - on 19 November it wears a bandit mask and holds up a car key, with five
//   wanted stars and a line beside it; KVIST_HEIST=1/0 forces it;
// - after two minutes without a key it sits and thinks, and a bubble above it
//   shows a thought, a new one every eight seconds.
//
// It is drawn as sharp as the terminal allows (`Look`): the real picture where
// the kitty graphics protocol's Unicode placeholders work (kitty, Ghostty), so
// the picture is still ordinary text cells to this program; the same picture
// as sixel where Windows Terminal says it draws sixels (`prepare_sixel`);
// octants (2x4 pixels a cell) where the font is known to have them; quadrants
// (2x2) in any other terminal; and on the Linux console and the classic
// Windows console, whose fonts have no quadrants, half blocks (1x2), in 16
// colours on Linux. KVIST_MASCOT names a look by hand, or `off`.

use std::io::{self, Write};
use std::sync::{Mutex, OnceLock};
use std::time::Duration;

use chrono::Datelike;
use ratatui::buffer::Buffer;
use ratatui::layout::Rect;
use ratatui::style::Color;
use serde_json::Value;

use crate::palette::{self, Depth, Palette};
use crate::sixel::{self, Painter, Placement};

const GREETING_FRAME: Duration = Duration::from_millis(500);
const WINTER_FRAME: Duration = Duration::from_millis(130);
pub const IDLE_AFTER: Duration = Duration::from_secs(2 * 60);
const THOUGHT_EVERY: Duration = Duration::from_secs(8);
/// The pale cream of the skin's thought bubble, and the yellow of the wanted stars.
pub const BUBBLE_COLOR: &str = "#ffe9cc";
pub const STARS_COLOR: &str = "#ffd23f";
/// The kitty image ids: a fixed prefix and the picture's number, small enough
/// for the 24-bit colour a placeholder carries it in.
const IMAGE_ID_BASE: u32 = 0x4B_53_00;
/// The diacritics that number a placeholder's row and column, in the kitty
/// protocol's order (rowcolumn-diacritics.txt); 24 cover the squirrel.
const DIACRITICS: [char; 24] = [
    '\u{0305}', '\u{030D}', '\u{030E}', '\u{0310}', '\u{0312}', '\u{033D}', '\u{033E}', '\u{033F}', '\u{0346}', '\u{034A}',
    '\u{034B}', '\u{034C}', '\u{0350}', '\u{0351}', '\u{0352}', '\u{0357}', '\u{035B}', '\u{0363}', '\u{0364}', '\u{0365}',
    '\u{0366}', '\u{0367}', '\u{0368}', '\u{0369}',
];

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Look {
    Pictures,
    Sixel,
    Octants,
    Quadrants,
    Halves,
    Off,
}

impl Look {
    /// `KVIST_MASCOT` by hand, else what the terminal is.
    pub fn pick(chosen: Option<&str>, glyphs: Option<&str>, term: &str, env: &dyn Fn(&str) -> bool) -> Look {
        match chosen.map(str::to_lowercase).as_deref() {
            Some("off") => return Look::Off,
            Some("pictures") => return Look::Pictures,
            Some("sixel") => return Look::Sixel,
            Some("octants") => return Look::Octants,
            Some("quadrants") => return Look::Quadrants,
            Some("halves") => return Look::Halves,
            _ => {}
        }
        if term == "linux" || crate::glyphs::windows_console(env) {
            return Look::Halves;
        }
        let multiplexed = env("TMUX") || term.starts_with("screen") || term.starts_with("tmux");
        let kitty = term == "xterm-kitty" || env("KITTY_WINDOW_ID");
        let ghostty = term == "xterm-ghostty" || env("GHOSTTY_RESOURCES_DIR");
        if (kitty || ghostty) && !multiplexed {
            return Look::Pictures;
        }
        match glyphs.map(str::to_lowercase).as_deref() {
            Some("octants") => Look::Octants,
            Some("quadrants") => Look::Quadrants,
            _ if env("WT_SESSION") => Look::Octants,
            _ => Look::Quadrants,
        }
    }

    pub fn from_env() -> Look {
        let var = |name: &str| std::env::var(name).ok();
        let term = var("TERM").unwrap_or_default();
        let look = Look::pick(var("KVIST_MASCOT").as_deref(), var("KVIST_GLYPHS").as_deref(), &term, &|name| {
            std::env::var_os(name).is_some()
        });
        if look == Look::Octants && sixel_cell().is_some() { Look::Sixel } else { look }
    }
}

/// The cell size sixels are drawn at, once the terminal said it draws them.
static SIXEL_CELL: OnceLock<Option<(u32, u32)>> = OnceLock::new();

fn sixel_cell() -> Option<(u32, u32)> {
    SIXEL_CELL.get().copied().flatten()
}

/// Asks Windows Terminal whether it draws sixels, before the squirrel is first wanted; it must be
/// in raw mode. Only there by itself: older versions draw none and say so, and in WSL the answer
/// does not reach this program. `KVIST_MASCOT=sixel` asks any terminal, and trusts it without an answer.
pub fn prepare_sixel() {
    let chosen = std::env::var("KVIST_MASCOT").ok().map(|look| look.to_lowercase());
    let forced = chosen.as_deref() == Some("sixel");
    let windows_terminal = cfg!(windows) && std::env::var_os("WT_SESSION").is_some() && chosen.is_none();
    if !forced && !windows_terminal {
        return;
    }
    let cell = if cfg!(windows) { sixel::probe_windows() } else { None };
    let _ = SIXEL_CELL.set(if forced { cell.or(Some(sixel::WINDOWS_TERMINAL_CELL)) } else { cell });
}

/// Where the sixel squirrel goes this frame (set while drawing), and what the screen shows now.
static SIXEL_WANTED: Mutex<Option<Placement>> = Mutex::new(None);
static SIXEL_PAINTER: Mutex<Option<Painter>> = Mutex::new(None);

/// After a frame is drawn: puts the sixel squirrel where this frame wanted it, if it is not there yet.
pub fn paint_sixel(out: &mut impl Write, buffer: &Buffer, screen: Rect) -> io::Result<()> {
    let s = squirrel();
    if s.look != Look::Sixel {
        return Ok(());
    }
    let wanted = SIXEL_WANTED.lock().map_err(|_| io::Error::other("sixel placement lock"))?.take();
    let picture = wanted.and_then(|placement| {
        let sixel = if placement.picture == image_id(None) { &s.thinking_sixel } else { s.sixels.get((placement.picture - image_id(Some(0))) as usize)? };
        Some((placement, sixel.as_str()))
    });
    let mut painter = SIXEL_PAINTER.lock().map_err(|_| io::Error::other("sixel painter lock"))?;
    painter.get_or_insert_with(Painter::default).paint(out, buffer, screen, picture)
}

pub fn heist_day() -> bool {
    match std::env::var("KVIST_HEIST").as_deref() {
        Ok("0") => false,
        Ok("1") => true,
        _ => {
            let today = chrono::Local::now();
            today.month() == 11 && today.day() == 19
        }
    }
}

pub fn winter() -> bool {
    match std::env::var("KVIST_WINTER").as_deref() {
        Ok("1") => true,
        Ok("0") => false,
        _ => winter_in(&chrono::Local::now()),
    }
}

/// December to the end of February, the whole of it: the blanket is up on the first of December.
fn winter_in(today: &impl Datelike) -> bool {
    matches!(today.month(), 12 | 1 | 2)
}

/// One cell: the character, its colour and its background (`None`: the panel's own).
pub type Cell = (String, Option<String>, Option<String>);
type Frame = Vec<Vec<Cell>>;

pub struct Squirrel {
    pub look: Look,
    pub heist: bool,
    /// The greeting, then the winter loop if it is winter (text looks).
    frames: Vec<Frame>,
    thinking: Frame,
    /// The same as base64 PNGs (the picture look).
    pngs: Vec<String>,
    thinking_png: String,
    /// The same as sixel (the sixel look).
    sixels: Vec<String>,
    thinking_sixel: String,
    greeting: usize,
    thoughts: Vec<String>,
    rows: u16,
    columns: u16,
}

pub fn squirrel() -> &'static Squirrel {
    static SQUIRREL: OnceLock<Squirrel> = OnceLock::new();
    SQUIRREL.get_or_init(|| load(Look::from_env(), heist_day(), winter()))
}

fn load(look: Look, heist: bool, winter: bool) -> Squirrel {
    let cells: Value = serde_json::from_str(include_str!("../assets/squirrel.json")).unwrap_or_default();
    let skin: Value = serde_json::from_str(include_str!(concat!(env!("OUT_DIR"), "/mascot.json"))).unwrap_or_default();
    let kind = match look {
        Look::Octants => "octants",
        Look::Halves => "halves",
        _ => "quadrants",
    };
    let set = &cells[kind];
    let mut frames = frames_of(&set[if heist { "heist" } else { "plain" }]);
    let images = if heist { "mascot-heist-images" } else { "mascot-images" };
    let mut pngs = strings_of(&skin[images]["MASCOT_PNGS"]);
    let greeting = frames.len();
    if winter && !heist {
        frames.extend(frames_of(&set["winter"]));
        pngs.extend(strings_of(&skin["mascot-winter-images"]["MASCOT_PNGS"]));
    }
    let thinking_png = skin["mascot-images"]["MASCOT_THINKING_PNG"].as_str().unwrap_or_default().to_string();
    let rows = cells["rows"].as_u64().unwrap_or(0) as u16;
    let columns = cells["columns"].as_u64().unwrap_or(0) as u16;
    let as_sixel = |png: &String| match (look, sixel_cell()) {
        (Look::Sixel, Some(cell)) => sixel::from_png(png, columns, rows, cell).unwrap_or_default(),
        _ => String::new(),
    };
    Squirrel {
        look,
        heist,
        thinking: frames_of(&set["thinking"]).into_iter().next().unwrap_or_default(),
        frames,
        sixels: pngs.iter().map(as_sixel).collect(),
        thinking_sixel: as_sixel(&thinking_png),
        pngs,
        thinking_png,
        greeting,
        thoughts: strings_of(&skin["idle-thoughts"]["IDLE_THOUGHTS"]),
        rows,
        columns,
    }
}

fn strings_of(value: &Value) -> Vec<String> {
    value.as_array().into_iter().flatten().filter_map(|v| v.as_str().map(str::to_string)).collect()
}

pub fn frames_of(value: &Value) -> Vec<Frame> {
    let text = |v: &Value| v.as_str().map(str::to_string);
    let cell = |c: &Value| (text(&c[0]).unwrap_or_else(|| " ".into()), text(&c[1]), text(&c[2]));
    let row = |r: &Value| r.as_array().map(|cells| cells.iter().map(cell).collect()).unwrap_or_default();
    let frame = |f: &Value| f.as_array().map(|rows| rows.iter().map(row).collect()).unwrap_or_default();
    value.as_array().map(|all| all.iter().map(frame).collect()).unwrap_or_default()
}

/// The frame `elapsed` after the start, and how long until the next one (`None` once it stays put).
fn frame_in(elapsed: Duration, greeting: usize, total: usize) -> (usize, Option<Duration>) {
    let greeting_time = GREETING_FRAME * greeting.saturating_sub(1) as u32;
    if elapsed < greeting_time {
        let index = (elapsed.as_millis() / GREETING_FRAME.as_millis()) as usize;
        return (index, Some(GREETING_FRAME * (index as u32 + 1) - elapsed));
    }
    let winter = total.saturating_sub(greeting);
    if winter == 0 {
        return (greeting.saturating_sub(1), None);
    }
    // The last greeting frame shows for one greeting beat, then the winter loop runs.
    let since = elapsed - greeting_time;
    if since < GREETING_FRAME {
        return (greeting - 1, Some(GREETING_FRAME - since));
    }
    let looped = (since - GREETING_FRAME).as_millis() / WINTER_FRAME.as_millis();
    (greeting + (looped as usize % winter), Some(WINTER_FRAME))
}

fn image_id(frame: Option<usize>) -> u32 {
    frame.map_or(IMAGE_ID_BASE, |index| IMAGE_ID_BASE + 1 + index as u32)
}

impl Squirrel {
    /// Columns and rows it takes; nothing when it is off.
    pub fn size(&self) -> (u16, u16) {
        if self.look == Look::Off { (0, 0) } else { (self.columns, self.rows) }
    }

    /// Draws the squirrel with its top left corner at (`x`, `y`); `idle`: it sits and thinks.
    /// Returns how long until it changes.
    pub fn draw(&self, buf: &mut Buffer, x: u16, y: u16, elapsed: Duration, idle: bool, palette: &Palette) -> Option<Duration> {
        if self.look == Look::Off {
            return None;
        }
        let (index, next) = if idle { (None, None) } else {
            let (index, next) = frame_in(elapsed, self.greeting, self.frames.len().max(self.pngs.len()));
            (Some(index), next)
        };
        if self.look == Look::Pictures {
            self.placeholders(buf, x, y, image_id(index));
            return next;
        }
        if self.look == Look::Sixel {
            let placement = Placement { area: Rect::new(x, y, self.columns, self.rows), picture: image_id(index) };
            if let Ok(mut wanted) = SIXEL_WANTED.lock() {
                *wanted = Some(placement);
            }
            return next;
        }
        let frame = match index {
            None => &self.thinking,
            Some(index) => self.frames.get(index)?,
        };
        draw_cells(buf, x, y, frame, palette);
        next
    }

    fn placeholders(&self, buf: &mut Buffer, x: u16, y: u16, id: u32) {
        placeholders(buf, x, y, id, self.columns, self.rows);
    }

    /// Sends every picture once, each with a virtual placement the placeholders show at the squirrel's size.
    pub fn upload(&self, out: &mut impl Write) -> io::Result<()> {
        if self.look != Look::Pictures {
            return Ok(());
        }
        upload(out, image_id(None), &self.thinking_png, self.columns, self.rows)?;
        for (index, png) in self.pngs.iter().enumerate() {
            upload(out, image_id(Some(index)), png, self.columns, self.rows)?;
        }
        out.flush()
    }

    /// The thought in the bubble `idle_for` after the last key; `seed` picks where the list starts.
    pub fn thought(&self, idle_for: Duration, seed: usize) -> &str {
        if self.thoughts.is_empty() {
            return "…";
        }
        let turn = (idle_for.saturating_sub(IDLE_AFTER).as_millis() / THOUGHT_EVERY.as_millis()) as usize;
        &self.thoughts[(seed + turn) % self.thoughts.len()]
    }
}

/// The placeholder cells of one picture: each names its row and column, and its colour is the picture's id.
pub fn placeholders(buf: &mut Buffer, x: u16, y: u16, id: u32, columns: u16, rows: u16) {
    let color = Color::Rgb((id >> 16) as u8, (id >> 8) as u8, id as u8);
    for row in 0..rows.min(DIACRITICS.len() as u16) {
        for column in 0..columns.min(DIACRITICS.len() as u16) {
            let Some(cell) = buf.cell_mut((x + column, y + row)) else { continue };
            cell.set_symbol(&format!("\u{10EEEE}{}{}", DIACRITICS[row as usize], DIACRITICS[column as usize]));
            cell.set_fg(color);
        }
    }
}

/// Draws a frame of `[char, fg, bg]` cells with its top left corner at (`x`, `y`); a blank cell without a background is left alone.
pub fn draw_cells(buf: &mut Buffer, x: u16, y: u16, frame: &[Vec<Cell>], palette: &Palette) {
    for (dy, row) in frame.iter().enumerate() {
        for (dx, (symbol, fg, bg)) in row.iter().enumerate() {
            if symbol == " " && bg.is_none() {
                continue;
            }
            let Some(cell) = buf.cell_mut((x + dx as u16, y + dy as u16)) else { continue };
            let (symbol, fg, bg) = console_cell(symbol, fg.as_deref(), bg.as_deref(), palette);
            cell.set_symbol(symbol);
            if let Some(color) = fg {
                cell.set_fg(color);
            }
            if let Some(color) = bg {
                cell.set_bg(color);
            }
        }
    }
}

/// A cell's colours for the terminal. On the Linux console a background can be
/// only one of the 8 dark colours, so a half block whose lower colour is a
/// bright one is turned over (▀ for ▄): the bright colour becomes the
/// foreground, which may be any of the 16.
fn console_cell<'a>(symbol: &'a str, fg: Option<&str>, bg: Option<&str>, palette: &Palette) -> (&'a str, Option<Color>, Option<Color>) {
    if palette.depth != Depth::Basic {
        return (symbol, fg.and_then(|c| palette.hex(c)), bg.and_then(|c| palette.hex(c)));
    }
    let index = |hex: Option<&str>| hex.and_then(palette::rgb).map(|(r, g, b)| palette::vga_index(r, g, b));
    let (mut symbol, mut fg, mut bg) = (symbol, index(fg), index(bg));
    if bg.is_some_and(|b| b >= 8) && fg.is_none_or(|f| f < 8) {
        let flipped = match symbol {
            "▀" => Some("▄"),
            "▄" => Some("▀"),
            _ => None,
        };
        if let Some(flipped) = flipped {
            symbol = flipped;
            std::mem::swap(&mut fg, &mut bg);
        }
    }
    // What is still bright in the background shows as its dark twin.
    let bg = bg.map(|b| if b >= 8 && b != 8 { b - 8 } else if b == 8 { 0 } else { b });
    (symbol, fg.map(palette::named), bg.map(palette::named))
}

pub fn upload(out: &mut impl Write, id: u32, png_base64: &str, columns: u16, rows: u16) -> io::Result<()> {
    const CHUNK: usize = 4096;
    let chunks: Vec<&[u8]> = png_base64.as_bytes().chunks(CHUNK).collect();
    for (at, chunk) in chunks.iter().enumerate() {
        let more = u8::from(at + 1 < chunks.len());
        let chunk = std::str::from_utf8(chunk).unwrap_or_default();
        if at == 0 {
            write!(out, "\x1b_Ga=t,f=100,t=d,i={id},q=2,m={more};{chunk}\x1b\\")?;
        } else {
            write!(out, "\x1b_Gm={more};{chunk}\x1b\\")?;
        }
    }
    write!(out, "\x1b_Ga=p,U=1,i={id},c={columns},r={rows},q=2\x1b\\")
}

/// Removes this program's pictures from the terminal.
pub fn forget(out: &mut impl Write) -> io::Result<()> {
    if squirrel().look != Look::Pictures {
        return Ok(());
    }
    let count = squirrel().pngs.len() as u32 + 1;
    for id in IMAGE_ID_BASE..IMAGE_ID_BASE + count {
        write!(out, "\x1b_Ga=d,d=I,i={id},q=2\x1b\\")?;
    }
    out.flush()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_look_has_the_squirrel_at_one_size() {
        for look in [Look::Octants, Look::Quadrants, Look::Halves] {
            let plain = load(look, false, false);
            assert_eq!(plain.frames.len(), 6, "{look:?}");
            assert_eq!(plain.size(), (24, 12));
            assert_eq!(plain.frames[0].len(), 12);
            assert!(plain.frames.iter().all(|f| f.iter().all(|row| row.len() == 24)));
            assert!(!plain.thinking.is_empty());
        }
        let winter = load(Look::Quadrants, false, true);
        assert!(winter.frames.len() > 6 && winter.pngs.len() == winter.frames.len());
        let heist = load(Look::Quadrants, true, true);
        assert_eq!(heist.frames.len(), heist.greeting, "the heist day keeps its own squirrel");
        assert!(load(Look::Pictures, false, false).thoughts.len() > 5);
    }

    #[test]
    fn every_picture_becomes_a_sixel_the_squirrels_size() {
        let squirrel = load(Look::Pictures, false, true);
        for png in squirrel.pngs.iter().chain(std::iter::once(&squirrel.thinking_png)) {
            let sixel = sixel::from_png(png, squirrel.columns, squirrel.rows, sixel::WINDOWS_TERMINAL_CELL).expect("a PNG");
            assert!(sixel.starts_with("\x1bP0;1;0q\"1;1;240;240#0;2;"), "{}", &sixel[..40]);
            assert!(sixel.ends_with("-\x1b\\"));
        }
    }

    #[test]
    fn halves_use_only_glyphs_every_console_font_has() {
        let halves = load(Look::Halves, false, true);
        let all = halves.frames.iter().chain(std::iter::once(&halves.thinking));
        for frame in all {
            for (symbol, _, _) in frame.iter().flatten() {
                assert!([" ", "▀", "▄", "█"].contains(&symbol.as_str()), "{symbol}");
            }
        }
    }

    #[test]
    fn the_terminal_picks_the_sharpest_look() {
        let none = |_: &str| false;
        assert_eq!(Look::pick(None, None, "linux", &none), Look::Halves);
        assert_eq!(Look::pick(None, None, "xterm-kitty", &none), Look::Pictures);
        assert_eq!(Look::pick(None, None, "xterm-kitty", &|n| n == "TMUX"), Look::Quadrants);
        assert_eq!(Look::pick(None, None, "xterm-256color", &|n| n == "WT_SESSION"), Look::Octants);
        assert_eq!(Look::pick(None, Some("octants"), "alacritty", &none), Look::Octants);
        assert_eq!(Look::pick(None, None, "alacritty", &none), Look::Quadrants);
        assert_eq!(Look::pick(Some("off"), None, "xterm-kitty", &none), Look::Off);
    }

    #[test]
    fn a_bright_lower_half_on_the_console_is_turned_over() {
        let palette = Palette::new(Depth::Basic);
        let (symbol, fg, bg) = console_cell("▄", Some("#202020"), Some("#fc8a38"), &palette);
        assert_eq!((symbol, fg, bg), ("▀", Some(Color::LightRed), Some(Color::Black)));
    }

    #[test]
    fn winter_runs_from_the_first_of_december_to_the_end_of_february() {
        for (month, day) in [(12, 1), (12, 31), (1, 1), (2, 28)] {
            let date = chrono::NaiveDate::from_ymd_opt(2027, month, day).unwrap();
            assert!(winter_in(&date), "{date} is winter");
        }
        for (month, day) in [(3, 1), (11, 30), (11, 19), (7, 15)] {
            let date = chrono::NaiveDate::from_ymd_opt(2027, month, day).unwrap();
            assert!(!winter_in(&date), "{date} is not winter");
        }
    }

    #[test]
    fn the_greeting_plays_once_and_winter_loops_after_it() {
        assert_eq!(frame_in(Duration::from_millis(1200), 6, 6).0, 2);
        assert_eq!(frame_in(Duration::from_secs(60), 6, 6), (5, None));
        assert_eq!(frame_in(Duration::from_millis(2600), 6, 15).0, 5);
        assert_eq!(frame_in(Duration::from_millis(3000 + 130 * 4), 6, 15), (10, Some(WINTER_FRAME)));
        assert_eq!(frame_in(Duration::from_millis(3000 + 130 * 9), 6, 15).0, 6, "the loop starts again");
    }
}
