// Three colours and the blue of the person's own messages. Every cell gets its
// background from here, so the terminal's own theme never shows: black is
// black in a light theme too. Colours are sent the way the terminal can take
// them: 24-bit where it says so, else the fixed 256-colour cube and grey ramp
// (which no theme remaps), else the 16 named colours (the Linux console).

use ratatui::style::Color;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Depth {
    True,
    Indexed,
    Basic,
}

/// The Linux console stays at VGA depth even if it inherited a stale `COLORTERM`.
pub fn depth(colorterm: Option<&str>, term: Option<&str>, windows: bool) -> Depth {
    if term == Some("linux") {
        return Depth::Basic;
    }
    if matches!(colorterm, Some("truecolor" | "24bit")) || windows {
        return Depth::True;
    }
    match term {
        Some("vt100" | "vt220" | "ansi" | "cons25") => Depth::Basic,
        _ => Depth::Indexed,
    }
}

#[derive(Clone, Copy, Debug)]
pub struct Palette {
    pub black: Color,
    pub white: Color,
    /// Secondary text, borders, and the background of whatever the pointer is over.
    pub gray: Color,
    /// The hover background: a grey dark enough for white text on it.
    pub hover: Color,
    /// The resting background of a button: a little above black, well below the hover grey.
    pub raised: Color,
    /// Faint lines and far stars.
    pub faint: Color,
    pub blue: Color,
    /// Removed lines of a diff.
    pub red: Color,
    /// Added lines of a diff (green).
    pub added: Color,
    /// The background of selected text: Claude Code's.
    pub selection: Color,
    /// Shell mode: the input's frame and the person's own commands in the conversation.
    pub shell: Color,
    /// Fenced Markdown code.
    pub code: Color,
    /// The warmer flame accent for text between backticks. Basic ANSI has no orange.
    pub inline_code: Color,
    /// The orange of the task in progress. Basic ANSI's yellow is brown on the console: its nearest to orange.
    pub orange: Color,
    /// `orange` cooled down: the other end of `glow`.
    pub ember: Color,
    pub depth: Depth,
}

impl Palette {
    pub fn new(depth: Depth) -> Palette {
        match depth {
            Depth::True => Palette {
                black: Color::Rgb(0, 0, 0),
                white: Color::Rgb(240, 240, 240),
                gray: Color::Rgb(138, 138, 138),
                hover: Color::Rgb(84, 84, 84),
                raised: Color::Rgb(30, 30, 30),
                faint: Color::Rgb(70, 70, 70),
                blue: Color::Rgb(37, 99, 235),
                red: Color::Rgb(239, 83, 80),
                added: Color::Rgb(87, 199, 120),
                selection: Color::Rgb(38, 79, 120),
                shell: Color::Rgb(214, 51, 140),
                code: Color::Rgb(255, 164, 90),
                inline_code: Color::Rgb(255, 151, 55),
                orange: Color::Rgb(255, 140, 40),
                ember: Color::Rgb(120, 56, 14),
                depth,
            },
            Depth::Indexed => Palette {
                black: Color::Indexed(16),
                white: Color::Indexed(255),
                gray: Color::Indexed(245),
                hover: Color::Indexed(239),
                raised: Color::Indexed(234),
                faint: Color::Indexed(238),
                blue: Color::Indexed(26),
                red: Color::Indexed(203),
                added: Color::Indexed(78),
                selection: Color::Indexed(24),
                shell: Color::Indexed(162),
                code: Color::Indexed(215),
                inline_code: Color::Indexed(208),
                orange: Color::Indexed(208),
                ember: Color::Indexed(166),
                depth,
            },
            Depth::Basic => Palette {
                black: Color::Black,
                white: Color::White,
                gray: Color::Gray,
                hover: Color::DarkGray,
                raised: Color::Black,
                faint: Color::DarkGray,
                blue: Color::Blue,
                red: Color::LightRed,
                added: Color::LightGreen,
                selection: Color::Blue,
                shell: Color::Magenta,
                code: Color::LightYellow,
                inline_code: Color::LightYellow,
                orange: Color::Yellow,
                ember: Color::Yellow,
                depth,
            },
        }
    }

    pub fn from_env() -> Palette {
        let colorterm = std::env::var("COLORTERM").ok();
        let term = std::env::var("TERM").ok();
        // Every console of Windows 10 and later takes 24-bit colour, the classic window as well, and says nothing about it.
        Palette::new(depth(colorterm.as_deref(), term.as_deref(), cfg!(windows)))
    }

    /// A grey of `level` (0 black … 255 white), as close as the terminal allows.
    pub fn grey(&self, level: u8) -> Color {
        match self.depth {
            Depth::True => Color::Rgb(level, level, level),
            // The ramp 232..=255 runs from 8 to 238 in steps of 10.
            Depth::Indexed => match level {
                0..=3 => Color::Indexed(16),
                248..=255 => Color::Indexed(231),
                _ => Color::Indexed(232 + ((level.saturating_sub(3)) / 10).min(23)),
            },
            Depth::Basic => match level {
                0..=60 => Color::Black,
                61..=140 => Color::DarkGray,
                141..=210 => Color::Gray,
                _ => Color::White,
            },
        }
    }

    /// Between `ember` (0) and `orange` (1); a terminal without 24-bit colour has the two alone.
    pub fn glow(&self, heat: f32) -> Color {
        match (self.ember, self.orange) {
            (Color::Rgb(r0, g0, b0), Color::Rgb(r1, g1, b1)) => {
                let mix = |from: u8, to: u8| (f32::from(from) + (f32::from(to) - f32::from(from)) * heat.clamp(0.0, 1.0)) as u8;
                Color::Rgb(mix(r0, r1), mix(g0, g1), mix(b0, b1))
            }
            (ember, orange) => if heat < 0.5 { ember } else { orange },
        }
    }

    /// `#rrggbb` as the terminal can show it (the squirrel's own colours).
    pub fn hex(&self, hex: &str) -> Option<Color> {
        let (r, g, b) = rgb(hex)?;
        Some(match self.depth {
            Depth::True => Color::Rgb(r, g, b),
            Depth::Indexed => Color::Indexed(cube(r, g, b)),
            Depth::Basic => basic(r, g, b),
        })
    }
}

/// The nearest colour of the 6×6×6 cube (16..=231).
fn cube(r: u8, g: u8, b: u8) -> u8 {
    const STEPS: [u8; 6] = [0, 95, 135, 175, 215, 255];
    let nearest = |v: u8| STEPS.iter().enumerate().min_by_key(|(_, s)| (i32::from(**s) - i32::from(v)).abs()).map(|(i, _)| i as u8).unwrap_or(0);
    16 + 36 * nearest(r) + 6 * nearest(g) + nearest(b)
}

/// The Linux console's 16 colours (the VGA palette), in their ANSI order.
const VGA: [(u8, u8, u8); 16] = [
    (0, 0, 0), (170, 0, 0), (0, 170, 0), (170, 85, 0), (0, 0, 170), (170, 0, 170), (0, 170, 170), (170, 170, 170),
    (85, 85, 85), (255, 85, 85), (85, 255, 85), (255, 255, 85), (85, 85, 255), (255, 85, 255), (85, 255, 255), (255, 255, 255),
];

/// The index (0..16) of the nearest VGA colour.
pub fn vga_index(r: u8, g: u8, b: u8) -> u8 {
    let distance = |&(vr, vg, vb): &(u8, u8, u8)| {
        let d = |a: u8, b: u8| (i32::from(a) - i32::from(b)).pow(2);
        d(vr, r) * 3 + d(vg, g) * 4 + d(vb, b) * 2
    };
    VGA.iter().enumerate().min_by_key(|(_, c)| distance(c)).map(|(i, _)| i as u8).unwrap_or(0)
}

pub fn named(index: u8) -> Color {
    const NAMED: [Color; 16] = [
        Color::Black, Color::Red, Color::Green, Color::Yellow, Color::Blue, Color::Magenta, Color::Cyan, Color::Gray,
        Color::DarkGray, Color::LightRed, Color::LightGreen, Color::LightYellow, Color::LightBlue, Color::LightMagenta,
        Color::LightCyan, Color::White,
    ];
    NAMED[usize::from(index % 16)]
}

fn basic(r: u8, g: u8, b: u8) -> Color {
    named(vga_index(r, g, b))
}

/// `#rrggbb` as numbers.
pub fn rgb(hex: &str) -> Option<(u8, u8, u8)> {
    let value = u32::from_str_radix(hex.strip_prefix('#')?, 16).ok()?;
    Some(((value >> 16) as u8, (value >> 8) as u8, value as u8))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_terminal_says_how_many_colours_it_takes() {
        assert_eq!(depth(Some("truecolor"), Some("xterm-256color"), false), Depth::True);
        assert_eq!(depth(None, Some("xterm-256color"), true), Depth::True);
        assert_eq!(depth(None, Some("linux"), false), Depth::Basic);
        assert_eq!(depth(Some("truecolor"), Some("linux"), false), Depth::Basic);
        assert_eq!(depth(None, Some("screen"), false), Depth::Indexed);
    }

    #[test]
    fn greys_and_colours_fall_back_to_fixed_indices() {
        let palette = Palette::new(Depth::Indexed);
        assert_eq!(palette.grey(0), Color::Indexed(16));
        assert_eq!(palette.grey(128), Color::Indexed(244));
        assert_eq!(palette.hex("#fc8a38"), Some(Color::Indexed(209)));
        assert_eq!(palette.hex("nope"), None);
        assert_eq!(vga_index(252, 138, 56), 9, "the squirrel's orange is light red on the console");
        assert_eq!(vga_index(20, 20, 20), 0);
    }
}
