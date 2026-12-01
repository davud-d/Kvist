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

/// Draws the mark with its top left corner at (`x`, `y`).
pub fn draw(buf: &mut Buffer, x: u16, y: u16, size: Size, palette: &Palette) {
    let shade = Style::default().fg(palette.hex(SHADE).unwrap_or(palette.blue));
    let main = Style::default().fg(palette.hex(MAIN).unwrap_or(palette.white));
    for (n, (left, right)) in rows(size).iter().enumerate() {
        let left_width = left.chars().count();
        put(buf, x, y + n as u16, left, left_width, shade);
        put(buf, x + left_width as u16, y + n as u16, right, right.chars().count(), main);
    }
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
}
