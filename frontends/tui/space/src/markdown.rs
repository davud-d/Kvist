// The conversation's Markdown as lines of styled terminal cells.

use pulldown_cmark::{Alignment, CodeBlockKind, Event, HeadingLevel, Options, Parser, Tag, TagEnd};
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
    code: Option<(String, String)>,
    link: Option<String>,
    table: Option<Table>,
}

struct Table {
    alignments: Vec<Alignment>,
    rows: Vec<Vec<Spans>>,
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
        if self.lines.last().is_some_and(|line| !line.spans.is_empty()) && self.lists.is_empty() {
            self.lines.push(Line::default());
        }
    }

    /// Ends the text gathered so far as wrapped lines.
    fn flush(&mut self) {
        if self.spans.iter().all(|(t, _)| t.trim().is_empty()) && self.item_marker.is_none() {
            self.spans.clear();
            return;
        }
        let mut rest = self.block_prefix();
        let mut first = rest.clone();
        if let Some(marker) = self.item_marker.take() {
            let width = marker.width();
            first.push((marker, Style::default().fg(self.palette.gray)));
            rest.push((" ".repeat(width), self.base));
        }
        let spans = std::mem::take(&mut self.spans);
        self.lines.extend(wrap(&spans, self.width, &first, &rest));
    }

    fn text(&mut self, text: &str) {
        if let Some((_, code)) = self.code.as_mut() {
            code.push_str(text);
            return;
        }
        let style = self.style();
        self.spans.push((text.to_string(), style));
    }

    fn code_block(&mut self, language: &str, code: &str) {
        let bar = Style::default().fg(self.palette.gray);
        let text = Style::default().fg(self.palette.code).bg(self.palette.raised);
        let mut prefix = self.block_prefix();
        prefix.push((format!("{} ", glyphs().thought), bar));
        let mut first = prefix.clone();
        if let Some(marker) = self.item_marker.take() {
            let at = first.len() - 1;
            prefix.insert(at, (" ".repeat(marker.width()), self.base));
            first.insert(at, (marker, bar));
        }
        if !language.is_empty() {
            self.lines.extend(wrap(&[(language.to_string(), bar)], self.width, &first, &prefix));
            first.clone_from(&prefix);
        }
        for line in code.strip_suffix('\n').unwrap_or(code).split('\n') {
            let line = keep_indent(&line.replace('\t', "    "));
            self.lines.extend(wrap(&[(line, text)], self.width, &first, &prefix));
            first.clone_from(&prefix);
        }
    }

    fn block_prefix(&self) -> Spans {
        let mut prefix = self.gutter();
        prefix.push((" ".repeat(self.indent()), self.base));
        prefix
    }

    fn end_table(&mut self, table: Table) {
        let Table { alignments, rows } = table;
        let columns = alignments.len();
        if columns == 0 || rows.is_empty() {
            return;
        }
        let prefix = self.block_prefix();
        let available = self.width.saturating_sub(prefix.iter().map(|(t, _)| t.width()).sum());
        let white = Style::default().fg(self.palette.white);
        let divider = 3 * (columns - 1);
        // Each column needs room for at least one wide character. If the grid cannot fit, show records.
        if available < 2 * columns + divider {
            let (header, body) = rows.split_first().unwrap();
            for row in body {
                for (label, value) in header.iter().zip(row) {
                    let mut field = label.clone();
                    field.push((": ".into(), white));
                    field.extend(value.iter().cloned());
                    self.lines.extend(wrap(&field, self.width, &prefix, &prefix));
                }
                self.lines.push(Line::default());
            }
            if body.is_empty() {
                for cell in header {
                    self.lines.extend(wrap(cell, self.width, &prefix, &prefix));
                }
            } else {
                self.lines.pop();
            }
            return;
        }
        let mut widths = vec![1; columns];
        for row in &rows {
            for (cell, width) in row.iter().zip(&mut widths) {
                *width = (*width).max(cell.iter().map(|(t, _)| t.width()).sum());
            }
        }
        let budget = available - divider;
        if widths.iter().sum::<usize>() > budget {
            // Give short columns what they need, sharing the rest between the long ones.
            let mut order: Vec<usize> = (0..columns).collect();
            order.sort_by_key(|&i| widths[i]);
            let mut remaining = budget;
            for (n, i) in order.into_iter().enumerate() {
                widths[i] = widths[i].min(remaining / (columns - n));
                remaining -= widths[i];
            }
        }
        let g = glyphs();
        let separator = format!(" {} ", g.line_v);
        for (r, row) in rows.iter().enumerate() {
            let cells: Vec<_> = row.iter().zip(&widths).map(|(cell, &width)| wrap(cell, width, &[], &[])).collect();
            let height = cells.iter().map(Vec::len).max().unwrap_or(0);
            for y in 0..height {
                let mut spans: Vec<_> = prefix.iter().map(|(t, s)| Span::styled(t.clone(), *s)).collect();
                for (i, (&width, alignment)) in widths.iter().zip(&alignments).enumerate() {
                    let cell = cells.get(i).and_then(|lines| lines.get(y));
                    if i + 1 == columns && cell.is_none_or(|line| line.width() == 0) {
                        if i > 0 {
                            spans.push(Span::styled(format!(" {}", g.line_v), white));
                        }
                        break;
                    }
                    if i > 0 {
                        spans.push(Span::styled(separator.clone(), white));
                    }
                    let spare = width.saturating_sub(cell.map_or(0, Line::width));
                    let left = match alignment {
                        Alignment::Right => spare,
                        Alignment::Center => spare / 2,
                        _ => 0,
                    };
                    if left > 0 {
                        spans.push(Span::raw(" ".repeat(left)));
                    }
                    if let Some(cell) = cell {
                        spans.extend(cell.spans.iter().cloned());
                    }
                    if i + 1 < columns && spare > left {
                        spans.push(Span::raw(" ".repeat(spare - left)));
                    }
                }
                self.lines.push(Line::from(spans));
            }
            if r == 0 {
                let mut spans: Vec<_> = prefix.iter().map(|(t, s)| Span::styled(t.clone(), *s)).collect();
                let rule = widths.iter().map(|&w| g.rule.repeat(w)).collect::<Vec<_>>().join("─┼─");
                spans.push(Span::styled(rule, white));
                self.lines.push(Line::from(spans));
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
                let color = if level <= HeadingLevel::H2 && self.quote == 0 {
                    self.base.fg.unwrap_or(self.palette.white)
                } else {
                    self.palette.gray
                };
                self.push_style(|s| s.fg(color).add_modifier(marker));
            }
            Tag::BlockQuote(_) => {
                self.gap();
                self.quote += 1;
                let gray = self.palette.gray;
                self.push_style(|s| s.fg(gray).add_modifier(Modifier::ITALIC));
            }
            Tag::FootnoteDefinition(label) => {
                self.gap();
                let gray = self.palette.gray;
                self.push_style(|s| s.fg(gray));
                self.text(&format!("[{label}] "));
            }
            Tag::CodeBlock(kind) => {
                if self.item_marker.is_none() {
                    self.flush();
                    self.gap();
                }
                let language = match kind {
                    CodeBlockKind::Fenced(info) => info.split_whitespace().next().unwrap_or_default().to_string(),
                    CodeBlockKind::Indented => String::new(),
                };
                self.code = Some((language, String::new()));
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
            Tag::Table(alignments) => {
                self.flush();
                self.gap();
                let white = self.palette.white;
                self.push_style(|s| s.fg(white));
                self.table = Some(Table { alignments, rows: Vec::new() });
            }
            Tag::TableHead | Tag::TableRow => {
                if let Some(table) = self.table.as_mut() {
                    table.rows.push(Vec::new());
                }
                if matches!(tag, Tag::TableHead) {
                    self.push_style(|s| s.add_modifier(Modifier::BOLD));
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
            TagEnd::FootnoteDefinition => {
                self.flush();
                self.styles.pop();
            }
            TagEnd::CodeBlock => {
                if let Some((language, code)) = self.code.take() {
                    self.code_block(&language, &code);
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
                if let Some(row) = self.table.as_mut().and_then(|t| t.rows.last_mut()) {
                    row.push(cell);
                }
            }
            TagEnd::TableHead => {
                self.styles.pop();
            }
            TagEnd::Table => {
                self.styles.pop();
                if let Some(table) = self.table.take() {
                    self.end_table(table);
                }
            }
            _ => {}
        }
    }
}

/// Highlight code spans in a user bubble without interpreting any other markup.
pub fn inline_code_spans(text: &str, palette: &Palette, base: Style) -> Spans {
    let mut spans = Vec::new();
    let mut end = 0;
    let accent = inline_code_style(palette, base);
    for (event, range) in Parser::new(text).into_offset_iter() {
        if let Event::Code(code) = event {
            if range.start > end {
                spans.push((text[end..range.start].to_string(), base));
            }
            spans.push((code.into_string(), accent));
            end = range.end;
        }
    }
    if end < text.len() {
        spans.push((text[end..].to_string(), base));
    }
    spans
}

fn inline_code_style(palette: &Palette, base: Style) -> Style {
    base.fg(palette.inline_code).bg(palette.raised)
}

/// `markdown` wrapped to the chat column, its text in `base`.
pub fn render(markdown: &str, width: u16, palette: &Palette, base: Style) -> Vec<Line<'static>> {
    render_with_label(markdown, width, palette, base, None)
}

/// A label is UI text, not Markdown. Put it after the last paragraph, or on its own line after a block.
pub fn render_with_label(markdown: &str, width: u16, palette: &Palette, base: Style, label: Option<&str>) -> Vec<Line<'static>> {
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
    let options = Options::ENABLE_TABLES | Options::ENABLE_STRIKETHROUGH | Options::ENABLE_TASKLISTS | Options::ENABLE_FOOTNOTES;
    let mut events = Parser::new_ext(markdown, options).peekable();
    let mut label = label;
    while let Some(event) = events.next() {
        match event {
            Event::Start(tag) => builder.start(tag),
            Event::End(tag) => {
                if tag == TagEnd::Paragraph && events.peek().is_none() && let Some(label) = label.take() {
                    builder.flush();
                    let style = Style::default().fg(palette.gray);
                    if let Some(last) = builder.lines.last_mut().filter(|line| line.width() + 1 + label.width() <= builder.width) {
                        last.spans.push(Span::styled(format!(" {label}"), style));
                    } else {
                        builder.lines.extend(wrap(&[(label.to_string(), style)], builder.width, &[], &[]));
                    }
                }
                builder.end(tag);
            }
            Event::Text(text) => builder.text(&text),
            Event::Code(code) => {
                let style = inline_code_style(palette, builder.style());
                builder.spans.push((code.to_string(), style));
            }
            Event::FootnoteReference(label) => builder.spans.push((format!("[{label}]"), builder.style().fg(palette.gray))),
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
    if let Some(label) = label {
        let label = (label.to_string(), Style::default().fg(palette.gray));
        builder.lines.extend(wrap(&[label], builder.width, &[], &[]));
    }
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

    #[test]
    fn headings_inline_code_and_notes_have_distinct_styles() {
        let palette = Palette::new(Depth::True);
        let md = "# Main\n\n### Detail\n\n**`command`**[^note]\n\n> Aside\n\n[^note]: Explanation\n\n```rust\n    example()\n```";
        let lines = render(md, 40, &palette, Style::default().fg(palette.white));
        let style = |text: &str| lines.iter().flat_map(|line| &line.spans).find(|span| span.content.contains(text)).unwrap().style;
        assert_eq!(style("Main"), Style::default().fg(palette.white).add_modifier(Modifier::BOLD | Modifier::UNDERLINED));
        assert_eq!(style("Detail"), Style::default().fg(palette.gray).add_modifier(Modifier::BOLD));
        assert_eq!(style("command"), Style::default().fg(palette.inline_code).bg(palette.raised).add_modifier(Modifier::BOLD));
        assert!(style("Aside").add_modifier.contains(Modifier::ITALIC));
        for text in ["Aside", "[note]", "Explanation", "rust"] {
            assert_eq!(style(text).fg, Some(palette.gray), "{text}");
        }
        assert_eq!(style("example()").fg, Some(palette.code));
    }

    #[test]
    fn a_table_wraps_cells_without_moving_columns_or_losing_content() {
        let palette = Palette::new(Depth::Indexed);
        let md = "| задача | вес |\n| :--- | ---: |\n| длинное описание | 2 |\n| 界 | 321 |";
        let lines = render(md, 15, &palette, Style::default().fg(palette.gray));
        assert_eq!(plain(&lines), ["задача    │ вес", "──────────┼────", "длинное   │   2", "описание  │", "界        │ 321"]);
        assert!(lines.iter().all(|line| line.width() <= 15));
        let find = |text: &str| lines.iter().flat_map(|line| &line.spans).find(|span| span.content.as_ref() == text).unwrap().style;
        assert_eq!(find("задача").fg, Some(palette.white));
        assert!(find("задача").add_modifier.contains(Modifier::BOLD));
        assert_eq!(find("длинное").fg, Some(palette.white));
        assert!(!find("длинное").add_modifier.contains(Modifier::BOLD));
    }

    #[test]
    fn a_table_with_too_many_columns_becomes_labelled_records() {
        let palette = Palette::new(Depth::Basic);
        let md = "| A | B | C |\n| - | - | - |\n| x | y | z |\n| 1 | 2 | `c` |";
        let lines = render(md, 10, &palette, Style::default());
        assert_eq!(plain(&lines), ["A: x", "B: y", "C: z", "", "A: 1", "B: 2", "C: c"]);
        assert_eq!(lines.last().unwrap().spans.last().unwrap().style.fg, Some(palette.inline_code));
    }
}
