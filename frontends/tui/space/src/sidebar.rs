// The side panel, as OpenCode keeps one on the right of a session: the
// session's title and model, what the session has cost so far (every call,
// cache included), how full the context is, what was looked up (searches,
// pages, the browser), the files made or changed with their +/− lines, and the
// squirrel in the lower right corner.

use std::time::Duration;

use ratatui::buffer::Buffer;
use ratatui::layout::Rect;
use ratatui::style::{Modifier, Style};
use unicode_width::UnicodeWidthStr;

use crate::glyphs::glyphs;
use crate::markdown::wrap;
use crate::mascot::{self, Squirrel};
use crate::palette::Palette;
use crate::state::{Session, SourceKind, Spend};
use crate::strings::strings;
use crate::view::{Hit, Hits, put};

pub const WIDTH: u16 = 42;
const LIST_ROWS: usize = 3;

#[derive(Default)]
struct ListWindow {
    area: Rect,
    start: Option<usize>, // None follows the default: newest sources, first files.
    first: usize,
    last_start: usize,
}

impl ListWindow {
    fn layout(&mut self, pen: &Pen, len: usize, capacity: usize, newest: bool) -> std::ops::Range<usize> {
        let rows = capacity.min(LIST_ROWS).min(len);
        self.last_start = len - rows;
        self.first = self.start.unwrap_or(if newest { self.last_start } else { 0 }).min(self.last_start);
        self.area = Rect::new(pen.x - 2, pen.y, pen.width + 4, 1 + rows.max(1) as u16);
        self.first..self.first + rows
    }

    fn wheel(&mut self, at: ratatui::layout::Position, up: bool, newest: bool) -> bool {
        if !self.area.contains(at) { return false; }
        let next = if up { self.first.saturating_sub(1) } else { (self.first + 1).min(self.last_start) };
        self.first = next;
        self.start = (next != if newest { self.last_start } else { 0 }).then_some(next);
        true
    }
}

#[derive(Default)]
pub struct Scroll {
    sources: ListWindow,
    files: ListWindow,
}

impl Scroll {
    pub fn wheel(&mut self, x: u16, y: u16, up: bool) -> bool {
        let at = ratatui::layout::Position { x, y };
        self.sources.wheel(at, up, true) || self.files.wheel(at, up, false)
    }
}

pub fn removed_suffix(removed: u32) -> String {
    if removed == 0 { String::new() } else { format!(" {}{removed}", glyphs().minus) }
}

/// 12345 → "12.3k", 1234567 → "1.23M".
pub fn tokens(count: u64) -> String {
    match count {
        0..=999 => count.to_string(),
        1_000..=999_999 => format!("{:.1}k", count as f64 / 1_000.0),
        _ => format!("{:.2}M", count as f64 / 1_000_000.0),
    }
}

/// Dollars with as many places as a small sum needs.
pub fn money(spend: &Spend) -> Option<String> {
    if !spend.priced {
        return None;
    }
    let places = if spend.cost >= 1.0 { 2 } else if spend.cost >= 0.01 { 3 } else { 4 };
    let approx = if spend.approx { glyphs().approx } else { "" };
    Some(format!("{approx}${:.*}", places, spend.cost))
}

/// `text` cut to `width` cells, keeping its end (paths) or its start.
pub fn fit(text: &str, width: usize, keep_end: bool) -> String {
    if text.width() <= width {
        return text.to_string();
    }
    let ellipsis = glyphs().ellipsis;
    let room = width.saturating_sub(ellipsis.width());
    let mut kept = String::new();
    let mut used = 0;
    let chars: Vec<char> = if keep_end { text.chars().rev().collect() } else { text.chars().collect() };
    for ch in chars {
        let w = ch.to_string().width();
        if used + w > room {
            break;
        }
        used += w;
        kept.push(ch);
    }
    if keep_end {
        format!("{ellipsis}{}", kept.chars().rev().collect::<String>())
    } else {
        format!("{kept}{ellipsis}")
    }
}

struct Pen<'a> {
    buf: &'a mut Buffer,
    x: u16,
    y: u16,
    width: u16,
    bottom: u16,
}

impl Pen<'_> {
    fn room(&self) -> bool {
        self.y < self.bottom
    }

    fn text(&mut self, text: &str, style: Style) {
        if self.room() {
            put(self.buf, self.x, self.y, text, usize::from(self.width), style);
            self.y += 1;
        }
    }

    /// Text on the left and other text against the right edge, on one row.
    fn pair(&mut self, left: &str, left_style: Style, right: &str, right_style: Style) {
        if !self.room() {
            return;
        }
        let right_width = right.width() as u16;
        let left = fit(left, usize::from(self.width.saturating_sub(right_width + 1)), false);
        put(self.buf, self.x, self.y, &left, usize::from(self.width), left_style);
        put(self.buf, self.x + self.width - right_width, self.y, right, usize::from(right_width), right_style);
        self.y += 1;
    }

    fn gap(&mut self) {
        self.y += 1;
    }
}

pub struct Panel<'a> {
    pub session: &'a Session,
    pub palette: &'a Palette,
    pub elapsed: Duration,
    pub idle_for: Duration,
    pub thought_seed: usize,
}

impl Panel<'_> {
    pub fn draw(&self, buf: &mut Buffer, area: Rect, hits: &mut Hits, scroll: &mut Scroll) {
        let p = self.palette;
        for y in area.top()..area.bottom() {
            for x in area.left()..area.right() {
                if let Some(cell) = buf.cell_mut((x, y)) {
                    cell.reset();
                    cell.set_bg(p.black);
                }
            }
            put(buf, area.x, y, glyphs().line_v, 1, Style::default().fg(p.faint));
        }
        let squirrel = mascot::squirrel();
        let (sq_w, sq_h) = squirrel.size();
        // Keep the mascot independent of list length. On short screens use a one-row
        // spend/context summary and give each list at least one scrollable row.
        let show_squirrel = sq_h > 0 && area.height >= sq_h + 10 && area.width >= sq_w + 4;
        let idle = self.idle_for >= mascot::IDLE_AFTER;
        let bubble = show_squirrel && area.height >= sq_h + 23 && (idle || squirrel.heist);
        let reserved = if show_squirrel { sq_h + if bubble { 4 } else { 1 } } else { 1 };
        let mut pen = Pen { buf, x: area.x + 3, y: area.y + 1, width: area.width.saturating_sub(5), bottom: area.bottom().saturating_sub(reserved) };
        if pen.bottom.saturating_sub(pen.y) >= 22 {
            self.header(&mut pen);
            pen.gap();
            self.spent(&mut pen);
            pen.gap();
            self.context(&mut pen);
            pen.gap();
        } else {
            self.compact_header(&mut pen);
        }
        // Split scarce rows fairly; an empty or short list gives its spare rows to the other.
        let available = usize::from(pen.bottom.saturating_sub(pen.y)).saturating_sub(2);
        let sources = self.session.sources.len().clamp(1, LIST_ROWS);
        let files = self.session.files.len().clamp(1, LIST_ROWS);
        let gap = usize::from(available > sources + files);
        let room = available - gap;
        let source_rows = sources.min(room.div_ceil(2).max(room.saturating_sub(files)));
        self.sources(&mut pen, &mut scroll.sources, source_rows);
        if gap > 0 { pen.gap(); }
        self.files(&mut pen, hits, &mut scroll.files, room - source_rows);
        if show_squirrel {
            let x = area.right() - sq_w - 2;
            let y = area.bottom() - sq_h - 1;
            squirrel.draw(pen.buf, x, y, self.elapsed, idle, p);
            if bubble { self.above_squirrel(pen.buf, area, y, squirrel, idle); }
        }
    }

    fn header(&self, pen: &mut Pen) {
        let s = self.session;
        let p = self.palette;
        let title = if s.title.is_empty() { strings().new_session.to_string() } else { s.title.clone() };
        let bold = Style::default().fg(p.white).add_modifier(Modifier::BOLD);
        for line in wrap(&[(title, bold)], usize::from(pen.width), &[], &[]).into_iter().take(2) {
            let text: String = line.spans.iter().map(|x| x.content.as_ref()).collect();
            pen.text(&text, bold);
        }
        let model = [s.model.as_str(), s.provider.as_str()].iter().filter(|x| !x.is_empty()).copied().collect::<Vec<_>>().join(" · ");
        if !model.is_empty() {
            pen.text(&fit(&model, usize::from(pen.width), false), Style::default().fg(p.gray));
        }
    }

    fn compact_header(&self, pen: &mut Pen) {
        self.header(pen);
        let s = strings();
        let spend = &self.session.spend;
        let cost = money(spend).or_else(|| spend.plan.clone()).unwrap_or_else(|| {
            if spend.calls == 0 { "$0".into() } else { s.spent_unknown.into() }
        });
        let (used, limit) = self.session.context;
        let used = if limit > 0 { format!("{}%", used.saturating_mul(100) / limit) } else { tokens(used) };
        let gray = Style::default().fg(self.palette.gray);
        pen.pair(&format!("{} {cost}", s.spent), gray, &format!("{} {used}", s.context), gray);
    }

    fn list_heading(&self, pen: &mut Pen, title: &str, len: usize, range: &std::ops::Range<usize>) {
        if !range.is_empty() && range.len() < len {
            let position = format!("{}–{}/{len}", range.start + 1, range.end);
            pen.pair(title, Style::default().fg(self.palette.white).add_modifier(Modifier::BOLD), &position, Style::default().fg(self.palette.gray));
        } else {
            self.heading(pen, title, Some(len));
        }
    }

    fn heading(&self, pen: &mut Pen, title: &str, count: Option<usize>) {
        let bold = Style::default().fg(self.palette.white).add_modifier(Modifier::BOLD);
        match count {
            Some(n) if n > 0 => pen.pair(title, bold, &n.to_string(), Style::default().fg(self.palette.gray)),
            _ => pen.text(title, bold),
        }
    }

    fn spent(&self, pen: &mut Pen) {
        let s = strings();
        let p = self.palette;
        let spend = &self.session.spend;
        self.heading(pen, s.spent, None);
        let gray = Style::default().fg(p.gray);
        if let Some(plan) = &spend.plan {
            return self.plan_spent(pen, plan, spend);
        }
        match money(spend) {
            Some(total) => pen.text(&total, Style::default().fg(p.white).add_modifier(Modifier::BOLD)),
            None if spend.calls == 0 => pen.text("$0", Style::default().fg(p.white).add_modifier(Modifier::BOLD)),
            None => pen.text(s.spent_unknown, gray),
        }
        if spend.calls == 0 {
            return;
        }
        self.token_line(pen, spend);
    }

    fn token_line(&self, pen: &mut Pen, spend: &Spend) {
        let s = strings();
        let fresh = spend.input.saturating_sub(spend.cache_read);
        let line = format!(
            "{} {} · {} {} · {} {}",
            s.tokens_in,
            tokens(fresh),
            s.tokens_cached,
            tokens(spend.cache_read),
            s.tokens_out,
            tokens(spend.output)
        );
        pen.text(&fit(&line, usize::from(pen.width), false), Style::default().fg(self.palette.gray));
    }

    /// A subscription has no bill and its allowance cannot be read (docs/UI_API.md, `usage`): the plan, the
    /// tokens Kvist spent from it, and in grey what they would have cost at the API's list price.
    fn plan_spent(&self, pen: &mut Pen, plan: &str, spend: &Spend) {
        let s = strings();
        let p = self.palette;
        let name = if plan == "chatgpt" { "ChatGPT".to_string() } else { crate::state::titlecase(plan) };
        pen.text(&s.plan.replace("{plan}", &name), Style::default().fg(p.white).add_modifier(Modifier::BOLD));
        self.token_line(pen, spend);
        // An API price of plan usage is an estimate by nature, so it always reads "about".
        if spend.api_priced {
            let places = if spend.api_cost >= 1.0 { 2 } else if spend.api_cost >= 0.01 { 3 } else { 4 };
            let line = s.at_api_prices.replace("{money}", &format!("{} ${:.*}", glyphs().approx, places, spend.api_cost));
            pen.text(&fit(&line, usize::from(pen.width), false), Style::default().fg(p.faint));
        }
        if spend.priced
            && let Some(total) = money(spend)
        {
            pen.text(&total, Style::default().fg(p.white).add_modifier(Modifier::BOLD));
        }
    }

    fn context(&self, pen: &mut Pen) {
        let s = strings();
        let p = self.palette;
        let (used, limit) = self.session.context;
        let percent = if limit > 0 { (used * 100 / limit).min(100) } else { 0 };
        let bold = Style::default().fg(p.white).add_modifier(Modifier::BOLD);
        pen.pair(s.context, bold, &format!("{percent}%"), Style::default().fg(p.gray));
        if !pen.room() {
            return;
        }
        let width = usize::from(pen.width);
        let filled = if limit > 0 { (used as usize * width / limit as usize).min(width) } else { 0 };
        let g = glyphs();
        put(pen.buf, pen.x, pen.y, &g.bar_full.repeat(filled), width, Style::default().fg(p.white));
        put(pen.buf, pen.x + filled as u16, pen.y, &g.bar_empty.repeat(width - filled), width - filled, Style::default().fg(p.faint));
        pen.y += 1;
        let detail = if limit > 0 { format!("{} {} {}", tokens(used), s.of, tokens(limit)) } else { tokens(used) };
        pen.text(&detail, Style::default().fg(p.gray));
    }

    fn sources(&self, pen: &mut Pen, window: &mut ListWindow, capacity: usize) {
        let s = strings();
        let p = self.palette;
        let all = &self.session.sources;
        let range = window.layout(pen, all.len(), capacity, true);
        self.list_heading(pen, s.sources, all.len(), &range);
        let gray = Style::default().fg(p.gray);
        if all.is_empty() {
            pen.text(s.no_sources, Style::default().fg(p.faint));
            return;
        }
        let g = glyphs();
        for source in &all[range] {
            let icon = match source.kind {
                SourceKind::Search => g.web_search,
                SourceKind::Page => g.page,
                SourceKind::Browser => g.browser,
            };
            let text = source.text.trim_start_matches("https://").trim_start_matches("http://");
            pen.text(&fit(&format!("{icon} {text}"), usize::from(pen.width), false), gray);
        }
    }

    fn files(&self, pen: &mut Pen, hits: &mut Hits, window: &mut ListWindow, capacity: usize) {
        let s = strings();
        let p = self.palette;
        let files = &self.session.files;
        let range = window.layout(pen, files.len(), capacity, false);
        self.list_heading(pen, s.files, files.len(), &range);
        if files.is_empty() {
            pen.text(s.no_files, Style::default().fg(p.faint));
            return;
        }
        for index in range {
            let file = &files[index];
            let plus = format!("+{}", file.added);
            let minus = removed_suffix(file.removed);
            let count_width = plus.width() + minus.width();
            let tag = if file.created { format!(" {}", s.created) } else { String::new() };
            let room = usize::from(pen.width).saturating_sub(count_width + tag.width() + 1);
            let path = fit(&file.path, room, true);
            let y = pen.y;
            put(pen.buf, pen.x, y, &path, room, Style::default().fg(p.white));
            put(pen.buf, pen.x + path.width() as u16, y, &tag, tag.width(), Style::default().fg(p.gray));
            let right = pen.x + pen.width - count_width as u16;
            put(pen.buf, right, y, &plus, plus.width(), Style::default().fg(p.added));
            put(pen.buf, right + plus.width() as u16, y, &minus, minus.width(), Style::default().fg(p.red));
            hits.push((Rect::new(pen.x - 1, y, pen.width + 2, 1), Hit::File(index)));
            pen.y += 1;
        }
    }

    /// The thought bubble of the idle squirrel, or the heist day's wanted stars.
    fn above_squirrel(&self, buf: &mut Buffer, area: Rect, squirrel_y: u16, squirrel: &Squirrel, idle: bool) {
        let p = self.palette;
        let x = area.x + 3;
        let width = area.width.saturating_sub(5);
        if idle {
            let cream = p.hex(mascot::BUBBLE_COLOR).unwrap_or(p.white);
            let style = Style::default().fg(cream);
            let thought = squirrel.thought(self.idle_for, self.thought_seed);
            let text = fit(thought, usize::from(width.saturating_sub(4)), false);
            let inner = text.width();
            let b = glyphs().bubble;
            let y = squirrel_y.saturating_sub(3);
            put(buf, x, y, &format!("{}{}{}", b[0], b[1].repeat(inner + 2), b[2]), usize::from(width), style);
            put(buf, x, y + 1, &format!("{} {text} {}", b[3], b[4]), usize::from(width), style);
            put(buf, x, y + 2, &format!("{}{}{}", b[5], b[6].repeat(inner + 2), b[7]), usize::from(width), style);
            return;
        }
        if squirrel.heist {
            let stars = p.hex(mascot::STARS_COLOR).unwrap_or(p.white);
            let y = squirrel_y.saturating_sub(2);
            let wanted = glyphs().wanted;
            put(buf, x, y, wanted, usize::from(width), Style::default().fg(stars));
            let line = fit(strings().heist_line, usize::from(width).saturating_sub(wanted.width() + 1), false);
            put(buf, x + wanted.width() as u16 + 1, y, &line, usize::from(width), Style::default().fg(p.gray));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn figures_read_short() {
        assert_eq!(tokens(999), "999");
        assert_eq!(tokens(12_345), "12.3k");
        assert_eq!(tokens(1_234_567), "1.23M");
        let mut spend = Spend { priced: true, cost: 0.0421, ..Spend::default() };
        assert_eq!(money(&spend).as_deref(), Some("$0.042"));
        spend.approx = true;
        spend.cost = 2.5;
        assert_eq!(money(&spend).as_deref(), Some("≈$2.50"));
        assert_eq!(money(&Spend::default()), None);
    }

    #[test]
    fn a_plan_session_shows_the_plan_tokens_and_the_api_price_in_grey() {
        use crate::palette::{Depth, Palette};
        use std::time::{Duration, Instant};
        let mut session = Session::new();
        session.apply(&serde_json::json!({"type": "usage", "input_tokens": 12000, "output_tokens": 400, "cache_read_tokens": 9000,
            "plan": "chatgpt", "api_equivalent_usd": 0.0421}), Instant::now(), false);
        let palette = Palette::new(Depth::True);
        let panel = Panel { session: &session, palette: &palette, elapsed: Duration::ZERO, idle_for: Duration::ZERO, thought_seed: 0 };
        let area = Rect::new(0, 0, WIDTH, 40);
        let mut buf = Buffer::empty(area);
        panel.draw(&mut buf, area, &mut Vec::new(), &mut Scroll::default());
        let text: Vec<String> = (0..40).map(|y| (0..WIDTH).map(|x| buf[(x, y)].symbol().to_string()).collect::<String>()).collect();
        let at = text.iter().position(|row| row.contains("ChatGPT plan")).expect("the plan is named");
        assert!(text[at + 1].contains("in 3.0k") && text[at + 1].contains("cached 9.0k"));
        assert!(text[at + 2].contains("≈ $0.042 at API prices"), "{:?}", &text[at..at + 3]);
        assert!(!text.iter().any(|row| row.contains("no price")));
    }

    #[test]
    fn long_text_is_cut_with_an_ellipsis() {
        assert_eq!(fit("src/deep/path/file.rs", 10, true), "…h/file.rs");
        assert_eq!(fit("a long title", 6, false), "a lon…");
        assert_eq!(fit("short", 10, false), "short");
    }
}
