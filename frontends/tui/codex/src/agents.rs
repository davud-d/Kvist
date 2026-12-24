// The sessions of every window and folder on one screen, live: what each one does, who waits for the person, and the
// selected one beside the list, as a conversation one can write into. Laid out after the latest Codex's list of agents.
// The hub (`kvist-session --agents`, docs/UI_API.md) says what there is; agents_list.rs decides what is shown where.

use std::collections::hash_map::DefaultHasher;
use std::hash::{Hash, Hasher};
use std::path::PathBuf;
use std::sync::Arc;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use crossterm::event::{KeyCode, KeyEvent, KeyEventKind, KeyModifiers, MouseEvent};
use ratatui::buffer::Buffer;
use ratatui::layout::Rect;
use ratatui::style::{Style, Stylize};
use ratatui::text::{Line, Span};
use ratatui::widgets::{Clear, Widget, WidgetRef};
use serde_json::{Value, json};
use tokio::sync::mpsc::{UnboundedReceiver, unbounded_channel};
use unicode_width::{UnicodeWidthChar, UnicodeWidthStr};

use crate::agents_list::{Agent, AgentsList, Grouping, Heading, Item, Key, STATES, Selected, State};
use crate::app_event::AppEvent;
use crate::app_event_sender::AppEventSender;
use crate::calls;
use crate::chat::Chat;
use crate::core::AgentsLink;
use crate::pager_overlay::ConversationView;
use crate::render::renderable::Renderable;
use crate::strings::strings;
use crate::style::{accent_color, secondary_text_style, selection_style, user_message_style};
use crate::terminal_palette::best_color;
use crate::tui::{FrameRequester, Tui};

/// Narrower than this there is no room for two columns: the list stands alone.
const TWO_COLUMNS: u16 = 100;
/// The selection rests this long before its conversation is asked for, so holding an arrow key reads no files.
const REST: Duration = Duration::from_millis(90);
const TICK: Duration = Duration::from_millis(50);
/// How often the ages are written anew when nothing else happens.
const MINUTE: Duration = Duration::from_secs(30);
const MARGIN: u16 = 2;
/// The titles' colours, one per session, so an eye finds the same one again: Catppuccin's soft tones.
const TITLES: [(u8, u8, u8); 8] = [
    (243, 139, 168), (250, 179, 135), (249, 226, 175), (166, 227, 161), (148, 226, 213), (137, 180, 250), (203, 166, 247), (245, 194, 231),
];

/// What the screen asks of the app.
pub(crate) enum Wish {
    None,
    Close,
    Open(PathBuf, String),
    New,
    /// A new session in its own copy of the project.
    NewCopy,
}

/// The selected session beside the list: a chat of its own, fed by the hub.
struct Preview {
    key: Key,
    chat: Chat,
    conversation: ConversationView,
    events: UnboundedReceiver<AppEvent>,
    /// Nothing is believed before the hub says that what follows is this session.
    begun: bool,
    streaming: bool,
}

pub(crate) struct AgentsScreen {
    link: AgentsLink,
    list: AgentsList,
    preview: Option<Preview>,
    /// The keys go to the conversation beside the list.
    writing: bool,
    rested: Option<Instant>,
    help: bool,
    problem: String,
    first_row: usize,
    frames: FrameRequester,
}

impl AgentsScreen {
    pub(crate) fn new(link: AgentsLink, home: PathBuf, current: Option<String>, frames: FrameRequester) -> AgentsScreen {
        let list = AgentsList::new(home.display().to_string(), current);
        AgentsScreen { link, list, preview: None, writing: false, rested: None, help: false, problem: String::new(), first_row: 0, frames }
    }

    // --- What the hub says ----------------------------------------------------------

    pub(crate) fn on_event(&mut self, event: &Value) {
        let text = |key: &str| event.get(key).and_then(Value::as_str).unwrap_or("");
        match text("type") {
            "agents" => {
                let woke = self.list.update(event);
                // A session opened since is followed live from now on.
                if self.preview.as_ref().is_some_and(|preview| woke.contains(&preview.key)) {
                    self.preview = None;
                }
                self.follow_selection();
            }
            "watching" => {
                if let Some(preview) = self.watched(event) {
                    preview.begun = true;
                }
            }
            "watched" => {
                if let (Some(preview), Some(told)) = (self.watched(event).filter(|preview| preview.begun), event.get("event")) {
                    preview.chat.on_core_event(told);
                }
                self.serve_preview();
            }
            "agents_error" => self.problem = text("message").to_string(),
            _ => {}
        }
        self.frames.schedule_frame();
    }

    pub(crate) fn on_gone(&mut self) {
        self.problem = strings().agents_gone.to_string();
        self.frames.schedule_frame();
    }

    fn watched(&mut self, event: &Value) -> Option<&mut Preview> {
        let same = |key: &str, value: &str| event.get(key).and_then(Value::as_str) == Some(value);
        self.preview.as_mut().filter(|preview| same("workspace", &preview.key.workspace) && same("session", &preview.key.session))
    }

    /// The conversation beside the list follows the selection once it rests.
    fn follow_selection(&mut self) {
        let shown = self.preview.as_ref().map(|preview| &preview.key);
        let wanted = self.list.selected_agent().map(|agent| &agent.key);
        if wanted.is_some() && wanted != shown && self.rested.is_none() {
            self.rested = Some(Instant::now());
            self.frames.schedule_frame_in(REST);
        }
    }

    fn show_selected(&mut self) {
        self.rested = None;
        let Some(key) = self.list.selected_agent().map(|agent| agent.key.clone()) else {
            self.preview = None;
            return;
        };
        if self.preview.as_ref().is_some_and(|preview| preview.key == key) {
            return;
        }
        let (tx, events) = unbounded_channel();
        let chat = Chat::beside(AppEventSender::new(tx), self.frames.clone(), PathBuf::from(&key.workspace));
        self.link.send(&json!({"op": "watch", "workspace": key.workspace, "session": key.session}));
        self.preview = Some(Preview { key, chat, conversation: ConversationView::new(), events, begun: false, streaming: false });
        self.serve_preview();
    }

    /// What the conversation beside the list asks for: its cells go to its own view, its messages to its session.
    fn serve_preview(&mut self) {
        let Some(preview) = self.preview.as_mut() else { return };
        while let Ok(event) = preview.events.try_recv() {
            match event {
                AppEvent::InsertHistoryCell(cell) => {
                    let cell: Arc<dyn crate::history_cell::HistoryCell> = cell.into();
                    if !cell.display_lines(u16::MAX).is_empty() {
                        preview.conversation.insert_cell(cell);
                    }
                }
                AppEvent::SendToCore(message) => {
                    let key = &preview.key;
                    self.link.send(&json!({"op": "send", "workspace": key.workspace, "session": key.session, "message": message}));
                }
                AppEvent::Interrupt => preview.chat.interrupt(),
                AppEvent::StartCommitAnimation => preview.streaming = true,
                AppEvent::StopCommitAnimation => preview.streaming = false,
                // Leaving, other interfaces and pagers belong to the window's own session.
                _ => {}
            }
        }
    }

    // --- Keys -------------------------------------------------------------------------

    pub(crate) fn on_key(&mut self, key: KeyEvent) -> Wish {
        if key.kind == KeyEventKind::Release {
            return Wish::None;
        }
        self.frames.schedule_frame();
        self.problem.clear();
        if self.writing {
            self.on_writing_key(key);
            return Wish::None;
        }
        let ctrl = key.modifiers.contains(KeyModifiers::CONTROL);
        match key.code {
            KeyCode::Char('c') if ctrl => return Wish::Close,
            KeyCode::Char('g') if ctrl => self.list.turn_grouping(),
            KeyCode::Esc if self.help => self.help = false,
            KeyCode::Esc | KeyCode::Char('q') => return Wish::Close,
            KeyCode::Char('?') => self.help = !self.help,
            KeyCode::Up | KeyCode::Char('k') => self.list.step(-1),
            KeyCode::Down | KeyCode::Char('j') => self.list.step(1),
            KeyCode::PageUp => self.list.step(-10),
            KeyCode::PageDown => self.list.step(10),
            KeyCode::Left | KeyCode::Char('h') => self.list.turn_tab(false),
            KeyCode::Right | KeyCode::Char('l') => self.list.turn_tab(true),
            KeyCode::Char('n') => return Wish::New,
            KeyCode::Char('w') => return Wish::NewCopy,
            KeyCode::Char('p') => self.pin(),
            KeyCode::Char('s') => self.stop(),
            KeyCode::Tab => {
                self.show_selected();
                self.writing = self.preview.is_some();
            }
            KeyCode::Enter => match &self.list.selected {
                Some(Selected::More) => self.link.send(&json!({"op": "more"})),
                Some(Selected::Agent(key)) => return Wish::Open(PathBuf::from(&key.workspace), key.session.clone()),
                None => {}
            },
            _ => {}
        }
        self.follow_selection();
        Wish::None
    }

    fn on_writing_key(&mut self, key: KeyEvent) {
        let Some(preview) = self.preview.as_mut() else {
            self.writing = false;
            return;
        };
        let free = preview.chat.bottom_pane().no_modal_or_popup_active();
        let empty = preview.chat.bottom_pane().composer_is_empty();
        let ctrl_c = key.code == KeyCode::Char('c') && key.modifiers.contains(KeyModifiers::CONTROL);
        if free && (key.code == KeyCode::Esc || (key.code == KeyCode::Tab && empty) || (ctrl_c && empty)) {
            self.writing = false;
            return;
        }
        if ctrl_c {
            preview.chat.bottom_pane().on_ctrl_c();
        } else {
            preview.chat.handle_key_event(key);
        }
        self.serve_preview();
    }

    pub(crate) fn on_paste(&mut self, pasted: String) {
        if let Some(preview) = self.preview.as_mut().filter(|_| self.writing) {
            preview.chat.handle_paste(pasted);
            self.frames.schedule_frame();
        }
    }

    pub(crate) fn on_mouse(&mut self, tui: &mut Tui, mouse: MouseEvent) {
        if let Some(preview) = self.preview.as_mut() {
            preview.conversation.handle_mouse_event(tui, mouse);
        }
    }

    fn pin(&mut self) {
        let Some(agent) = self.list.selected_agent() else { return };
        self.link.send(&json!({"op": "pin", "workspace": agent.key.workspace, "session": agent.key.session, "on": !agent.pinned}));
    }

    fn stop(&mut self) {
        let Some(agent) = self.list.selected_agent().filter(|agent| matches!(agent.state, State::Working | State::NeedsYou)) else { return };
        let message = json!({"type": "cancel"});
        self.link.send(&json!({"op": "send", "workspace": agent.key.workspace, "session": agent.key.session, "message": message}));
    }

    // --- Drawing ------------------------------------------------------------------------

    pub(crate) fn draw(&mut self, tui: &mut Tui) -> std::io::Result<()> {
        match self.rested.map(|since| REST.saturating_sub(since.elapsed())) {
            Some(Duration::ZERO) => self.show_selected(),
            // Drawn for another reason, or a moment early: the frame asked for has come and gone.
            Some(left) => self.frames.schedule_frame_in(left),
            None => {}
        }
        if let Some(preview) = self.preview.as_mut() {
            if preview.chat.flush_paste_burst_if_due() {
                self.frames.schedule_frame();
            }
            if preview.streaming {
                preview.chat.on_commit_tick();
                self.frames.schedule_frame_in(TICK);
            }
        }
        self.serve_preview();
        self.frames.schedule_frame_in(MINUTE);
        let height = tui.terminal.size()?.height;
        tui.draw(height, |frame| {
            if let Some(cursor) = self.render(frame.area(), frame.buffer) {
                frame.set_cursor_position(cursor);
            }
        })
    }

    /// Draws the screen; returns where the cursor stands, while the person writes.
    fn render(&mut self, area: Rect, buf: &mut Buffer) -> Option<(u16, u16)> {
        Clear.render(area, buf);
        if area.width < 20 || area.height < 8 {
            return None;
        }
        if area.width < TWO_COLUMNS {
            // One column at a time: the list, or the conversation written into.
            if self.writing {
                return self.render_preview(area, buf);
            }
            self.render_list(area, buf);
            return None;
        }
        let left = area.width * 62 / 100;
        self.render_list(Rect { width: left, ..area }, buf);
        for y in area.y..area.bottom() {
            buf[(area.x + left, y)].set_symbol("│").set_style(secondary_text_style());
        }
        let beside = Rect { x: area.x + left + 2, width: area.width - left - 2, ..area };
        self.render_preview(beside, buf)
    }

    fn render_preview(&mut self, area: Rect, buf: &mut Buffer) -> Option<(u16, u16)> {
        let writing = self.writing;
        let preview = self.preview.as_mut()?;
        let bottom = preview.chat.desired_height(area.width).min(area.height.saturating_sub(1));
        let (top, bottom) = (Rect { height: area.height - bottom, ..area }, Rect { y: area.bottom() - bottom, height: bottom, ..area });
        preview.conversation.render(top, buf);
        preview.chat.render(bottom, buf);
        preview.chat.cursor_pos(bottom).filter(|_| writing)
    }

    fn render_list(&mut self, area: Rect, buf: &mut Buffer) {
        let inner = Rect { x: area.x + MARGIN, y: area.y + 1, width: area.width.saturating_sub(2 * MARGIN), height: area.height.saturating_sub(2) };
        let row = |y: u16| Rect { y: inner.y + y, height: 1, ..inner };
        self.header().render_ref(row(0), buf);
        self.tabs(inner.width).render_ref(row(1), buf);
        Line::from(Span::styled("─".repeat(inner.width.into()), secondary_text_style())).render_ref(row(2), buf);
        let foot = if self.problem.is_empty() { self.hints() } else { Line::from(self.problem.clone().red()) };
        foot.render_ref(Rect { y: inner.bottom() - 1, height: 1, ..inner }, buf);
        let body = Rect { y: inner.y + 4, height: inner.height.saturating_sub(6), ..inner };
        if self.help {
            for (line, y) in help_lines().iter().zip(body.y..body.bottom()) {
                line.render_ref(Rect { y, height: 1, ..body }, buf);
            }
            return;
        }
        self.render_rows(body, buf);
    }

    fn render_rows(&mut self, body: Rect, buf: &mut Buffer) {
        let now = SystemTime::now().duration_since(UNIX_EPOCH).map_or(0.0, |elapsed| elapsed.as_secs_f64());
        let mut rows: Vec<(Line<'static>, bool)> = Vec::new();
        let mut selected_rows = 0..0;
        for item in self.list.items() {
            match item {
                Item::Heading(heading, count) => {
                    if !rows.is_empty() {
                        rows.push((Line::default(), false));
                    }
                    rows.push((heading_line(&heading, count, body.width), false));
                }
                Item::Agent(agent) => {
                    let selected = matches!(&self.list.selected, Some(Selected::Agent(key)) if *key == agent.key);
                    let begin = rows.len();
                    rows.push((agent_line(&agent, now, body.width, selected), selected));
                    if let Some(doing) = doing_line(&agent, body.width) {
                        rows.push((doing, false));
                    }
                    if selected {
                        selected_rows = begin..rows.len();
                    }
                }
                Item::More => {
                    let selected = self.list.selected == Some(Selected::More);
                    rows.push((Line::default(), false));
                    if selected {
                        selected_rows = rows.len()..rows.len() + 1;
                    }
                    rows.push((Line::from(format!("{}   {}", if selected { "›" } else { " " }, strings().agents_more)), selected));
                }
            }
        }
        if rows.is_empty() {
            rows.push((Line::from(Span::styled(strings().agents_none, secondary_text_style())), false));
        }
        let height = usize::from(body.height);
        // The selected session stays in sight, with the heading over the first one.
        if selected_rows.end > self.first_row + height {
            self.first_row = selected_rows.end - height;
        } else if selected_rows.start < self.first_row {
            self.first_row = selected_rows.start;
        }
        if selected_rows.start <= 1 {
            self.first_row = 0;
        }
        self.first_row = self.first_row.min(rows.len().saturating_sub(height));
        for ((line, selected), y) in rows.into_iter().skip(self.first_row).zip(body.y..body.bottom()) {
            let area = Rect { y, height: 1, ..body };
            line.render_ref(area, buf);
            if selected {
                buf.set_style(area, selection_style());
            }
        }
    }

    fn header(&self) -> Line<'static> {
        let s = strings();
        let grouping = match self.list.grouping {
            Grouping::Project => s.agents_by_project,
            Grouping::State => s.agents_by_state,
        };
        Line::from(vec![s.agents_title.bold(), Span::styled(format!("  {grouping}  ^g"), secondary_text_style())])
    }

    fn tabs(&self, width: u16) -> Line<'static> {
        let s = strings();
        let all = std::iter::once((None, s.agents_all)).chain(STATES.map(|state| (Some(state), state_name(state))));
        let mut spans = Vec::new();
        let tight = width < 70;
        for (tab, name) in all {
            let text = format!(" {name} {} ", self.list.count(tab));
            let style = if tab == self.list.tab { user_message_style().bold() } else { secondary_text_style() };
            spans.push(Span::styled(text, style));
            spans.push(if tight { "".into() } else { "  ".into() });
        }
        Line::from(spans)
    }

    fn hints(&self) -> Line<'static> {
        let s = strings();
        hint_line(&[
            ("?", s.agents_help),
            ("esc", s.hint_back),
            ("↑/↓", s.agents_move),
            ("enter", s.agents_open),
            ("tab", s.agents_write),
            ("n", s.agents_new),
        ])
    }
}

fn hint_line(hints: &[(&'static str, &'static str)]) -> Line<'static> {
    let mut spans: Vec<Span<'static>> = Vec::new();
    for (key, what) in hints {
        if !spans.is_empty() {
            spans.push(Span::styled(" · ", secondary_text_style()));
        }
        spans.push((*key).bold());
        spans.push(Span::styled(format!(" {what}"), secondary_text_style()));
    }
    Line::from(spans)
}

fn help_lines() -> Vec<Line<'static>> {
    let s = strings();
    let keys = [
        ("↑ ↓", s.agents_move),
        ("← →", s.agents_help_tabs),
        ("enter", s.agents_open),
        ("tab", s.agents_help_write),
        ("n", s.agents_new),
        ("w", s.agents_new_copy),
        ("s", s.agents_help_stop),
        ("p", s.agents_help_pin),
        ("ctrl + g", s.agents_help_group),
        ("esc", s.hint_back),
    ];
    keys.iter().map(|(key, what)| Line::from(vec![format!("  {key:<10}").bold(), Span::styled(*what, secondary_text_style())])).collect()
}

fn state_name(state: State) -> &'static str {
    let s = strings();
    match state {
        State::NeedsYou => s.agents_needs_you,
        State::Working => s.agents_working,
        State::Ready => s.agents_ready,
        State::Inactive => s.agents_inactive,
    }
}

fn heading_line(heading: &Heading, count: usize, width: u16) -> Line<'static> {
    let name = match heading {
        Heading::Pinned => strings().agents_pinned.to_string(),
        Heading::Project(folder) => {
            let path = std::path::Path::new(folder);
            let shown = match crate::exec_command::relativize_to_home(path) {
                Some(rest) if rest.as_os_str().is_empty() => "~".to_string(),
                Some(rest) => format!("~/{}", rest.display()),
                None => folder.clone(),
            };
            crate::text_formatting::center_truncate_path(&shown, usize::from(width).saturating_sub(6))
        }
        Heading::State(state) => state_name(*state).to_string(),
    };
    Line::from(Span::styled(format!("{name}  {count}"), secondary_text_style()))
}

/// `› ○ Title …            Working   5m ago`
fn agent_line(agent: &Agent, now: f64, width: u16, selected: bool) -> Line<'static> {
    const STATE_COLUMN: usize = 11;
    const AGE_COLUMN: usize = 9;
    let mark = match agent.state {
        State::NeedsYou => Span::styled("● ", Style::default().fg(best_color((249, 226, 175)))),
        State::Working => Span::styled("● ", Style::default().fg(best_color((166, 227, 161)))),
        _ if agent.unseen => Span::styled("● ", Style::default().fg(accent_color())),
        _ => Span::styled("○ ", secondary_text_style()),
    };
    let room = usize::from(width).saturating_sub(4 + STATE_COLUMN + AGE_COLUMN + 2);
    let title = if agent.title.trim().is_empty() { strings().agents_untitled } else { agent.title.trim() };
    let title = if agent.worktree { format!("{} · {}", cut(title, room.saturating_sub(strings().in_worktree.len() + 3)), strings().in_worktree) } else { title.to_string() };
    let title = cut(&title, room);
    let gap = " ".repeat(room - title.width() + 1);
    let age = cut(&age(now - agent.updated), AGE_COLUMN);
    let state = cut(state_name(agent.state), STATE_COLUMN);
    let state_gap = " ".repeat(STATE_COLUMN - state.width() + AGE_COLUMN - age.width() + 1);
    Line::from(vec![
        if selected { "› ".into() } else { "  ".into() },
        mark,
        Span::styled(title, Style::default().fg(title_color(&agent.key))),
        gap.into(),
        state.into(),
        state_gap.into(),
        Span::styled(age, secondary_text_style()),
    ])
}

/// Under a session at work: what it does, in its own words where it gave them, or the question it waits with.
fn doing_line(agent: &Agent, width: u16) -> Option<Line<'static>> {
    let words = match agent.state {
        State::NeedsYou => agent.question.lines().next().unwrap_or("").to_string(),
        State::Working => doing_words(&agent.doing),
        _ => return None,
    };
    let words = cut(words.trim(), usize::from(width).saturating_sub(7));
    (!words.is_empty()).then(|| Line::from(Span::styled(format!("    └ {words}"), secondary_text_style())))
}

fn doing_words(doing: &Value) -> String {
    let s = strings();
    let text = |key: &str| doing.get(key).and_then(Value::as_str).unwrap_or("").trim();
    match text("kind") {
        "" => s.working.to_string(),
        "thinking" => s.thinking.to_string(),
        "answer" => s.agents_answering.to_string(),
        "skill" if doing.get("name").is_none() => s.agents_skill.replace("{name}", text("target")),
        // Why a command runs says more than the command.
        _ if !text("purpose").is_empty() => text("purpose").to_string(),
        _ => calls::label(doing, crate::strings::russian()),
    }
}

fn title_color(key: &Key) -> ratatui::style::Color {
    let mut hasher = DefaultHasher::new();
    key.hash(&mut hasher);
    best_color(TITLES[(hasher.finish() % TITLES.len() as u64) as usize])
}

fn age(seconds: f64) -> String {
    let s = strings();
    let minutes = (seconds.max(0.0) / 60.0) as u64;
    match minutes {
        0 => s.agents_now.to_string(),
        1..60 => s.agents_minutes.replace("{n}", &minutes.to_string()),
        60..1440 => s.agents_hours.replace("{n}", &(minutes / 60).to_string()),
        _ => s.agents_days.replace("{n}", &(minutes / 1440).to_string()),
    }
}

/// At most `room` columns of a text on one line, with an ellipsis where it was cut.
fn cut(text: &str, room: usize) -> String {
    let flat: String = text.chars().map(|c| if c.is_control() { ' ' } else { c }).collect();
    if flat.width() <= room {
        return flat;
    }
    let mut kept = String::new();
    let mut used = 0;
    for c in flat.chars() {
        let wide = c.width().unwrap_or(0);
        if used + wide + 1 > room {
            break;
        }
        kept.push(c);
        used += wide;
    }
    if room > 0 { kept + "…" } else { kept }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn agent(state: State, doing: Value) -> Agent {
        let key = Key { workspace: "/w".to_string(), session: "s".to_string() };
        Agent { key, title: "Чинит платежи".to_string(), state, doing, question: "Run it?\nmore".to_string(), updated: 0.0, unseen: false, pinned: false, worktree: false }
    }

    fn told(line: &Line) -> String {
        line.spans.iter().map(|span| span.content.as_ref()).collect()
    }

    #[test]
    fn a_row_fills_its_width_exactly_whatever_the_title() {
        for title in ["", "short", "Очень длинное название сессии, которому не хватит места в строке", "日本語のとても長いタイトルがここに入りますよ"] {
            let mut agent = agent(State::Working, Value::Null);
            agent.title = title.to_string();
            for worktree in [false, true] {
                agent.worktree = worktree;
                let line = told(&agent_line(&agent, 300.0, 60, false));
                assert_eq!((line.width(), line.contains("· worktree")), (60, worktree), "{title}");
            }
        }
    }

    #[test]
    fn work_is_told_in_the_agents_own_words_first() {
        let tool = json!({"kind": "terminal", "name": {"en": "Terminal", "ru": "Терминал"}, "target": "npm test", "purpose": "Check the tests"});
        assert_eq!(doing_words(&tool), "Check the tests");
        let edit = json!({"kind": "edit", "name": {"en": "Edit", "ru": "Изменения"}, "target": "a.py"});
        assert!(doing_words(&edit).ends_with("a.py"));
    }

    #[test]
    fn a_waiting_session_shows_its_question_and_a_quiet_one_nothing() {
        assert_eq!(told(&doing_line(&agent(State::NeedsYou, Value::Null), 60).unwrap()), "    └ Run it?");
        assert!(doing_line(&agent(State::Ready, Value::Null), 60).is_none());
    }

    #[test]
    fn a_cut_text_never_passes_its_room() {
        for room in 0..12 {
            assert!(cut("日本語 и текст", room).width() <= room);
        }
        assert_eq!(cut("two\nlines", 20), "two lines");
    }
}
