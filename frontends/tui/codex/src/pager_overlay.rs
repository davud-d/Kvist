// Derived from OpenAI Codex, codex-rs/tui/src/pager_overlay.rs (rust-v0.57.0),
// Apache-2.0. Modified for Kvist: no edit-previous-message (Kvist's core has
// no backtracking), Esc and the wheel work in the pager, the words are
// bilingual, and the scrolling view is also the conversation of the
// full-screen mode (`ConversationView`).

use std::io::Result;
use std::sync::Arc;
use std::time::Duration;

use crate::history_cell::HistoryCell;
use crate::history_cell::RememberedCell;
use crate::strings::strings;
use crate::history_cell::UserHistoryCell;
use crate::key_hint;
use crate::key_hint::KeyBinding;
use crate::render::Insets;
use crate::render::renderable::InsetRenderable;
use crate::render::renderable::Renderable;
use crate::tui;
use crate::tui::TuiEvent;
use crossterm::event::KeyCode;
use crossterm::event::KeyEvent;
use crossterm::event::MouseEvent;
use crossterm::event::MouseEventKind;
use ratatui::buffer::Buffer;
use ratatui::buffer::Cell;
use ratatui::layout::Rect;
use ratatui::style::Style;
use ratatui::style::Stylize;
use ratatui::text::Line;
use ratatui::text::Span;
use ratatui::text::Text;
use ratatui::widgets::Clear;
use ratatui::widgets::Paragraph;
use ratatui::widgets::Widget;
use ratatui::widgets::WidgetRef;
use ratatui::widgets::Wrap;

pub(crate) enum Overlay {
    Transcript(TranscriptOverlay),
    Static(StaticOverlay),
}

impl Overlay {
    pub(crate) fn new_transcript(cells: Vec<Arc<dyn HistoryCell>>) -> Self {
        Self::Transcript(TranscriptOverlay::new(cells))
    }

    pub(crate) fn new_static_with_lines(lines: Vec<Line<'static>>, title: String) -> Self {
        Self::Static(StaticOverlay::with_title(lines, title))
    }

    /// A cell the conversation gained while the transcript is open.
    pub(crate) fn insert_cell(&mut self, cell: Arc<dyn HistoryCell>) {
        if let Overlay::Transcript(transcript) = self {
            transcript.insert_cell(cell);
        }
    }

    pub(crate) fn handle_event(&mut self, tui: &mut tui::Tui, event: TuiEvent) -> Result<()> {
        match self {
            Overlay::Transcript(o) => o.handle_event(tui, event),
            Overlay::Static(o) => o.handle_event(tui, event),
        }
    }

    pub(crate) fn is_done(&self) -> bool {
        match self {
            Overlay::Transcript(o) => o.is_done(),
            Overlay::Static(o) => o.is_done(),
        }
    }
}

const KEY_UP: KeyBinding = key_hint::plain(KeyCode::Up);
const KEY_DOWN: KeyBinding = key_hint::plain(KeyCode::Down);
const KEY_PAGE_UP: KeyBinding = key_hint::plain(KeyCode::PageUp);
const KEY_PAGE_DOWN: KeyBinding = key_hint::plain(KeyCode::PageDown);
const KEY_SPACE: KeyBinding = key_hint::plain(KeyCode::Char(' '));
const KEY_HOME: KeyBinding = key_hint::plain(KeyCode::Home);
const KEY_END: KeyBinding = key_hint::plain(KeyCode::End);
const KEY_Q: KeyBinding = key_hint::plain(KeyCode::Char('q'));
const KEY_ESC: KeyBinding = key_hint::plain(KeyCode::Esc);
const KEY_CTRL_T: KeyBinding = key_hint::ctrl(KeyCode::Char('t'));
const KEY_CTRL_C: KeyBinding = key_hint::ctrl(KeyCode::Char('c'));

// Common pager navigation hints rendered on the first line
fn pager_key_hints() -> [(&'static [KeyBinding], &'static str); 3] {
    let s = strings();
    [
        (&[KEY_UP, KEY_DOWN], s.to_scroll),
        (&[KEY_PAGE_UP, KEY_PAGE_DOWN], s.to_page),
        (&[KEY_HOME, KEY_END], s.to_jump),
    ]
}

// Render a single line of key hints from (key(s), description) pairs.
fn render_key_hints(area: Rect, buf: &mut Buffer, pairs: &[(&[KeyBinding], &str)]) {
    let mut spans: Vec<Span<'static>> = vec![" ".into()];
    let mut first = true;
    for (keys, desc) in pairs {
        if !first {
            spans.push("   ".into());
        }
        for (i, key) in keys.iter().enumerate() {
            if i > 0 {
                spans.push("/".into());
            }
            spans.push(Span::from(key));
        }
        spans.push(" ".into());
        spans.push(Span::from(desc.to_string()));
        first = false;
    }
    Paragraph::new(vec![Line::from(spans).dim()]).render_ref(area, buf);
}

/// Generic widget for rendering a pager view.
struct PagerView {
    renderables: Vec<Box<dyn Renderable>>,
    scroll_offset: usize,
    title: String,
    last_content_height: Option<usize>,
    last_rendered_height: Option<usize>,
    /// Kvist: `~` marks the rows past the end (a pager), or they stay blank
    /// (the full-screen conversation).
    mark_end: bool,
}

impl PagerView {
    fn new(renderables: Vec<Box<dyn Renderable>>, title: String, scroll_offset: usize) -> Self {
        Self {
            renderables,
            scroll_offset,
            title,
            last_content_height: None,
            last_rendered_height: None,
            mark_end: true,
        }
    }

    fn content_height(&self, width: u16) -> usize {
        self.renderables
            .iter()
            .map(|c| c.desired_height(width) as usize)
            .sum()
    }

    fn render(&mut self, area: Rect, buf: &mut Buffer) {
        Clear.render(area, buf);
        self.render_header(area, buf);
        let content_area = self.content_area(area);
        self.update_last_content_height(content_area.height);
        let content_height = self.content_height(content_area.width);
        self.last_rendered_height = Some(content_height);
        self.scroll_offset = self
            .scroll_offset
            .min(content_height.saturating_sub(content_area.height as usize));

        self.render_content(content_area, buf);

        self.render_bottom_bar(area, content_area, buf, content_height);
    }

    fn render_header(&self, area: Rect, buf: &mut Buffer) {
        Span::from("/ ".repeat(area.width as usize / 2))
            .dim()
            .render_ref(area, buf);
        let header = format!("/ {}", self.title);
        header.dim().render_ref(area, buf);
    }

    fn render_content(&self, area: Rect, buf: &mut Buffer) {
        let mut y = -(self.scroll_offset as isize);
        let mut drawn_bottom = area.y;
        for renderable in &self.renderables {
            let top = y;
            let height = renderable.desired_height(area.width) as isize;
            y += height;
            let bottom = y;
            // Kvist: `top` and `bottom` are relative to the area; Codex compared
            // them with `area.y`, which only works for an area near the top.
            if bottom <= 0 {
                continue;
            }
            if top >= area.height as isize {
                break;
            }
            if top < 0 {
                let drawn = render_offset_content(area, buf, &**renderable, (-top) as u16);
                drawn_bottom = drawn_bottom.max(area.y + drawn);
            } else {
                let draw_height = (height as u16).min(area.height.saturating_sub(top as u16));
                let draw_area = Rect::new(area.x, area.y + top as u16, area.width, draw_height);
                renderable.render(draw_area, buf);
                drawn_bottom = drawn_bottom.max(draw_area.y.saturating_add(draw_area.height));
            }
        }

        for y in drawn_bottom..area.bottom() {
            if area.width == 0 || !self.mark_end {
                break;
            }
            buf[(area.x, y)] = Cell::from('~');
            for x in area.x + 1..area.right() {
                buf[(x, y)] = Cell::from(' ');
            }
        }
    }

    fn render_bottom_bar(
        &self,
        full_area: Rect,
        content_area: Rect,
        buf: &mut Buffer,
        total_len: usize,
    ) {
        let sep_y = content_area.bottom();
        let sep_rect = Rect::new(full_area.x, sep_y, full_area.width, 1);

        Span::from("─".repeat(sep_rect.width as usize))
            .dim()
            .render_ref(sep_rect, buf);
        let percent = if total_len == 0 {
            100
        } else {
            let max_scroll = total_len.saturating_sub(content_area.height as usize);
            if max_scroll == 0 {
                100
            } else {
                (((self.scroll_offset.min(max_scroll)) as f32 / max_scroll as f32) * 100.0).round()
                    as u8
            }
        };
        let pct_text = format!(" {percent}% ");
        let pct_w = pct_text.chars().count() as u16;
        let pct_x = sep_rect.x + sep_rect.width - pct_w - 1;
        Span::from(pct_text)
            .dim()
            .render_ref(Rect::new(pct_x, sep_rect.y, pct_w, 1), buf);
    }

    /// Kvist: the wheel moves three rows at a time, as terminals scroll.
    fn handle_mouse_event(&mut self, tui: &mut tui::Tui, mouse: MouseEvent) {
        match mouse.kind {
            MouseEventKind::ScrollUp => self.scroll_offset = self.visible_offset().saturating_sub(3),
            MouseEventKind::ScrollDown => self.scroll_offset = self.visible_offset().saturating_add(3),
            _ => return,
        }
        tui.frame_requester().schedule_frame_in(Duration::from_millis(16));
    }

    /// The offset as drawn: `usize::MAX` (follow the end) is the last page.
    fn visible_offset(&self) -> usize {
        let max_scroll = self
            .last_rendered_height
            .zip(self.last_content_height)
            .map_or(0, |(total, height)| total.saturating_sub(height));
        self.scroll_offset.min(max_scroll)
    }

    fn handle_key_event(&mut self, tui: &mut tui::Tui, key_event: KeyEvent) -> Result<()> {
        match key_event {
            e if KEY_UP.is_press(e) => {
                self.scroll_offset = self.visible_offset().saturating_sub(1);
            }
            e if KEY_DOWN.is_press(e) => {
                self.scroll_offset = self.visible_offset().saturating_add(1);
            }
            e if KEY_PAGE_UP.is_press(e) => {
                let page = self.last_content_height.unwrap_or(1).max(1);
                self.scroll_offset = self.visible_offset().saturating_sub(page);
            }
            e if KEY_PAGE_DOWN.is_press(e) || KEY_SPACE.is_press(e) => {
                let page = self.last_content_height.unwrap_or(1).max(1);
                self.scroll_offset = self.visible_offset().saturating_add(page);
            }
            e if KEY_HOME.is_press(e) => {
                self.scroll_offset = 0;
            }
            e if KEY_END.is_press(e) => {
                self.scroll_offset = usize::MAX;
            }
            _ => {
                return Ok(());
            }
        }
        tui.frame_requester()
            .schedule_frame_in(Duration::from_millis(16));
        Ok(())
    }

    fn update_last_content_height(&mut self, height: u16) {
        self.last_content_height = Some(height as usize);
    }

    fn content_area(&self, area: Rect) -> Rect {
        let mut area = area;
        area.y = area.y.saturating_add(1);
        area.height = area.height.saturating_sub(2);
        area
    }
}

impl PagerView {
    fn is_scrolled_to_bottom(&self) -> bool {
        if self.scroll_offset == usize::MAX {
            return true;
        }
        let Some(height) = self.last_content_height else {
            return false;
        };
        if self.renderables.is_empty() {
            return true;
        }
        let Some(total_height) = self.last_rendered_height else {
            return false;
        };
        if total_height <= height {
            return true;
        }
        let max_scroll = total_height.saturating_sub(height);
        self.scroll_offset >= max_scroll
    }
}

/// A renderable that caches its desired height.
struct CachedRenderable {
    renderable: Box<dyn Renderable>,
    height: std::cell::Cell<Option<u16>>,
    last_width: std::cell::Cell<Option<u16>>,
}

impl CachedRenderable {
    fn new(renderable: impl Into<Box<dyn Renderable>>) -> Self {
        Self {
            renderable: renderable.into(),
            height: std::cell::Cell::new(None),
            last_width: std::cell::Cell::new(None),
        }
    }
}

impl Renderable for CachedRenderable {
    fn render(&self, area: Rect, buf: &mut Buffer) {
        self.renderable.render(area, buf);
    }
    fn desired_height(&self, width: u16) -> u16 {
        if self.last_width.get() != Some(width) {
            let height = self.renderable.desired_height(width);
            self.height.set(Some(height));
            self.last_width.set(Some(width));
        }
        self.height.get().unwrap_or(0)
    }
}

struct CellRenderable {
    cell: Arc<dyn HistoryCell>,
    style: Style,
}

impl Renderable for CellRenderable {
    fn render(&self, area: Rect, buf: &mut Buffer) {
        let p =
            Paragraph::new(Text::from(self.cell.transcript_lines(area.width))).style(self.style);
        p.render(area, buf);
    }

    fn desired_height(&self, width: u16) -> u16 {
        self.cell.desired_transcript_height(width)
    }
}

/// Kvist: a cell as the conversation shows it (what inline mode writes to the
/// scrollback), for the full-screen mode.
struct DisplayCellRenderable {
    cell: Arc<dyn HistoryCell>,
}

impl DisplayCellRenderable {
    /// The rows as the inline mode writes them to the scrollback: wrapped
    /// here, so the height and the drawing come from the same lines.
    fn rows(&self, width: u16) -> Vec<Line<'static>> {
        let lines = self.cell.display_lines(width);
        crate::wrapping::word_wrap_lines(&lines, crate::wrapping::RtOptions::new(width.max(1) as usize))
    }
}

impl Renderable for DisplayCellRenderable {
    fn render(&self, area: Rect, buf: &mut Buffer) {
        let rows = self.rows(area.width);
        // A line's style covers the whole row, as the inline mode's scrollback has it.
        for (y, line) in (area.y..area.bottom()).zip(&rows) {
            buf.set_style(Rect::new(area.x, y, area.width, 1), line.style);
        }
        Paragraph::new(Text::from(rows)).render(area, buf);
    }

    fn desired_height(&self, width: u16) -> u16 {
        u16::try_from(self.rows(width).len()).unwrap_or(u16::MAX)
    }
}

/// A cell in a pager: Codex's styling of user messages, and a blank row
/// before every cell that starts something new.
fn cell_renderable(cell: Arc<dyn HistoryCell>, first: bool, transcript: bool) -> Box<dyn Renderable> {
    let is_user = cell.as_any().is::<UserHistoryCell>();
    let continuation = cell.is_stream_continuation();
    // A remembered line can be rewritten where it stands, so its height is asked every time.
    let changes = cell.as_any().is::<RememberedCell>();
    let drawn: Box<dyn Renderable> = if transcript {
        let style = if is_user { crate::style::history_prompt_style() } else { Style::default() };
        Box::new(CellRenderable { cell, style })
    } else {
        Box::new(DisplayCellRenderable { cell })
    };
    let renderable: Box<dyn Renderable> = if changes { drawn } else { Box::new(CachedRenderable::new(drawn)) };
    if continuation || first {
        return renderable;
    }
    Box::new(InsetRenderable::new(renderable, Insets::tlbr(1, 0, 0, 0)))
}

pub(crate) struct TranscriptOverlay {
    view: PagerView,
    is_done: bool,
}

impl TranscriptOverlay {
    pub(crate) fn new(transcript_cells: Vec<Arc<dyn HistoryCell>>) -> Self {
        let renderables = transcript_cells
            .into_iter()
            .enumerate()
            .map(|(i, cell)| cell_renderable(cell, i == 0, true))
            .collect();
        Self {
            view: PagerView::new(renderables, strings().transcript_title.to_string(), usize::MAX),
            is_done: false,
        }
    }

    pub(crate) fn insert_cell(&mut self, cell: Arc<dyn HistoryCell>) {
        let follow_bottom = self.view.is_scrolled_to_bottom();
        let first = self.view.renderables.is_empty();
        self.view.renderables.push(cell_renderable(cell, first, true));
        if follow_bottom {
            self.view.scroll_offset = usize::MAX;
        }
    }

    fn render_hints(&self, area: Rect, buf: &mut Buffer) {
        let line1 = Rect::new(area.x, area.y, area.width, 1);
        let line2 = Rect::new(area.x, area.y.saturating_add(1), area.width, 1);
        render_key_hints(line1, buf, &pager_key_hints());
        let pairs: Vec<(&[KeyBinding], &str)> = vec![(&[KEY_Q, KEY_ESC], strings().to_close)];
        render_key_hints(line2, buf, &pairs);
    }

    pub(crate) fn render(&mut self, area: Rect, buf: &mut Buffer) {
        let top_h = area.height.saturating_sub(3);
        let top = Rect::new(area.x, area.y, area.width, top_h);
        let bottom = Rect::new(area.x, area.y + top_h, area.width, 3);
        self.view.render(top, buf);
        self.render_hints(bottom, buf);
    }

    pub(crate) fn handle_event(&mut self, tui: &mut tui::Tui, event: TuiEvent) -> Result<()> {
        match event {
            TuiEvent::Key(key_event) => match key_event {
                e if KEY_Q.is_press(e)
                    || KEY_ESC.is_press(e)
                    || KEY_CTRL_C.is_press(e)
                    || KEY_CTRL_T.is_press(e) =>
                {
                    self.is_done = true;
                    Ok(())
                }
                other => self.view.handle_key_event(tui, other),
            },
            TuiEvent::Mouse(mouse) => {
                self.view.handle_mouse_event(tui, mouse);
                Ok(())
            }
            TuiEvent::Draw => {
                tui.draw(u16::MAX, |frame| {
                    self.render(frame.area(), frame.buffer);
                })?;
                Ok(())
            }
            _ => Ok(()),
        }
    }

    pub(crate) fn is_done(&self) -> bool {
        self.is_done
    }
}

pub(crate) struct StaticOverlay {
    view: PagerView,
    is_done: bool,
}

impl StaticOverlay {
    pub(crate) fn with_title(lines: Vec<Line<'static>>, title: String) -> Self {
        let paragraph = Paragraph::new(Text::from(lines)).wrap(Wrap { trim: false });
        Self {
            view: PagerView::new(vec![Box::new(CachedRenderable::new(paragraph))], title, 0),
            is_done: false,
        }
    }

    fn render_hints(&self, area: Rect, buf: &mut Buffer) {
        let line1 = Rect::new(area.x, area.y, area.width, 1);
        let line2 = Rect::new(area.x, area.y.saturating_add(1), area.width, 1);
        render_key_hints(line1, buf, &pager_key_hints());
        let pairs: Vec<(&[KeyBinding], &str)> = vec![(&[KEY_Q, KEY_ESC], strings().to_close)];
        render_key_hints(line2, buf, &pairs);
    }

    pub(crate) fn render(&mut self, area: Rect, buf: &mut Buffer) {
        let top_h = area.height.saturating_sub(3);
        let top = Rect::new(area.x, area.y, area.width, top_h);
        let bottom = Rect::new(area.x, area.y + top_h, area.width, 3);
        self.view.render(top, buf);
        self.render_hints(bottom, buf);
    }

    pub(crate) fn handle_event(&mut self, tui: &mut tui::Tui, event: TuiEvent) -> Result<()> {
        match event {
            TuiEvent::Key(key_event) => match key_event {
                e if KEY_Q.is_press(e) || KEY_ESC.is_press(e) || KEY_CTRL_C.is_press(e) => {
                    self.is_done = true;
                    Ok(())
                }
                other => self.view.handle_key_event(tui, other),
            },
            TuiEvent::Mouse(mouse) => {
                self.view.handle_mouse_event(tui, mouse);
                Ok(())
            }
            TuiEvent::Draw => {
                tui.draw(u16::MAX, |frame| {
                    self.render(frame.area(), frame.buffer);
                })?;
                Ok(())
            }
            _ => Ok(()),
        }
    }

    pub(crate) fn is_done(&self) -> bool {
        self.is_done
    }
}

/// Kvist: the conversation of the full-screen mode, Codex's pager without its
/// header and hints. It follows the end until the person scrolls up, and
/// follows it again once they are back at the end. Following is a choice the
/// person makes, not a position: the area changes height while a turn runs
/// (the active cells grow and go), and that must not leave the end behind.
pub(crate) struct ConversationView {
    view: PagerView,
    follow: bool,
}

impl ConversationView {
    pub(crate) fn new() -> Self {
        let mut view = PagerView::new(Vec::new(), String::new(), usize::MAX);
        view.mark_end = false;
        Self { view, follow: true }
    }

    pub(crate) fn insert_cell(&mut self, cell: Arc<dyn HistoryCell>) {
        let first = self.view.renderables.is_empty();
        self.view.renderables.push(cell_renderable(cell, first, false));
    }

    /// The furthest the view can scroll at its last drawn size.
    fn max_scroll(&self) -> usize {
        let total = self.view.last_rendered_height.unwrap_or(0);
        let height = self.view.last_content_height.unwrap_or(0);
        total.saturating_sub(height)
    }

    /// Rows above the end the person scrolled back, or `None` at the end.
    pub(crate) fn scrolled_back(&self) -> Option<usize> {
        if self.follow {
            return None;
        }
        Some(self.max_scroll().saturating_sub(self.view.scroll_offset))
    }

    pub(crate) fn scroll_to_end(&mut self) {
        self.follow = true;
    }

    /// After a scroll: back at the end means following it again.
    fn after_scroll(&mut self) {
        self.follow = self.view.scroll_offset >= self.max_scroll();
    }

    /// PageUp/PageDown/Home/End (and the arrows in `pager`); true when used.
    pub(crate) fn handle_key_event(&mut self, tui: &mut tui::Tui, key_event: KeyEvent) -> bool {
        let used = [KEY_PAGE_UP, KEY_PAGE_DOWN].iter().any(|k| k.is_press(key_event))
            || (key_event.modifiers == crossterm::event::KeyModifiers::CONTROL
                && matches!(key_event.code, KeyCode::Home | KeyCode::End));
        if !used {
            return false;
        }
        let key_event = match key_event.code {
            KeyCode::Home => KeyEvent::new(KeyCode::Home, crossterm::event::KeyModifiers::NONE),
            KeyCode::End => KeyEvent::new(KeyCode::End, crossterm::event::KeyModifiers::NONE),
            _ => key_event,
        };
        if self.follow {
            self.view.scroll_offset = self.max_scroll();
        }
        // Scrolling cannot fail; a draw is only scheduled.
        let _ = self.view.handle_key_event(tui, key_event);
        self.after_scroll();
        true
    }

    pub(crate) fn handle_mouse_event(&mut self, tui: &mut tui::Tui, mouse: MouseEvent) {
        if self.follow {
            self.view.scroll_offset = self.max_scroll();
        }
        self.view.handle_mouse_event(tui, mouse);
        self.after_scroll();
    }

    pub(crate) fn render(&mut self, area: Rect, buf: &mut Buffer) {
        let follow = self.follow;
        let view = &mut self.view;
        view.last_content_height = Some(area.height as usize);
        let content_height = view.content_height(area.width);
        view.last_rendered_height = Some(content_height);
        let max_scroll = content_height.saturating_sub(area.height as usize);
        view.scroll_offset = if follow { max_scroll } else { view.scroll_offset.min(max_scroll) };
        // As the latest Codex's full screen: the conversation starts at the top
        // and the input stays at the bottom.
        Clear.render(area, buf);
        view.render_content(area, buf);
    }
}

fn render_offset_content(
    area: Rect,
    buf: &mut Buffer,
    renderable: &dyn Renderable,
    scroll_offset: u16,
) -> u16 {
    let height = renderable.desired_height(area.width);
    let mut tall_buf = Buffer::empty(Rect::new(
        0,
        0,
        area.width,
        height.min(area.height + scroll_offset),
    ));
    renderable.render(*tall_buf.area(), &mut tall_buf);
    let copy_height = area
        .height
        .min(tall_buf.area().height.saturating_sub(scroll_offset));
    for y in 0..copy_height {
        let src_y = y + scroll_offset;
        for x in 0..area.width {
            buf[(area.x + x, area.y + y)] = tall_buf[(x, src_y)].clone();
        }
    }

    copy_height
}


#[cfg(test)]
mod tests {
    use super::*;
    use crate::history_cell::new_info_event;

    fn conversation_with(rows: usize) -> ConversationView {
        let mut view = ConversationView::new();
        for i in 0..rows {
            view.insert_cell(Arc::new(new_info_event(format!("row {i}"), None)));
        }
        view
    }

    fn draw(view: &mut ConversationView, height: u16) -> Vec<String> {
        let area = Rect::new(0, 0, 40, height);
        let mut buf = Buffer::empty(area);
        view.render(area, &mut buf);
        (0..height)
            .map(|y| (0..40).map(|x| buf[(x, y)].symbol().to_string()).collect::<String>().trim_end().to_string())
            .collect()
    }

    #[test]
    fn a_rewritten_remembered_line_is_drawn_again_at_its_new_height() {
        let mut view = ConversationView::new();
        let cell = RememberedCell::new("noted: a", true);
        view.insert_cell(Arc::new(cell.clone()));
        view.insert_cell(Arc::new(new_info_event("after".into(), None)));
        draw(&mut view, 10);
        cell.taken_back("forgot: a line long enough to need a second row of this view");
        let rows = draw(&mut view, 10);
        assert!(rows[0].contains("forgot:") && rows[1].contains("view"), "{rows:?}");
        assert!(rows[3].contains("after"), "{rows:?}");
    }

    #[test]
    fn the_end_stays_in_view_when_the_area_shrinks_during_a_turn() {
        let mut view = conversation_with(30);
        draw(&mut view, 20);
        // The active cells and the status take rows below; the conversation gets fewer.
        let rows = draw(&mut view, 12);
        assert!(rows.last().unwrap().contains("row 29"), "{rows:?}");
        view.insert_cell(Arc::new(new_info_event("row 30".into(), None)));
        let rows = draw(&mut view, 12);
        assert!(rows.last().unwrap().contains("row 30"), "{rows:?}");
        assert_eq!(view.scrolled_back(), None);
    }

    #[test]
    fn a_short_conversation_starts_at_the_top() {
        let mut view = conversation_with(2);
        let rows = draw(&mut view, 10);
        assert!(rows[0].contains("row 0") && rows[2].contains("row 1"), "{rows:?}");
        assert!(rows[3..].iter().all(String::is_empty), "{rows:?}");
    }
}
