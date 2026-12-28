// The list of every session on screen (`/agents`, or ← in an empty input). It is
// Space's side panel on the other side, where ← leads: who waits, who works, the rest
// by project. Beside it stands the selected session's conversation as Space always
// draws one (a second `App` without a core of its own, fed by the hub), so it is read,
// written into and answered from here. Narrow, one of the two is on screen at a time.

use std::path::{Path, PathBuf};
use std::sync::mpsc::{Receiver, TryRecvError};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use crossterm::event::{Event, KeyCode, KeyEvent, KeyEventKind, KeyModifiers, MouseButton, MouseEvent, MouseEventKind};
use ratatui::Frame;
use ratatui::buffer::Buffer;
use ratatui::layout::{Position, Rect};
use ratatui::style::{Modifier, Style};
use ratatui::text::{Line, Span};
use serde_json::{Value, json};
use unicode_width::UnicodeWidthStr;

use crate::app::{App, Draft, Wish};
use crate::glyphs::glyphs;
use crate::hub::Link;
use crate::markdown::wrap;
use crate::sessions::{Entry, Key, List, Row, Section, Selected, State};
use crate::sidebar::fit;
use crate::state::view_label;
use crate::strings::strings;
use crate::view::{Hit, areas, fill, put};

/// From this width the list and the conversation stand side by side.
const SIDE_BY_SIDE: u16 = 96;
/// The list's columns: on a wide screen as the side panel has them, else what 100 columns can spare.
const PANEL: u16 = 44;
const NARROW_PANEL: u16 = 38;
/// The widest the list gets when it stands alone.
const ALONE: u16 = 76;
/// The selection rests this long before its conversation is asked for, so a held arrow reads no journals.
const REST: Duration = Duration::from_millis(90);
/// Where the title starts after the row's mark.
const TITLE_AT: u16 = 2;
const QUESTION_ROWS: usize = 2;

/// The selected session's conversation.
pub(crate) struct Preview {
    pub(crate) key: Key,
    pub(crate) app: Box<App>,
    /// Nothing is believed before the hub says that what follows is this session.
    begun: bool,
}

pub(crate) struct Screen {
    /// `None` only in tests, which hand the events in themselves.
    link: Option<(Link, Receiver<Value>)>,
    pub(crate) list: List,
    pub(crate) preview: Option<Preview>,
    /// The keys go to the conversation, not to the list.
    pub(crate) writing: bool,
    rested: Option<Instant>,
    /// The first row of the list on screen.
    first: usize,
    /// What the list drawn last offers to the pointer, by the index of its `Hit::Session`.
    shown: Vec<Selected>,
    /// Where the conversation was drawn.
    talk: Option<Rect>,
    /// Everything sent to the hub, for tests that have none to receive it.
    #[cfg(test)]
    pub(crate) sent: Vec<Value>,
}

impl Screen {
    pub(crate) fn new(link: Option<(Link, Receiver<Value>)>, here: Key) -> Screen {
        Screen {
            link,
            list: List::new(here),
            preview: None,
            writing: false,
            rested: None,
            first: 0,
            shown: Vec::new(),
            talk: None,
            #[cfg(test)]
            sent: Vec::new(),
        }
    }

    fn send(&mut self, message: Value) {
        #[cfg(test)]
        self.sent.push(message.clone());
        if let Some((link, _)) = &mut self.link {
            link.send(&message);
        }
    }

    /// A request about one session: `{"op": …, "workspace", "session", …}`.
    fn ask(&mut self, op: &str, key: &Key, extra: Option<(&str, Value)>) {
        let mut message = json!({"op": op, "workspace": key.workspace, "session": key.session});
        if let Some((name, value)) = extra {
            message[name] = value;
        }
        self.send(message);
    }

    /// What the conversation wrote goes to its session.
    fn flush(&mut self) {
        let Some(preview) = self.preview.as_mut() else { return };
        if preview.app.outbox.is_empty() {
            return;
        }
        let key = preview.key.clone();
        for message in std::mem::take(&mut preview.app.outbox) {
            self.ask("send", &key, Some(("message", message)));
        }
    }

    fn pin(&mut self) {
        let Some(row) = self.list.selected_row() else { return };
        let (key, on) = (row.key.clone(), !row.pinned);
        self.ask("pin", &key, Some(("on", on.into())));
    }

    fn running(&self) -> Option<&Row> {
        self.list.selected_row().filter(|row| matches!(row.state, State::Working | State::NeedsYou))
    }

    fn stop(&mut self) -> bool {
        let Some(key) = self.running().map(|row| row.key.clone()) else { return false };
        self.ask("send", &key, Some(("message", json!({"type": "cancel"}))));
        true
    }

    fn matches(&self, event: &Value) -> bool {
        let same = |name: &str, value: &str| event.get(name).and_then(Value::as_str) == Some(value);
        self.preview.as_ref().is_some_and(|preview| same("workspace", &preview.key.workspace) && same("session", &preview.key.session))
    }
}

/// Where the keys and the pointer lead out of the screen.
enum Go {
    Stay,
    Back,
    /// This window goes to a session of this folder (`None`: a new one).
    Open(PathBuf, Option<String>),
    /// This window goes to a new session in its own copy of the project.
    OpenCopy,
}

impl App {
    /// The window's own session, as the list names it.
    pub(crate) fn here(&self) -> Key {
        let workspace = self.session.workspace.as_ref().map(|path| path.display().to_string()).unwrap_or_default();
        Key { workspace, session: self.session.name.clone() }
    }

    pub(crate) fn show_list(&mut self, now: Instant) {
        if self.screen.is_some() {
            return;
        }
        if !self.hub {
            return self.toast(strings().list_unavailable.to_string(), true, now);
        }
        let folder = self.session.workspace.clone().unwrap_or_default();
        match Link::open(&self.argv, &folder) {
            Ok(link) => self.enter_list(Some(link)),
            Err(error) => self.toast(format!("{}: {error}", strings().list_gone), true, now),
        }
    }

    pub(crate) fn enter_list(&mut self, link: Option<(Link, Receiver<Value>)>) {
        self.selection = None;
        self.context = None;
        self.screen = Some(Box::new(Screen::new(link, self.here())));
    }

    /// Back to the window's own session, with what was written to it from the list.
    pub(crate) fn close_list(&mut self) {
        let Some(mut screen) = self.screen.take() else { return };
        self.drop_preview(&mut screen);
        if self.input.is_empty() {
            self.restore_draft(&self.here());
        }
    }

    /// Lets the conversation beside the list go, keeping what was written into it.
    fn drop_preview(&mut self, screen: &mut Screen) {
        screen.flush();
        let Some(mut preview) = screen.preview.take() else { return };
        self.next_image = self.next_image.max(preview.app.next_image);
        let draft = Draft { text: preview.app.input.text.clone(), attachments: std::mem::take(&mut preview.app.attachments) };
        if draft.text.is_empty() {
            self.drafts.remove(&preview.key);
        } else {
            self.drafts.insert(preview.key, draft);
        }
        screen.send(json!({"op": "unwatch"}));
    }

    /// The conversation beside the list becomes the selected session's.
    fn watch_selected(&mut self, screen: &mut Screen) {
        screen.rested = None;
        let wanted = screen.list.selected_row().cloned();
        if screen.preview.as_ref().map(|preview| &preview.key) == wanted.as_ref().map(|row| &row.key) {
            return;
        }
        self.drop_preview(screen);
        let Some(row) = wanted else { return };
        let mut app = App::beside(self.palette, self.start);
        app.session.ready = true;
        app.session.workspace = Some(PathBuf::from(&row.key.workspace));
        app.session.name.clone_from(&row.key.session);
        app.session.title.clone_from(&row.title);
        app.session.model.clone_from(&row.model);
        app.session.effort.clone_from(&row.effort);
        app.pictures = self.pictures;
        app.next_image = self.next_image;
        if let Some(draft) = self.drafts.remove(&row.key) {
            app.input.set(&draft.text);
            app.attachments = draft.attachments;
        }
        screen.ask("watch", &row.key, None);
        screen.preview = Some(Preview { key: row.key, app: Box::new(app), begun: false });
    }

    /// The hub's lines and the clock of the conversation beside the list; true when something
    /// came that should show at once.
    pub(crate) fn poll_list(&mut self, now: Instant) -> bool {
        let Some(mut screen) = self.screen.take() else { return false };
        screen.list.here = self.here();
        let mut events = Vec::new();
        let mut gone = false;
        if let Some((_, lines)) = &screen.link {
            loop {
                match lines.try_recv() {
                    Ok(event) => events.push(event),
                    Err(TryRecvError::Empty) => break,
                    Err(TryRecvError::Disconnected) => {
                        gone = true;
                        break;
                    }
                }
            }
        }
        let answered = events.iter().any(|event| event["type"] == "agents");
        for event in &events {
            self.on_list_event(&mut screen, event, now);
        }
        let selected = screen.list.selected_row().map(|row| row.key.clone());
        if screen.preview.as_ref().map(|preview| &preview.key) != selected.as_ref() {
            match screen.rested {
                Some(since) if now.saturating_duration_since(since) >= REST => self.watch_selected(&mut screen),
                Some(_) => {}
                None if screen.preview.is_none() => self.watch_selected(&mut screen),
                None => screen.rested = Some(now),
            }
        }
        let mut wish = None;
        if let Some(preview) = screen.preview.as_mut() {
            let app = &mut preview.app;
            app.session.tick(now);
            app.fetch_page(now);
            app.prepare_dialog();
            self.quit |= app.quit;
            wish = app.wish.take().map(|wish| (preview.key.workspace.clone(), wish));
        }
        screen.flush();
        self.screen = Some(screen);
        match wish {
            Some((folder, Wish::Move(session))) => self.follow(Go::Open(PathBuf::from(folder), session), now),
            Some((_, Wish::List)) => self.follow(Go::Back, now),
            None => {}
        }
        if gone {
            self.close_list();
            self.toast(strings().list_gone.to_string(), true, now);
        }
        answered
    }

    fn on_list_event(&mut self, screen: &mut Screen, event: &Value, now: Instant) {
        match event.get("type").and_then(Value::as_str) {
            Some("agents") => {
                let woke = screen.list.update(event);
                // A session opened since is followed live from now on.
                if screen.preview.as_ref().is_some_and(|preview| woke.contains(&preview.key)) {
                    self.drop_preview(screen);
                    self.watch_selected(screen);
                }
            }
            Some("watching") if screen.matches(event) => {
                if let Some(preview) = screen.preview.as_mut() {
                    preview.begun = true;
                }
            }
            Some("watched") if screen.matches(event) => {
                if let (Some(preview), Some(told)) = (screen.preview.as_mut().filter(|preview| preview.begun), event.get("event")) {
                    preview.app.on_core(told, now);
                }
            }
            Some("agents_error") => self.toast(event["message"].as_str().unwrap_or("").to_string(), true, now),
            _ => {}
        }
    }

    /// A key, a paste or the pointer while the list is on screen.
    pub(crate) fn list_input(&mut self, event: Event, now: Instant) {
        let Some(mut screen) = self.screen.take() else { return };
        let go = match event {
            Event::Key(key) if key.kind != KeyEventKind::Release => self.list_key(&mut screen, key, now),
            Event::Paste(text) => self.list_paste(&mut screen, text, now),
            Event::Mouse(mouse) => self.list_mouse(&mut screen, mouse, now),
            _ => Go::Stay,
        };
        screen.flush();
        self.screen = Some(screen);
        self.follow(go, now);
    }

    fn follow(&mut self, go: Go, now: Instant) {
        match go {
            Go::Stay => {}
            Go::Back => self.close_list(),
            Go::OpenCopy => {
                self.close_list();
                self.move_to(self.session.workspace.clone().unwrap_or_default(), None, now);
                self.copy_when_ready = true;
            }
            Go::Open(folder, session) => {
                self.close_list();
                let here = self.here();
                let same = session.as_deref() == Some(here.session.as_str()) && folder == Path::new(&here.workspace);
                if !same || self.core_error.is_some() {
                    self.move_to(folder, session, now);
                }
            }
        }
    }

    fn list_paste(&mut self, screen: &mut Screen, text: String, now: Instant) -> Go {
        if screen.preview.is_none() {
            self.watch_selected(screen);
        }
        if let Some(preview) = screen.preview.as_mut() {
            screen.writing = true;
            preview.app.on_event(Event::Paste(text), now);
        }
        Go::Stay
    }

    fn list_key(&mut self, screen: &mut Screen, key: KeyEvent, now: Instant) -> Go {
        self.last_key = now;
        let ctrl = key.modifiers.contains(KeyModifiers::CONTROL);
        match key.code {
            KeyCode::Char('n') if ctrl => return Go::Open(self.session.workspace.clone().unwrap_or_default(), None),
            // While writing it deletes a word, as everywhere.
            KeyCode::Char('w') if ctrl && !screen.writing => return Go::OpenCopy,
            KeyCode::Char('p') if ctrl => {
                screen.pin();
                return Go::Stay;
            }
            KeyCode::Char('x') if ctrl => {
                if screen.stop() {
                    self.toast(strings().stopped.to_string(), false, now);
                }
                return Go::Stay;
            }
            _ => {}
        }
        if screen.writing {
            return self.writing_key(screen, key, now);
        }
        match key.code {
            KeyCode::Esc => return Go::Back,
            KeyCode::Char('c' | 'd') if ctrl => return Go::Back,
            KeyCode::Up => screen.list.step(-1),
            KeyCode::Down => screen.list.step(1),
            KeyCode::Home => screen.list.step(isize::MIN / 2),
            KeyCode::End => screen.list.step(isize::MAX / 2),
            KeyCode::PageUp | KeyCode::PageDown => {
                if let Some(preview) = screen.preview.as_mut() {
                    preview.app.on_event(Event::Key(key), now);
                }
            }
            KeyCode::Right | KeyCode::Tab => self.turn_to_conversation(screen),
            KeyCode::Enter => match screen.list.selected.clone() {
                Some(Selected::More) => screen.send(json!({"op": "more"})),
                Some(Selected::Session(key)) => return Go::Open(PathBuf::from(key.workspace), Some(key.session)),
                None => {}
            },
            // Writing needs no key of its own: the first letter starts the message. A waiting question
            // is only turned to, so one stray key never answers it.
            KeyCode::Char(_) if !ctrl && !key.modifiers.contains(KeyModifiers::ALT) => {
                self.turn_to_conversation(screen);
                if let Some(preview) = screen.preview.as_mut().filter(|preview| preview.app.session.asks.is_empty()) {
                    preview.app.on_event(Event::Key(key), now);
                }
            }
            _ => {}
        }
        Go::Stay
    }

    /// The keys go to the conversation beside the list, which is the selected session's by now.
    fn turn_to_conversation(&mut self, screen: &mut Screen) {
        self.watch_selected(screen);
        screen.writing = screen.preview.is_some();
    }

    /// Keys while writing into a session from the list. They are Space's own, except that
    /// Esc, ← and Ctrl+C with nothing left to close lead back to the list: they never stop
    /// another session's work, which has Ctrl+X.
    fn writing_key(&mut self, screen: &mut Screen, key: KeyEvent, now: Instant) -> Go {
        let Some(preview) = screen.preview.as_mut() else {
            screen.writing = false;
            return Go::Stay;
        };
        let app = &mut preview.app;
        app.prepare_dialog();
        let ctrl = key.modifiers.contains(KeyModifiers::CONTROL);
        let over = app.viewer.is_some() || app.context.is_some() || app.btw.panel().is_some();
        let back = match key.code {
            KeyCode::Esc => !over && app.menu().is_empty() && !(app.input.shell && app.input.is_empty()),
            KeyCode::Char('c') if ctrl => !over && app.selection.is_none() && app.session.asks.is_empty() && app.input.is_empty(),
            KeyCode::Tab => app.menu().is_empty() && app.session.asks.is_empty() && app.input.is_empty(),
            KeyCode::Left if key.modifiers.is_empty() => app.left_is_free(),
            _ => false,
        };
        if back {
            screen.writing = false;
            return Go::Stay;
        }
        app.on_event(Event::Key(key), now);
        app.prepare_dialog();
        Go::Stay
    }

    fn list_mouse(&mut self, screen: &mut Screen, mouse: MouseEvent, now: Instant) -> Go {
        let at = Position { x: mouse.column, y: mouse.row };
        let pressed = matches!(mouse.kind, MouseEventKind::Down(MouseButton::Left));
        let over_talk = screen.talk.is_some_and(|area| area.contains(at));
        // The row over the conversation leads back to the list where it stands alone.
        if pressed && self.hit_at(at.x, at.y) == Some(Hit::Back) {
            screen.writing = false;
            return Go::Stay;
        }
        if over_talk {
            self.mouse = None;
            if let Some(preview) = screen.preview.as_mut() {
                screen.writing |= pressed;
                preview.app.on_event(Event::Mouse(mouse), now);
            }
            return Go::Stay;
        }
        self.mouse = Some((mouse.column, mouse.row));
        if let Some(preview) = screen.preview.as_mut() {
            preview.app.mouse = None;
        }
        match mouse.kind {
            MouseEventKind::ScrollUp => screen.list.step(-1),
            MouseEventKind::ScrollDown => screen.list.step(1),
            MouseEventKind::Down(MouseButton::Left) => return self.list_click(screen, at),
            _ => {}
        }
        Go::Stay
    }

    /// A click selects a session; a second one on it opens it in this window.
    fn list_click(&mut self, screen: &mut Screen, at: Position) -> Go {
        let Some(Hit::Session(index)) = self.hit_at(at.x, at.y) else { return Go::Stay };
        let Some(choice) = screen.shown.get(index).cloned() else { return Go::Stay };
        let again = !screen.writing && screen.list.selected.as_ref() == Some(&choice);
        screen.writing = false;
        screen.list.selected = Some(choice.clone());
        match choice {
            Selected::More => screen.send(json!({"op": "more"})),
            Selected::Session(key) if again => return Go::Open(PathBuf::from(key.workspace), Some(key.session)),
            Selected::Session(_) => {}
        }
        Go::Stay
    }

    // ---- drawing ----

    pub(crate) fn draw_list_screen(&mut self, frame: &mut Frame) {
        let Some(mut screen) = self.screen.take() else { return };
        let now = Instant::now();
        let area = frame.area();
        let t = now.saturating_duration_since(self.start).as_secs_f32();
        let palette = self.palette;
        self.hits.clear();
        self.block_hits.clear();
        self.input_area = None;
        self.chat_area = None;
        self.winter.draw_backdrop(frame.buffer_mut(), area, now, &palette, &mut self.field, t, self.focused);
        self.ring.advance(now);
        let wide = area.width >= SIDE_BY_SIDE;
        let panel = if area.width >= 130 { PANEL } else { NARROW_PANEL };
        let (list, talk) = match (wide, screen.writing) {
            (true, _) => (Some(Rect { width: panel, ..area }), Some(Rect { x: area.x + panel, width: area.width - panel, ..area })),
            (false, true) => (None, Some(area)),
            (false, false) => (Some(area), None),
        };
        screen.talk = talk;
        // All of this screen is read, the list as much as the conversation: the whole picture steps back.
        self.winter.shade(frame.buffer_mut(), area, now);
        let cursor = talk.and_then(|talk| self.draw_talk(frame.buffer_mut(), talk, &mut screen, !wide, now));
        if let Some(list) = list {
            self.draw_sessions(frame.buffer_mut(), list, &mut screen, wide);
        }
        self.toasts(frame.buffer_mut(), talk.unwrap_or(area), now);
        self.hover(frame.buffer_mut());
        let cursor = cursor.filter(|_| screen.writing);
        self.winter.show_through_at_cursor(frame.buffer_mut(), palette.black, cursor, palette.white);
        if let Some(position) = cursor {
            frame.set_cursor_position(position);
        }
        self.screen = Some(screen);
    }

    fn draw_talk(&mut self, buf: &mut Buffer, area: Rect, screen: &mut Screen, alone: bool, now: Instant) -> Option<Position> {
        let column = areas(area, 3, false, 0, false).chat;
        let preview = screen.preview.as_mut()?;
        preview.app.focused = self.focused;
        preview.app.beside = Some(crate::app::Beside { focused: screen.writing });
        preview.app.prepare_dialog();
        let cursor = preview.app.draw_area(buf, area, now);
        let row = screen.list.row(&preview.key)?;
        // The whole row is the header's: a star beside the title would read as a mark of its state.
        if !self.winter.shows_landscape() {
            fill(buf, Rect { height: 1, ..area }, Style::default().bg(self.palette.black));
        }
        self.talk_header(buf, Rect { y: area.y, height: 1, ..column }, &preview.app, row, alone);
        cursor
    }

    /// Whose conversation this is: title and folder, and its state at the right edge.
    fn talk_header(&mut self, buf: &mut Buffer, area: Rect, app: &App, row: &Row, alone: bool) {
        let p = self.palette;
        let ground = if self.winter.shows_landscape() { Style::default() } else { Style::default().bg(p.black) };
        let s = strings();
        let (state, color) = match row.state {
            State::NeedsYou => (s.state_waits, p.orange),
            State::Working => (s.state_working, p.white),
            State::Ready => (s.state_ready, p.gray),
            State::Inactive => (s.state_inactive, p.gray),
        };
        let back = if alone { "← " } else { "" };
        if alone {
            self.hits.push((Rect { width: 2, ..area }, Hit::Back));
        }
        let right = state.width() as u16;
        let room = usize::from(area.width.saturating_sub(right + 2));
        let title = if app.session.title.is_empty() { s.list_untitled } else { app.session.title.as_str() };
        let title = fit(&format!("{back}{}", one_line(title)), room, false);
        put(buf, area.x, area.y, &title, room, ground.fg(p.white).add_modifier(Modifier::BOLD));
        let used = title.width() + 3;
        if used + 8 < room {
            let folder = fit(&shown_folder(&row.key.workspace), room - used, true);
            put(buf, area.x + used as u16, area.y, &folder, room - used, ground.fg(p.gray));
        }
        if right < area.width {
            put(buf, area.right() - right, area.y, state, usize::from(right), ground.fg(color));
        }
    }

    fn draw_sessions(&mut self, buf: &mut Buffer, area: Rect, screen: &mut Screen, panel: bool) {
        let p = self.palette;
        let inner = if panel {
            // Over the landscape the list has no ground of its own: what it painted black would
            // show the picture at full strength again, not the shaded one.
            if !self.winter.shows_landscape() {
                fill(buf, area, Style::default().bg(p.black));
            }
            for y in area.top()..area.bottom() {
                put(buf, area.right() - 1, y, glyphs().line_v, 1, Style::default().fg(p.faint));
            }
            Rect::new(area.x + 2, area.y + 1, area.width.saturating_sub(4), area.height.saturating_sub(2))
        } else {
            let width = area.width.saturating_sub(4).min(ALONE);
            Rect::new(area.x + (area.width - width) / 2, area.y + 1, width, area.height.saturating_sub(2))
        };
        if inner.width < 12 || inner.height < 4 {
            return;
        }
        let hints = hint_rows(&self.hints(screen), usize::from(inner.width));
        let hints_top = inner.bottom().saturating_sub(hints.len() as u16);
        for (n, hint) in hints.iter().enumerate() {
            put(buf, inner.x, hints_top + n as u16, hint, usize::from(inner.width), Style::default().fg(p.gray));
        }
        // A row stays free above the keys for the count of what is below.
        let body = Rect { height: hints_top.saturating_sub(inner.y + 1), ..inner };
        screen.shown = screen.list.choices();
        let rows = self.list_rows(screen, usize::from(body.width));
        if rows.is_empty() {
            if screen.list.choices().is_empty() {
                put(buf, body.x, body.y, strings().list_empty, usize::from(body.width), Style::default().fg(p.gray));
            }
            return;
        }
        let height = usize::from(body.height);
        screen.first = scrolled(&rows, screen.first, height);
        for (row, y) in rows.iter().skip(screen.first).zip(body.top()..body.bottom()) {
            self.draw_row(buf, Rect { y, height: 1, ..body }, row, screen.writing);
        }
        let hidden = |rows: &[ListRow]| rows.iter().filter(|row| row.title).count();
        let count = |buf: &mut Buffer, y: u16, text: &str, n: usize| {
            if n > 0 {
                put(buf, body.x + TITLE_AT, y, &text.replace("{n}", &n.to_string()), usize::from(body.width), Style::default().fg(p.gray));
            }
        };
        count(buf, inner.y - 1, strings().list_above, hidden(&rows[..screen.first]));
        count(buf, body.bottom(), strings().list_below, hidden(&rows[rows.len().min(screen.first + height)..]));
    }

    /// The keys that do something now.
    fn hints(&self, screen: &Screen) -> Vec<&'static str> {
        let s = strings();
        let stop = screen.running().map(|_| s.key_stop);
        if screen.writing {
            return std::iter::once(s.key_to_list).chain(stop).collect();
        }
        let asks = screen.preview.as_ref().is_some_and(|preview| !preview.app.session.asks.is_empty());
        let mut keys = vec![s.key_open, if asks { s.key_answer } else { s.key_write }, s.key_new, s.key_new_copy];
        if let Some(row) = screen.list.selected_row() {
            keys.push(if row.pinned { s.key_unpin } else { s.key_pin });
        }
        keys.extend(stop);
        keys.push(s.key_back);
        keys
    }

    fn list_rows(&self, screen: &Screen, width: usize) -> Vec<ListRow> {
        let p = self.palette;
        let s = strings();
        let now = SystemTime::now().duration_since(UNIX_EPOCH).map_or(0.0, |elapsed| elapsed.as_secs_f64());
        let mut rows: Vec<ListRow> = Vec::new();
        let mut index = 0;
        for entry in screen.list.entries() {
            match entry {
                Entry::Heading(section) => {
                    if !rows.is_empty() {
                        rows.push(ListRow::plain(Line::default(), None));
                    }
                    rows.push(ListRow::plain(self.heading(&section, width), None));
                }
                Entry::Session(row) => {
                    let selected = screen.list.selected == Some(Selected::Session(row.key.clone()));
                    let label = label_of(row, &screen.list.here, now);
                    rows.push(self.title_row(row, &label, width, index, selected));
                    let room = width.saturating_sub(usize::from(TITLE_AT));
                    for line in under(row, room, p.white, p.gray) {
                        rows.push(ListRow { selected, ..ListRow::plain(indented(line), Some(index)) });
                    }
                    index += 1;
                }
                Entry::More => {
                    let selected = screen.list.selected == Some(Selected::More);
                    rows.push(ListRow::plain(Line::default(), None));
                    let text = fit(&format!("{}{}", s.list_older, glyphs().ellipsis), width.saturating_sub(2), false);
                    let line = indented(Line::styled(text, Style::default().fg(p.gray)));
                    rows.push(ListRow { selected, title: true, ..ListRow::plain(line, Some(index)) });
                    index += 1;
                }
            }
        }
        rows
    }

    fn heading(&self, section: &Section, width: usize) -> Line<'static> {
        let p = self.palette;
        let s = strings();
        let bold = Style::default().fg(p.white).add_modifier(Modifier::BOLD);
        let (text, style) = match section {
            Section::Pinned => (s.list_pinned.to_string(), bold),
            Section::Waiting => (s.list_waiting.to_string(), bold.fg(p.orange)),
            Section::Working => (s.list_working.to_string(), bold),
            Section::Project(folder) => (shown_folder(folder), Style::default().fg(p.gray)),
        };
        Line::styled(fit(&text, width, matches!(section, Section::Project(_))), style)
    }

    /// `? Title of the session        label`
    fn title_row(&self, row: &Row, label: &str, width: usize, index: usize, selected: bool) -> ListRow {
        let p = self.palette;
        let g = glyphs();
        let (mark, color) = match row.state {
            State::NeedsYou => ("?", p.orange),
            // The ring is drawn over this place, turning.
            State::Working => (" ", p.orange),
            _ if row.unseen => (g.done, p.added),
            State::Ready => ("·", p.gray),
            State::Inactive => (" ", p.gray),
        };
        let room = width.saturating_sub(usize::from(TITLE_AT));
        // The label gives way to the title on a narrow list.
        let label = fit(label, room / 3, false);
        let title = if row.title.trim().is_empty() { strings().list_untitled.to_string() } else { one_line(&row.title) };
        let title = if row.worktree { format!("{title} · worktree") } else { title };
        let title = fit(&title, room.saturating_sub(label.width() + 2), false);
        let gap = " ".repeat(room.saturating_sub(title.width() + label.width()));
        let ink = if row.state == State::Inactive { p.gray } else { p.white };
        let line = Line::from(vec![
            Span::styled(format!("{mark} "), Style::default().fg(color).add_modifier(Modifier::BOLD)),
            Span::styled(title, Style::default().fg(ink)),
            Span::raw(gap),
            Span::styled(label, Style::default().fg(p.gray)),
        ]);
        ListRow { line, choice: Some(index), title: true, selected, ring: row.state == State::Working }
    }

    fn draw_row(&mut self, buf: &mut Buffer, area: Rect, row: &ListRow, writing: bool) {
        let p = self.palette;
        let chosen = row.selected && row.title && !writing;
        // The bar reaches a cell past the row on each side.
        let bar = Rect { x: area.x.saturating_sub(1), width: area.width + 2, ..area }.intersection(buf.area);
        if chosen {
            // The backdrop's own blocks and stars would be inverted into the bar.
            fill(buf, bar, Style::default());
        }
        buf.set_line(area.x, area.y, &row.line, area.width);
        if row.ring {
            self.ring.draw(buf, area.x, area.y, &p);
        }
        if let Some(index) = row.choice {
            self.hits.push((area, Hit::Session(index)));
        }
        if !(row.selected && row.title) {
            return;
        }
        if writing {
            // The keys are in the conversation: the list only shows where they came from.
            put(buf, area.x.saturating_sub(2), area.y, glyphs().pointer, 1, Style::default().fg(p.white));
            for x in area.x + TITLE_AT..area.right() {
                buf[(x, area.y)].modifier.insert(Modifier::BOLD);
            }
            return;
        }
        // As Space's command list and its dialogs mark the chosen row.
        for x in bar.left()..bar.right() {
            let cell = &mut buf[(x, area.y)];
            cell.set_fg(p.black);
            cell.set_bg(p.white);
        }
    }
}

/// A row of the list as it is drawn.
struct ListRow {
    line: Line<'static>,
    /// Which choice a click on it selects.
    choice: Option<usize>,
    /// The first row of a choice.
    title: bool,
    selected: bool,
    ring: bool,
}

impl ListRow {
    fn plain(line: Line<'static>, choice: Option<usize>) -> ListRow {
        ListRow { line, choice, title: false, selected: false, ring: false }
    }
}

/// The first row to draw: the selected session stays whole on screen, with the heading over it
/// when it is the first of its group.
fn scrolled(rows: &[ListRow], first: usize, height: usize) -> usize {
    let Some(start) = rows.iter().position(|row| row.selected) else { return first.min(rows.len().saturating_sub(height)) };
    let end = start + rows[start..].iter().take_while(|row| row.selected).count();
    // Headings and the gap before them come along.
    let top = start - rows[..start].iter().rev().take_while(|row| row.choice.is_none()).count();
    let mut first = first;
    if end > first + height {
        first = end - height;
    }
    if top < first {
        first = top;
    }
    // A selection taller than the screen keeps its title.
    first.max((start + 1).saturating_sub(height)).min(rows.len().saturating_sub(height))
}

fn indented(line: Line<'static>) -> Line<'static> {
    let mut spans = vec![Span::raw(" ".repeat(usize::from(TITLE_AT)))];
    // The colour may be the line's, not its spans'; lost, the words take the backdrop's and vanish into it.
    let style = line.style;
    spans.extend(line.spans.into_iter().map(|span| Span::styled(span.content, style.patch(span.style))));
    Line::from(spans)
}

/// What stands under a title: the question a session waits with, or what it is doing.
fn under(row: &Row, width: usize, white: ratatui::style::Color, gray: ratatui::style::Color) -> Vec<Line<'static>> {
    match row.state {
        State::NeedsYou => {
            let style = Style::default().fg(white);
            let mut lines = wrap(&[(one_line(&row.question), style)], width, &[], &[]);
            if lines.len() > QUESTION_ROWS {
                lines.truncate(QUESTION_ROWS);
                let last: String = lines[QUESTION_ROWS - 1].spans.iter().map(|span| span.content.as_ref()).collect();
                lines[QUESTION_ROWS - 1] = Line::styled(fit(&format!("{last}{}", glyphs().ellipsis), width, false), style);
            }
            lines.retain(|line| line.width() > 0);
            lines
        }
        State::Working => vec![Line::styled(fit(&one_line(&doing_words(&row.doing)), width, false), Style::default().fg(gray))],
        State::Ready | State::Inactive => Vec::new(),
    }
}

/// What a session does, in Kvist's own words about it where it gave them (a command's purpose).
fn doing_words(doing: &Value) -> String {
    let s = strings();
    let text = |key: &str| doing.get(key).and_then(Value::as_str).unwrap_or("").trim();
    match text("kind") {
        "" => s.doing_working.to_string(),
        "thinking" => s.thinking.to_string(),
        "answer" => s.doing_answer.to_string(),
        "skill" if doing.get("name").is_none() => s.doing_skill.replace("{name}", text("target")),
        _ => view_label(doing, s.russian),
    }
}

/// At the right of a title: that it is this window's, else its folder for one that waits or works
/// elsewhere, else how long it has rested.
fn label_of(row: &Row, here: &Key, now: f64) -> String {
    if row.key == *here {
        return strings().list_here.to_string();
    }
    let resting = matches!(row.state, State::Ready | State::Inactive);
    if (!resting || row.pinned) && row.key.workspace != here.workspace {
        let folder = Path::new(&row.key.workspace).file_name().and_then(|name| name.to_str());
        return folder.unwrap_or(&row.key.workspace).to_string();
    }
    if resting { age(now - row.updated) } else { String::new() }
}

fn age(seconds: f64) -> String {
    let s = strings();
    let minutes = (seconds.max(0.0) / 60.0) as u64;
    match minutes {
        0 => s.age_now.to_string(),
        1..60 => s.age_minutes.replace("{n}", &minutes.to_string()),
        60..1440 => s.age_hours.replace("{n}", &(minutes / 60).to_string()),
        _ => s.age_days.replace("{n}", &(minutes / 1440).to_string()),
    }
}

/// A folder as a person writes it: the home folder is `~`.
fn shown_folder(folder: &str) -> String {
    let home = std::env::var("HOME").ok().filter(|home| !home.is_empty());
    match home.and_then(|home| Path::new(folder).strip_prefix(home).ok().map(|rest| rest.display().to_string())) {
        Some(rest) if rest.is_empty() => "~".to_string(),
        Some(rest) => format!("~/{rest}"),
        None => folder.to_string(),
    }
}

/// Titles and questions come from a model: one line, nothing that moves the cursor.
fn one_line(text: &str) -> String {
    text.split(|c: char| c.is_control() || c == ' ').filter(|word| !word.is_empty()).collect::<Vec<_>>().join(" ")
}

/// The key hints in as few rows as they fit, never cutting one in two.
fn hint_rows(hints: &[&str], width: usize) -> Vec<String> {
    let mut rows: Vec<String> = Vec::new();
    for hint in hints {
        match rows.last_mut() {
            Some(row) if row.width() + 3 + hint.width() <= width => {
                row.push_str(" · ");
                row.push_str(hint);
            }
            _ => rows.push(fit(hint, width, false)),
        }
    }
    rows
}


#[cfg(test)]
#[path = "sessions_view_tests.rs"]
mod tests;
