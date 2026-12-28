// Drawing a frame: the backdrop first, then the conversation column, the input
// with its status and footer, the side panel, and on top whatever is open (a
// dialog, the command list, a file's changes). Everything clickable is
// recorded as a hit rectangle; the one under the pointer gets a grey
// background at the end, which is the interface's whole hover effect.

use std::time::Instant;

use ratatui::Frame;
use ratatui::buffer::Buffer;
use ratatui::layout::{Position, Rect};
use ratatui::style::{Modifier, Style};
use ratatui::text::Line;
use unicode_width::UnicodeWidthStr;

use crate::app::{App, Viewer};
use crate::btw::{Panel as Aside, Phase};
use crate::chat::{self, line_width};
use crate::fx;
use crate::glyphs::glyphs;
use crate::helpers;
use crate::logo;
use crate::scanner;
use crate::slash;
use crate::markdown::{self, keep_indent, wrap};
use crate::palette::Palette;
use crate::sidebar::{self, Panel, fit};
use crate::state::{AskKind, Item, Session};
use crate::strings::{self, strings};
use crate::typing::{self, Typewriter};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Hit {
    /// Open or close a conversation item.
    Item(usize),
    /// Take back the remembered line at this conversation item: its word only.
    Undo(usize),
    /// Fold or unfold the side panel's task list.
    Tasks,
    /// Show a file's changes.
    File(usize),
    /// Open the text the context holds after the compaction at this conversation item.
    Context(usize),
    /// A dialog's choice.
    Choice(usize),
    Yes,
    Always,
    No,
    /// An entry of the command list.
    Slash(usize),
    /// Stop the turn.
    Stop,
    /// Back to the newest message.
    Bottom,
    /// The input's menu: copy the selection, paste the clipboard, select the whole message, delete
    /// the selection.
    Copy,
    Paste,
    SelectAll,
    DeleteText,
    /// A row of the helpers' picker.
    Helper(usize),
    /// The footer's count of working helpers.
    Helpers,
    /// A session in the list, by its place among the list's choices.
    Session(usize),
    /// From a conversation that stands alone back to the list.
    Back,
    /// Out of a helper's session, or close the picker.
    Leave,
}

pub type Hits = Vec<(Rect, Hit)>;

/// What is drawn over the conversation hides its words, and a press on the overlay must not take a
/// remembered line back through it.
fn cover(hits: &mut Hits, area: Rect) {
    hits.retain(|(rect, hit)| !(matches!(hit, Hit::Undo(_)) && rect.intersects(area)));
}

/// Text at (`x`, `y`), at most `width` cells.
pub fn put(buf: &mut Buffer, x: u16, y: u16, text: &str, width: usize, style: Style) {
    if width > 0 && y < buf.area.bottom() && x < buf.area.right() {
        let room = usize::from(buf.area.right() - x).min(width);
        buf.set_stringn(x, y, text, room, style);
    }
}

/// A styled line at (`x`, `y`), at most `width` cells; off the screen it is skipped, as a
/// write past the buffer would bring the whole interface down.
pub fn put_line(buf: &mut Buffer, x: u16, y: u16, line: &Line, width: u16) {
    if width > 0 && y < buf.area.bottom() && x < buf.area.right() {
        buf.set_line(x, y, line, (buf.area.right() - x).min(width));
    }
}

pub fn fill(buf: &mut Buffer, area: Rect, style: Style) {
    let area = area.intersection(buf.area);
    for y in area.top()..area.bottom() {
        for x in area.left()..area.right() {
            if let Some(cell) = buf.cell_mut((x, y)) {
                cell.reset();
                cell.set_style(style);
            }
        }
    }
}

/// A box outline in `style` with rounded corners (square ones on the console).
/// Shell mode's marks on the input: its name on the top edge and the "!" before the command.
fn shell_frame(buf: &mut Buffer, area: Rect, inner: Rect, p: Palette) {
    let style = Style::default().fg(p.shell).bg(p.black);
    let label = format!(" {} ", strings().shell_mode);
    let room = usize::from(area.width.saturating_sub(4));
    if label.width() <= room {
        put(buf, area.x + 2, area.y, &label, room, style);
    }
    put(buf, inner.x, inner.y, "!", 1, style.add_modifier(Modifier::BOLD));
}

fn frame_box(buf: &mut Buffer, area: Rect, style: Style) {
    if area.width < 2 || area.height < 2 {
        return;
    }
    let g = glyphs();
    let inner = usize::from(area.width - 2);
    put(buf, area.x, area.y, &format!("{}{}{}", g.corners[0], g.rule.repeat(inner), g.corners[1]), usize::from(area.width), style);
    put(buf, area.x, area.bottom() - 1, &format!("{}{}{}", g.corners[2], g.rule.repeat(inner), g.corners[3]), usize::from(area.width), style);
    for y in area.y + 1..area.bottom() - 1 {
        put(buf, area.x, y, g.line_v, 1, style);
        put(buf, area.right() - 1, y, g.line_v, 1, style);
    }
}

pub struct Areas {
    pub main: Rect,
    /// The conversation, or on the first screen the logo and the lines under it.
    pub chat: Rect,
    pub status: Rect,
    /// The attached pictures, over the input (empty when there are none).
    pub strip: Rect,
    pub input: Rect,
    pub footer: Rect,
    pub sidebar: Option<Rect>,
    /// The first screen: no conversation yet, the input in the middle under the logo.
    pub home: bool,
}

/// Rows of the first screen above the input: the logo, a gap, the tagline, the folder, a gap.
fn home_rows(screen: Rect) -> u16 {
    logo::Size::for_room(screen.width, screen.height).rows() + 4
}

/// Where everything goes. `home`: nothing was said yet, so there is no side panel and the
/// input sits in the middle under the logo, as OpenCode's first screen has it. `boxed` is
/// what the input (or the picker in its place) wants, its frame included.
/// `panel`: whether the side panel may have a place (beside the list of sessions it has none).
pub fn areas(screen: Rect, boxed: u16, home: bool, strip: u16, panel: bool) -> Areas {
    let sidebar = (panel && !home && screen.width >= 110 && screen.height >= 16)
        .then(|| Rect::new(screen.right() - sidebar::WIDTH, screen.y, sidebar::WIDTH, screen.height));
    let main_width = screen.width - sidebar.map_or(0, |s| s.width);
    let main = Rect::new(screen.x, screen.y, main_width, screen.height);
    let most = if home { 76 } else { 100 };
    let width = main.width.saturating_sub(4).min(most).max(10.min(main.width));
    let x = main.x + (main.width - width) / 2;
    let input_height = boxed.min(main.height.saturating_sub(4).max(3));
    if home {
        let block = home_rows(screen) + strip + input_height + 1;
        let top = main.y + main.height.saturating_sub(block) / 2;
        let chat = Rect::new(main.x, top, main.width, home_rows(screen));
        let strip = Rect::new(x, chat.bottom(), width, strip);
        let input = Rect::new(x, strip.bottom(), width, input_height);
        let footer = Rect::new(x, input.bottom(), width, 1);
        let status = Rect::new(x, input.y.saturating_sub(1), width, 1);
        return Areas { main, chat, status, strip, input, footer, sidebar, home };
    }
    let footer = Rect::new(x, main.bottom().saturating_sub(1), width, 1);
    let input = Rect::new(x, footer.y.saturating_sub(input_height), width, input_height);
    let status = Rect::new(x, input.y.saturating_sub(1), width, 1);
    let strip = Rect::new(x, status.y.saturating_sub(strip), width, strip);
    let chat = Rect::new(x, main.y + 1, width, strip.y.saturating_sub(main.y + 2));
    Areas { main, chat, status, strip, input, footer, sidebar, home }
}

/// The `/btw` panel takes the place of the input and the footer: the whole width of the main
/// column, at its bottom. The status line and the conversation end above it.
fn with_aside(mut areas: Areas, height: u16) -> Areas {
    let main = areas.main;
    areas.input = Rect::new(main.x, main.bottom() - height, main.width, height);
    areas.status.y = areas.input.y.saturating_sub(1);
    areas.strip.height = 0;
    areas.footer.height = 0;
    areas.chat.height = if areas.home {
        areas.chat.height.min(areas.status.y.saturating_sub(areas.chat.y))
    } else {
        areas.status.y.saturating_sub(areas.chat.y + 1)
    };
    areas
}

/// Cells left of the `/btw` panel's question; its answer and keys stand two cells further in.
const ASIDE_INDENT: u16 = 2;

/// The `/btw` panel's text, wrapped: the question (three rows at most) and the answer.
struct AsideText {
    question: Vec<Line<'static>>,
    answer: Vec<Line<'static>>,
}

impl AsideText {
    fn new(aside: &Aside, width: u16, p: &Palette, spinner: &str) -> AsideText {
        let text = usize::from(width.saturating_sub(ASIDE_INDENT * 3).max(10));
        let spans = [("/btw ".to_string(), Style::default().fg(p.white)), (aside.question.clone(), Style::default().fg(p.gray))];
        let mut question = wrap(&spans, text, &[], &[]);
        if question.len() > 3 {
            question.truncate(3);
            question[2] = Line::styled(glyphs().ellipsis, Style::default().fg(p.gray));
        }
        let answer_width = text.saturating_sub(usize::from(ASIDE_INDENT)).max(10);
        let mut answer = match aside.answer.is_empty() {
            true => Vec::new(),
            false => markdown::render(&aside.answer, answer_width as u16, p, Style::default().fg(p.white)),
        };
        let said = |words: &str, color| wrap(&[(words.to_string(), Style::default().fg(color))], answer_width, &[], &[]);
        match &aside.phase {
            Phase::Answering if answer.is_empty() => answer = said(&format!("{spinner} {}", strings().thinking), p.gray),
            Phase::Failed(why) => answer.extend(said(why, p.red)),
            Phase::Stopped => answer.extend(said(strings().stopped, p.gray)),
            Phase::Answering | Phase::Done => {}
        }
        AsideText { question, answer }
    }

    /// The panel's rows: the rule, the question, the answer between two gaps and the keys, at most
    /// about three fifths of the screen.
    fn height(&self, screen: u16, main: u16) -> u16 {
        let fixed = self.question.len() as u16 + 4;
        let most = (screen * 3 / 5).max(fixed + 1);
        let answer = self.answer.len().clamp(1, usize::from(most - fixed)) as u16;
        (fixed + answer).min(main)
    }
}

/// The streaming code block spans the main area on wide terminals and shrinks
/// with a narrow one: centered, two cells in from the edges when they fit.
fn block_span(main: Rect) -> (u16, u16) {
    let width = main.width.saturating_sub(4).max(10.min(main.width));
    (main.x + (main.width - width) / 2, width)
}

/// Text whose letters light up as a band passes over them: the status line while the agent works.
fn put_band(buf: &mut Buffer, x: u16, y: u16, text: &str, width: u16, palette: &Palette, t: f32) {
    for (at, ch) in text.chars().enumerate() {
        let at = at as u16;
        if at >= width {
            break;
        }
        let glow = fx::shimmer(at, width, t);
        let color = if glow > 0.55 {
            palette.white
        } else if glow > 0.2 {
            palette.grey(190)
        } else {
            palette.gray
        };
        let mut raw = [0u8; 4];
        put(buf, x + at, y, ch.encode_utf8(&mut raw), 1, Style::default().fg(color));
    }
}

/// Cells from the footer's right edge to the scanner's first one.
const SCANNER_INSET: u16 = scanner::WIDTH + 5;

/// Puts the latest heading of a thought still being written in place of "Thinking…".
fn retype(writer: &mut Typewriter, session: &Session, palette: &Palette, target: Option<usize>, line: &mut Line, now: Instant) {
    let Some(index) = target else { return };
    let Some(Item::Thought { text, seconds: None, .. }) = session.items.get(index) else { return };
    let title = text.lines().rev().find_map(typing::heading);
    let (shown, bright) = writer.show(index, title.unwrap_or(strings().thinking), title.is_some(), now);
    let Some(label) = line.spans.get_mut(1) else { return };
    label.content = shown.to_string().into();
    if bright {
        label.style = Style::default().fg(palette.white).add_modifier(Modifier::BOLD);
    }
}

/// The clock of a compaction still running, put in the last span of its title while drawing.
fn tick(session: &Session, target: Option<usize>, line: &mut Line, now: Instant) {
    let Some(Item::Compaction(block)) = target.and_then(|index| session.items.get(index)) else { return };
    let Some(since) = block.since.filter(|_| block.running()) else { return };
    if let Some(clock) = line.spans.last_mut() {
        clock.content = format!("  {}", chat::duration(now.saturating_duration_since(since).as_secs_f64())).into();
    }
}

impl App {
    pub fn draw(&mut self, frame: &mut Frame) {
        if self.screen.is_some() {
            return self.draw_list_screen(frame);
        }
        let screen = frame.area();
        if let Some(position) = self.draw_area(frame.buffer_mut(), screen, Instant::now()) {
            frame.set_cursor_position(position);
        }
    }

    /// The whole interface in `screen`, or, `beside` the list of sessions, a conversation without
    /// the backdrop and the side panel. Returns where the cursor goes.
    pub(crate) fn draw_area(&mut self, buf: &mut Buffer, screen: Rect, now: Instant) -> Option<Position> {
        let beside = self.beside.is_some();
        self.hits.clear();
        self.block_hits.clear();
        self.dialog_area = None;
        // A menu over a field that is not there (a dialog came, the session closed) has nothing to act on.
        if !self.context_ready() {
            self.context = None;
        }
        let palette = self.palette;
        let home = self.session.items.is_empty() && !beside;
        let strip = if self.helpers.is_some() { 0 } else { self.strip_height() };
        // In shell mode the "!" takes the first two cells of the field.
        let inner = areas(screen, 3, home, strip, !beside).input.width.saturating_sub(if self.input.shell { 6 } else { 4 });
        self.input.width = inner;
        let (input_rows, _) = self.input.rows(inner, false);
        let boxed = match &self.helpers {
            Some(picker) => helpers::height(picker.listed(&self.session).len()),
            None => (input_rows.len() as u16).clamp(1, 8) + 2,
        };
        let mut areas = areas(screen, boxed, home, strip, !beside);
        // A dialog of the running turn comes before the `/btw` panel, which is back once it is answered.
        let aside = self
            .btw
            .panel()
            .filter(|_| self.session.asks.is_empty())
            .map(|panel| AsideText::new(panel, areas.main.width, &palette, fx::spinner(now, self.start)));
        if let Some(text) = &aside {
            let height = text.height(screen.height, areas.main.height);
            areas = with_aside(areas, height);
        }
        self.btw_area = None;
        let t = now.saturating_duration_since(self.start).as_secs_f32();
        // A turn just ended: a fountain of sparks from the status line.
        if self.was_busy && !self.session.busy {
            let seed = now.saturating_duration_since(self.start).as_millis() as u64;
            self.sparks.push(fx::Sparks::burst(now, areas.status.x, areas.status.y, areas.status.width, seed));
        }
        self.was_busy = self.session.busy;
        self.sparks.retain(|sparks| sparks.alive(now));
        if !beside {
            self.winter.draw_backdrop(buf, screen, now, &palette, &mut self.field, t, self.focused);
        }
        if home {
            self.winter.unshade();
            self.chat_area = None;
            self.welcome(buf, areas.chat, t);
        } else {
            self.conversation(buf, areas.chat, areas.main, now);
        }
        if let Some(child) = self.helpers.as_ref().and_then(|h| h.child.as_ref()) {
            let header = Rect::new(areas.chat.x, areas.main.y, areas.chat.width, 1.min(areas.main.height));
            helpers::draw_header(buf, header, child, &self.session, &palette, &mut self.hits);
        }
        self.ring.advance(now);
        self.status_line(buf, areas.status, areas.sidebar.is_none(), now);
        self.attachment_strip(buf, areas.strip);
        let cursor = match &self.helpers {
            _ if aside.is_some() => {
                self.input_area = None;
                None
            }
            Some(picker) => {
                self.input_area = None;
                helpers::draw_panel(buf, areas.input, picker, &self.session, &palette, &mut self.hits);
                None
            }
            None => {
                self.input_area = Some(areas.input);
                self.input_box(buf, areas.input, now)
            }
        };
        match &aside {
            Some(text) => self.aside_panel(buf, areas.input, text),
            None => self.footer(buf, areas.footer, now),
        }
        if let Some(area) = areas.sidebar {
            let panel = Panel {
                session: &self.session,
                palette: &palette,
                elapsed: now.saturating_duration_since(self.start),
                ring: &self.ring,
                idle_for: now.saturating_duration_since(self.last_key),
            };
            panel.draw(buf, area, &mut self.hits, &mut self.sidebar_scroll);
        } else {
            self.sidebar_scroll = sidebar::Scroll::default();
        }
        let mut cursor = cursor;
        if self.session.asks.front().is_some() {
            // The dialog is modal: nothing behind it takes the pointer, neither the grey nor a click.
            self.hits.clear();
            self.block_hits.clear();
            self.input_area = None;
            cursor = self.dialog(buf, areas.main);
        } else if self.viewer.is_some() {
            self.viewer_overlay(buf, areas.main);
            cursor = None;
        } else if aside.is_none() {
            self.slash_list(buf, areas.input, areas.main, areas.home);
        }
        self.toasts(buf, areas.main, now);
        self.context_menu(buf, screen);
        self.hover(buf);
        for sparks in &self.sparks {
            sparks.draw(buf, now, &palette);
        }
        if !beside {
            self.winter.show_through_at_cursor(buf, palette.black, cursor, palette.white);
        }
        cursor
    }

    /// The grey under whatever the pointer is over.
    pub(crate) fn hover(&self, buf: &mut Buffer) {
        let Some((x, y)) = self.mouse else { return };
        // A selection is what the pointer made; the grey would hide it.
        if self.selection.is_some() && self.chat_area.is_some_and(|a| a.contains(Position { x, y })) {
            return;
        }
        let Some((rect, _)) = self.hits.iter().rev().find(|(rect, _)| rect.contains(Position { x, y })) else { return };
        let rect = rect.intersection(buf.area);
        for cy in rect.top()..rect.bottom() {
            for cx in rect.left()..rect.right() {
                if let Some(cell) = buf.cell_mut((cx, cy)) {
                    cell.set_bg(self.palette.hover);
                    // Whatever is under the pointer reads white on the grey.
                    let p = &self.palette;
                    if [p.black, p.gray, p.faint].contains(&cell.fg) {
                        cell.set_fg(self.palette.white);
                    }
                }
            }
        }
    }

    pub fn hit_at(&self, x: u16, y: u16) -> Option<Hit> {
        self.hits.iter().rev().find(|(rect, _)| rect.contains(Position { x, y })).map(|(_, hit)| *hit)
    }

    /// The input's menu at the point it was opened: white on black, the grey of the pointer over what
    /// can be clicked, and an item the message offers nothing for is faint and takes no click.
    fn context_menu(&mut self, buf: &mut Buffer, screen: Rect) {
        let Some(at) = self.context else { return };
        let p = self.palette;
        let s = strings();
        let items = [
            (Hit::Copy, s.context_copy, self.input.has_selection()),
            (Hit::Paste, s.context_paste, true),
            (Hit::SelectAll, s.context_select_all, !self.input.is_empty()),
            (Hit::DeleteText, s.context_delete, self.input.has_selection()),
        ];
        // The dialog edits its own answer, not the message behind it: it offers only the paste.
        let items = if self.text_dialog() { &items[1..2] } else { &items[..] };
        let widest = items.iter().map(|(_, label, _)| label.width()).max().unwrap_or(0) as u16;
        let width = widest + 4;
        let height = items.len() as u16 + 2;
        if width + 2 > screen.width || height + 2 > screen.height {
            return;
        }
        let x = at.0.min(screen.right().saturating_sub(width + 1));
        let y = at.1.min(screen.bottom().saturating_sub(height + 1));
        let area = Rect::new(x, y, width, height);
        fill(buf, area, Style::default().bg(p.black));
        frame_box(buf, area, Style::default().fg(p.gray).bg(p.black));
        for (n, (hit, label, enabled)) in items.iter().enumerate() {
            let row = Rect::new(area.x + 1, area.y + 1 + n as u16, area.width - 2, 1);
            let fg = if *enabled { p.white } else { p.faint };
            put(buf, row.x + 1, row.y, label, usize::from(row.width - 2), Style::default().fg(fg).bg(p.black));
            if *enabled {
                self.hits.push((row, *hit));
            }
        }
    }

    /// The first screen above the input: the Kvist logo, what Kvist is, and the folder.
    fn welcome(&self, buf: &mut Buffer, area: Rect, t: f32) {
        let p = &self.palette;
        let s = strings();
        let size = logo::Size::for_room(area.width, buf.area.height);
        let top = area.y;
        let width = logo::width(size);
        let x = area.x + area.width.saturating_sub(width) / 2;
        let landscape = self.winter.shows_landscape();
        if !landscape {
            fill(buf, Rect::new(x, top, width.min(area.width), size.rows()), Style::default().bg(p.black));
        }
        logo::draw(buf, x, top, size, t, p, landscape);
        let lines: [(String, Style); 2] = [
            (s.welcome.to_string(), Style::default().fg(p.gray)),
            (
                self.session.location.clone(),
                Style::default().fg(p.faint),
            ),
        ];
        for (i, (text, style)) in lines.iter().enumerate() {
            let text = fit(text, usize::from(area.width), false);
            let w = text.width() as u16;
            let x = area.x + area.width.saturating_sub(w) / 2;
            let y = top + size.rows() + 1 + i as u16;
            put(buf, x, y, &text, usize::from(area.width), *style);
        }
    }

    fn conversation(&mut self, buf: &mut Buffer, area: Rect, main: Rect, now: Instant) {
        let session = helpers::shown(&self.session, &self.helpers);
        let (block_x, block_width) = block_span(main);
        let key = (session.revision, area.width, block_width, session.stream_frame(now));
        if self.layout_key != key {
            self.rows = chat::layout_with(session, area.width, block_width, &self.palette, now);
            self.layout_key = key;
        }
        let total = self.rows.len();
        if total == 0 && self.helpers.is_some() {
            let waiting = format!("{}{}", strings().reading_helper, glyphs().ellipsis);
            put(buf, area.x, area.y, &waiting, usize::from(area.width), Style::default().fg(self.palette.gray));
        }
        let height = usize::from(area.height);
        self.scroll = self.scroll.min(total.saturating_sub(height));
        let end = total - self.scroll;
        // Short conversations start at the top, like a chat.
        let start = end.saturating_sub(height);
        self.chat_area = Some(area);
        self.view_start = start;
        let spin = fx::spinner(now, self.start);
        self.winter.shade(buf, area, now);
        for (n, row) in self.rows[start..end].iter().enumerate() {
            let y = area.y + n as u16;
            let (x, limit) = match row.block {
                Some(_) => (block_x, block_width),
                None => (area.x + row.x, area.width.saturating_sub(row.x)),
            };
            let mut line = row.line.clone();
            if row.spin
                && let Some(first) = line.spans.first_mut()
            {
                first.content = format!("{spin} ").into();
                retype(&mut self.typewriter, helpers::shown(&self.session, &self.helpers), &self.palette, row.target, &mut line, now);
                tick(helpers::shown(&self.session, &self.helpers), row.target, &mut line, now);
            }
            // The final stage outlives reasoning_commit, even while the answer streams.
            if let Some(Item::Thought { stages, open: false, .. }) = row.target.and_then(|i| session.items.get(i))
                && let Some((shown, shade)) = stages.frame(now)
                && let Some(label) = line.spans.get_mut(1)
            {
                let color = match shade {
                    typing::Shade::Bright => self.palette.white,
                    typing::Shade::Gray => self.palette.gray,
                    typing::Shade::Faint => self.palette.faint,
                };
                label.content = shown.into();
                label.style = Style::default().fg(color).add_modifier(Modifier::BOLD);
            }
            // The backdrop is the ground of plain words: no plate of their own.
            if let Some((w, color)) = row.fill {
                fill(buf, Rect::new(x, y, w.min(limit), 1), Style::default().bg(color));
            }
            put_line(buf, x, y, &line, limit);
            if let Some(target) = row.target {
                if matches!(session.items.get(target), Some(Item::Remembered { .. })) {
                    let word = line.spans.last().map_or(0, |span| span.width()) as u16;
                    let start = x + (line_width(&line) as u16).saturating_sub(word);
                    self.hits.push((Rect::new(start, y, word, 1).intersection(area), Hit::Undo(target)));
                } else {
                    let hit = if row.context { Hit::Context(target) } else { Hit::Item(target) };
                    self.hits.push((Rect::new(area.x, y, area.width, 1), hit));
                }
            }
            if let Some(index) = row.block
                && self.helpers.as_ref().and_then(|h| h.child.as_ref()).is_none()
            {
                self.block_hits.push((Rect::new(block_x, y, block_width, 1), index));
            }
        }
        self.paint_selection(buf, area, start, end);
        if self.scroll > 0 {
            let label = format!(" ↓ {} ", self.scroll);
            let width = (label.width() as u16).min(area.width);
            let x = area.right() - width;
            put(buf, x, area.bottom().saturating_sub(1), &label, usize::from(width), Style::default().fg(self.palette.black).bg(self.palette.white));
            self.hits.push((Rect::new(x, area.bottom().saturating_sub(1), width, 1), Hit::Bottom));
        }
    }

    /// Claude Code's selection: the text keeps its colour on a blue ground, running from where the drag
    /// began to the right edge, whole rows between, and from the left edge to where it ends.
    fn paint_selection(&self, buf: &mut Buffer, area: Rect, start: usize, end: usize) {
        let Some(selection) = self.selection else { return };
        let ((top_row, top_col), (bottom_row, bottom_col)) = selection.ordered();
        for row in top_row.max(start)..=bottom_row.min(end.saturating_sub(1)) {
            if row < start || row >= end {
                continue;
            }
            let from = if row == top_row { top_col } else { 0 };
            let to = if row == bottom_row { bottom_col } else { area.width.saturating_sub(1) };
            let y = area.y + (row - start) as u16;
            let text_end = self.rows.get(row).map_or(0, |r| r.x + line_width(&r.line) as u16);
            for x in from..=to.min(area.width.saturating_sub(1)) {
                if let Some(cell) = buf.cell_mut((area.x + x, y)) {
                    // Past the row's text the stars are the backdrop, not something selected.
                    if x >= text_end {
                        cell.set_symbol(" ");
                    }
                    cell.set_bg(self.palette.selection);
                }
            }
        }
    }

    /// `alone`: there is no side panel, so the task's ring and the count of tasks are here.
    fn status_line(&mut self, buf: &mut Buffer, area: Rect, alone: bool, now: Instant) {
        let p = self.palette;
        let s = strings();
        // Over a helper's session the line is about that helper, and Esc leads back instead of stopping.
        if let Some(child) = self.helpers.as_ref().and_then(|h| h.child.as_ref()) {
            if let Some((working, text)) = helpers::status_text(child, &self.session, now) {
                let mark = if working { fx::spinner(now, self.start) } else { glyphs().bullet };
                put(buf, area.x, area.y, &format!("{mark} {text}"), usize::from(area.width), Style::default().fg(p.white));
            }
            return;
        }
        // A closed session says so in the input's place.
        if self.session.closed.is_some() {
            return;
        }
        if !self.can_stop() {
            return;
        }
        let tasks = &self.session.tasks;
        let ringed = alone && !self.session.talking && self.session.busy && tasks.now_doing().is_some();
        // A compaction between turns shows its own life in the conversation: here only how to stop it.
        let mut text = if self.session.talking || !self.session.busy {
            String::new()
        } else {
            let since = self.session.busy_since.map_or(0.0, |at| now.saturating_duration_since(at).as_secs_f64());
            let time = chat::duration(since);
            let doing = tasks.now_doing().unwrap_or(s.working).trim_end_matches(['.', '…']);
            // A long task gives way to the clock and the way to stop.
            let room = usize::from(area.width).saturating_sub(time.width() + s.stop_hint.width() + 16);
            let mark = if ringed { " " } else { fx::spinner(now, self.start) };
            format!("{mark} {}{}  {time}", fit(doing, room.max(s.working.width()), false), glyphs().ellipsis)
        };
        if alone && tasks.live && !text.is_empty() {
            text.push_str(&format!("  ·  {}/{}", tasks.done(), tasks.items.len()));
        }
        let nearby = strings::nearby(self.session.neighbors.0, self.session.neighbors.1);
        if !text.is_empty() && !nearby.is_empty() {
            text.push_str(&format!("  ·  {nearby}"));
        }
        if !self.queued.is_empty() {
            if !text.is_empty() {
                text.push_str("  ·  ");
            }
            text.push_str(&format!("{} {}", self.queued.len(), s.queued_count));
        }
        // Beside the list Esc leads back to it, and stopping has its own key.
        let hint = if self.beside.is_some() { s.list_stop_hint } else { s.stop_hint };
        let hint_width = hint.width() as u16 + 2;
        // Under an open `/btw` panel Esc closes the panel, so the way to stop is not offered.
        let show_hint = self.btw.panel().is_none() && !self.session.talking && hint_width < area.width && text.width() + usize::from(hint_width) <= usize::from(area.width);
        let text_width = area.width.saturating_sub(if show_hint { hint_width } else { 0 });
        if !text.is_empty() {
            put_band(buf, area.x, area.y, &text, text_width, &p, now.saturating_duration_since(self.start).as_secs_f32());
        }
        if ringed && text_width >= 1 {
            self.ring.draw(buf, area.x, area.y, &p);
        }
        if show_hint {
            let x = area.right() - hint_width;
            put(buf, x, area.y, &format!(" {hint} "), usize::from(hint_width), Style::default().fg(p.gray));
            self.hits.push((Rect::new(x, area.y, hint_width, 1), Hit::Stop));
        }
    }

    /// The `/btw` panel: a rule, the question, the answer and the keys. Not a part of the conversation.
    fn aside_panel(&mut self, buf: &mut Buffer, area: Rect, text: &AsideText) {
        let p = self.palette;
        cover(&mut self.hits, area);
        fill(buf, area, Style::default().bg(p.black));
        self.btw_area = Some(area);
        put(buf, area.x, area.y, &glyphs().rule.repeat(usize::from(area.width)), usize::from(area.width), Style::default().fg(p.gray));
        let width = area.width.saturating_sub(ASIDE_INDENT * 2);
        let mut y = area.y + 1;
        for line in &text.question {
            put_line(buf, area.x + ASIDE_INDENT, y, line, width);
            y += 1;
        }
        let x = area.x + ASIDE_INDENT * 2;
        let width = area.width.saturating_sub(ASIDE_INDENT * 3);
        y += 1;
        let keys_at = area.bottom().saturating_sub(1);
        let rows = usize::from(keys_at.saturating_sub(y + 1));
        let most = text.answer.len().saturating_sub(rows);
        let first = self.btw.panel_mut().map_or(0, |panel| {
            panel.scroll = panel.scroll.min(most);
            panel.scroll
        });
        for line in text.answer.iter().skip(first).take(rows) {
            put_line(buf, x, y, line, width);
            y += 1;
        }
        let s = strings();
        let keys = if most > 0 { format!("{} · {}", s.btw_scroll, s.btw_keys) } else { s.btw_keys.to_string() };
        put(buf, x, keys_at, &keys, usize::from(width), Style::default().fg(p.faint));
    }

    /// The input box; returns where the cursor goes.
    fn input_box(&self, buf: &mut Buffer, area: Rect, now: Instant) -> Option<Position> {
        let p = self.palette;
        let t = now.saturating_duration_since(self.start).as_secs_f32();
        fill(buf, area, Style::default().bg(p.black));
        // While the core starts the message can be written already; only a failed start takes the field away.
        if !self.session.ready
            && let Some(error) = &self.core_error
        {
            self.failed_box(buf, area, error);
            return None;
        }
        if let Some(notice) = &self.session.closed {
            self.closed_box(buf, area, notice);
            return None;
        }
        let border = if self.input.shell { p.shell } else if self.session.busy { p.grey(fx::breath(t)) } else { p.gray };
        frame_box(buf, area, Style::default().fg(border).bg(p.black));
        let mut inner = Rect::new(area.x + 2, area.y + 1, area.width.saturating_sub(4), area.height.saturating_sub(2));
        if self.input.shell {
            shell_frame(buf, area, inner, p);
            inner = Rect::new(inner.x + 2, inner.y, inner.width.saturating_sub(2), inner.height);
        }
        if self.input.is_empty() {
            let s = strings();
            let compacting = !self.session.busy && self.session.compacting();
            let hint = match self.queued.first() {
                None if self.input.shell => s.shell_placeholder.to_string(),
                Some(next) => {
                    let when = match next.state {
                        _ if compacting => s.queued_for_compaction,
                        crate::app::WaitState::Held => s.queued,
                        _ => s.steering,
                    };
                    format!("{when}: {}  ·  {}", next.text.replace('\n', " "), s.recall_hint)
                }
                None if self.session.busy && self.session.steers => s.placeholder_steer.to_string(),
                None if self.session.busy => s.placeholder_busy.to_string(),
                None if compacting => s.placeholder_compacting.to_string(),
                None => s.placeholder.to_string(),
            };
            let hint_color = if self.winter.shows_landscape() { p.gray } else { p.faint };
            put(buf, inner.x, inner.y, &fit(&hint, usize::from(inner.width), false), usize::from(inner.width), Style::default().fg(hint_color));
            return Some(Position::new(inner.x, inner.y));
        }
        let (rows, (cursor_row, cursor_col)) = self.input.rows(inner.width, false);
        let visible = usize::from(inner.height);
        let first = (cursor_row + 1).saturating_sub(visible);
        for (n, row) in rows.iter().skip(first).take(visible).enumerate() {
            put(buf, inner.x, inner.y + n as u16, row, usize::from(inner.width), Style::default().fg(p.white));
        }
        // Selected text keeps its colour on the selection's ground, as in the conversation.
        for (row, from, to) in self.input.marked(inner.width) {
            if row < first || row >= first + visible {
                continue;
            }
            let y = inner.y + (row - first) as u16;
            for x in from..to.min(inner.width) {
                if let Some(cell) = buf.cell_mut((inner.x + x, y)) {
                    cell.set_bg(p.selection);
                }
            }
        }
        Some(Position::new(inner.x + cursor_col, inner.y + (cursor_row - first) as u16))
    }

    /// In the input's place once the session is closed: no field to type into, only the way on.
    fn closed_box(&self, buf: &mut Buffer, area: Rect, notice: &str) {
        let p = self.palette;
        frame_box(buf, area, Style::default().fg(p.faint).bg(p.black));
        let inner = usize::from(area.width.saturating_sub(4));
        let text = if notice.is_empty() { strings().session_closed } else { notice };
        put(buf, area.x + 2, area.y + 1, &fit(text, inner, false), inner, Style::default().fg(p.gray).bg(p.black));
    }

    /// In the input's place when the core could not start: why.
    fn failed_box(&self, buf: &mut Buffer, area: Rect, error: &str) {
        let p = self.palette;
        frame_box(buf, area, Style::default().fg(p.faint).bg(p.black));
        let inner = usize::from(area.width.saturating_sub(4));
        let text = format!("{}: {error}", strings().start_failed);
        put(buf, area.x + 2, area.y + 1, &fit(&text, inner, false), inner, Style::default().fg(p.red));
    }

    /// OpenCode's live count at the start of the footer, "↓ 2 helpers"; returns the cells it took.
    fn working_helpers(&mut self, buf: &mut Buffer, area: Rect) -> u16 {
        let p = self.palette;
        let working = self.session.agents().filter(|agent| agent.state.active()).count();
        if working == 0 {
            return 0;
        }
        let count = format!(" {}", strings::helper_count(working));
        let width = count.width() as u16 + 1;
        if width + 4 > area.width {
            return 0;
        }
        put(buf, area.x + 1, area.y, "↓", 1, Style::default().fg(p.white));
        put(buf, area.x + 2, area.y, &count, usize::from(width - 1), Style::default().fg(p.gray));
        self.hits.push((Rect::new(area.x + 1, area.y, width, 1), Hit::Helpers));
        put(buf, area.x + 1 + width, area.y, " · ", 3, Style::default().fg(p.faint));
        width + 3
    }

    fn footer(&mut self, buf: &mut Buffer, area: Rect, now: Instant) {
        let taken_by_helpers = self.working_helpers(buf, area);
        let p = self.palette;
        let s = strings();
        let left = if self.session.ready || self.core_error.is_some() {
            [self.session.role.as_str(), self.session.model.as_str(), self.session.effort.as_str()]
                .iter()
                .filter(|x| !x.is_empty() && **x != "false")
                .copied()
                .collect::<Vec<_>>()
                .join(" · ")
        } else {
            let waiting = if self.send_when_ready { s.starting_queued } else { s.starting };
            format!("{} {waiting}{}", fx::spinner(now, self.start), glyphs().ellipsis)
        };
        // Enter, new lines and quitting need no words; only a selection says how to copy it, as Claude Code does.
        let right = if self.selection.is_some() { s.copy_hint.to_string() } else { String::new() };
        // The scanner stands a little in from the right edge; the copy hint takes its place.
        let scanning = self.session.busy && right.is_empty() && area.width > SCANNER_INSET * 2;
        let right_width = right.width() as u16;
        let taken = if scanning { SCANNER_INSET + 1 } else { right_width };
        let width = area.width.saturating_sub(taken + taken_by_helpers + 2);
        let row = Rect::new(area.x + 1 + taken_by_helpers, area.y, width, 1);
        let role = self.session.role.as_str();
        let prefix = if role.is_empty() || role == "false" { String::new() } else { format!("{role} · ") };
        let used = crate::model_icon::label(buf, row, &self.session, &left, &prefix, Style::default().fg(p.gray));
        if right_width + 2 + taken_by_helpers + used as u16 <= area.width {
            put(buf, area.right() - right_width - 1, area.y, &right, usize::from(right_width), Style::default().fg(p.faint));
        }
        if !scanning {
            return;
        }
        let g = glyphs();
        let from = area.right() - SCANNER_INSET;
        for (x, (lit, level)) in (from..).zip(scanner::cells(now.saturating_duration_since(self.start))) {
            let symbol = if lit { g.scan_on } else { g.scan_off };
            put(buf, x, area.y, symbol, 1, Style::default().fg(p.grey(level)));
        }
    }

    /// The commands that start with what is typed, above the input.
    fn slash_list(&mut self, buf: &mut Buffer, input: Rect, main: Rect, home: bool) {
        let matches = self.menu();
        if matches.is_empty() {
            return;
        }
        let p = self.palette;
        let chosen = self.chosen();
        let (below, shown) = list_place(matches.len(), input, main, home);
        if shown == 0 {
            return;
        }
        let start = slash::window_start(matches.len(), chosen, shown);
        let height = shown as u16 + 2;
        let y = if below { input.bottom() } else { input.y.saturating_sub(height) };
        let area = Rect::new(input.x, y, input.width, height);
        let russian = strings().russian;
        cover(&mut self.hits, area);
        fill(buf, area, Style::default().bg(p.black));
        frame_box(buf, area, Style::default().fg(p.gray).bg(p.black));
        let name_width = slash::name_width().min(24) + 1;
        for (n, command) in matches.iter().enumerate().skip(start).take(shown) {
            let y = area.y + 1 + (n - start) as u16;
            let selected = n == chosen;
            let row = Rect::new(area.x + 1, y, area.width - 2, 1);
            if selected {
                fill(buf, row, Style::default().bg(p.white));
            }
            let (fg, dim) = if selected { (p.black, p.black) } else { (p.white, p.gray) };
            let bg = if selected { p.white } else { p.black };
            put(buf, row.x + 1, y, &command.name, if command.name.starts_with('@') { usize::from(row.width - 1) } else { name_width }, Style::default().fg(fg).bg(bg).add_modifier(Modifier::BOLD));
            let detail = fit(command.hint(russian), usize::from(row.width).saturating_sub(name_width + 4), false);
            put(buf, row.x + 3 + name_width as u16, y, &detail, usize::from(row.width), Style::default().fg(dim).bg(bg));
            self.hits.push((row, Hit::Slash(n)));
        }
    }

    /// The front question: a box in the middle of the conversation. Returns the cursor of a text answer.
    fn dialog(&mut self, buf: &mut Buffer, main: Rect) -> Option<Position> {
        let p = self.palette;
        let s = strings();
        let ask = self.session.asks.front()?.clone();
        if main.height < 9 {
            // Too short for any box: a text answer alone needs its 3-row field inside the frame.
            return None;
        }
        let width = main.width.saturating_sub(6).min(76).max(20.min(main.width));
        let inner = usize::from(width.saturating_sub(4));
        let bold = Style::default().fg(p.white).add_modifier(Modifier::BOLD);
        let title = wrap(&[(ask.title.clone(), bold)], inner, &[], &[]);
        let body_style = Style::default().fg(p.gray);
        let body: Vec<Line> = ask
            .body
            .lines()
            .flat_map(|line| {
                let style = if looks_like_patch(&ask.body) { chat::patch_style(line, &p) } else { body_style };
                wrap(&[(keep_indent(line), style)], inner, &[], &[])
            })
            .collect();
        let mut help = if ask.help.is_empty() { Vec::new() } else { wrap(&[(ask.help.clone(), Style::default().fg(p.faint))], inner, &[], &[]) };
        // Frame, the gap under the title and the keys row take 5 rows; the rest is shared out so the
        // box never runs past the screen: the answer first, then the title, then the help.
        let room = usize::from(main.height.saturating_sub(5));
        let answer_rows = match ask.kind {
            AskKind::Choice => ask.choices.len().min(10).min(room.max(1)),
            AskKind::Confirm => 1,
            AskKind::Text | AskKind::Secret => 3,
        };
        let mut title = title;
        title.truncate(room.saturating_sub(answer_rows).max(1));
        help.truncate(room.saturating_sub(answer_rows + title.len()));
        let choices_rows = answer_rows as u16;
        let fixed = title.len() as u16 + help.len() as u16 + choices_rows + 5;
        let body_room = main.height.saturating_sub(fixed + 2).min(body.len() as u16);
        let height = fixed + body_room + u16::from(body_room > 0);
        let area = Rect::new(main.x + (main.width - width) / 2, main.y + main.height.saturating_sub(height) / 2, width, height.min(main.height));
        fill(buf, area, Style::default().bg(p.black));
        frame_box(buf, area, Style::default().fg(p.white).bg(p.black));
        let x = area.x + 2;
        let mut y = area.y + 1;
        for line in &title {
            put_line(buf, x, y, line, inner as u16);
            y += 1;
        }
        y += 1;
        if body_room > 0 {
            let most = body.len().saturating_sub(usize::from(body_room));
            self.dialog_scroll = self.dialog_scroll.min(most);
            for line in body.iter().skip(self.dialog_scroll).take(usize::from(body_room)) {
                put_line(buf, x, y, line, inner as u16);
                y += 1;
            }
            y += 1;
        }
        let mut cursor = None;
        match ask.kind {
            AskKind::Choice => {
                let shown = usize::from(choices_rows);
                let start = self.dialog_selected.saturating_sub(shown.saturating_sub(1)).min(ask.choices.len() - shown);
                for (n, choice) in ask.choices.iter().enumerate().skip(start).take(shown) {
                    let row = Rect::new(area.x + 1, y, area.width - 2, 1);
                    let selected = n == self.dialog_selected;
                    let (fg, bg) = if selected { (p.black, p.white) } else { (p.white, p.black) };
                    if selected {
                        fill(buf, row, Style::default().bg(bg));
                    }
                    let mark = if selected { glyphs().pointer } else { " " };
                    let label = format!("{mark} {}", choice.label);
                    put(buf, row.x + 1, y, &label, usize::from(row.width - 2), Style::default().fg(fg).bg(bg).add_modifier(Modifier::BOLD));
                    let used = label.width() as u16 + 3;
                    if !choice.detail.is_empty() && used < row.width {
                        let detail = fit(&choice.detail, usize::from(row.width - used - 1), false);
                        put(buf, row.x + used, y, &detail, usize::from(row.width - used), Style::default().fg(if selected { p.black } else { p.gray }).bg(bg));
                    }
                    self.hits.push((row, Hit::Choice(n)));
                    y += 1;
                }
            }
            AskKind::Confirm => {
                let mut bx = x;
                for (n, hit) in crate::app::confirm_buttons(&ask).into_iter().enumerate() {
                    let label = match hit {
                        Hit::Yes => s.yes,
                        Hit::Always => s.always,
                        _ => s.no,
                    };
                    let text = format!("  {label}  ");
                    let w = text.width() as u16;
                    let selected = self.dialog_selected == n;
                    let style = if selected { Style::default().fg(p.black).bg(p.white).add_modifier(Modifier::BOLD) } else { Style::default().fg(p.white).bg(p.raised) };
                    put(buf, bx, y, &text, usize::from(w), style);
                    self.hits.push((Rect::new(bx, y, w, 1), hit));
                    bx += w + 2;
                }
                y += 1;
            }
            AskKind::Text | AskKind::Secret => {
                let field = Rect::new(x, y, inner as u16, 3);
                self.input_area = Some(field);
                frame_box(buf, field, Style::default().fg(p.gray).bg(p.black));
                let (rows, (row, col)) = self.answer.rows(field.width.saturating_sub(4), ask.kind == AskKind::Secret);
                let shown = rows.get(row).cloned().unwrap_or_default();
                put(buf, field.x + 2, y + 1, &shown, usize::from(field.width.saturating_sub(4)), Style::default().fg(p.white));
                cursor = Some(Position::new(field.x + 2 + col, y + 1));
                y += 3;
            }
        }
        for line in &help {
            put_line(buf, x, y, line, inner as u16);
            y += 1;
        }
        let text = matches!(ask.kind, AskKind::Text | AskKind::Secret);
        let keys = match self.beside {
            Some(beside) if !beside.focused => s.key_answer,
            Some(_) if text => s.beside_text_keys,
            Some(_) if ask.kind == AskKind::Choice => s.beside_choice_keys,
            Some(_) => s.beside_confirm_keys,
            None if text => s.text_keys,
            // The choices stand under one another, so ← is free to lead to the sessions.
            None if self.hub && ask.kind == AskKind::Choice => s.listed_choice_keys,
            None => s.dialog_keys,
        };
        put(buf, x, area.bottom() - 2, keys, inner, Style::default().fg(p.faint));
        self.dialog_area = Some(area);
        cursor
    }

    /// Rows the attached pictures take: a tile and its caption where pictures are drawn, else one row of squares.
    fn strip_height(&self) -> u16 {
        match (self.attached().is_empty(), self.pictures) {
            (true, _) => 0,
            (false, true) => crate::attach::TILE_ROWS + 1,
            (false, false) => 1,
        }
    }

    /// The pictures attached to the message being written: tiles of the pictures themselves in a
    /// terminal that draws them, else small labelled squares.
    fn attachment_strip(&self, buf: &mut Buffer, area: Rect) {
        if area.height == 0 {
            return;
        }
        let p = self.palette;
        fill(buf, area, Style::default().bg(p.black));
        let mut x = area.x;
        for attachment in self.attached() {
            if self.pictures {
                let columns = crate::attach::TILE_COLUMNS;
                if x + columns > area.right() {
                    break;
                }
                crate::mascot::placeholders(buf, x, area.y, attachment.image_id(), columns, crate::attach::TILE_ROWS);
                let caption = fit(&format!("#{} {}", attachment.id, attachment.name), usize::from(columns), false);
                put(buf, x, area.y + crate::attach::TILE_ROWS, &caption, usize::from(columns), Style::default().fg(p.gray));
                x += columns + 2;
                continue;
            }
            let chip = format!(" {} #{} {} ", glyphs().image, attachment.id, attachment.name);
            let width = chip.width() as u16;
            if x + width > area.right() {
                break;
            }
            put(buf, x, area.y, &chip, usize::from(width), Style::default().fg(p.white).bg(p.raised));
            x += width + 1;
        }
    }

    /// The core's notices, top right of the conversation (left of the side panel), newest on top.
    pub(crate) fn toasts(&mut self, buf: &mut Buffer, main: Rect, now: Instant) {
        let p = self.palette;
        let width = main.width.saturating_sub(4).min(44);
        if width < 12 {
            return;
        }
        let mut y = main.y + 1;
        let mut covered = Vec::new();
        for toast in self.live_toasts(now).iter().rev().take(4) {
            let style = Style::default().fg(if toast.error { p.red } else { p.white });
            let lines = wrap(&[(toast.text.clone(), style)], usize::from(width - 4), &[], &[]);
            let lines = &lines[..lines.len().min(4)];
            let area = Rect::new(main.right() - width - 2, y, width, lines.len() as u16 + 2);
            if area.bottom() > main.bottom() {
                break;
            }
            covered.push(area);
            fill(buf, area, Style::default().bg(p.black));
            frame_box(buf, area, Style::default().fg(if toast.error { p.red } else { p.gray }).bg(p.black));
            for (n, line) in lines.iter().enumerate() {
                put_line(buf, area.x + 2, area.y + 1 + n as u16, line, width - 4);
            }
            y = area.bottom();
        }
        for area in covered {
            cover(&mut self.hits, area);
        }
    }

    fn viewer_overlay(&mut self, buf: &mut Buffer, main: Rect) {
        let p = self.palette;
        let Some(viewer) = self.viewer.as_mut() else { return };
        let area = Rect::new(main.x + 2, main.y + 1, main.width.saturating_sub(4), main.height.saturating_sub(2));
        cover(&mut self.hits, area);
        fill(buf, area, Style::default().bg(p.black));
        frame_box(buf, area, Style::default().fg(p.white).bg(p.black));
        let inner = Rect::new(area.x + 2, area.y + 1, area.width.saturating_sub(4), area.height.saturating_sub(3));
        put(buf, inner.x, area.y, &format!(" {} ", viewer.title), usize::from(inner.width), Style::default().fg(p.white).bg(p.black).add_modifier(Modifier::BOLD));
        let key = (inner.width, viewer.text.len());
        let lines = match viewer.wrapped.take() {
            Some((width, len, lines)) if (width, len) == key => lines,
            _ => viewer_lines(viewer, inner.width, &p),
        };
        let loading = viewer.paging.as_ref().is_some_and(|paging| paging.loading);
        let total = lines.len() + usize::from(loading);
        viewer.shape = (total, usize::from(inner.height));
        viewer.scroll = viewer.scroll.min(total.saturating_sub(usize::from(inner.height)));
        for (n, line) in lines.iter().skip(viewer.scroll).take(usize::from(inner.height)).enumerate() {
            put_line(buf, inner.x, inner.y + n as u16, line, inner.width);
        }
        if loading && lines.len() >= viewer.scroll && lines.len() - viewer.scroll < usize::from(inner.height) {
            let row = inner.y + (lines.len() - viewer.scroll) as u16;
            put(buf, inner.x, row, strings().compact_context_loading, usize::from(inner.width), Style::default().fg(p.faint));
        }
        viewer.wrapped = Some((key.0, key.1, lines));
        put(buf, inner.x, area.bottom() - 2, strings().viewer_keys, usize::from(inner.width), Style::default().fg(p.faint));
    }
}

/// Where the command list opens and how many rows it shows, always all inside the screen. On the first
/// screen it opens under the input; when fewer than five commands fit there and above has more room, above.
fn list_place(count: usize, input: Rect, main: Rect, home: bool) -> (bool, usize) {
    const MOST: usize = 8;
    const ENOUGH: usize = 5;
    let want = count.min(MOST);
    let below = usize::from(main.bottom().saturating_sub(input.bottom())).saturating_sub(2);
    let above = usize::from(input.y.saturating_sub(main.y)).saturating_sub(2);
    let under = home && (below >= want.min(ENOUGH) || below >= above);
    let room = if under { below } else { above };
    (under, want.min(room))
}

fn viewer_lines(viewer: &Viewer, width: u16, palette: &Palette) -> Vec<Line<'static>> {
    // What a compaction left is conversation text, in which a line that starts with "-" is no removed line.
    let style = |line: &str| match viewer.paging {
        Some(_) if line.starts_with("══") => Style::default().fg(palette.white).add_modifier(Modifier::BOLD),
        Some(_) => Style::default().fg(palette.gray),
        None => chat::patch_style(line, palette),
    };
    viewer.text.lines().flat_map(|line| wrap(&[(keep_indent(line), style(line))], usize::from(width), &[], &[])).collect()
}

fn looks_like_patch(text: &str) -> bool {
    text.lines().any(|l| l.starts_with("@@")) || text.starts_with("--- ")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn queued_messages_remain_visible_while_talking_and_on_narrow_screens() {
        let now = Instant::now();
        let mut app = App::new(Palette::new(crate::palette::Depth::True), now);
        app.session.busy = true;
        app.session.talking = true;
        for text in ["one", "two"] {
            app.queued.push(crate::app::Waiting { id: text.into(), text: text.into(), state: crate::app::WaitState::Held });
        }
        let area = Rect::new(0, 0, 40, 1);
        let mut buf = Buffer::empty(area);
        app.status_line(&mut buf, area, true, now);
        let text: String = (0..area.width).map(|x| buf[(x, 0)].symbol()).collect();
        assert!(text.contains(&format!("2 {}", strings().queued_count)), "{text}");
        app.session.talking = false;
        let area = Rect::new(0, 0, 10, 1);
        let mut buf = Buffer::empty(area);
        app.status_line(&mut buf, area, true, now);
        assert!(!app.hits.iter().any(|(_, hit)| *hit == Hit::Stop));
    }

    #[test]
    fn the_task_in_progress_takes_the_place_of_working() {
        let now = Instant::now();
        let mut app = App::new(Palette::new(crate::palette::Depth::True), now);
        app.session.busy = true;
        let line = |app: &mut App, width: u16, alone: bool| {
            let area = Rect::new(0, 0, width, 1);
            let mut buf = Buffer::empty(area);
            app.hits.clear();
            app.status_line(&mut buf, area, alone, now);
            (0..width).map(|x| buf[(x, 0)].symbol()).collect::<String>()
        };
        let step = |doing: &str, status: &str| {
            serde_json::json!({"type": "step", "call_id": "t", "tool": {"kind": "tasks", "input": {"items": [
                {"title": "Panel", "status": status, "doing": doing}, {"title": "Tests", "status": "pending"}]}}})
        };
        assert!(line(&mut app, 90, false).contains(strings().working));
        app.session.apply(&step("Drawing the panel", "in_progress"), now, false);
        let wide = line(&mut app, 90, false);
        assert!(wide.contains("Drawing the panel") && !wide.contains(strings().working) && !wide.contains("0/2"), "{wide}");
        assert!(line(&mut app, 90, true).contains("0/2"));
        app.session.apply(&step(&"very long words ".repeat(9), "in_progress"), now, false);
        line(&mut app, 70, true);
        assert!(app.hits.iter().any(|(_, hit)| *hit == Hit::Stop), "a long task leaves the way to stop");
        app.session.apply(&step("", "in_progress"), now, false);
        assert!(line(&mut app, 90, false).contains("Panel"), "the title stands in");
        app.session.apply(&step("", "done"), now, false);
        assert!(line(&mut app, 90, false).contains(strings().working), "between tasks it just works");
    }

    #[test]
    fn the_side_panel_appears_on_wide_screens_only() {
        assert!(areas(Rect::new(0, 0, 160, 50), 3, false, 0, true).sidebar.is_some());
        let narrow = areas(Rect::new(0, 0, 80, 25), 3, false, 0, true);
        assert!(narrow.sidebar.is_none());
        assert!(narrow.chat.bottom() <= narrow.status.y && narrow.status.y < narrow.input.y && narrow.input.bottom() <= narrow.footer.y);
    }

    #[test]
    fn the_command_list_stays_on_screen_and_moves_up_when_below_is_short() {
        let main = Rect::new(0, 0, 120, 40);
        assert_eq!(list_place(30, Rect::new(10, 20, 80, 3), main, true), (true, 8), "room below");
        assert_eq!(list_place(30, Rect::new(10, 30, 80, 3), main, true), (true, 5), "five fit below");
        assert_eq!(list_place(30, Rect::new(10, 33, 80, 3), main, true), (false, 8), "too short below, above it goes");
        assert_eq!(list_place(3, Rect::new(10, 33, 80, 3), main, true), (false, 3), "a short list that does not fit below goes up whole");
        assert_eq!(list_place(30, Rect::new(10, 36, 80, 3), main, false), (false, 8), "in a conversation it opens above");
    }

    #[test]
    fn the_first_screen_has_no_panel_and_the_input_in_the_middle() {
        let home = areas(Rect::new(0, 0, 160, 50), 3, true, 0, true);
        assert!(home.sidebar.is_none());
        assert!(home.input.y > 15 && home.input.bottom() < 35, "{:?}", home.input);
        assert_eq!(home.footer.y, home.input.bottom());
        assert_eq!(home.chat.bottom(), home.input.y);
    }

    #[test]
    fn the_end_of_a_turn_throws_sparks() {
        use ratatui::Terminal;
        use ratatui::backend::TestBackend;

        let mut app = App::new(Palette::new(crate::palette::Depth::True), Instant::now());
        let mut terminal = Terminal::new(TestBackend::new(100, 30)).unwrap();
        app.session.busy = true;
        terminal.draw(|frame| app.draw(frame)).unwrap();
        assert!(app.sparks.is_empty(), "nothing is thrown while the turn runs");
        app.session.busy = false;
        terminal.draw(|frame| app.draw(frame)).unwrap();
        assert!(!app.sparks.is_empty(), "the end of the turn is worth a burst");
    }
}
