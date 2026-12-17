// A write or edit the model is still typing: the core streams its text as
// `call_stream` events while the call is being written. The block shows the
// last rows of the file, or both sides of an edit, in ordinary text cells,
// and folds itself away two seconds after the call's result, from the bottom
// up. Colours come from the palette and every mark from `glyphs`, so the
// console and the oldest terminals get the same thing in their own alphabet.

use std::cell::Cell;
use std::time::{Duration, Instant};

use ratatui::style::{Modifier, Style};
use ratatui::text::{Line, Span};
use unicode_width::UnicodeWidthStr;

use crate::glyphs::glyphs;
use crate::markdown::{keep_indent, wrap};
use crate::palette::Palette;

/// Rows of code the block shows at most; the rest is reached with the wheel.
pub const MAX_BODY: usize = 14;
/// How long a finished call's block stays before it folds.
const LINGER: Duration = Duration::from_secs(2);
/// How long the block takes to open and to fold.
const OPEN: Duration = Duration::from_millis(420);
const FOLD: Duration = Duration::from_millis(360);
/// Wheel step inside the block, in rows.
const WHEEL: usize = 3;

#[derive(Debug)]
pub struct CodeBlock {
    pub tool: String,
    pub path: String,
    fields: Vec<(String, String)>,
    created: Instant,
    pub finished: Option<Instant>,
    /// Rows scrolled up from the end; 0 follows the writing.
    pub up: usize,
    /// The most the wheel can scroll up, as of the last drawing.
    most: Cell<usize>,
}

fn ease(t: f32) -> f32 {
    let t = t.clamp(0.0, 1.0);
    1.0 - (1.0 - t).powi(3)
}

impl CodeBlock {
    pub fn new(tool: &str, path: &str, now: Instant) -> CodeBlock {
        CodeBlock { tool: tool.into(), path: path.into(), fields: Vec::new(), created: now, finished: None, up: 0, most: Cell::new(0) }
    }

    /// Adds the words that begin on `line` of `field`; pieces that do not follow
    /// on are dropped. Every piece of the first line says line 0, so line 0
    /// starts the field over (the request was retried) only once the text has
    /// gone past the first line.
    pub fn feed(&mut self, field: &str, line: u32, text: &str) {
        let index = self.fields.iter().position(|(name, _)| name == field).unwrap_or_else(|| {
            self.fields.push((field.into(), String::new()));
            self.fields.len() - 1
        });
        let have = &mut self.fields[index].1;
        if line == 0 && have.contains('\n') {
            have.clear();
        }
        if line as usize != have.matches('\n').count() {
            return;
        }
        have.push_str(text);
    }

    fn text_of(&self, field: &str) -> &str {
        self.fields.iter().find(|(name, _)| name == field).map_or("", |(_, text)| text.as_str())
    }

    pub fn finish(&mut self, now: Instant) {
        if self.finished.is_none() {
            self.finished = Some(now);
        }
    }

    /// 1 while the block is open, easing to 0 as it folds.
    pub fn open(&self, now: Instant) -> f32 {
        let opening = ease(now.saturating_duration_since(self.created).as_secs_f32() / OPEN.as_secs_f32());
        let Some(done) = self.finished else { return opening };
        let since = now.saturating_duration_since(done);
        if since < LINGER {
            return opening;
        }
        let folding = ease((since - LINGER).as_secs_f32() / FOLD.as_secs_f32());
        opening * (1.0 - folding)
    }

    /// Still opening or folding: the screen should draw at a faster beat.
    pub fn moving(&self, now: Instant) -> bool {
        if now.saturating_duration_since(self.created) < OPEN {
            return true;
        }
        self.finished.is_some_and(|done| {
            let since = now.saturating_duration_since(done);
            since >= LINGER && since < LINGER + FOLD
        })
    }

    /// Folded away: the block can leave the conversation.
    pub fn gone(&self, now: Instant) -> bool {
        self.finished.is_some_and(|done| now.saturating_duration_since(done) >= LINGER + FOLD)
    }

    /// The wheel over the block moves its own window, not the conversation.
    pub fn scroll(&mut self, up: bool) -> bool {
        let most = self.most.get();
        let next = if up { (self.up + WHEEL).min(most) } else { self.up.saturating_sub(WHEEL) };
        let changed = next != self.up;
        self.up = next;
        changed
    }

    /// The block as lines of the conversation, `width` columns each: the
    /// header, the window of code, and a line saying that more lies above.
    /// A folding block loses its rows from the bottom up.
    pub fn lines(&self, width: u16, now: Instant, palette: &Palette) -> Vec<Line<'static>> {
        let all = self.body(width, palette);
        let body = all.len().min(MAX_BODY);
        let most = all.len().saturating_sub(MAX_BODY);
        self.most.set(most);
        let up = self.up.min(most);
        let end = all.len() - up;
        let start = end - body;
        let mut lines = self.header(width, palette);
        if start > 0 {
            let bar = Style::default().fg(palette.gray);
            lines.push(Line::from(vec![
                Span::styled(format!("{} ", glyphs().thought), bar),
                Span::styled(glyphs().ellipsis.to_string(), Style::default().fg(palette.faint)),
            ]));
        }
        lines.extend(all[start..end].iter().cloned());
        let open = self.open(now);
        if open <= 0.0 {
            return Vec::new();
        }
        let shown = (open * lines.len() as f32).ceil() as usize;
        lines.truncate(shown);
        lines
    }

    /// The path (or the tool, when there is none) over the code.
    fn header(&self, width: u16, palette: &Palette) -> Vec<Line<'static>> {
        let g = glyphs();
        let name = if self.path.is_empty() { self.tool.as_str() } else { self.path.as_str() };
        let style = Style::default().fg(palette.gray);
        let mark = (format!("{} ", g.write), style);
        let pad = ("  ".to_string(), style);
        wrap(&[(name.to_string(), style)], usize::from(width), &[mark], &[pad])
    }

    fn body(&self, width: u16, palette: &Palette) -> Vec<Line<'static>> {
        let g = glyphs();
        let mut rows = Vec::new();
        if self.tool == "replace_in_file" {
            let old = g.minus.chars().next().unwrap_or('-');
            self.side(self.text_of("old_text"), width, palette, Some((old, palette.red)), &mut rows);
            self.side(self.text_of("new_text"), width, palette, Some(('+', palette.added)), &mut rows);
        } else {
            self.side(self.text_of("content"), width, palette, None, &mut rows);
        }
        rows
    }

    /// One side of a write as wrapped rows behind the block's bar; `marker` is
    /// the change sign and the colour of that side.
    fn side(&self, text: &str, width: u16, palette: &Palette, marker: Option<(char, ratatui::style::Color)>, rows: &mut Vec<Line<'static>>) {
        if text.is_empty() {
            return;
        }
        let bar_style = Style::default().fg(palette.gray);
        let bar = (format!("{} ", glyphs().thought), bar_style);
        let pad = (" ".repeat(bar.0.width()), bar_style);
        for line in text.lines() {
            let code = keep_indent(&line.replace('\t', "    "));
            match marker {
                Some((sign, color)) => {
                    let lead = format!("{sign} ");
                    let lead_style = Style::default().fg(color).bg(palette.raised).add_modifier(Modifier::BOLD);
                    let text_style = Style::default().fg(color).bg(palette.raised);
                    let first = vec![bar.clone(), (lead.clone(), lead_style)];
                    let rest = vec![pad.clone(), (" ".repeat(lead.width()), text_style)];
                    rows.extend(wrap(&[(code, text_style)], usize::from(width), &first, &rest));
                }
                None => {
                    let style = Style::default().fg(palette.code).bg(palette.raised);
                    rows.extend(wrap(&[(code, style)], usize::from(width), &[bar.clone()], &[pad.clone()]));
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::palette::Depth;

    fn plain(line: &Line) -> String {
        line.spans.iter().map(|span| span.content.as_ref()).collect()
    }

    #[test]
    fn a_write_shows_the_last_rows_and_a_retry_starts_it_over() {
        let now = Instant::now();
        let palette = Palette::new(Depth::True);
        let mut block = CodeBlock::new("write_file", "app/main.py", now);
        block.feed("content", 0, "import os\nx = 1\n");
        block.feed("content", 2, "y = 2\n");
        block.feed("content", 9, "skipped\n");
        let lines = block.lines(60, now + Duration::from_millis(500), &palette);
        assert!(plain(&lines[0]).contains("app/main.py"));
        assert!(plain(&lines[1]).contains("import os") && plain(&lines[3]).contains("y = 2"));
        assert!(!plain(&lines[3]).contains("skipped"));
        block.feed("content", 0, "z\n");
        let lines = block.lines(60, now + Duration::from_millis(500), &palette);
        assert!(plain(&lines[1]).contains("z") && !plain(&lines[1]).contains("import os"));
    }

    #[test]
    fn words_of_the_first_line_add_up_instead_of_starting_over() {
        let now = Instant::now();
        let palette = Palette::new(Depth::True);
        let mut block = CodeBlock::new("write_file", "notes.md", now);
        block.feed("content", 0, "# Cloud ");
        block.feed("content", 0, "notes\n\nFirst ");
        block.feed("content", 2, "line\n");
        let lines = block.lines(60, now + Duration::from_millis(500), &palette);
        assert!(plain(&lines[1]).contains("# Cloud notes"), "{}", plain(&lines[1]));
        assert!(plain(&lines[3]).contains("First line"));
    }

    #[test]
    fn a_long_write_shows_the_end_and_the_wheel_goes_back() {
        let now = Instant::now();
        let palette = Palette::new(Depth::True);
        let mut block = CodeBlock::new("write_file", "a.py", now);
        let code: String = (1..=40).map(|n| format!("line_{n} = {n}\n")).collect();
        block.feed("content", 0, &code);
        let later = now + Duration::from_millis(500);
        let lines = block.lines(60, later, &palette);
        assert_eq!(lines.len(), MAX_BODY + 2, "the ellipsis row, the header and the last rows");
        assert!(plain(&lines[1]).contains(&glyphs().ellipsis));
        assert!(plain(&lines[2]).contains("line_27") && plain(&lines[MAX_BODY + 1]).contains("line_40"));
        assert!(block.scroll(true));
        let back = block.lines(60, later, &palette);
        assert!(plain(&back[2]).contains("line_24"));
        block.up = 1000;
        let first = block.lines(60, later, &palette);
        assert!(plain(&first[1]).contains("line_1 "), "{}", plain(&first[1]));
        assert!(block.scroll(false));
    }

    #[test]
    fn a_replacement_marks_what_goes_out_and_what_comes_in() {
        let now = Instant::now();
        let palette = Palette::new(Depth::True);
        let mut block = CodeBlock::new("replace_in_file", "a.py", now);
        block.feed("old_text", 0, "x = 1\n");
        block.feed("new_text", 0, "x = 2\ny = 3\n");
        let lines = block.lines(60, now + Duration::from_millis(500), &palette);
        assert!(plain(&lines[1]).contains(&format!("{} x = 1", glyphs().minus)));
        assert!(plain(&lines[2]).contains("+ x = 2") && plain(&lines[3]).contains("+ y = 3"));
        assert!(lines[1].spans.iter().any(|s| s.style.fg == Some(palette.red)), "{:?}", lines[1].spans);
        assert!(lines[2].spans.iter().any(|s| s.style.fg == Some(palette.added)), "{:?}", lines[2].spans);
    }

    #[test]
    fn a_finished_block_lingers_two_seconds_and_folds_from_the_bottom() {
        let now = Instant::now();
        let palette = Palette::new(Depth::True);
        let mut block = CodeBlock::new("write_file", "a.py", now);
        block.feed("content", 0, "a\nb\nc\n");
        let done = now + Duration::from_secs(1);
        block.finish(done);
        let full = block.lines(60, done, &palette).len();
        assert_eq!(full, 4, "the header and three rows");
        assert!(!block.moving(done + Duration::from_millis(100)), "lingering is still");
        assert_eq!(block.lines(60, done + Duration::from_millis(1900), &palette).len(), full);
        let half = block.lines(60, done + Duration::from_millis(2200), &palette);
        assert!(!half.is_empty() && half.len() < full && plain(&half[0]).contains("a.py"), "{:?}", half.iter().map(plain).collect::<Vec<_>>());
        assert!(block.moving(done + Duration::from_millis(2200)));
        assert!(block.lines(60, done + Duration::from_millis(2400), &palette).is_empty());
        assert!(block.gone(done + Duration::from_millis(2400)));
        assert!(!block.moving(done + Duration::from_secs(5)));
    }

    #[test]
    fn the_console_palette_keeps_the_block_inside_its_sixteen_colours() {
        let now = Instant::now();
        let palette = Palette::new(Depth::Basic);
        let mut block = CodeBlock::new("replace_in_file", "a.py", now);
        block.feed("old_text", 0, "x = 1\n");
        block.feed("new_text", 0, "x = 2\n");
        let lines = block.lines(60, now + Duration::from_millis(500), &palette);
        assert!(plain(&lines[0]).contains(&format!("{} a.py", glyphs().write)));
        let colours: Vec<_> = lines.iter().flat_map(|l| l.spans.iter().map(|s| s.style.fg)).collect();
        assert!(colours.contains(&Some(ratatui::style::Color::LightRed)));
        assert!(colours.contains(&Some(ratatui::style::Color::LightGreen)));
        for colour in colours.into_iter().flatten() {
            assert!(matches!(colour, ratatui::style::Color::Black | ratatui::style::Color::White | ratatui::style::Color::Gray | ratatui::style::Color::DarkGray | ratatui::style::Color::LightRed | ratatui::style::Color::LightGreen | ratatui::style::Color::LightYellow), "{colour:?}");
        }
    }

    #[test]
    fn long_lines_wrap_and_indentation_stays() {
        let now = Instant::now();
        let palette = Palette::new(Depth::True);
        let mut block = CodeBlock::new("write_file", "a.py", now);
        block.feed("content", 0, "    deep = 1\n");
        let lines = block.lines(12, now + Duration::from_millis(500), &palette);
        let body = plain(&lines[1]).replace('\u{a0}', " ");
        assert!(body.contains("    de"), "{body:?}");
        assert!(lines.len() > 2, "the rest wrapped onto another row");
    }
}
