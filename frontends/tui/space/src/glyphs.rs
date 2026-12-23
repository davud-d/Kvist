// The symbols of the interface. A terminal emulator's font has them all; the
// Linux console's font has about the CP437 set (arrows, single box lines,
// shades, half blocks, √), so there every symbol outside it has a stand-in.

use std::sync::OnceLock;

pub struct Glyphs {
    /// The spinner's families, one after another every few seconds: braille dots, a block
    /// pulse, an orbit, arrows, moon phases. The console gets the plain set alone.
    pub spinners: &'static [&'static [&'static str]],
    /// The ring of the task in progress (ring.rs), two cells wide: how many dots it has, and its cells with
    /// some of them lit. Bit 0 is the dot at the top left, the rest go on clockwise.
    pub ring_dots: u32,
    pub ring: fn(u8) -> (char, char),
    /// A task not started yet.
    pub waiting: &'static str,
    /// Sparks of the burst that ends a turn.
    pub spark: &'static [&'static str],
    /// The scanner's cell under its trail, and at rest.
    pub scan_on: &'static str,
    pub scan_off: &'static str,
    pub done: &'static str,
    pub failed: &'static str,
    pub nested: &'static str,
    /// What a command typed after "!" printed hangs from this, under the person's line.
    pub hook: &'static str,
    pub read: &'static str,
    pub write: &'static str,
    pub shell: &'static str,
    pub search: &'static str,
    pub web_search: &'static str,
    pub page: &'static str,
    pub browser: &'static str,
    pub other: &'static str,
    pub thought: &'static str,
    pub error: &'static str,
    pub bullet: &'static str,
    pub ellipsis: &'static str,
    pub rule: &'static str,
    pub bar_full: &'static str,
    pub bar_empty: &'static str,
    pub corners: [&'static str; 4],
    pub line_v: &'static str,
    pub closed: &'static str,
    pub opened: &'static str,
    pub pointer: &'static str,
    /// An attached picture's square, where pictures are not drawn.
    pub image: &'static str,
    pub star_far: &'static [&'static str],
    pub star_mid: &'static [&'static str],
    pub star_near: &'static [&'static str],
    pub meteor: &'static str,
    pub meteor_tail: &'static str,
    pub wanted: &'static str,
    pub minus: &'static str,
    pub approx: &'static str,
    pub dash: &'static str,
}

const UNICODE: Glyphs = Glyphs {
    spinners: &[
        &["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"],
        &["⠁", "⠂", "⠄", "⡀", "⢀", "⠠", "⠐", "⠈"],
        &["▁", "▂", "▃", "▄", "▅", "▆", "▇", "█", "▇", "▆", "▅", "▄", "▃", "▂"],
        &["◐", "◓", "◑", "◒"],
        &["←", "↖", "↑", "↗", "→", "↘", "↓", "↙"],
    ],
    ring_dots: 8,
    ring: braille_ring,
    waiting: "○",
    spark: &["✦", "✧", "*", "+", "·"],
    scan_on: "■",
    scan_off: "⬝",
    done: "✓",
    failed: "✗",
    nested: "↳",
    hook: "⎿",
    read: "→",
    write: "←",
    shell: "$",
    search: "✱",
    web_search: "◈",
    page: "%",
    browser: "◉",
    other: "⚙",
    thought: "┃",
    error: "✗",
    bullet: "•",
    ellipsis: "…",
    rule: "─",
    bar_full: "█",
    bar_empty: "░",
    corners: ["╭", "╮", "╰", "╯"],
    line_v: "│",
    closed: "▸",
    opened: "▾",
    pointer: "›",
    image: "▣",
    star_far: &["."],
    star_mid: &["·"],
    star_near: &["·", "∙"],
    meteor: "✦",
    meteor_tail: "·",
    wanted: "★★★★★",
    minus: "−",
    approx: "≈",
    dash: "—",
};

const CONSOLE: Glyphs = Glyphs {
    spinners: &[&["|", "/", "-", "\\"]],
    ring_dots: 4,
    ring: console_ring,
    waiting: "·",
    spark: &["*", "+", ".", "·"],
    scan_on: "■",
    scan_off: "·",
    done: "√",
    failed: "x",
    nested: "└",
    hook: "└",
    read: "→",
    write: "←",
    shell: "$",
    search: "*",
    web_search: "?",
    page: "%",
    browser: "@",
    other: "·",
    thought: "│",
    error: "x",
    bullet: "-",
    ellipsis: "...",
    rule: "─",
    bar_full: "█",
    bar_empty: "░",
    corners: ["┌", "┐", "└", "┘"],
    line_v: "│",
    closed: "►",
    opened: "▼",
    pointer: ">",
    image: "■",
    star_far: &["."],
    star_mid: &["·"],
    star_near: &["∙"],
    meteor: "*",
    meteor_tail: "·",
    wanted: "*****",
    minus: "-",
    approx: "~",
    dash: "-",
};

/// Two braille cells are 4×4 dots; the ring is the 8 on the edge without the corners.
fn braille_ring(lit: u8) -> (char, char) {
    // Each dot's cell (0 left, 1 right) and its bit in the braille block.
    const DOTS: [(usize, u32); 8] = [(0, 0x08), (1, 0x01), (1, 0x10), (1, 0x20), (1, 0x40), (0, 0x80), (0, 0x04), (0, 0x02)];
    let mut cells = [0x2800; 2];
    for (index, (cell, bit)) in DOTS.iter().enumerate() {
        if lit >> index & 1 == 1 {
            cells[*cell] |= bit;
        }
    }
    let shown = |code| char::from_u32(code).unwrap_or(' ');
    (shown(cells[0]), shown(cells[1]))
}

/// The console's font has no braille: four dots, a high and a low one in each cell.
fn console_ring(lit: u8) -> (char, char) {
    let cell = |high: u8, low: u8| match (lit >> high & 1, lit >> low & 1) {
        (1, 1) => ':',
        (1, _) => '°',
        (_, 1) => '.',
        _ => ' ',
    };
    (cell(0, 3), cell(1, 2))
}

pub fn for_term(term: &str, windows_console: bool) -> &'static Glyphs {
    if term == "linux" || windows_console { &CONSOLE } else { &UNICODE }
}

/// The classic Windows console window (conhost: PowerShell or cmd opened on their own). It draws with
/// one font, Consolas or Lucida Console, and has no fallback, so braille, quadrants and round corners
/// come out as boxes with a question mark; its font does carry the CP437 set. Windows Terminal says
/// so with WT_SESSION, VS Code and the like with TERM_PROGRAM, and those fall back to other fonts.
pub fn windows_console(env: &dyn Fn(&str) -> bool) -> bool {
    cfg!(windows) && !env("WT_SESSION") && !env("TERM_PROGRAM")
}

pub fn glyphs() -> &'static Glyphs {
    static CHOSEN: OnceLock<&'static Glyphs> = OnceLock::new();
    CHOSEN.get_or_init(|| {
        for_term(&std::env::var("TERM").unwrap_or_default(), windows_console(&|name| std::env::var_os(name).is_some()))
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Every symbol of the console set is in CP437 (plus ASCII), which the console fonts carry.
    #[test]
    fn the_console_set_stays_inside_cp437() {
        const CP437: &str = "→←↑↓│─┌┐└┘├┤┬┴┼░▒▓█▀▄▌▐■►▼√·∙≈±°";
        let g = for_term("linux", false);
        let mut all: Vec<&str> = vec![
            g.done, g.failed, g.nested, g.read, g.write, g.shell, g.search, g.web_search, g.page, g.browser,
            g.other, g.thought, g.error, g.bullet, g.ellipsis, g.rule, g.bar_full, g.bar_empty, g.meteor, g.meteor_tail,
            g.wanted, g.minus, g.approx, g.dash, g.scan_on, g.scan_off, g.line_v, g.closed, g.opened, g.pointer, g.image, g.waiting,
        ];
        for family in g.spinners {
            all.extend(*family);
        }
        all.extend(g.spark);
        all.extend(g.corners);
        all.extend(g.star_far.iter().chain(g.star_mid).chain(g.star_near));
        for symbol in all {
            assert!(symbol.chars().all(|c| c.is_ascii() || CP437.contains(c)), "{symbol}");
        }
        for lit in 0..1 << g.ring_dots {
            let (left, right) = (g.ring)(lit);
            assert!([left, right].iter().all(|c| c.is_ascii() || CP437.contains(*c)), "{left}{right}");
        }
    }
}
