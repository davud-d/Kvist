//! The `/btw` panel (docs/UI_API.md §7, "Asking on the side"), in the composer's place and drawn as
//! Codex's own bottom pane views are. It is not one of the view stack: the core's dialogs open over
//! it, and it is there again once they are answered. What it shows is Glass's `btw.rs`.

use std::cell::Cell;
use std::time::Duration;

use crossterm::event::KeyCode;
use crossterm::event::KeyEvent;
use crossterm::event::KeyModifiers;
use crossterm::event::MouseEvent;
use crossterm::event::MouseEventKind;
use ratatui::buffer::Buffer;
use ratatui::layout::Position;
use ratatui::layout::Rect;
use ratatui::style::Stylize;
use ratatui::text::Line;
use ratatui::text::Span;
use ratatui::widgets::Block;
use ratatui::widgets::Widget;
use ratatui::widgets::WidgetRef;
use serde_json::Value;

use crate::app_event::AppEvent;
use crate::app_event_sender::AppEventSender;
use crate::btw::Btw;
use crate::btw::Panel;
use crate::btw::Phase;
use crate::key_hint;
use crate::markdown::append_markdown;
use crate::render::renderable::Renderable;
use crate::shimmer::shimmer_spans;
use crate::strings::strings;
use crate::style::secondary_text_style;
use crate::style::user_message_style;
use crate::tui::FrameRequester;
use crate::wrapping::RtOptions;
use crate::wrapping::word_wrap_lines;

/// The rows that hold neither question nor answer: the surface's padding, the gap and the keys.
const FRAME_ROWS: u16 = 4;

pub(crate) struct AsideView {
    btw: Btw,
    app_event_tx: AppEventSender,
    frame_requester: FrameRequester,
    /// Takes the place of "c to copy": that the answer was copied, or why it could not be.
    note: Option<String>,
    copy: fn(&str) -> Result<(), String>,
    /// Why the core stopped, after which no question is answered.
    lost: Option<String>,
    screen_rows: u16,
    /// As last drawn: where the panel was and the furthest its answer scrolls.
    drawn: Cell<(Rect, usize)>,
}

impl AsideView {
    pub(crate) fn new(app_event_tx: AppEventSender, frame_requester: FrameRequester) -> Self {
        Self {
            btw: Btw::default(),
            app_event_tx,
            frame_requester,
            note: None,
            copy: crate::clipboard::copy,
            lost: None,
            screen_rows: 24,
            drawn: Cell::new((Rect::ZERO, 0)),
        }
    }

    pub(crate) fn is_open(&self) -> bool {
        self.btw.panel().is_some()
    }

    /// The terminal's height, of which the panel takes three fifths at most.
    pub(crate) fn set_screen_rows(&mut self, rows: u16) {
        self.screen_rows = rows;
    }

    /// Opens the panel and sends the question, whatever the core is doing.
    pub(crate) fn ask(&mut self, question: &str) {
        self.note = None;
        for message in self.btw.ask(question) {
            self.send(message);
        }
        if let Some(why) = &self.lost {
            self.btw.abandon(why);
        }
    }

    /// A `btw` event or the result that ends a question: `None` when the event is neither, else the
    /// notice to show for a question that failed before it had anything to draw.
    pub(crate) fn take(&mut self, event: &Value) -> Option<Option<String>> {
        let taken = self.btw.take(event, strings().ru)?;
        if let Some(stop) = taken.send {
            self.send(stop);
        }
        Some(taken.notice)
    }

    pub(crate) fn abandon(&mut self, why: &str) {
        self.lost = Some(why.to_string());
        self.btw.abandon(why);
    }

    pub(crate) fn close(&mut self) {
        if let Some(stop) = self.btw.close() {
            self.send(stop);
        }
    }

    pub(crate) fn handle_key_event(&mut self, key_event: KeyEvent) {
        let modified = key_event.modifiers.intersects(KeyModifiers::CONTROL | KeyModifiers::ALT);
        match key_event.code {
            KeyCode::Esc => self.close(),
            // The same key on the Russian layout types a Cyrillic letter.
            KeyCode::Char('c' | 'с') if !modified => self.copy_answer(),
            KeyCode::Up => self.scroll(-1),
            KeyCode::Down => self.scroll(1),
            KeyCode::PageUp => self.scroll(-10),
            KeyCode::PageDown => self.scroll(10),
            _ => {}
        }
    }

    /// The wheel over the panel scrolls it; false for any other mouse event.
    pub(crate) fn wheel(&mut self, mouse: MouseEvent) -> bool {
        let rows = match mouse.kind {
            MouseEventKind::ScrollUp => -3,
            MouseEventKind::ScrollDown => 3,
            _ => return false,
        };
        if !self.is_open() || !self.drawn.get().0.contains(Position::new(mouse.column, mouse.row)) {
            return false;
        }
        self.scroll(rows);
        true
    }

    fn scroll(&mut self, rows: isize) {
        let most = self.drawn.get().1;
        if let Some(panel) = self.btw.panel_mut() {
            panel.scroll = panel.scroll.min(most).saturating_add_signed(rows).min(most);
            self.frame_requester.schedule_frame();
        }
    }

    fn copy_answer(&mut self) {
        let Some(answer) = self.btw.panel().map(|panel| panel.answer.as_str()).filter(|answer| !answer.is_empty()) else {
            return;
        };
        self.note = Some(match (self.copy)(answer) {
            Ok(()) => strings().btw_copied.to_string(),
            Err(error) => error,
        });
    }

    fn send(&self, message: Value) {
        self.app_event_tx.send(AppEvent::SendToCore(message));
    }

    /// The question (three rows at most) and the answer, wrapped for a panel this wide.
    fn text(&self, panel: &Panel, width: u16) -> (Vec<Line<'static>>, Vec<Line<'static>>) {
        let width = usize::from(width.saturating_sub(4).max(12));
        let asked = Line::from(vec!["/btw ".bold(), Span::styled(panel.question.clone(), secondary_text_style())]);
        let mut question = word_wrap_lines(&[asked], RtOptions::new(width));
        if question.len() > 3 {
            question.truncate(3);
            question[2] = Line::from(Span::styled("…", secondary_text_style()));
        }
        let width = width - 2;
        let mut markdown = Vec::new();
        append_markdown(&panel.answer, Some(width), &mut markdown);
        let mut answer = word_wrap_lines(&markdown, RtOptions::new(width));
        if panel.answer.is_empty() {
            answer.clear();
        }
        match &panel.phase {
            Phase::Answering if answer.is_empty() => answer.push(Line::from(shimmer_spans(strings().thinking))),
            Phase::Failed(why) => answer.extend(word_wrap_lines(&[Line::from(why.clone().red())], RtOptions::new(width))),
            Phase::Stopped => answer.push(Line::from(Span::styled(strings().btw_stopped, secondary_text_style()))),
            Phase::Answering | Phase::Done => {}
        }
        (question, answer)
    }

    fn keys(&self, scrolls: bool) -> Line<'static> {
        let s = strings();
        let quiet = |text: String| Span::styled(text, secondary_text_style());
        let mut spans: Vec<Span<'static>> = match &self.note {
            Some(note) => vec![quiet(note.clone())],
            None => vec![key_hint::plain(KeyCode::Char('c')).into(), quiet(format!(" {}", s.btw_copy))],
        };
        spans.extend([quiet(" · ".to_string()), key_hint::plain(KeyCode::Esc).into(), quiet(format!(" {}", s.btw_close))]);
        if scrolls {
            spans.extend([quiet(" · ".to_string()), "↑/↓".bold(), quiet(format!(" {}", s.btw_scroll))]);
        }
        Line::from(spans)
    }
}

impl Renderable for AsideView {
    fn desired_height(&self, width: u16) -> u16 {
        let Some(panel) = self.btw.panel() else { return 0 };
        let (question, answer) = self.text(panel, width);
        let fixed = question.len() as u16 + FRAME_ROWS;
        let most = (self.screen_rows * 3 / 5).max(fixed + 1);
        fixed + answer.len().clamp(1, usize::from(most - fixed)) as u16
    }

    fn render(&self, area: Rect, buf: &mut Buffer) {
        let Some(panel) = self.btw.panel() else { return };
        if area.height < 2 || area.width < 8 {
            return;
        }
        let surface = Rect::new(area.x, area.y, area.width, area.height - 1);
        Block::default().style(user_message_style()).render(surface, buf);
        let (question, answer) = self.text(panel, area.width);
        let bottom = surface.bottom().saturating_sub(1);
        let mut y = surface.y + 1;
        for line in &question {
            if y < bottom {
                line.render_ref(Rect::new(area.x + 2, y, area.width - 4, 1), buf);
            }
            y += 1;
        }
        y += 1;
        let rows = usize::from(bottom.saturating_sub(y));
        let most = answer.len().saturating_sub(rows);
        for line in answer.iter().skip(panel.scroll.min(most)).take(rows) {
            line.render_ref(Rect::new(area.x + 4, y, area.width - 6, 1), buf);
            y += 1;
        }
        self.keys(most > 0).render_ref(Rect::new(area.x + 2, area.bottom() - 1, area.width - 2, 1), buf);
        self.drawn.set((area, most));
        if panel.phase == Phase::Answering && panel.answer.is_empty() {
            self.frame_requester.schedule_frame_in(Duration::from_millis(80));
        }
    }
}

#[cfg(test)]
impl AsideView {
    /// A test must not write the person's clipboard.
    pub(crate) fn set_copy(&mut self, copy: fn(&str) -> Result<(), String>) {
        self.copy = copy;
    }
}
