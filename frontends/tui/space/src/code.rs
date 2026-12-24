// A write or edit the model is still typing: the core streams its text as
// `call_stream` events while the call is being written. The block is a black
// panel across the main area: a write shows the last ten rows of the file;
// an append shows the last three grey lines of the file above and below the
// appended lines coming in green and bold on the right, with a grey shaded
// seam on the left of those added rows; an edit grows as a side-by-side diff,
// left what goes out and right what comes in, with three grey lines of context
// from the file above and below the change as OpenCode shows it, and the same
// seam left of lines only the new file has. It folds itself away two seconds
// after the call's result, from the bottom up. Colours come from the palette
// and every mark from `glyphs`, so the console and the oldest terminals get
// the same thing in their own alphabet.

use std::cell::Cell;
use std::path::{Component, Path};
use std::time::{Duration, Instant};

use ratatui::style::{Color, Modifier, Style};
use ratatui::text::{Line, Span};
use unicode_width::UnicodeWidthStr;

use crate::diff::{append_rows, diff_lines, pair_rows, DiffRow, Kind, CONTEXT};
use crate::glyphs::glyphs;
use crate::markdown::{keep_indent, wrap};
use crate::palette::Palette;

/// Rows of code the block shows at most — the last ones; the rest is reached with the wheel.
pub const MAX_BODY: usize = 10;
/// How long a finished call's block stays before it folds.
const LINGER: Duration = Duration::from_secs(2);
/// How long the block takes to open and to fold.
const OPEN: Duration = Duration::from_millis(420);
const FOLD: Duration = Duration::from_millis(360);
/// Wheel step inside the block, in rows.
const WHEEL: usize = 3;

#[derive(Debug)]
struct Field {
    name: String,
    text: String,
    done: bool,
}

#[derive(Debug)]
pub struct CodeBlock {
    pub tool: String,
    pub path: String,
    fields: Vec<Field>,
    /// Up to three lines of the file around the change: above and below a
    /// replacement, and both above and below an append.
    before: Vec<String>,
    after: Vec<String>,
    context_loaded: bool,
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
        CodeBlock {
            tool: tool.into(),
            path: path.into(),
            fields: Vec::new(),
            before: Vec::new(),
            after: Vec::new(),
            context_loaded: false,
            created: now,
            finished: None,
            up: 0,
            most: Cell::new(0),
        }
    }

    /// Adds the words that begin on `line` of `field`; pieces that do not follow
    /// on are dropped. Every piece of the first line says line 0, so line 0
    /// starts the field over (the request was retried) only once the text has
    /// gone past the first line.
    pub fn feed(&mut self, field: &str, line: u32, text: &str, done: bool) {
        let index = self.fields.iter().position(|item| item.name == field).unwrap_or_else(|| {
            self.fields.push(Field { name: field.into(), text: String::new(), done: false });
            self.fields.len() - 1
        });
        if line == 0 && self.fields[index].text.contains('\n') {
            let item = &mut self.fields[index];
            item.text.clear();
            item.done = false;
            if field == "old_text" {
                self.before.clear();
                self.after.clear();
                self.context_loaded = false;
            }
        }
        let item = &mut self.fields[index];
        if line as usize != item.text.matches('\n').count() {
            return;
        }
        item.text.push_str(text);
        if done {
            item.done = true;
        }
    }

    fn text_of(&self, field: &str) -> &str {
        self.fields.iter().find(|item| item.name == field).map_or("", |item| item.text.as_str())
    }

    fn has(&self, field: &str) -> bool {
        self.fields.iter().any(|item| item.name == field)
    }

    /// An append is an edit whose `new_text` came with no `old_text`: the core streams the old text first.
    fn appends(&self) -> bool {
        self.tool == "edit" && self.has("new_text") && !self.has("old_text")
    }

    fn field_done(&self, field: &str) -> bool {
        self.fields.iter().any(|item| item.name == field && item.done)
    }

    /// Reads up to three lines of the file for the block's context: above and
    /// below the fragment being replaced once `old_text` has arrived, or the
    /// tail an append adds to. A missing file or fragment leaves the block
    /// without context lines rather than failing it.
    pub fn load_context(&mut self, workspace: &Path) {
        if self.context_loaded {
            return;
        }
        if self.appends() {
            self.context_loaded = true;
            if let Some(before) = file_tail(workspace, &self.path) {
                self.before = before;
            }
        } else if self.tool == "edit" && self.field_done("old_text") {
            self.context_loaded = true;
            let old = self.text_of("old_text");
            if old.is_empty() {
                return;
            }
            let loaded = file_context(workspace, &self.path, old);
            if let Some((before, after)) = loaded {
                self.before = before;
                self.after = after;
            }
        }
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
        let mut lines: Vec<Line<'static>> = lines
            .into_iter()
            .map(|line| paint(line, usize::from(width), palette.black))
            .collect();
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
        let mut rows = Vec::new();
        match self.tool.as_str() {
            "edit" => self.diff_body(width, palette, &mut rows),
            _ => self.side(self.text_of("content"), width, palette, &mut rows),
        }
        rows
    }

    /// The edit as OpenCode shows it: what goes out on the left, what comes in
    /// on the right, and three lines of unchanged context from the file around
    /// each change. An append repeats the file's tail as grey context above
    /// and below the additions on the right, as if the context were pushed
    /// apart to make room for them; the left side of rows only the new file
    /// has is a grey shaded seam.
    /// While the new side is still being written, old lines the new side has
    /// not reached yet stay grey instead of flashing red.
    fn diff_body(&self, width: u16, palette: &Palette, rows_out: &mut Vec<Line<'static>>) {
        let (rows, settled) = if self.appends() {
            let content = self.text_of("new_text");
            if content.is_empty() {
                return;
            }
            let settled = self.field_done("new_text") || self.finished.is_some();
            (append_rows(&self.before, content), settled)
        } else {
            let old = self.text_of("old_text");
            let new = self.text_of("new_text");
            if old.is_empty() && new.is_empty() {
                return;
            }
            let settled = self.field_done("new_text") || self.finished.is_some();
            let old = framed(&self.before, old, &self.after);
            let new = framed(&self.before, new, &self.after);
            (diff_lines(&old, &new, 1, CONTEXT), settled)
        };
        if rows.is_empty() {
            return;
        }
        let pairs = pair_rows(&rows);
        let bar_style = Style::default().fg(palette.gray);
        let bar = format!("{} ", glyphs().thought);
        let bar_width = bar.width();
        let content_width = usize::from(width).saturating_sub(bar_width);
        let gap = usize::from(content_width > 0);
        let usable = content_width.saturating_sub(gap);
        let left_width = usable / 2;
        let right_width = usable - left_width;
        for pair in pairs {
            let pending = !settled && pair.right.is_none();
            let left = pair.left.map(|i| diff_side(&rows[i], left_width, palette, pending));
            let right = pair.right.map(|i| diff_side(&rows[i], right_width, palette, false));
            let right_lines = right.unwrap_or_default();
            let left_lines = match left {
                Some(lines) => lines,
                None if pair.right.is_some() => seam_lines(left_width, right_lines.len().max(1), palette),
                None => Vec::new(),
            };
            let height = left_lines.len().max(right_lines.len()).max(1);
            for row in 0..height {
                let mut spans = vec![Span::styled(bar.clone(), bar_style)];
                spans.extend(pane_spans(left_lines.get(row), left_width, palette));
                if gap > 0 {
                    spans.push(Span::styled(" ", Style::default().bg(palette.black)));
                }
                spans.extend(pane_spans(right_lines.get(row), right_width, palette));
                rows_out.push(Line::from(spans));
            }
        }
    }

    /// One side of a write as wrapped rows behind the block's bar.
    fn side(&self, text: &str, width: u16, palette: &Palette, rows: &mut Vec<Line<'static>>) {
        if text.is_empty() {
            return;
        }
        let bar_style = Style::default().fg(palette.gray);
        let bar = (format!("{} ", glyphs().thought), bar_style);
        let pad = (" ".repeat(bar.0.width()), bar_style);
        let style = Style::default().fg(palette.code).bg(palette.black);
        for line in text.lines() {
            let code = keep_indent(&line.replace('\t', "    "));
            rows.extend(wrap(&[(code, style)], usize::from(width), std::slice::from_ref(&bar), std::slice::from_ref(&pad)));
        }
    }
}

/// The left side where only the new file has lines: a grey shaded seam
/// marking where the context was pushed apart for them.
fn seam_lines(width: usize, rows: usize, palette: &Palette) -> Vec<Line<'static>> {
    let fill = glyphs().bar_empty.repeat(width);
    let style = Style::default().fg(palette.gray).bg(palette.black);
    (0..rows).map(|_| Line::from(Span::styled(fill.clone(), style))).collect()
}

/// One cell of an edit's side as wrapped rows, the sign in the gutter. A
/// removal not yet reached by the streaming new side is grey like context.
fn diff_side(row: &DiffRow, width: usize, palette: &Palette, pending: bool) -> Vec<Line<'static>> {
    let pending = row.kind == Kind::Del && pending;
    let (sign, color) = match row.kind {
        Kind::Ctx => (' ', palette.gray),
        Kind::Del if pending => (' ', palette.gray),
        Kind::Del => (glyphs().minus.chars().next().unwrap_or('-'), palette.red),
        Kind::Add => ('+', palette.added),
    };
    let sign_style = Style::default().fg(color).bg(palette.black).add_modifier(Modifier::BOLD);
    let mut text_style = Style::default().fg(color).bg(palette.black);
    if row.kind == Kind::Add {
        text_style = text_style.add_modifier(Modifier::BOLD);
    }
    let lead = format!("{sign} ");
    let first = vec![(lead.clone(), sign_style)];
    let rest = vec![(" ".repeat(lead.width()), text_style)];
    let code = keep_indent(&row.text.replace('\t', "    "));
    wrap(&[(code, text_style)], width, &first, &rest)
}

/// A side's visual line cut or padded to exactly `width` cells, so the two
/// columns line up.
fn pane_spans(line: Option<&Line<'static>>, width: usize, palette: &Palette) -> Vec<Span<'static>> {
    let mut spans = Vec::new();
    let mut used = 0usize;
    if let Some(line) = line {
        for span in &line.spans {
            if used >= width {
                break;
            }
            let mut text = String::new();
            for ch in span.content.chars() {
                let cell = ch.to_string().width();
                if used + cell > width {
                    break;
                }
                text.push(ch);
                used += cell;
            }
            if !text.is_empty() {
                spans.push(Span::styled(text, span.style));
            }
        }
    }
    if used < width {
        spans.push(Span::styled(" ".repeat(width - used), Style::default().bg(palette.black)));
    }
    spans
}

/// `text` with the file's context lines above and below it, one per line.
fn framed(before: &[String], text: &str, after: &[String]) -> String {
    let mut out = String::new();
    for line in before {
        out.push_str(line);
        out.push('\n');
    }
    out.push_str(text);
    if !after.is_empty() {
        if !out.is_empty() && !out.ends_with('\n') {
            out.push('\n');
        }
        out.push_str(&after.join("\n"));
    }
    out
}

/// The workspace text file named by `path`; paths outside the workspace or
/// naming secret material are never read.
fn read_workspace_file(workspace: &Path, path: &str) -> Option<String> {
    let requested = Path::new(path);
    if requested.components().any(|part| matches!(part, Component::ParentDir | Component::Prefix(_))) {
        return None;
    }
    if requested.components().any(|part| matches!(part, Component::Normal(_)) && is_secret_name(&part.as_os_str().to_string_lossy())) {
        return None;
    }
    let root = workspace.canonicalize().ok()?;
    let joined = if requested.is_absolute() { requested.to_path_buf() } else { workspace.join(requested) };
    let target = joined.canonicalize().ok()?;
    if !target.starts_with(&root) {
        return None;
    }
    std::fs::read_to_string(target).ok()
}

/// Up to `CONTEXT` lines at the end of the file an append adds to.
fn file_tail(workspace: &Path, path: &str) -> Option<Vec<String>> {
    let text = read_workspace_file(workspace, path)?;
    let mut lines: Vec<String> = text.lines().map(str::to_string).collect();
    let keep = lines.len().saturating_sub(CONTEXT);
    lines.drain(..keep);
    Some(lines)
}

/// Up to `CONTEXT` complete lines of the file above and below `old_text`.
fn file_context(workspace: &Path, path: &str, old_text: &str) -> Option<(Vec<String>, Vec<String>)> {
    let text = read_workspace_file(workspace, path)?;
    let start = text.find(old_text)?;
    let end = start + old_text.len();
    let mut before_end = start;
    if before_end > 0 && !text[..before_end].ends_with('\n') {
        before_end = text[..before_end].rfind('\n').map_or(0, |at| at + 1);
    }
    let mut before: Vec<String> = text[..before_end].lines().map(str::to_string).collect();
    let keep = before.len().saturating_sub(CONTEXT);
    before.drain(..keep);
    let mut rest = &text[end..];
    if !old_text.ends_with('\n') {
        rest = rest.split_once('\n').map_or("", |(_, tail)| tail);
    }
    let after: Vec<String> = rest.lines().take(CONTEXT).map(str::to_string).collect();
    Some((before, after))
}

/// A basename kernel's sandbox hides: `.env` variants, keys and credentials.
fn is_secret_name(name: &str) -> bool {
    let lowered = name.to_ascii_lowercase();
    lowered.starts_with(".env")
        || lowered.ends_with(".env")
        || matches!(
            lowered.as_str(),
            ".ssh" | ".aws" | ".gnupg" | ".kube" | ".azure" | ".kvist"
                | "id_rsa" | "id_ed25519" | "id_ecdsa" | "id_dsa"
                | "credentials" | ".netrc" | ".npmrc" | ".pypirc" | ".git-credentials"
        )
        || lowered.ends_with(".pem")
        || lowered.ends_with(".key")
        || lowered.ends_with(".p12")
        || lowered.ends_with(".pfx")
        || lowered.ends_with(".crt")
}

/// The line across the whole block width on the block's ground.
fn paint(mut line: Line<'static>, width: usize, bg: Color) -> Line<'static> {
    let mut used = 0usize;
    for span in &mut line.spans {
        span.style = span.style.bg(bg);
        used += span.content.width();
    }
    if used < width {
        line.spans.push(Span::styled(" ".repeat(width - used), Style::default().bg(bg)));
    }
    line
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::palette::Depth;

    fn plain(line: &Line) -> String {
        line.spans.iter().map(|span| span.content.as_ref()).collect()
    }

    fn has_fg(line: &Line, color: ratatui::style::Color) -> bool {
        line.spans.iter().any(|span| span.style.fg == Some(color))
    }

    #[test]
    fn a_write_shows_the_last_rows_and_a_retry_starts_it_over() {
        let now = Instant::now();
        let palette = Palette::new(Depth::True);
        let mut block = CodeBlock::new("write", "app/main.py", now);
        block.feed("content", 0, "import os\nx = 1\n", false);
        block.feed("content", 2, "y = 2\n", false);
        block.feed("content", 9, "skipped\n", false);
        let lines = block.lines(60, now + Duration::from_millis(500), &palette);
        assert!(plain(&lines[0]).contains("app/main.py"));
        assert!(plain(&lines[1]).contains("import os") && plain(&lines[3]).contains("y = 2"));
        assert!(!plain(&lines[3]).contains("skipped"));
        block.feed("content", 0, "z\n", false);
        let lines = block.lines(60, now + Duration::from_millis(500), &palette);
        assert!(plain(&lines[1]).contains("z") && !plain(&lines[1]).contains("import os"));
    }

    #[test]
    fn words_of_the_first_line_add_up_instead_of_starting_over() {
        let now = Instant::now();
        let palette = Palette::new(Depth::True);
        let mut block = CodeBlock::new("write", "notes.md", now);
        block.feed("content", 0, "# Cloud ", false);
        block.feed("content", 0, "notes\n\nFirst ", false);
        block.feed("content", 2, "line\n", false);
        let lines = block.lines(60, now + Duration::from_millis(500), &palette);
        assert!(plain(&lines[1]).contains("# Cloud notes"), "{}", plain(&lines[1]));
        assert!(plain(&lines[3]).contains("First line"));
    }

    #[test]
    fn a_long_write_shows_the_end_and_the_wheel_goes_back() {
        let now = Instant::now();
        let palette = Palette::new(Depth::True);
        let mut block = CodeBlock::new("write", "a.py", now);
        let code: String = (1..=40).map(|n| format!("line_{n} = {n}\n")).collect();
        block.feed("content", 0, &code, false);
        let later = now + Duration::from_millis(500);
        let lines = block.lines(60, later, &palette);
        assert_eq!(lines.len(), MAX_BODY + 2, "the ellipsis row, the header and the last rows");
        assert!(plain(&lines[1]).contains(glyphs().ellipsis));
        assert!(plain(&lines[2]).contains("line_31") && plain(&lines[MAX_BODY + 1]).contains("line_40"));
        assert!(block.scroll(true));
        let back = block.lines(60, later, &palette);
        assert!(plain(&back[2]).contains("line_28"));
        block.up = 1000;
        let first = block.lines(60, later, &palette);
        assert!(plain(&first[1]).contains("line_1 "), "{}", plain(&first[1]));
        assert!(block.scroll(false));
    }

    #[test]
    fn an_edit_puts_what_goes_out_on_the_left_and_what_comes_in_on_the_right() {
        let now = Instant::now();
        let palette = Palette::new(Depth::True);
        let mut block = CodeBlock::new("edit", "a.py", now);
        block.feed("old_text", 0, "x = 1\n", true);
        block.feed("new_text", 0, "x = 2\ny = 3\n", true);
        let lines = block.lines(60, now + Duration::from_millis(500), &palette);
        let first = plain(&lines[1]);
        let old_at = first.find("x = 1").unwrap_or_else(|| panic!("the old line is shown: {first:?}"));
        let new_at = first.find("x = 2").unwrap_or_else(|| panic!("the new line is on the same row: {first:?}"));
        assert!(old_at < new_at, "old on the left, new on the right: {first:?}");
        assert!(first.contains("−") && first.contains('+'), "{first:?}");
        assert!(plain(&lines[2]).contains("y = 3") && !plain(&lines[2]).contains("x = 1"), "{:?}", plain(&lines[2]));
        assert!(has_fg(&lines[1], palette.red) && has_fg(&lines[1], palette.added), "{:?}", lines[1].spans);
        assert!(has_fg(&lines[2], palette.added));
    }

    #[test]
    fn an_addition_only_edit_shows_three_grey_context_lines_and_no_red() {
        let now = Instant::now();
        let palette = Palette::new(Depth::True);
        let mut block = CodeBlock::new("edit", "a.py", now);
        block.feed("old_text", 0, "one\ntwo\nthree\nfour\nfive\n", true);
        block.feed("new_text", 0, "one\ntwo\nthree\nfour\nfive\nsix\n", true);
        let lines = block.lines(90, now + Duration::from_millis(500), &palette);
        assert_eq!(lines.len(), 5, "the header, three context rows and the addition");
        for line in &lines[1..4] {
            assert!(plain(line).contains("three") || plain(line).contains("four") || plain(line).contains("five"), "{:?}", plain(line));
            assert!(has_fg(line, palette.gray), "context is grey: {:?}", line.spans);
            assert!(!has_fg(line, palette.red), "no red on an addition-only edit");
        }
        assert!(plain(&lines[1]).matches("three").count() == 2, "context sits on both sides: {:?}", plain(&lines[1]));
        let added = &lines[4];
        assert!(plain(added).contains("+ six"), "{:?}", plain(added));
        assert!(plain(added).contains(glyphs().bar_empty), "the insertion seam sits on the left: {:?}", plain(added));
        assert!(
            added.spans.iter().any(|span| span.content.contains("six")
                && span.style.fg == Some(palette.added)
                && span.style.add_modifier.contains(Modifier::BOLD)),
            "the added line is bold green: {:?}",
            added.spans
        );
        assert!(has_fg(added, palette.added));
        assert!(!has_fg(added, palette.red));
        for line in &lines {
            assert!(!has_fg(line, palette.red), "no red anywhere in an addition-only edit: {:?}", plain(line));
        }
    }

    #[test]
    fn old_lines_not_yet_reached_by_the_new_side_do_not_flash_red() {
        let now = Instant::now();
        let palette = Palette::new(Depth::True);
        let mut block = CodeBlock::new("edit", "a.rs", now);
        block.feed("old_text", 0, "a\nb\nc\n", true);
        block.feed("new_text", 0, "a\n", false);
        let streaming = block.lines(60, now + Duration::from_millis(500), &palette);
        assert!(streaming.iter().all(|line| !has_fg(line, palette.red)), "{:?}", streaming.iter().map(plain).collect::<Vec<_>>());
        assert!(streaming.iter().any(|line| plain(line).contains('b')), "the old lines are still visible");
        block.feed("new_text", 1, "c\n", true);
        let settled = block.lines(60, now + Duration::from_millis(500), &palette);
        assert!(settled.iter().any(|line| has_fg(line, palette.red) && plain(line).contains('b')), "{:?}", settled.iter().map(plain).collect::<Vec<_>>());
    }

    #[test]
    fn a_finished_block_lingers_two_seconds_and_folds_from_the_bottom() {
        let now = Instant::now();
        let palette = Palette::new(Depth::True);
        let mut block = CodeBlock::new("write", "a.py", now);
        block.feed("content", 0, "a\nb\nc\n", true);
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
    fn a_write_is_a_black_block_of_the_last_ten_lines() {
        let now = Instant::now();
        let palette = Palette::new(Depth::True);
        let mut block = CodeBlock::new("write", "a.py", now);
        let code: String = (1..=15).map(|n| format!("line_{n} = {n}\n")).collect();
        block.feed("content", 0, &code, false);
        let lines = block.lines(40, now + Duration::from_millis(500), &palette);
        assert_eq!(lines.len(), MAX_BODY + 2, "header, ellipsis and ten rows");
        assert!(plain(&lines[1]).contains(glyphs().ellipsis));
        assert!(plain(&lines[2]).contains("line_6") && plain(&lines[MAX_BODY + 1]).contains("line_15"), "the last ten rows are shown");
        for line in &lines {
            assert_eq!(line.spans.iter().map(|span| span.content.width()).sum::<usize>(), 40, "{:?}", plain(line));
            assert!(line.spans.iter().all(|span| span.style.bg == Some(palette.black)), "{:?}", plain(line));
        }
    }

    #[test]
    fn an_append_shows_the_file_tail_grey_above_and_below_the_green_additions() {
        let dir = std::env::temp_dir().join(format!("kvist-space-append-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("a.py"), "one\ntwo\nthree\nfour\nfive\n").unwrap();
        let now = Instant::now();
        let palette = Palette::new(Depth::True);
        let mut block = CodeBlock::new("edit", "a.py", now);
        block.feed("new_text", 0, "six\nseven\n", true);
        block.load_context(&dir);
        let lines = block.lines(90, now + Duration::from_millis(500), &palette);
        assert_eq!(lines.len(), 9, "header, three grey rows above, two additions and three below: {:?}", lines.iter().map(plain).collect::<Vec<_>>());
        for (line, expected) in lines[1..4].iter().chain(lines[6..9].iter()).zip(["three", "four", "five", "three", "four", "five"]) {
            let text = plain(line);
            assert_eq!(text.matches(expected).count(), 2, "context sits on both sides: {text:?}");
            assert!(has_fg(line, palette.gray) && !has_fg(line, palette.red), "context is grey: {:?}", line.spans);
        }
        for (line, expected) in lines[4..6].iter().zip(["six", "seven"]) {
            let text = plain(line);
            assert!(text.contains(&format!("+ {expected}")), "{text:?}");
            let seam = line
                .spans
                .iter()
                .find(|span| span.content.contains(glyphs().bar_empty))
                .unwrap_or_else(|| panic!("the left side is a grey seam: {text:?}"));
            assert_eq!(seam.style.fg, Some(palette.gray));
            assert!(
                line.spans.iter().any(|span| span.content.contains(expected)
                    && span.style.fg == Some(palette.added)
                    && span.style.add_modifier.contains(Modifier::BOLD)),
                "the added line is bold green: {:?}",
                line.spans
            );
            assert!(!text.contains('−') && has_fg(line, palette.added) && !has_fg(line, palette.red), "{:?}", line.spans);
        }
        for line in &lines {
            assert_eq!(line.spans.iter().map(|span| span.content.width()).sum::<usize>(), 90, "{:?}", plain(line));
            assert!(line.spans.iter().all(|span| span.style.bg == Some(palette.black)), "{:?}", plain(line));
            assert!(!has_fg(line, palette.red), "an append has no removals: {:?}", plain(line));
        }
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn an_append_into_a_missing_file_shows_additions_without_context() {
        let dir = std::env::temp_dir().join(format!("kvist-space-append-new-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let now = Instant::now();
        let palette = Palette::new(Depth::True);
        let mut block = CodeBlock::new("edit", "new.py", now);
        block.feed("new_text", 0, "first\nsecond\n", true);
        block.load_context(&dir);
        let lines = block.lines(60, now + Duration::from_millis(500), &palette);
        assert_eq!(lines.len(), 3, "the header and two additions: {:?}", lines.iter().map(plain).collect::<Vec<_>>());
        assert!(plain(&lines[1]).contains("+ first") && has_fg(&lines[1], palette.added));
        assert!(plain(&lines[1]).contains(glyphs().bar_empty), "the seam still marks the insertion: {:?}", plain(&lines[1]));
        assert!(plain(&lines[2]).contains("+ second") && has_fg(&lines[2], palette.added));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn an_edit_shows_three_lines_of_file_context_above_and_below_the_action() {
        let dir = std::env::temp_dir().join(format!("kvist-space-code-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("a.py"), "one\ntwo\nthree\nfour\nfive\nsix\nseven\neight\n").unwrap();
        let now = Instant::now();
        let palette = Palette::new(Depth::True);
        let mut block = CodeBlock::new("edit", "a.py", now);
        block.feed("old_text", 0, "four\n", true);
        block.feed("new_text", 0, "four\nnew\n", true);
        block.load_context(&dir);
        let lines = block.lines(90, now + Duration::from_millis(500), &palette);
        assert_eq!(lines.len(), 8, "header, three lines above, the addition and three below: {:?}", lines.iter().map(plain).collect::<Vec<_>>());
        for (line, expected) in lines[1..4].iter().zip(["two", "three", "four"]) {
            let text = plain(line);
            assert_eq!(text.matches(expected).count(), 2, "context sits on both sides: {text:?}");
            assert!(has_fg(line, palette.gray) && !has_fg(line, palette.red), "context is grey: {:?}", line.spans);
        }
        let added = &lines[4];
        let added_text = plain(added);
        assert!(added_text.contains("+ new"), "{added_text:?}");
        assert!(!added_text.contains('−') && !has_fg(added, palette.red), "no red on an addition: {:?}", added.spans);
        for (line, expected) in lines[5..8].iter().zip(["five", "six", "seven"]) {
            let text = plain(line);
            assert_eq!(text.matches(expected).count(), 2, "context sits on both sides: {text:?}");
            assert!(has_fg(line, palette.gray) && !has_fg(line, palette.red), "context is grey: {:?}", line.spans);
        }
        for line in &lines {
            assert_eq!(line.spans.iter().map(|span| span.content.width()).sum::<usize>(), 90, "{:?}", plain(line));
            assert!(line.spans.iter().all(|span| span.style.bg == Some(palette.black)), "{:?}", plain(line));
        }
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn the_console_palette_keeps_the_block_inside_its_sixteen_colours() {
        let now = Instant::now();
        let palette = Palette::new(Depth::Basic);
        let mut block = CodeBlock::new("edit", "a.py", now);
        block.feed("old_text", 0, "x = 1\n", true);
        block.feed("new_text", 0, "x = 2\n", true);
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
        let mut block = CodeBlock::new("write", "a.py", now);
        block.feed("content", 0, "    deep = 1\n", true);
        let lines = block.lines(12, now + Duration::from_millis(500), &palette);
        let body = plain(&lines[1]).replace('\u{a0}', " ");
        assert!(body.contains("    de"), "{body:?}");
        assert!(lines.len() > 2, "the rest wrapped onto another row");
    }

    #[test]
    fn long_diff_lines_wrap_inside_their_own_column() {
        let now = Instant::now();
        let palette = Palette::new(Depth::True);
        let mut block = CodeBlock::new("edit", "a.py", now);
        block.feed("old_text", 0, "    old_value = compute(1, 2, 3)\n", true);
        block.feed("new_text", 0, "    new_value = compute(4, 5, 6)\n", true);
        let lines = block.lines(60, now + Duration::from_millis(500), &palette);
        for line in &lines {
            assert!(line.spans.iter().map(|s| s.content.width()).sum::<usize>() <= 60, "{:?}", plain(line));
        }
        let body: Vec<String> = lines.iter().map(plain).collect();
        assert!(body.iter().any(|line| line.contains("old_value")), "{body:?}");
        assert!(body.iter().any(|line| line.contains("new_value")), "{body:?}");
    }
}
