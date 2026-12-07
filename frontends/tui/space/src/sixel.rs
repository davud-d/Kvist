// Sixel pictures, for the squirrel in Windows Terminal (1.22 and later), which
// has no kitty graphics but draws sixels. A sixel is pixels written at the
// cursor, not cells: ratatui knows nothing of it, so the squirrel's cells stay
// blank and the picture is painted over them after each frame that needs it
// (a new picture, a new place, or cells under it that something else drew on
// and gave back). Writing text over a sixel erases it there, as in xterm.

use std::collections::HashMap;
use std::io::{self, Write};
use std::time::{Duration, Instant};

use crossterm::event::{self, Event, KeyCode, KeyEventKind};
use image::RgbaImage;
use image::imageops::FilterType;
use ratatui::buffer::Buffer;
use ratatui::layout::Rect;
use ratatui::style::Color;

/// The cell Windows Terminal draws sixels at, whatever its font: it scales the picture to the real cells.
pub const WINDOWS_TERMINAL_CELL: (u32, u32) = (10, 20);
/// How long the terminal has to answer; every terminal answers DA1 at once.
const PROBE_WAIT: Duration = Duration::from_millis(500);
const MAX_COLORS: usize = 256;

type Rgb = (u8, u8, u8);

/// Asks the terminal for its cell size in pixels (`CSI 16 t`) and its attributes (DA1, which comes
/// last); the cell size if the attributes include 4, sixel graphics. On Windows the answers arrive as
/// typed keys, which is how crossterm hands them over there; elsewhere it keeps DA1 to itself.
pub fn probe_windows() -> Option<(u32, u32)> {
    let mut out = io::stdout();
    write!(out, "\x1b[16t\x1b[c").ok()?;
    out.flush().ok()?;
    let deadline = Instant::now() + PROBE_WAIT;
    let mut answer = String::new();
    while !answer_complete(&answer) {
        let left = deadline.saturating_duration_since(Instant::now());
        if left.is_zero() || !event::poll(left).ok()? {
            return None;
        }
        let Ok(Event::Key(key)) = event::read() else { continue };
        if key.kind != KeyEventKind::Press {
            continue;
        }
        match key.code {
            KeyCode::Esc => answer.push('\x1b'),
            KeyCode::Char(c) => answer.push(c),
            _ => {}
        }
    }
    parse_answer(&answer)
}

fn answer_complete(answer: &str) -> bool {
    answer.rfind("\x1b[?").is_some_and(|at| answer[at..].ends_with('c'))
}

/// `ESC[6;H;Wt` (optional) and `ESC[?…c` → the cell size, if sixel is among the attributes.
fn parse_answer(answer: &str) -> Option<(u32, u32)> {
    let at = answer.rfind("\x1b[?")?;
    let attributes = answer[at + 3..].trim_end_matches('c');
    if !attributes.split(';').any(|a| a == "4") {
        return None;
    }
    let cell = answer.split("\x1b[6;").nth(1).and_then(|rest| {
        let (height, rest) = rest.split_once(';')?;
        let (width, _) = rest.split_once('t')?;
        Some((width.parse().ok()?, height.parse().ok()?))
    });
    Some(cell.filter(|&(w, h): &(u32, u32)| w > 0 && h > 0).unwrap_or(WINDOWS_TERMINAL_CELL))
}

/// A base64 PNG stretched over `columns` x `rows` cells of `cell` pixels, as sixel; pixel art keeps hard
/// edges. It is laid on the panel's black, so every frame covers the one before it whole.
pub fn from_png(png_base64: &str, columns: u16, rows: u16, cell: (u32, u32)) -> Option<String> {
    let bytes = crate::term::base64_decode(png_base64)?;
    let mut picture = image::load_from_memory(&bytes).ok()?.to_rgba8();
    for pixel in picture.pixels_mut() {
        let [r, g, b, a] = pixel.0;
        let on_black = |c: u8| (u16::from(c) * u16::from(a) / 255) as u8;
        pixel.0 = [on_black(r), on_black(g), on_black(b), 255];
    }
    let (width, height) = (u32::from(columns) * cell.0, u32::from(rows) * cell.1);
    Some(encode(&image::imageops::resize(&picture, width, height, FilterType::Nearest)))
}

/// Sixel with a transparent background (P2 = 1) and square pixels (raster attributes 1:1).
pub fn encode(picture: &RgbaImage) -> String {
    let (width, height) = picture.dimensions();
    let (colors, index) = palette(picture);
    let mut out = format!("\x1bP0;1;0q\"1;1;{width};{height}");
    for (i, (r, g, b)) in colors.iter().enumerate() {
        let percent = |c: u8| u32::from(c) * 100 / 255;
        out.push_str(&format!("#{i};2;{};{};{}", percent(*r), percent(*g), percent(*b)));
    }
    for top in (0..height).step_by(6) {
        let band: Vec<Vec<Option<usize>>> =
            (top..(top + 6).min(height)).map(|y| (0..width).map(|x| index(picture.get_pixel(x, y).0)).collect()).collect();
        let mut used: Vec<usize> = band.iter().flatten().flatten().copied().collect();
        used.sort_unstable();
        used.dedup();
        for color in used {
            out.push_str(&format!("#{color}"));
            let column = |x: usize| band.iter().enumerate().fold(0u8, |bits, (dy, row)| bits | (u8::from(row[x] == Some(color)) << dy));
            run_lengths(&mut out, (0..width as usize).map(column));
            out.push('$');
        }
        out.push('-');
    }
    out.push_str("\x1b\\");
    out
}

/// The picture's opaque colours, made coarser until at most 256 are left, and the register of a pixel.
fn palette(picture: &RgbaImage) -> (Vec<Rgb>, impl Fn([u8; 4]) -> Option<usize>) {
    let mut shift = 0;
    let coarse = move |shift: u32, [r, g, b, _]: [u8; 4]| (r >> shift << shift, g >> shift << shift, b >> shift << shift);
    let mut registers: HashMap<Rgb, usize> = HashMap::new();
    loop {
        registers.clear();
        for pixel in picture.pixels().filter(|p| p.0[3] >= 128) {
            let next = registers.len();
            registers.entry(coarse(shift, pixel.0)).or_insert(next);
        }
        if registers.len() <= MAX_COLORS || shift >= 5 {
            break;
        }
        shift += 1;
    }
    let mut colors = vec![(0, 0, 0); registers.len()];
    for (&color, &i) in &registers {
        colors[i] = color;
    }
    (colors, move |pixel: [u8; 4]| if pixel[3] < 128 { None } else { registers.get(&coarse(shift, pixel)).copied() })
}

/// Sixel characters, a run of four or more written once with its count.
fn run_lengths(out: &mut String, columns: impl Iterator<Item = u8>) {
    let mut run: Option<(u8, usize)> = None;
    let flush = |out: &mut String, (bits, count): (u8, usize)| {
        let symbol = char::from(63 + bits);
        if count >= 4 {
            out.push_str(&format!("!{count}{symbol}"));
        } else {
            out.extend(std::iter::repeat_n(symbol, count));
        }
    };
    for bits in columns {
        run = match run {
            Some((same, count)) if same == bits => Some((same, count + 1)),
            Some(done) => {
                flush(out, done);
                Some((bits, 1))
            }
            None => Some((bits, 1)),
        };
    }
    if let Some(done) = run {
        flush(out, done);
    }
}

/// Where a picture was put, which, and whether the cells under it were free of anything else.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Placement {
    pub area: Rect,
    pub picture: u32,
}

/// What is on the screen now: the placement painted (if any) and the screen size, which a resize clears.
#[derive(Default)]
pub struct Painter {
    painted: Option<(Placement, bool)>,
    screen: Rect,
}

impl Painter {
    /// After a frame: paints `wanted`'s `sixel` if its cells are blank and it is not there yet; wipes a
    /// picture that moved, went away or got covered (its still blank cells), since ratatui does not
    /// write blanks that were blank before and they would keep it. A resize has cleared the screen.
    pub fn paint(&mut self, out: &mut impl Write, buffer: &Buffer, screen: Rect, wanted: Option<(Placement, &str)>) -> io::Result<()> {
        let covered = wanted.is_some_and(|(placement, _)| !blank(buffer, placement.area));
        let now = wanted.map(|(placement, _)| (placement, covered));
        if now == self.painted && screen == self.screen {
            return Ok(());
        }
        write!(out, "\x1b7")?;
        let shown = |painted: Option<(Placement, bool)>| painted.filter(|(_, covered)| !covered).map(|(p, _)| p.area);
        if let Some(before) = shown(self.painted).filter(|&area| screen == self.screen && shown(now) != Some(area)) {
            wipe(out, buffer, before)?;
        }
        if let Some((placement, sixel)) = wanted.filter(|_| !covered) {
            write!(out, "\x1b[{};{}H{sixel}", placement.area.y + 1, placement.area.x + 1)?;
        }
        write!(out, "\x1b8")?;
        self.painted = now;
        self.screen = screen;
        Ok(())
    }
}

fn blank(buffer: &Buffer, area: Rect) -> bool {
    area.positions().all(|position| buffer.cell(position).is_none_or(|cell| cell.symbol() == " "))
}

/// Writes the blank cells of `area` again, each in its background, which erases a sixel there.
fn wipe(out: &mut impl Write, buffer: &Buffer, area: Rect) -> io::Result<()> {
    for position in area.positions() {
        let Some(cell) = buffer.cell(position).filter(|cell| cell.symbol() == " ") else { continue };
        write!(out, "\x1b[{};{}H\x1b[{}m ", position.y + 1, position.x + 1, background(cell.bg))?;
    }
    write!(out, "\x1b[0m")
}

fn background(color: Color) -> String {
    match color {
        Color::Rgb(r, g, b) => format!("48;2;{r};{g};{b}"),
        Color::Indexed(i) => format!("48;5;{i}"),
        Color::Black => "40".into(),
        _ => "49".into(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use image::Rgba;

    #[test]
    fn the_terminals_answer_gives_the_cell_when_it_draws_sixels() {
        assert_eq!(parse_answer("\x1b[6;20;10t\x1b[?61;4;6;7;14;21;22;23;24;28;32;42c"), Some((10, 20)));
        assert_eq!(parse_answer("\x1b[?61;4;6;7c"), Some(WINDOWS_TERMINAL_CELL), "no cell size: Windows Terminal's own");
        assert_eq!(parse_answer("\x1b[6;20;10t\x1b[?61;6;7;22c"), None, "no 4: no sixels");
        assert!(answer_complete("\x1b[6;20;10t\x1b[?61;4c"));
        assert!(!answer_complete("\x1b[6;20;10t\x1b[?61;4"));
    }

    #[test]
    fn a_picture_becomes_sixel_with_transparent_holes() {
        let mut picture = RgbaImage::new(5, 7);
        for (x, y, pixel) in picture.enumerate_pixels_mut() {
            *pixel = if x == 2 { Rgba([0, 0, 0, 0]) } else if y < 6 { Rgba([255, 0, 0, 255]) } else { Rgba([0, 0, 255, 255]) };
        }
        let sixel = encode(&picture);
        assert!(sixel.starts_with("\x1bP0;1;0q\"1;1;5;7#0;2;100;0;0#1;2;0;0;100"), "{sixel:?}");
        // First band: red everywhere but the hole; second band: blue in its top row only.
        assert!(sixel.contains("#0~~?~~$-#1@@?@@$-"), "{sixel:?}");
        assert!(sixel.ends_with("\x1b\\"));
    }

    #[test]
    fn long_runs_are_counted() {
        let mut out = String::new();
        run_lengths(&mut out, [1, 1, 1, 1, 1, 0, 0].into_iter());
        assert_eq!(out, "!5@??");
    }

    #[test]
    fn it_paints_once_and_again_only_when_something_changed() {
        let screen = Rect::new(0, 0, 30, 20);
        let mut buffer = Buffer::empty(screen);
        let placement = Placement { area: Rect::new(2, 2, 4, 2), picture: 1 };
        let mut painter = Painter::default();
        let mut out = Vec::new();
        painter.paint(&mut out, &buffer, screen, Some((placement, "SIXEL"))).unwrap();
        assert!(String::from_utf8_lossy(&out).contains("\x1b[3;3HSIXEL"));

        out.clear();
        painter.paint(&mut out, &buffer, screen, Some((placement, "SIXEL"))).unwrap();
        assert!(out.is_empty(), "the same picture in the same place stays");

        buffer[(3, 3)].set_symbol("x");
        painter.paint(&mut out, &buffer, screen, Some((placement, "SIXEL"))).unwrap();
        assert!(!String::from_utf8_lossy(&out).contains("SIXEL"), "something drawn over it: no picture");

        buffer[(3, 3)].set_symbol(" ");
        out.clear();
        painter.paint(&mut out, &buffer, screen, Some((placement, "SIXEL"))).unwrap();
        assert!(String::from_utf8_lossy(&out).contains("SIXEL"), "given back: painted again");
    }
}
