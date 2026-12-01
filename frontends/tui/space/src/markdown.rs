// The agent's Markdown as lines of styled text, wrapped to a width, in the
// interface's three colours: weight, slant and underline do the work that
// colour does elsewhere.

use pulldown_cmark::{Event, HeadingLevel, Options, Parser, Tag, TagEnd};
use ratatui::style::{Modifier, Style};
use ratatui::text::{Line, Span};
use unicode_width::UnicodeWidthStr;

use crate::glyphs::glyphs;
use crate::palette::Palette;

pub type Spans = Vec<(String, Style)>;

/// `spans` wrapped to `width` cells: the first line starts with `first`, the others with `rest`.
pub fn wrap(spans: &[(String, Style)], width: usize, first: &[(String, Style)], rest: &[(String, Style)]) -> Vec<Line<'static>> {
    let prefix_width = |p: &[(String, Style)]| p.iter().map(|(t, _)| t.width()).sum::<usize>();
    let mut lines = Vec::new();
    let mut line: Spans = first.to_vec();
    let mut used = prefix_width(first);
    let mut room = width.max(prefix_width(first) + 1);
    let mut at_start = true;
    let push_line = |lines: &mut Vec<Line<'static>>, line: &mut Spans| {
        // Spaces where the line broke are not part of it.
        while line.len() > 1 && line.last().is_some_and(|(t, _)| t.trim().is_empty()) {
            line.pop();
        }
        let spans: Vec<Span<'static>> = std::mem::take(line).into_iter().map(|(t, s)| Span::styled(t, s)).collect();
        lines.push(Line::from(spans));
    };
    for (text, style) in spans {
        for (index, part) in text.split('\n').enumerate() {
            if index > 0 {
                push_line(&mut lines, &mut line);
                line = rest.to_vec();
                used = prefix_width(rest);
                room = width.max(used + 1);
                at_start = true;
            }
            for word in words(part) {
                let blank = word.trim().is_empty();
                let w = word.width();
                if blank && at_start {
                    continue;
                }
                if used + w > room && !at_start {
                    push_line(&mut lines, &mut line);
                    line = rest.to_vec();
                    used = prefix_width(rest);
                    room = width.max(used + 1);
                    at_start = true;
                    if blank {
                        continue;
                    }
                }
                if used + w <= room {
                    line.push((word.to_string(), *style));
                    used += w;
                    at_start = false;
                    continue;
                }
                // A word longer than the line is cut where the line ends.
                for ch in word.chars() {
                    let cw = ch.to_string().width();
                    if used + cw > room && !at_start {
                        push_line(&mut lines, &mut line);
                        line = rest.to_vec();
                        used = prefix_width(rest);
                        room = width.max(used + 1);
                    }
                    line.push((ch.to_string(), *style));
                    used += cw;
                    at_start = false;
                }
            }
        }
    }
    push_line(&mut lines, &mut line);
    lines
}

/// `line` with its leading spaces made no-break ones, which wrapping keeps: indentation in code and diffs is content.
pub fn keep_indent(line: &str) -> String {
    let body = line.trim_start_matches(' ');
    format!("{}{body}", "\u{a0}".repeat(line.len() - body.len()))
}

/// Words and the runs of spaces between them, in order.
fn words(text: &str) -> Vec<&str> {
    let mut out = Vec::new();
    let mut start = 0;
    let mut blank = None;
    for (at, ch) in text.char_indices() {
        let is_blank = ch == ' ';
        if blank.is_some_and(|b| b != is_blank) {
            out.push(&text[start..at]);
            start = at;
        }
        blank = Some(is_blank);
    }
    if start < text.len() {
        out.push(&text[start..]);
    }
    out
}

struct Builder<'p> {
    width: usize,
    palette: &'p Palette,
    base: Style,
    lines: Vec<Line<'static>>,
    spans: Spans,
    styles: Vec<Style>,
    lists: Vec<Option<u64>>,
    item_marker: Option<String>,
    quote: usize,
    code: Option<String>,
    link: Option<String>,
    table: Option<Vec<Vec<Spans>>>,
}

impl Builder<'_> {
    fn style(&self) -> Style {
        self.styles.last().copied().unwrap_or(self.base)
    }

    fn push_style(&mut self, change: impl FnOnce(Style) -> Style) {
        let next = change(self.style());
        self.styles.push(next);
    }

    fn indent(&self) -> usize {
        self.lists.len().saturating_sub(1) * 2
    }

    fn gutter(&self) -> Spans {
        let mut out: Spans = Vec::new();
        for _ in 0..self.quote {
            out.push((format!("{} ", glyphs().thought), Style::default().fg(self.palette.gray)));
        }
        out
    }

    fn gap(&mut self) {
        if !self.lines.is_empty() && self.lists.is_empty() {
            self.lines.push(Line::default());
        }
    }

    /// Ends the text gathered so far as wrapped lines.
    fn flush(&mut self) {
        if self.spans.iter().all(|(t, _)| t.trim().is_empty()) && self.item_marker.is_none() {
            self.spans.clear();
            return;
        }
        let pad = " ".repeat(self.indent());
        let mut first = self.gutter();
        let mut rest = self.gutter();
        first.push((pad.clone(), self.base));
        rest.push((pad, self.base));
        if let Some(marker) = self.item_marker.take() {
            let width = marker.width();
            first.push((marker, Style::default().fg(self.palette.gray)));
            rest.push((" ".repeat(width), self.base));
        }
        let spans = std::mem::take(&mut self.spans);
        self.lines.extend(wrap(&spans, self.width, &first, &rest));
    }

    fn text(&mut self, text: &str) {
        if let Some(code) = self.code.as_mut() {
            code.push_str(text);
            return;
        }
        let style = self.style();
        self.spans.push((text.to_string(), style));
    }

    fn code_block(&mut self, code: String) {
        let gutter = Style::default().fg(self.palette.faint);
        let text = Style::default().fg(self.palette.white);
        let prefix = vec![(format!("{} ", glyphs().thought), gutter)];
        for line in code.trim_end_matches('\n').split('\n') {
            self.lines.extend(wrap(&[(keep_indent(line), text)], self.width, &prefix, &prefix));
        }
    }

    fn end_table(&mut self, rows: Vec<Vec<Spans>>) {
        let columns = rows.iter().map(Vec::len).max().unwrap_or(0);
        let mut widths = vec![0usize; columns];
        for row in &rows {
            for (i, cell) in row.iter().enumerate() {
                widths[i] = widths[i].max(cell.iter().map(|(t, _)| t.width()).sum());
            }
        }
        let rule = Style::default().fg(self.palette.gray);
        for (r, row) in rows.iter().enumerate() {
            let mut spans: Spans = Vec::new();
            for (i, cell) in row.iter().enumerate() {
                if i > 0 {
                    spans.push((" │ ".into(), rule));
                }
                let used: usize = cell.iter().map(|(t, _)| t.width()).sum();
                for (t, s) in cell {
                    let s = if r == 0 { s.add_modifier(Modifier::BOLD) } else { *s };
                    spans.push((t.clone(), s));
                }
                spans.push((" ".repeat(widths[i] - used), self.base));
            }
            self.lines.extend(wrap(&spans, self.width, &[], &[]));
            if r == 0 {
                let total = widths.iter().sum::<usize>() + 3 * columns.saturating_sub(1);
                self.lines.push(Line::from(Span::styled(glyphs().rule.repeat(total.min(self.width)), rule)));
            }
        }
    }

    fn start(&mut self, tag: Tag) {
        match tag {
            Tag::Paragraph => {
                if self.item_marker.is_none() {
                    self.gap();
                }
            }
            Tag::Heading { level, .. } => {
                self.gap();
                let marker = if level <= HeadingLevel::H2 { Modifier::BOLD | Modifier::UNDERLINED } else { Modifier::BOLD };
                self.push_style(|s| s.add_modifier(marker));
            }
            Tag::BlockQuote(_) => {
                self.gap();
                self.quote += 1;
                self.push_style(|s| s.add_modifier(Modifier::ITALIC));
            }
            Tag::CodeBlock(_) => {
                self.flush();
                self.gap();
                self.code = Some(String::new());
            }
            Tag::List(start) => {
                self.flush();
                if self.lists.is_empty() {
                    self.gap();
                }
                self.lists.push(start);
            }
            Tag::Item => {
                self.flush();
                let marker = match self.lists.last_mut() {
                    Some(Some(n)) => {
                        let marker = format!("{n}. ");
                        *n += 1;
                        marker
                    }
                    _ => format!("{} ", glyphs().bullet),
                };
                self.item_marker = Some(marker);
            }
            Tag::Emphasis => self.push_style(|s| s.add_modifier(Modifier::ITALIC)),
            Tag::Strong => self.push_style(|s| s.add_modifier(Modifier::BOLD)),
            Tag::Strikethrough => self.push_style(|s| s.add_modifier(Modifier::CROSSED_OUT)),
            Tag::Link { dest_url, .. } => {
                self.link = Some(dest_url.to_string());
                self.push_style(|s| s.add_modifier(Modifier::UNDERLINED));
            }
            Tag::Table(_) => {
                self.flush();
                self.gap();
                self.table = Some(Vec::new());
            }
            Tag::TableHead | Tag::TableRow => {
                if let Some(table) = self.table.as_mut() {
                    table.push(Vec::new());
                }
            }
            Tag::TableCell => self.spans.clear(),
            _ => {}
        }
    }

    fn end(&mut self, tag: TagEnd) {
        match tag {
            TagEnd::Paragraph => self.flush(),
            TagEnd::Heading(_) => {
                self.flush();
                self.styles.pop();
            }
            TagEnd::BlockQuote(_) => {
                self.flush();
                self.quote = self.quote.saturating_sub(1);
                self.styles.pop();
            }
            TagEnd::CodeBlock => {
                if let Some(code) = self.code.take() {
                    self.code_block(code);
                }
            }
            TagEnd::List(_) => {
                self.flush();
                self.lists.pop();
            }
            TagEnd::Item => self.flush(),
            TagEnd::Emphasis | TagEnd::Strong | TagEnd::Strikethrough => {
                self.styles.pop();
            }
            TagEnd::Link => {
                self.styles.pop();
                let url = self.link.take().unwrap_or_default();
                let shown: String = self.spans.iter().map(|(t, _)| t.as_str()).collect();
                if !url.is_empty() && !shown.ends_with(&url) && !url.starts_with('#') {
                    self.spans.push((format!(" ({url})"), Style::default().fg(self.palette.gray)));
                }
            }
            TagEnd::TableCell => {
                let cell = std::mem::take(&mut self.spans);
                if let Some(row) = self.table.as_mut().and_then(|t| t.last_mut()) {
                    row.push(cell);
                }
            }
            TagEnd::Table => {
                if let Some(rows) = self.table.take() {
                    self.end_table(rows);
                }
            }
            _ => {}
        }
    }
}

/// `markdown` as lines at most `width` cells wide, its text in `base`.
pub fn render(markdown: &str, width: u16, palette: &Palette, base: Style) -> Vec<Line<'static>> {
    let mut builder = Builder {
        width: usize::from(width.max(8)),
        palette,
        base,
        lines: Vec::new(),
        spans: Vec::new(),
        styles: Vec::new(),
        lists: Vec::new(),
        item_marker: None,
        quote: 0,
        code: None,
        link: None,
        table: None,
    };
    let options = Options::ENABLE_TABLES | Options::ENABLE_STRIKETHROUGH | Options::ENABLE_TASKLISTS;
    for event in Parser::new_ext(markdown, options) {
        match event {
            Event::Start(tag) => builder.start(tag),
            Event::End(tag) => builder.end(tag),
            Event::Text(text) => builder.text(&text),
            Event::Code(code) => {
                let style = Style::default().fg(palette.white).bg(palette.raised);
                builder.spans.push((code.to_string(), style));
            }
            Event::SoftBreak => builder.text(" "),
            Event::HardBreak => builder.text("\n"),
            Event::Rule => {
                builder.flush();
                builder.gap();
                let rule = glyphs().rule.repeat(builder.width.min(40));
                builder.lines.push(Line::from(Span::styled(rule, Style::default().fg(palette.faint))));
            }
            Event::TaskListMarker(done) => builder.text(if done { "[x] " } else { "[ ] " }),
            Event::Html(html) | Event::InlineHtml(html) => builder.text(&html),
            _ => {}
        }
    }
    builder.flush();
    builder.lines
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::palette::Depth;

    fn plain(lines: &[Line]) -> Vec<String> {
        lines.iter().map(|l| l.spans.iter().map(|s| s.content.as_ref()).collect()).collect()
    }

    #[test]
    fn text_wraps_at_words_and_keeps_its_prefixes() {
        let s = Style::default();
        let lines = wrap(&[("one two three four".into(), s)], 9, &[("- ".into(), s)], &[("  ".into(), s)]);
        assert_eq!(plain(&lines), ["- one two", "  three", "  four"]);
        let long = wrap(&[("abcdefghij".into(), s)], 4, &[], &[]);
        assert_eq!(plain(&long), ["abcd", "efgh", "ij"]);
    }

    #[test]
    fn markdown_blocks_become_lines() {
        let palette = Palette::new(Depth::True);
        let md = "# Title\n\nSome **bold** and `code`.\n\n- one\n- two\n\n```\nlet x = 1;\n```\n\n| a | b |\n|---|---|\n| 1 | 22 |\n";
        let text = plain(&render(md, 40, &palette, Style::default()));
        assert_eq!(text[0], "Title");
        assert!(text.contains(&"Some bold and code.".to_string()));
        assert!(text.iter().any(|l| l.ends_with("one")) && text.iter().any(|l| l.ends_with("two")));
        assert!(text.iter().any(|l| l.contains("let x = 1;")));
        let code = plain(&render("```\nif x:\n    go()\n```", 40, &palette, Style::default()));
        assert_eq!(code[1].chars().filter(|c| *c == '\u{a0}').count(), 4);
        assert!(text.iter().any(|l| l.contains("1 │ 22")));
    }
}
