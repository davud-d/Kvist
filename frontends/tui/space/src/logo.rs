// The Kvist wordmark of the first screen: the one Kvist prints when it exits and
// the OpenCode interface shows in the middle of its home (frontends/tui/ink/ui/logo.ts,
// `logoRows`), "Kvi" in blue and "st" in cyan. It is made of full blocks and
// spaces only (half blocks in the compact size), which every terminal and the
// Linux console draw.

use ratatui::buffer::Buffer;
use ratatui::style::Style;

use crate::palette::Palette;
use crate::view::put;

/// One letter per pixel row, `#` a pixel (splash.py's glyphs).
const GLYPHS: [(char, [&str; 6]); 5] = [
    ('K', ["#    #", "#   # ", "#  #  ", "###   ", "#   # ", "#    #"]),
    ('v', ["     ", "     ", "#   #", "#   #", " # # ", "  #  "]),
    ('i', ["#", " ", "#", "#", "#", "#"]),
    ('s', ["     ", " ####", "#    ", "#####", "    #", " ####"]),
    ('t', ["   ", " # ", "###", " # ", " # ", " ##"]),
];

/// The colours of the exit logo: "Kvi" in blue, "st" in cyan.
const SHADE: &str = "#1f6fe0";
const MAIN: &str = "#12c8ff";

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Size {
    /// Each pixel two cells wide, so it comes out square: 6 rows.
    Large,
    /// Two pixel rows to a text row with half blocks: 3 rows.
    Compact,
}

impl Size {
    /// The large mark where it fits with a margin, else the compact one.
    pub fn for_room(width: u16, height: u16) -> Size {
        if width >= LARGE_WIDTH + 4 && height >= 24 { Size::Large } else { Size::Compact }
    }

    pub fn rows(self) -> u16 {
        match self {
            Size::Large => 6,
            Size::Compact => 3,
        }
    }
}

const LARGE_WIDTH: u16 = 48;

fn pixels(word: &str) -> Vec<String> {
    (0..6)
        .map(|row| {
            word.chars()
                .map(|letter| GLYPHS.iter().find(|(c, _)| *c == letter).map_or("", |(_, glyph)| glyph[row]))
                .collect::<Vec<_>>()
                .join(" ")
        })
        .collect()
}

fn paint(grid: &[String], size: Size) -> Vec<String> {
    match size {
        Size::Large => grid.iter().map(|line| line.chars().map(|p| if p == '#' { "██" } else { "  " }).collect()).collect(),
        Size::Compact => grid
            .chunks(2)
            .map(|pair| {
                let bottom = pair.get(1).map(String::as_str).unwrap_or("");
                pair[0]
                    .chars()
                    .zip(bottom.chars().chain(std::iter::repeat(' ')))
                    .map(|(top, low)| match (top == '#', low == '#') {
                        (true, true) => '█',
                        (true, false) => '▀',
                        (false, true) => '▄',
                        (false, false) => ' ',
                    })
                    .collect()
            })
            .collect(),
    }
}

/// The rows of the mark: the blue part ("Kvi" and the gap after it) and the cyan part ("st").
pub fn rows(size: Size) -> Vec<(String, String)> {
    let shade = paint(&pixels("Kvi").into_iter().map(|line| format!("{line} ")).collect::<Vec<_>>(), size);
    let main = paint(&pixels("st"), size);
    shade.into_iter().zip(main).collect()
}

/// Width in cells.
pub fn width(size: Size) -> u16 {
    rows(size).first().map_or(0, |(shade, main)| (shade.chars().count() + main.chars().count()) as u16)
}

/// Draws the mark with its top left corner at (`x`, `y`), a band of light running across it at
/// `t` seconds. Every cell is one block (or a space), so the shine is just its colour.
pub fn draw(buf: &mut Buffer, x: u16, y: u16, size: Size, t: f32, palette: &Palette, transparent: bool) {
    let shade = crate::palette::rgb(SHADE).unwrap_or((31, 111, 224));
    let main = crate::palette::rgb(MAIN).unwrap_or((18, 200, 255));
    let width = f32::from(width(size));
    let head = (t * 16.0).rem_euclid(width + 28.0) - 14.0;
    for (row, (left, right)) in rows(size).iter().enumerate() {
        let split = left.chars().count();
        for (col, ch) in left.chars().chain(right.chars()).enumerate() {
            if ch == ' ' {
                continue;
            }
            let glow = (1.0 - (col as f32 - head).abs() / 9.0).clamp(0.0, 1.0);
            let base = if col < split { shade } else { main };
            let color = palette.hex(&lighten(base, 0.85 * glow)).unwrap_or(palette.white);
            let mut raw = [0u8; 4];
            let ground = if transparent { buf.cell((x + col as u16, y + row as u16)).map_or(palette.black, |cell| cell.bg) } else { palette.black };
            put(buf, x + col as u16, y + row as u16, ch.encode_utf8(&mut raw), 1, Style::default().fg(color).bg(ground));
        }
    }
}

/// `base` mixed towards white by `amount` (0..=1), as `#rrggbb`.
fn lighten(base: (u8, u8, u8), amount: f32) -> String {
    let mix = |c: u8| (f32::from(c) + (255.0 - f32::from(c)) * amount.clamp(0.0, 1.0)) as u8;
    format!("#{:02x}{:02x}{:02x}", mix(base.0), mix(base.1), mix(base.2))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_mark_is_inks_in_both_sizes() {
        assert_eq!(width(Size::Large), LARGE_WIDTH, "Ink's LOGO_WIDTH.large");
        assert_eq!(width(Size::Compact), 24, "Ink's LOGO_WIDTH.compact");
        assert_eq!(rows(Size::Large).len(), 6);
        assert_eq!(rows(Size::Compact).len(), 3);
        let large = rows(Size::Large);
        assert!(large.iter().all(|(a, b)| format!("{a}{b}").chars().all(|c| c == '█' || c == ' ')), "full blocks only");
    }

    #[test]
    fn a_small_window_gets_the_compact_mark() {
        assert_eq!(Size::for_room(120, 40), Size::Large);
        assert_eq!(Size::for_room(50, 40), Size::Compact);
        assert_eq!(Size::for_room(120, 20), Size::Compact);
    }

    #[test]
    fn the_shine_lightens_but_stays_inside_the_mark() {
        assert_eq!(lighten((0, 0, 0), 1.0), "#ffffff");
        assert_eq!(lighten((0, 0, 0), 0.0), "#000000");
        let palette = Palette::new(crate::palette::Depth::True);
        let mut buf = Buffer::empty(ratatui::layout::Rect::new(0, 0, LARGE_WIDTH + 2, 8));
        draw(&mut buf, 1, 1, Size::Large, 0.4, &palette, false);
        let lit = buf.content.iter().filter(|cell| cell.symbol() == "█").count();
        assert_eq!(lit as u16, rows(Size::Large).iter().map(|(a, b)| a.chars().chain(b.chars()).filter(|c| *c == '█').count() as u16).sum::<u16>());
    }
}
