// The helpers' picker and a helper's own session on screen, adapted from
// OpenCode's subagent composer (MIT License, Copyright (c) 2025 opencode; see
// ../THIRD_PARTY.md), `packages/tui/src` of OpenCode 2.4.4:
//   routes/session/composer/subagents-tab.tsx  the list, its filter and keys
//   routes/session/composer/index.tsx          the panel in the input's place
//   routes/session/index.tsx                   a child session, Esc back to its parent
// A Kvist helper's session is its journal, read with `--session-op history`.

use std::sync::mpsc::Receiver;
use std::time::{Duration, Instant};

use crossterm::event::{KeyCode, KeyEvent, KeyModifiers};
use ratatui::buffer::Buffer;
use ratatui::layout::Rect;
use ratatui::style::{Modifier, Style};
use serde_json::{Value, json};
use unicode_width::UnicodeWidthStr;

use crate::app::App;
use crate::chat;
use crate::core::History;
use crate::glyphs::glyphs;
use crate::palette::Palette;
use crate::sidebar::{fit, money, tokens};
use crate::state::{Agent, HelperState, Item, Session, titlecase};
use crate::strings::strings;
use crate::view::{Hit, Hits, fill, put};

/// Rows of the list at most, as OpenCode's `maxHeight={5}`.
const ROWS: usize = 5;
/// How often a working helper's journal is read again.
const FOLLOW: Duration = Duration::from_secs(1);

/// The picker, open in the input's place.
pub struct Helpers {
    /// The chosen row of the list.
    pub selected: usize,
    /// The list shows the helpers still at work, else the ones that are over.
    pub active: bool,
    /// The helper whose session is on screen in the conversation's place.
    pub child: Option<Child>,
}

/// A helper's own session on screen.
pub struct Child {
    /// The helper's service session.
    pub name: String,
    pub session: Session,
    /// The journal's last event applied.
    seq: u64,
    reply: Option<Receiver<Result<(History, u64), String>>>,
    asked: Option<Instant>,
    /// The request in flight was made after the helper was over, so it reads to the end.
    last: bool,
    /// Read to its end: nothing more will come.
    complete: bool,
    /// Where the conversation was scrolled to, for the way back.
    parent_scroll: usize,
}

impl Child {
    fn new(name: &str, parent_scroll: usize) -> Child {
        Child { name: name.to_string(), session: Session::new(), seq: 0, reply: None, asked: None, last: false, complete: false, parent_scroll }
    }

    /// Applies a page of the journal; its events are the same ones a live session is built from.
    fn take(&mut self, page: &History, seq: u64, now: Instant) {
        // The journal's events go before the thought still being written.
        self.session.drop_live_thought();
        for event in &page.events {
            // A journal holds no dialogs that are still open.
            if event.get("type").and_then(Value::as_str) != Some("input_request") {
                self.session.apply(event, now, strings().russian);
            }
        }
        self.seq = self.seq.max(seq);
        if page.has_more {
            self.asked = None;
        } else if self.last {
            self.complete = true;
        }
    }
}

impl Helpers {
    /// The helpers the list shows, oldest first. The one on screen stays in it whatever its state:
    /// OpenCode drops a subagent that finishes while you read it, which leaves an empty list.
    pub fn listed<'a>(&self, session: &'a Session) -> Vec<&'a Agent> {
        let open = self.child.as_ref().map(|child| child.name.as_str());
        session.agents().filter(|agent| agent.state.active() == self.active || open == Some(agent.session.as_str())).collect()
    }
}

/// What the conversation's place shows: a helper's session while one is open.
pub fn shown<'a>(main: &'a Session, helpers: &'a Option<Helpers>) -> &'a Session {
    helpers.as_ref().and_then(|h| h.child.as_ref()).map_or(main, |child| &child.session)
}

pub fn shown_mut<'a>(main: &'a mut Session, helpers: &'a mut Option<Helpers>) -> &'a mut Session {
    helpers.as_mut().and_then(|h| h.child.as_mut()).map_or(main, |child| &mut child.session)
}

impl App {
    /// `↓` or the footer's count: opens the picker, or closes what is open.
    pub fn toggle_helpers(&mut self) {
        if self.helpers.is_some() {
            return self.leave_helpers();
        }
        if self.session.agents().next().is_none() {
            return;
        }
        // A helper's journal is read by its session's own core, which the list's conversation has none of.
        if self.beside.is_some() {
            return self.toast(strings().list_open_first.to_string(), true, Instant::now());
        }
        // With nobody at work the list would open empty, so it opens on those that are over.
        let active = self.session.agents().any(|agent| agent.state.active());
        self.helpers = Some(Helpers { selected: 0, active, child: None });
        self.selection = None;
    }

    /// Shows a helper's own session in the conversation's place, the picker under it.
    pub fn open_helper(&mut self, name: &str, now: Instant) {
        if self.beside.is_some() {
            return self.toast(strings().list_open_first.to_string(), true, now);
        }
        let Some(agent) = self.session.agent(name) else { return };
        let active = agent.state.active();
        let open = self.helpers.as_ref().and_then(|h| h.child.as_ref());
        let parent_scroll = open.map_or(self.scroll, |child| child.parent_scroll);
        let mut helpers = Helpers { selected: 0, active, child: Some(Child::new(name, parent_scroll)) };
        helpers.selected = helpers.listed(&self.session).iter().position(|a| a.session == name).unwrap_or(0);
        self.helpers = Some(helpers);
        self.show_from(0);
        self.follow_helper(now);
    }

    /// Esc: from a helper's session back to the conversation, else the picker closes.
    pub fn leave_helpers(&mut self) {
        let Some(child) = self.helpers.take().and_then(|h| h.child) else { return };
        self.show_from(child.parent_scroll);
    }

    /// The conversation's place now shows another session.
    fn show_from(&mut self, scroll: usize) {
        self.scroll = scroll;
        self.selection = None;
        self.layout_key = (u64::MAX, 0, 0, 0);
    }

    /// The picker's keys, OpenCode's `composer.subagent.*`.
    pub fn helpers_key(&mut self, key: KeyEvent, now: Instant) {
        let ctrl = key.modifiers.contains(KeyModifiers::CONTROL);
        let Some(helpers) = self.helpers.as_mut() else { return };
        let (count, at, chosen) = {
            let listed = helpers.listed(&self.session);
            let at = helpers.selected.min(listed.len().saturating_sub(1));
            let chosen = listed.get(at).map(|a| (a.session.clone(), a.id.clone(), a.state.active()));
            (listed.len(), at, chosen)
        };
        match key.code {
            KeyCode::Esc => self.leave_helpers(),
            KeyCode::Up if at == 0 => self.leave_helpers(),
            KeyCode::Up => helpers.selected = at - 1,
            KeyCode::Down if count > 0 => helpers.selected = (at + 1) % count,
            KeyCode::Enter => {
                if let Some((name, _, _)) = chosen {
                    self.open_helper(&name, now);
                }
            }
            KeyCode::Char('a') if ctrl => {
                helpers.active = !helpers.active;
                helpers.selected = 0;
            }
            KeyCode::Char('d') if ctrl => {
                if let Some((_, id, true)) = chosen {
                    self.send(&json!({"type": "helper_stop", "agent_id": id}), now);
                }
            }
            KeyCode::PageUp => self.scroll += 10,
            KeyCode::PageDown => self.scroll = self.scroll.saturating_sub(10),
            KeyCode::End if ctrl => self.scroll = 0,
            KeyCode::Home if ctrl => self.scroll = usize::MAX / 2,
            // The picker stands in the input's place; typing gives the input back.
            KeyCode::Char(_) if !ctrl && helpers.child.is_none() => {
                self.leave_helpers();
                self.write_key(key, now);
            }
            _ => {}
        }
    }

    /// A click on the picker's row.
    pub fn open_listed(&mut self, row: usize, now: Instant) {
        let Some(helpers) = &self.helpers else { return };
        let Some(name) = helpers.listed(&self.session).get(row).map(|agent| agent.session.clone()) else { return };
        self.open_helper(&name, now);
    }

    /// Reads what the shown helper's journal gained: once a second while it works, then once to its end.
    pub fn follow_helper(&mut self, now: Instant) {
        let Some(child) = self.helpers.as_mut().and_then(|h| h.child.as_mut()) else { return };
        let agent = self.session.agent(&child.name);
        let working = agent.is_some_and(|agent| agent.state.active());
        let thought = agent.filter(|_| working).map(|agent| agent.thought.clone()).unwrap_or_default();
        let mut failure = None;
        if let Some(reply) = child.reply.as_ref().and_then(|rx| rx.try_recv().ok()) {
            child.reply = None;
            match reply {
                Ok((page, seq)) => {
                    child.take(&page, seq, now);
                    if !child.session.role.is_empty() {
                        self.session.set_role(&child.name, &child.session.role);
                    }
                }
                // A helper just started may have no session yet: while it works the next read tries again.
                Err(error) if child.last => {
                    child.complete = true;
                    failure = Some(error);
                }
                Err(_) => {}
            }
        }
        // A thought just ended: read it from the journal now rather than in a second.
        if thought.is_empty() && matches!(child.session.items.last(), Some(Item::Thought { seconds: None, .. })) {
            child.asked = None;
        }
        child.session.set_live_thought(&thought);
        let due = child.asked.is_none_or(|at| now.saturating_duration_since(at) >= FOLLOW);
        if !child.complete && child.reply.is_none() && due && let Some(core) = &self.core {
            child.reply = Some(core.history_after(&child.name, child.seq));
            child.asked = Some(now);
            child.last = !working;
        }
        if let Some(error) = failure {
            self.toast(error, true, now);
        }
    }
}

/// Rows the panel wants: its list, the title, the keys and the blank rows around them.
pub fn height(listed: usize) -> u16 {
    listed.clamp(1, ROWS) as u16 + 6
}

/// OpenCode's composer: a raised panel with a bar down its left, the list and its keys.
pub fn draw_panel(buf: &mut Buffer, area: Rect, helpers: &Helpers, session: &Session, p: &Palette, hits: &mut Hits) {
    let s = strings();
    if area.width < 8 || area.height < 3 {
        return;
    }
    let ground = Style::default().bg(p.raised);
    fill(buf, area, ground);
    for y in area.top()..area.bottom() {
        put(buf, area.x, y, glyphs().thought, 1, ground.fg(p.faint));
    }
    let listed = helpers.listed(session);
    // On a short screen the blank rows give way first.
    let roomy = area.height >= height(listed.len());
    let gap = u16::from(roomy);
    let x = area.x + 2;
    let width = usize::from(area.width - 4);
    let mut y = area.y + gap;
    put(buf, x, y, s.helpers, width, ground.fg(p.white).add_modifier(Modifier::BOLD));
    let esc = Rect::new(area.right().saturating_sub(5), y, 3, 1);
    put(buf, esc.x, y, "esc", 3, ground.fg(p.gray));
    hits.push((esc, Hit::Leave));
    y += 1 + gap;
    let rows = usize::from(area.height.saturating_sub(2 + 3 * gap)).clamp(1, ROWS);
    let at = helpers.selected.min(listed.len().saturating_sub(1));
    if listed.is_empty() {
        let none = if helpers.active { s.no_active_helpers } else { s.no_inactive_helpers };
        put(buf, x, y, none, width, ground.fg(p.gray));
        y += 1;
    }
    for (n, agent) in listed.iter().enumerate().skip((at + 1).saturating_sub(rows)).take(rows) {
        let current = helpers.child.as_ref().is_some_and(|child| child.name == agent.session);
        let (fg, bg) = match (n == at, current) {
            (true, _) => (p.black, p.white),
            (false, true) => (p.white, p.hover),
            (false, false) => (p.white, p.raised),
        };
        let row = Rect::new(area.x + 1, y, area.width - 1, 1);
        fill(buf, row, Style::default().bg(bg));
        let status = match agent.state {
            HelperState::Running => s.running,
            HelperState::Paused => s.paused,
            _ => "",
        };
        let room = width.saturating_sub(status.width() + 1);
        let label = fit(&format!("{}: {}", titlecase(&agent.role), agent.task.lines().next().unwrap_or("")), room, false);
        let style = Style::default().fg(fg).bg(bg);
        let bold = if n == at { style.add_modifier(Modifier::BOLD) } else { style };
        put(buf, x, y, &label, room, bold);
        let status_style = if n == at { style } else { style.fg(p.gray) };
        put(buf, area.right().saturating_sub(status.width() as u16 + 2), y, status, status.width(), status_style);
        hits.push((row, Hit::Helper(n)));
        y += 1;
    }
    y += gap;
    let stoppable = listed.get(at).is_some_and(|agent| agent.state.active());
    let show = if helpers.active { s.show_inactive } else { s.show_active };
    let mut keys = vec![(show, "ctrl+a")];
    if stoppable {
        keys.insert(0, (s.interrupt, "ctrl+d"));
    }
    let end = area.right().saturating_sub(2);
    let mut hx = x;
    for (label, key) in keys {
        put(buf, hx, y, label, usize::from(end.saturating_sub(hx)), ground.fg(p.white).add_modifier(Modifier::BOLD));
        hx += label.width() as u16 + 1;
        put(buf, hx, y, key, usize::from(end.saturating_sub(hx)), ground.fg(p.gray));
        hx += key.width() as u16 + 2;
    }
}

/// Over a helper's session: the way back, whose it is, and what it spent once its journal says.
pub fn draw_header(buf: &mut Buffer, area: Rect, child: &Child, main: &Session, p: &Palette, hits: &mut Hits) {
    let Some(agent) = main.agent(&child.name) else { return };
    let spend = &child.session.spend;
    let mut figures = Vec::new();
    let (used, limit) = child.session.context;
    if used > 0 {
        let percent = if limit > 0 { format!(" ({}%)", (used * 100 / limit).min(100)) } else { String::new() };
        figures.push(format!("{}{percent}", tokens(used)));
    }
    figures.extend(money(spend));
    let figures = figures.join(" · ");
    let right = figures.width() as u16;
    let title = format!("← {} {} · {} {} {}", strings().helper, agent.id, titlecase(&agent.role), glyphs().dash, agent.task.lines().next().unwrap_or(""));
    let room = usize::from(area.width.saturating_sub(right + 2));
    let title = fit(&title, room, false);
    let ground = Style::default().bg(p.black);
    let left = Rect::new(area.x, area.y, title.width() as u16, 1);
    fill(buf, left, ground);
    put(buf, area.x, area.y, &title, room, ground.fg(p.white).add_modifier(Modifier::BOLD));
    hits.push((left, Hit::Leave));
    if right > 0 && area.width > right {
        put(buf, area.right() - right, area.y, &figures, usize::from(right), ground.fg(p.gray));
    }
}

/// Where the main session's spinner stands: how long the shown helper has been working.
pub fn status_text(child: &Child, main: &Session, now: Instant) -> Option<(bool, String)> {
    let agent = main.agent(&child.name)?;
    let s = strings();
    match agent.state {
        HelperState::Running => {
            let since = agent.started.map_or(0.0, |at| now.saturating_duration_since(at).as_secs_f64());
            Some((true, format!("{}{}  {}", s.working, glyphs().ellipsis, chat::duration(since))))
        }
        HelperState::Paused => Some((false, s.paused.to_string())),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::palette::Depth;
    use crate::state::Item;
    use ratatui::Terminal;
    use ratatui::backend::TestBackend;

    fn app() -> App {
        let mut app = App::new(Palette::new(Depth::True), Instant::now());
        let now = Instant::now();
        for event in [
            json!({"type": "hello", "session": "main"}),
            json!({"type": "user", "text": "look at the parser"}),
            json!({"type": "helper", "agent_id": "h1", "session": "helper-a", "state": "running", "task": "map the parser"}),
            json!({"type": "helper", "agent_id": "h2", "session": "helper-b", "state": "running", "task": "read the tests"}),
            json!({"type": "helper", "agent_id": "h3", "session": "helper-c", "state": "running", "task": "check docs"}),
            json!({"type": "helper", "agent_id": "h3", "session": "helper-c", "state": "done"}),
        ] {
            app.session.apply(&event, now, false);
        }
        app
    }

    fn press(app: &mut App, code: KeyCode) {
        app.on_key(KeyEvent::new(code, KeyModifiers::NONE), Instant::now());
    }

    fn screen(app: &mut App) -> String {
        let mut terminal = Terminal::new(TestBackend::new(120, 40)).unwrap();
        terminal.draw(|frame| app.draw(frame)).unwrap();
        let buf = terminal.backend().buffer();
        (0..40).map(|y| (0..120).map(|x| buf[(x, y)].symbol().to_string()).collect::<String>() + "\n").collect()
    }

    fn listed(app: &App) -> Vec<String> {
        app.helpers.as_ref().map(|h| h.listed(&app.session).iter().map(|a| a.id.clone()).collect()).unwrap_or_default()
    }

    #[test]
    fn down_opens_the_working_helpers_and_the_keys_walk_them() {
        let mut app = app();
        assert!(screen(&mut app).contains("↓ 2 helpers"));
        press(&mut app, KeyCode::Down);
        assert_eq!(listed(&app), ["h1", "h2"]);
        let drawn = screen(&mut app);
        assert!(drawn.contains("Helpers") && drawn.contains("General: map the parser") && drawn.contains("interrupt ctrl+d"), "{drawn}");
        press(&mut app, KeyCode::Down);
        press(&mut app, KeyCode::Down);
        assert_eq!(app.helpers.as_ref().map(|h| h.selected), Some(0), "down goes round");
        app.on_key(KeyEvent::new(KeyCode::Char('a'), KeyModifiers::CONTROL), Instant::now());
        assert_eq!(listed(&app), ["h3"]);
        assert!(!screen(&mut app).contains("interrupt ctrl+d"), "a finished helper cannot be stopped");
        press(&mut app, KeyCode::Up);
        assert!(app.helpers.is_none(), "up from the first row closes");
    }

    #[test]
    fn typing_over_the_picker_gives_the_input_back() {
        let mut app = app();
        press(&mut app, KeyCode::Down);
        press(&mut app, KeyCode::Char('o'));
        press(&mut app, KeyCode::Char('k'));
        assert!(app.helpers.is_none());
        assert_eq!(app.input.text, "ok");
        app.input.set("two\nlines");
        app.input.cursor = 0;
        press(&mut app, KeyCode::Down);
        assert!(app.helpers.is_none(), "down inside a message moves the cursor");
    }

    #[test]
    fn a_task_opens_its_helpers_session_and_esc_returns_where_it_was() {
        let mut app = app();
        app.scroll = 3;
        press(&mut app, KeyCode::Down);
        press(&mut app, KeyCode::Down);
        press(&mut app, KeyCode::Enter);
        let child = app.helpers.as_mut().and_then(|h| h.child.as_mut()).expect("h2's session");
        assert_eq!(child.name, "helper-b");
        child.take(
            &History {
                events: vec![
                    json!({"type": "user", "text": "read the tests"}),
                    json!({"type": "route", "role": "reader"}),
                    json!({"type": "step", "call_id": "1", "tool": {"kind": "read", "name": {"en": "Read file", "ru": "Чтение файла"}, "target": "test_parser.py", "input": {"path": "test_parser.py"}}}),
                    json!({"type": "action_result", "call_id": "1", "ok": true, "summary": "40 lines"}),
                ],
                has_more: false,
            },
            4,
            Instant::now(),
        );
        let drawn = screen(&mut app);
        assert!(drawn.contains("← Helper h2 · General — read the tests") && drawn.contains("Read file test_parser.py"), "{drawn}");
        assert!(!drawn.contains("look at the parser"), "the parent is out of sight");
        press(&mut app, KeyCode::Char('x'));
        assert!(app.input.is_empty(), "a helper's session takes no typing");
        press(&mut app, KeyCode::Esc);
        assert!(app.helpers.is_none() && app.scroll == 3);
        assert!(screen(&mut app).contains("look at the parser"));
    }

    #[test]
    fn a_click_on_a_task_or_its_notice_opens_the_session() {
        let mut app = app();
        let task = app.session.items.iter().position(|i| matches!(i, Item::Ended { .. })).expect("h3 ended");
        app.click(Hit::Item(task), Instant::now());
        assert_eq!(app.helpers.as_ref().and_then(|h| h.child.as_ref()).map(|c| c.name.as_str()), Some("helper-c"));
        assert_eq!(listed(&app), ["h3"], "the list shows the group of the open helper");
    }

    #[test]
    fn the_open_helper_stays_listed_after_it_finishes() {
        let mut app = app();
        press(&mut app, KeyCode::Down);
        press(&mut app, KeyCode::Enter);
        app.session.apply(&json!({"type": "helper", "agent_id": "h1", "session": "helper-a", "state": "done"}), Instant::now(), false);
        assert_eq!(listed(&app), ["h1", "h2"]);
        assert!(!screen(&mut app).contains("interrupt ctrl+d"));
    }

    #[test]
    fn the_panel_and_a_session_fit_any_screen() {
        let mut app = app();
        press(&mut app, KeyCode::Down);
        let sizes = [(1, 1), (8, 4), (20, 8), (30, 9), (40, 12), (80, 24), (160, 45)];
        for open in [false, true] {
            if open {
                press(&mut app, KeyCode::Enter);
            }
            for (width, height) in sizes {
                let mut terminal = Terminal::new(TestBackend::new(width, height)).unwrap();
                terminal.draw(|frame| app.draw(frame)).unwrap_or_else(|e| panic!("{width}x{height}: {e}"));
            }
        }
    }
}
