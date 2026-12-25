// The program's loop: start the core, apply its events, compose the terminal
// at the current frame rate, and turn keys and mouse actions into messages.

use std::collections::HashMap;
use std::io;
use std::path::{Path, PathBuf};
use std::sync::mpsc::{self, Receiver, TryRecvError};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use crossterm::event::{self, Event, KeyCode, KeyEvent, KeyEventKind, KeyModifiers, MouseButton, MouseEvent, MouseEventKind};
use ratatui::Terminal;
use ratatui::backend::CrosstermBackend;
use ratatui::layout::{Position, Rect};
use serde_json::{Value, json};

use crate::attach::{self, Attachment};
use crate::btw::Btw;
use crate::chat::Row;
use crate::clipboard;
use crate::core::{self, Core, History, Message};
use crate::helpers::{self, Helpers};
use crate::input::{Input, SHELL_MARK};
use crate::mascot;
use crate::palette::Palette;
use crate::sessions::Key;
use crate::sessions_view::Screen;
use crate::stars::Field;
use crate::slash::{self, Enter};
use crate::state::{Ask, AskKind, Choice, Effect, Item, Session, count, text_of};
use crate::strings::strings;
use crate::term;
use crate::typing::Typewriter;
use crate::view::Hit;

/// Exit status that asks the launcher for another interface (`KVIST_SWITCH_FILE`).
const SWITCH_FRONTEND: u8 = 64;
const FRAME: Duration = Duration::from_millis(66);
/// The loop sleeps on the terminal, so the core is looked at this often between frames.
const CORE_POLL: Duration = Duration::from_millis(8);
/// Esc a second time within this long clears a filled message.
const CONFIRM: Duration = Duration::from_secs(3);
/// Esc again this soon after a stop is the same gesture, not another stop.
const STOP_AGAIN: Duration = Duration::from_millis(600);
/// How long a notice stays, and how long Ctrl+C waits for its second press.
const TOAST: Duration = Duration::from_secs(5);
/// Clicks closer together than this make a double or triple click.
const MULTI_CLICK: Duration = Duration::from_millis(400);
/// The id of the interface picker, which is answered here, not by the core.
const INTERFACE_REQUEST: &str = "local:tui";
const WHEEL_ROWS: usize = 3;
/// The reasoning-effort levels, lowest first (the core's `effort` command, docs/UI_API.md §8c).
const EFFORTS: [&str; 6] = ["false", "low", "medium", "high", "xhigh", "max"];

pub struct Toast {
    pub text: String,
    pub error: bool,
    at: Instant,
}

/// Text selected in the conversation, from where the drag began to where it is: (row, column).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Selection {
    pub anchor: (usize, u16),
    pub head: (usize, u16),
}

impl Selection {
    /// The start and the end in reading order.
    pub fn ordered(&self) -> ((usize, u16), (usize, u16)) {
        if self.anchor <= self.head { (self.anchor, self.head) } else { (self.head, self.anchor) }
    }
}

/// A left button held down in the conversation.
#[derive(Clone, Copy)]
struct Press {
    at: (usize, u16),
    dragged: bool,
}

/// A long text read page by page from the core (`compaction_context`), as far as it has come.
pub struct Paging {
    pub id: String,
    /// Characters of the text received so far: the offset the next page must start at.
    loaded: usize,
    /// Where the next page starts; `None` once the whole text is here.
    next: Option<usize>,
    /// A page has been asked for and has not come.
    pub loading: bool,
}

pub struct Viewer {
    pub title: String,
    pub text: String,
    pub scroll: usize,
    /// Set for the text a compaction left: loaded in pages, shown as plain text, not as a diff.
    pub paging: Option<Paging>,
    /// How many lines the text wrapped into and how many rows were shown, as of the last drawing.
    pub shape: (usize, usize),
    /// The text wrapped for a width, kept while neither changes: a long text is not wrapped again every frame.
    pub wrapped: Option<(u16, usize, Vec<ratatui::text::Line<'static>>)>,
}

impl Viewer {
    pub fn new(title: String, text: String) -> Viewer {
        Viewer { title, text, scroll: 0, paging: None, shape: (0, 0), wrapped: None }
    }

    /// The text a compaction left, empty until its first page comes.
    fn of_compaction(id: &str) -> Viewer {
        let title = strings().compact_context_title.replace("{id}", id);
        let paging = Paging { id: id.to_string(), loaded: 0, next: Some(0), loading: false };
        Viewer { paging: Some(paging), ..Viewer::new(title, String::new()) }
    }

    /// A page (or the refusal) the core sent for this text; anything else is not for it.
    fn take_page(&mut self, event: &Value) {
        let Some(paging) = self.paging.as_mut() else { return };
        if text_of(event, "id") != paging.id {
            return;
        }
        paging.loading = false;
        if event.get("ok").and_then(Value::as_bool) != Some(true) {
            paging.next = None;
            let failed = strings().compact_context_failed.replace("{why}", &crate::compaction::clean(&text_of(event, "error"), false));
            self.text = if self.text.is_empty() { failed } else { format!("{}\n{failed}", self.text) };
            return;
        }
        // Only the page that follows what is here: a reply to an earlier question is not added twice.
        if count(event, "offset").map(|at| at as usize) != Some(paging.loaded) {
            return;
        }
        let page = crate::compaction::clean(&text_of(event, "text"), true);
        paging.loaded += text_of(event, "text").chars().count();
        paging.next = count(event, "next_offset").map(|at| at as usize);
        self.text.push_str(&page);
    }

    /// The offset of the next page when the person has scrolled close to what is loaded.
    fn wants_page(&self) -> Option<usize> {
        let paging = self.paging.as_ref()?;
        let (lines, rows) = self.shape;
        let near = self.scroll + rows.max(10) * 2 >= lines;
        paging.next.filter(|_| !paging.loading && near)
    }
}

/// What a command asks of the program beyond its own session (behind the hub).
#[derive(Clone, Debug, PartialEq)]
pub(crate) enum Wish {
    /// Show the list of sessions.
    List,
    /// This window goes to another session (`None`: a new one).
    Move(Option<String>),
}

/// Set on the conversation drawn beside the list of sessions: it has no core of its own.
#[derive(Clone, Copy, Debug)]
pub(crate) struct Beside {
    /// The keys go to it rather than to the list.
    pub(crate) focused: bool,
}

/// What was written to a session and not sent, kept while another one is on screen.
pub(crate) struct Draft {
    pub(crate) text: String,
    pub(crate) attachments: Vec<Attachment>,
}

pub struct App {
    /// The command that starts a core.
    pub(crate) argv: Vec<String>,
    /// The core goes through the hub, which knows every session.
    pub(crate) hub: bool,
    /// The list of sessions, while it is on screen.
    pub(crate) screen: Option<Box<Screen>>,
    pub(crate) wish: Option<Wish>,
    pub(crate) beside: Option<Beside>,
    /// What this conversation has for its session, when the hub carries it (`beside`).
    pub(crate) outbox: Vec<Value>,
    pub(crate) drafts: HashMap<Key, Draft>,
    pub palette: Palette,
    pub session: Session,
    pub input: Input,
    /// The answer being typed into a text dialog.
    pub answer: Input,
    pub core: Option<Core>,
    pub core_error: Option<String>,
    /// Enter was pressed while the core was starting: the input is sent when it says hello.
    pub send_when_ready: bool,
    /// A new session that asked for its own copy of the project: the core is told once it is up.
    pub(crate) copy_when_ready: bool,
    starting: Option<Receiver<Result<Core, String>>>,
    history: Option<Receiver<Result<History, String>>>,
    input_history: Option<Receiver<Result<Vec<String>, String>>>,
    pub field: Field,
    pub winter: crate::winter::Winter,
    /// The backdrop before Shift+Tab switched to the stars.
    background_restore: Option<crate::winter::Mode>,
    pub(crate) focused: bool,
    pub start: Instant,
    pub last_key: Instant,
    pub mouse: Option<(u16, u16)>,
    pub hits: Vec<(Rect, Hit)>,
    /// The streaming code blocks as drawn, so the wheel over one scrolls it and not the conversation.
    pub block_hits: Vec<(Rect, usize)>,
    /// The input's right-click menu: the point it was opened at, while it is open.
    pub context: Option<(u16, u16)>,
    /// Where the input was last drawn, so a click can be told to land on it.
    pub input_area: Option<Rect>,
    pub rows: Vec<Row>,
    pub layout_key: (u64, u16, u16, u64),
    pub typewriter: Typewriter,
    /// Rows from the bottom of the conversation.
    pub scroll: usize,
    pub sidebar_scroll: crate::sidebar::Scroll,
    /// The mark of the task in progress; it moves by chance, so it keeps its own state.
    pub ring: crate::ring::Ring,
    pub dialog_selected: usize,
    pub dialog_scroll: usize,
    pub dialog_area: Option<Rect>,
    dialog_id: String,
    /// The command list's chosen row.
    pub pick: usize,
    mentions: Vec<String>,
    paths: crate::mentions::Paths,
    pub viewer: Option<Viewer>,
    /// The question asked beside the work (`/btw`) and its panel.
    pub btw: Btw,
    /// Where that panel was last drawn, so the wheel over it scrolls it.
    pub btw_area: Option<Rect>,
    /// The helpers' picker, and with it a helper's session when one is open.
    pub helpers: Option<Helpers>,
    /// The last stop asked for.
    stop_at: Option<Instant>,
    /// `/memory` is with the core: getting acquainted sends many requests one after another and is stopped like a turn.
    pub reading: bool,
    /// The first Esc on a filled message: a second press within `CONFIRM` clears it.
    clear_at: Option<Instant>,
    quit_at: Option<Instant>,
    toasts: Vec<Toast>,
    /// Sparks of a finished turn, falling over the screen for a second.
    pub(crate) sparks: Vec<crate::fx::Sparks>,
    /// Whether the last frame was drawn during a running turn, so its end can be noticed.
    pub(crate) was_busy: bool,
    /// Where the conversation was drawn and its first visible row, to find what a click points at.
    pub chat_area: Option<Rect>,
    pub view_start: usize,
    pub selection: Option<Selection>,
    press: Option<Press>,
    /// The last click: when, where and how many in a row.
    last_click: Option<(Instant, (u16, u16), u8)>,
    /// Written while a turn runs: the run takes it at its next step, or it is sent once the turn ends.
    pub(crate) queued: Vec<Waiting>,
    next_steer: u64,
    /// The request the running turn answers, with its pictures: Esc gives it back while nothing has come of it.
    last_sent: Option<(String, Vec<Attachment>)>,
    /// Pictures pasted into the input; each is named by an `[Image #N]` marker in it.
    pub attachments: Vec<Attachment>,
    pub(crate) next_image: u32,
    /// The terminal draws pictures (kitty, Ghostty): attachments show as picture tiles.
    pub pictures: bool,
    /// The window title the terminal was last given.
    title_sent: String,
    pub(crate) quit: bool,
    exit_code: u8,
    /// Everything sent to the core, for tests that have no core to receive it.
    #[cfg(test)]
    pub(crate) sent: Vec<Value>,
}

impl App {
    pub(crate) fn new(mut palette: Palette, now: Instant) -> App {
        let winter = crate::winter::Winter::from_env(&palette);
        if winter.has_landscape() {
            // The usual greys disappear against the snow and the sunset.
            palette.gray = palette.grey(180);
            palette.faint = palette.grey(130);
        }
        App::with_backdrop(palette, winter, now)
    }

    /// A conversation drawn inside another window's frame, on its backdrop and with its colours.
    pub(crate) fn beside(palette: Palette, now: Instant) -> App {
        let mut app = App::with_backdrop(palette, crate::winter::Winter::off(), now);
        app.beside = Some(Beside { focused: false });
        app
    }

    fn with_backdrop(palette: Palette, winter: crate::winter::Winter, now: Instant) -> App {
        App {
            argv: Vec::new(),
            hub: false,
            screen: None,
            wish: None,
            beside: None,
            outbox: Vec::new(),
            drafts: HashMap::new(),
            palette,
            session: Session::new(),
            input: Input::default(),
            answer: Input::default(),
            core: None,
            core_error: None,
            send_when_ready: false,
            copy_when_ready: false,
            starting: None,
            history: None,
            input_history: None,
            field: Field::new(now.elapsed().as_nanos() as u64 ^ u64::from(std::process::id())),
            winter,
            background_restore: None,
            focused: true,
            start: now,
            last_key: now,
            mouse: None,
            hits: Vec::new(),
            block_hits: Vec::new(),
            context: None,
            input_area: None,
            rows: Vec::new(),
            layout_key: (u64::MAX, 0, 0, 0),
            typewriter: Typewriter::default(),
            scroll: 0,
            sidebar_scroll: crate::sidebar::Scroll::default(),
            ring: crate::ring::Ring::new(SystemTime::now().duration_since(UNIX_EPOCH).map_or(1, |since| since.as_nanos() as u64)),
            dialog_selected: 0,
            dialog_scroll: 0,
            dialog_area: None,
            dialog_id: String::new(),
            pick: 0,
            mentions: Vec::new(),
            paths: Default::default(),
            viewer: None,
            btw: Btw::default(),
            btw_area: None,
            helpers: None,
            stop_at: None,
            reading: false,
            clear_at: None,
            quit_at: None,
            toasts: Vec::new(),
            sparks: Vec::new(),
            was_busy: false,
            chat_area: None,
            view_start: 0,
            selection: None,
            press: None,
            last_click: None,
            queued: Vec::new(),
            next_steer: 0,
            last_sent: None,
            attachments: Vec::new(),
            next_image: 1,
            pictures: mascot::Look::from_env() == mascot::Look::Pictures,
            title_sent: term::PRODUCT.to_string(),
            quit: false,
            exit_code: 0,
            #[cfg(test)]
            sent: Vec::new(),
        }
    }


    fn clear_armed(&self, now: Instant) -> bool {
        self.clear_at.is_some_and(|at| now.saturating_duration_since(at) < CONFIRM)
    }

    pub fn quit_armed(&self, now: Instant) -> bool {
        self.quit_at.is_some_and(|at| now.saturating_duration_since(at) < TOAST)
    }

    /// The notices still on screen, oldest first.
    pub fn live_toasts(&self, now: Instant) -> Vec<&Toast> {
        self.toasts.iter().filter(|t| now.saturating_duration_since(t.at) < TOAST).collect()
    }

    /// `Kvist | <title>` once the session has one. Control characters are dropped: the title comes from a model.
    fn window_title(&self) -> String {
        let clean: String = self.session.title.chars().filter(|c| !c.is_control()).collect();
        let clean = clean.trim();
        if clean.is_empty() {
            return term::PRODUCT.to_string();
        }
        format!("{} | {}", term::PRODUCT, clean.chars().take(80).collect::<String>())
    }

    fn flush_title(&mut self) -> io::Result<()> {
        let title = self.window_title();
        if title == self.title_sent {
            return Ok(());
        }
        term::set_title(&title)?;
        self.title_sent = title;
        Ok(())
    }

    fn notify(&mut self, text: String, now: Instant) {
        self.toast(text, false, now);
    }

    pub(crate) fn toast(&mut self, text: String, error: bool, now: Instant) {
        if text.trim().is_empty() {
            return;
        }
        self.toasts.retain(|t| now.saturating_duration_since(t.at) < TOAST);
        self.toasts.push(Toast { text, error, at: now });
    }

    /// The commands the input is asking for: Glass's list, while no dialog is open and ↑ is not walking the history.
    pub fn menu(&self) -> Vec<crate::mentions::Item> {
        if self.session.asks.front().is_some() || self.viewer.is_some() || self.helpers.is_some() || self.input.browsing() || self.input.shell || self.session.closed.is_some() {
            return Vec::new();
        }
        crate::mentions::menu(&self.input.text, &self.mentions, &self.paths)
    }

    pub fn chosen(&self) -> usize {
        self.pick.min(self.menu().len().saturating_sub(1))
    }

    pub(crate) fn send(&mut self, message: &Value, now: Instant) {
        #[cfg(test)]
        self.sent.push(message.clone());
        if self.beside.is_some() {
            self.outbox.push(message.clone());
            return;
        }
        let Some(core) = self.core.as_mut() else {
            self.notify(strings().core_gone.to_string(), now);
            return;
        };
        if let Err(error) = core.send(message) {
            self.notify(format!("{}: {error}", strings().core_gone), now);
        }
    }

    // ---- the core ----

    /// Applies what the core sent. True when it answered the person (a command's result or a question),
    /// which is shown at once; a streaming reply is drawn at the frame pace.
    fn poll_core(&mut self, now: Instant) -> bool {
        if let Some(starting) = &self.starting {
            match starting.try_recv() {
                Ok(Ok(core)) => {
                    self.input_history = Some(core.input_history());
                    // A restart opens the session it left, drawn as after switching to it.
                    self.history = core.resumed.as_deref().map(|name| core.history(name));
                    self.core = Some(core);
                    self.starting = None;
                }
                Ok(Err(error)) => {
                    self.core_error = Some(error);
                    self.starting = None;
                }
                Err(TryRecvError::Empty) => {}
                Err(TryRecvError::Disconnected) => self.starting = None,
            }
        }
        if let Some(Ok(entries)) = self.input_history.as_ref().and_then(|rx| rx.try_recv().ok()) {
            self.input.set_history(entries);
            self.input_history = None;
        }
        if let Some(reply) = self.history.as_ref().and_then(|rx| rx.try_recv().ok()) {
            self.history = None;
            match reply {
                Ok(history) => self.replay(history, now),
                Err(error) => self.notify(error, now),
            }
        }
        let mut events = Vec::new();
        let mut gone = None;
        if let Some(core) = &self.core {
            loop {
                match core.messages.try_recv() {
                    Ok(Message::Event(event)) => events.push(event),
                    Ok(Message::Gone(why)) => {
                        gone = Some(why);
                        break;
                    }
                    Err(_) => break,
                }
            }
        }
        let answered = events.iter().any(is_answer);
        for event in events {
            self.on_core(&event, now);
        }
        self.send_held(now);
        self.fetch_page(now);
        self.follow_helper(now);
        if let Some(why) = gone {
            let log = self.core.as_ref().map(|c| c.log.display().to_string()).unwrap_or_default();
            self.core = None;
            self.session.busy = false;
            self.session.finish_streams(now);
            self.session.abandon_compaction(strings().core_gone);
            self.btw.abandon(strings().core_gone);
            let text = format!("{}: {why} ({log})", strings().core_gone);
            self.session.items.push(Item::Note { text: text.clone(), tone: crate::state::Tone::Error });
            self.session.revision += 1;
            self.core_error = Some(text);
        }
        answered
    }

    pub(crate) fn on_core(&mut self, event: &Value, now: Instant) {
        let russian = strings().russian;
        // Behind the hub the conversation so far comes as an event.
        if event.get("type").and_then(Value::as_str) == Some("history") {
            return self.join_history(event, now);
        }
        // A side question is not the session's: its events and its result change nothing but its panel.
        if let Some(taken) = self.btw.take(event, russian) {
            if let Some(stop) = taken.send {
                self.send(&stop, now);
            }
            if let Some(notice) = taken.notice {
                self.toast(notice, true, now);
            }
            return;
        }
        for effect in self.session.apply(event, now, russian) {
            match effect {
                Effect::Switched(name) => {
                    self.close_btw(now);
                    self.helpers = None;
                    // The text a compaction left belongs to the session it was asked in.
                    if self.viewer.as_ref().is_some_and(|viewer| viewer.paging.is_some()) {
                        self.viewer = None;
                    }
                    self.sidebar_scroll = Default::default();
                    self.layout_key = (u64::MAX, 0, 0, 0);
                    self.scroll = 0;
                    self.history = self.core.as_ref().map(|core| core.history(&name));
                }
                Effect::Toast(text, error) => self.toast(text, error, now),
                Effect::View(title, text) => self.viewer = Some(Viewer::new(title, text)),
                Effect::Open(session) => self.wish = Some(Wish::Move(session)),
                Effect::List => self.wish = Some(Wish::List),
            }
        }
        match event.get("type").and_then(Value::as_str) {
            Some("manifest") => {
                self.mentions = crate::mentions::read(event);
                self.paths.manifest(event);
                // The command list is the window's, so only its own session fills it.
                if self.beside.is_none() {
                    take_manifest(event, self.hub);
                }
                self.session.take_live_commands(event);
                if std::mem::take(&mut self.copy_when_ready) {
                    self.run_slash("worktree", vec!["on".to_string()], now);
                }
            }
            Some("turn_end") => {
                self.last_sent = None;
                self.send_queued(now);
            }
            Some("steer") => self.steer_answered(event, now),
            Some("unsent") => self.take_message_back(event),
            Some("command_result") => self.reading = false,
            Some("paths") => self.paths.answer(event),
            Some("compaction_context") => {
                if let Some(viewer) = self.viewer.as_mut() {
                    viewer.take_page(event);
                }
            }
            // What waited for a compaction between turns goes when it is over; during a turn, the turn's end sends it.
            Some("compaction") if !self.session.compacting() && !self.session.busy => self.send_queued(now),
            _ => {}
        }
        // A relaunch elsewhere (§8g) or a restart on the new version is the launcher's to do; both are `{switch, ..}` objects.
        let effects = event.get("effects");
        if let Some(choice) = ["relaunch", "restart"]
            .iter()
            .find_map(|key| effects.and_then(|e| e.get(*key)).and_then(|r| r.get("switch")).and_then(Value::as_str))
            .filter(|choice| !choice.is_empty() && self.beside.is_none())
        {
            self.write_switch(format!("space\n{}\n{choice}", self.folder_to_name()), now);
        }
    }

    /// The next page of the open compaction text, once the person has scrolled near the end of what is here.
    pub(crate) fn fetch_page(&mut self, now: Instant) {
        let Some(viewer) = self.viewer.as_mut() else { return };
        let Some(offset) = viewer.wants_page() else { return };
        let Some(paging) = viewer.paging.as_mut() else { return };
        paging.loading = true;
        let request = json!({"type": "compaction_context", "id": paging.id, "offset": offset});
        self.send(&request, now);
    }

    /// A click on "Read what the context holds now": opens the text and asks for its first page.
    fn open_context(&mut self, index: usize, now: Instant) {
        // Over a helper's session the block belongs to that helper's own context, which the core does not serve.
        if !self.session.reads_context || self.helpers.as_ref().is_some_and(|h| h.child.is_some()) {
            return;
        }
        let Some(Item::Compaction(block)) = self.session.items.get(index) else { return };
        let id = block.id.clone();
        self.viewer = Some(Viewer::of_compaction(&id));
        self.fetch_page(now);
    }

    /// The journal the hub sends a window that comes to a session. It stands before whatever this
    /// window has written meanwhile.
    fn join_history(&mut self, event: &Value, now: Instant) {
        let events = event.get("events").and_then(Value::as_array).cloned().unwrap_or_default();
        let has_more = event.get("has_more").and_then(Value::as_bool) == Some(true);
        let written = std::mem::take(&mut self.session.items);
        let turn = (self.session.busy, self.session.busy_since);
        self.replay(History { events, has_more }, now);
        if !written.is_empty() {
            self.session.items.extend(written);
            (self.session.busy, self.session.busy_since) = turn;
        }
        self.scroll = 0;
    }

    /// Shows a session's journal: the events go through the same `apply` as live ones.
    fn replay(&mut self, history: History, now: Instant) {
        let (name, title) = (self.session.name.clone(), self.session.title.clone());
        self.session.clear();
        self.session.name = name;
        // The journal records no title (it is made after its turn), so the one the core announced stays.
        self.session.title = title;
        let russian = strings().russian;
        for event in &history.events {
            // A journal holds no dialogs that are still open.
            if event.get("type").and_then(Value::as_str) == Some("input_request") {
                continue;
            }
            self.session.apply(event, now, russian);
        }
        if history.has_more {
            self.session.items.insert(0, Item::Note { text: crate::glyphs::glyphs().ellipsis.to_string(), tone: crate::state::Tone::Muted });
        }
        self.session.busy = false;
        self.session.busy_since = None;
        self.session.settle_helpers();
    }

    // ---- input ----

    pub(crate) fn on_event(&mut self, event: Event, now: Instant) {
        if self.screen.is_some() && !matches!(event, Event::FocusGained | Event::FocusLost | Event::Resize(..)) {
            return self.list_input(event, now);
        }
        self.apply_event(event, now);
        if let Some(request) = self.paths.wanted(&self.input.text) {
            self.send(&request, now);
        }
    }

    fn apply_event(&mut self, event: Event, now: Instant) {
        match event {
            Event::Key(key) if key.kind != KeyEventKind::Release => {
                self.last_key = now;
                self.on_key(key, now);
            }
            Event::Paste(text) => {
                self.last_key = now;
                self.paste(&text, now);
            }
            Event::Mouse(mouse) => self.on_mouse(mouse, now),
            Event::FocusGained => self.focused = true,
            Event::FocusLost => {
                self.focused = false;
                self.winter.pause(now);
            }
            _ => {}
        }
    }

    /// A paste: into a text dialog as it is; into the input a dropped picture's path becomes an
    /// attachment, and a paste that brings no text (the terminal had only a picture) reads the clipboard.
    fn paste(&mut self, text: &str, now: Instant) {
        if self.text_dialog() {
            return self.answer.insert(text);
        }
        // The `/btw` panel stands where the input is: nothing is written behind it.
        if self.session.asks.front().is_some() || self.core_error.is_some() && !self.session.ready || self.session.closed.is_some() || self.btw.panel().is_some() {
            return;
        }
        // A helper's session takes no typing; over the picker a paste gives the input back.
        if self.helpers.as_ref().is_some_and(|h| h.child.is_some()) {
            return;
        }
        self.helpers = None;
        // A paste changes the message, so it is no longer the one Enter was pressed on.
        self.send_when_ready = false;
        if text.is_empty() {
            return self.paste_from_clipboard(now);
        }
        // Pasted into the empty field, a "!" line comes in shell mode, as if typed.
        if let Some(command) = text.strip_prefix(SHELL_MARK)
            && self.input.enter_shell()
        {
            return self.input.insert(command);
        }
        match attach::from_paste(self.next_image, text) {
            Some(made) => made.into_iter().for_each(|one| self.put_attachment(one, now)),
            None => self.input.insert(text),
        }
        self.input.absorb_mark();
    }

    /// Ctrl+V: a picture on the clipboard is attached; otherwise its text is pasted.
    fn paste_from_clipboard(&mut self, now: Instant) {
        if self.text_dialog() {
            if let Some(text) = attach::clipboard_text() {
                self.answer.insert(&text);
            } else {
                self.toast(strings().no_clipboard_text.to_string(), true, now);
            }
            return;
        }
        match attach::from_clipboard(self.next_image) {
            attach::Clipboard::Pictures(made) => made.into_iter().for_each(|one| self.put_attachment(one, now)),
            attach::Clipboard::Text(text) => self.paste(&text, now),
            attach::Clipboard::Empty => self.toast(strings().no_clipboard.to_string(), true, now),
        }
    }

    fn put_attachment(&mut self, made: Result<Attachment, String>, now: Instant) {
        let attachment = match made {
            Ok(attachment) => attachment,
            Err(error) => return self.toast(error, true, now),
        };
        if self.attached().len() >= attach::MAX_IMAGES {
            return self.toast(strings().too_many_images.to_string(), true, now);
        }
        if self.pictures
            && let Err(error) = attachment.upload(&mut io::stdout())
        {
            self.toast(error.to_string(), true, now);
        }
        self.input.insert(&format!("[Image #{}] ", attachment.id));
        self.next_image = self.next_image.max(attachment.id + 1);
        self.attachments.push(attachment);
    }

    /// The attachments whose markers are still in the input, in the input's order.
    pub fn attached(&self) -> Vec<&Attachment> {
        attach::markers(&self.input.text).into_iter().filter_map(|id| self.attachments.iter().find(|a| a.id == id)).collect()
    }

    fn attached_in(&self, text: &str) -> Vec<&Attachment> {
        attach::markers(text).into_iter().filter_map(|id| self.attachments.iter().find(|a| a.id == id)).collect()
    }

    /// After a request is sent its pictures leave the terminal too.
    fn drop_attachments(&mut self) {
        if self.pictures {
            for attachment in &self.attachments {
                if let Err(error) = attachment.forget(&mut io::stdout()) {
                    eprintln!("kvist-space: could not remove a picture: {error}");
                }
            }
        }
        self.attachments.clear();
    }

    /// Lets go of the pictures one sent message named; the input may be writing about others.
    fn release_attachments(&mut self, text: &str) {
        let sent = attach::markers(text);
        let pictures = self.pictures;
        self.attachments.retain(|attachment| {
            if !sent.contains(&attachment.id) {
                return true;
            }
            if pictures && let Err(error) = attachment.forget(&mut io::stdout()) {
                eprintln!("kvist-space: could not remove a picture: {error}");
            }
            false
        });
    }

    pub(crate) fn text_dialog(&self) -> bool {
        self.session.asks.front().is_some_and(|a| matches!(a.kind, AskKind::Text | AskKind::Secret))
    }

    fn on_mouse(&mut self, mouse: MouseEvent, now: Instant) {
        self.mouse = Some((mouse.column, mouse.row));
        match mouse.kind {
            MouseEventKind::ScrollUp => self.wheel(mouse.column, mouse.row, true),
            MouseEventKind::ScrollDown => self.wheel(mouse.column, mouse.row, false),
            MouseEventKind::Down(MouseButton::Left) => self.mouse_down(mouse.column, mouse.row, now),
            MouseEventKind::Down(MouseButton::Right) => self.right_click(mouse.column, mouse.row),
            MouseEventKind::Drag(MouseButton::Left) => self.mouse_drag(mouse.column, mouse.row),
            MouseEventKind::Up(MouseButton::Left) => self.mouse_up(mouse.column, mouse.row, now),
            _ => {}
        }
    }

    /// Only an editable field can own the context menu. A text dialog is drawn over the main input.
    pub(crate) fn context_ready(&self) -> bool {
        self.text_dialog() || self.session.asks.is_empty()
            && self.viewer.is_none()
            && self.helpers.is_none()
            && self.session.closed.is_none()
            && (self.session.ready || self.core_error.is_none())
    }

    /// A right click on the input opens its menu at that point; anywhere else it closes it.
    fn right_click(&mut self, x: u16, y: u16) {
        let on_input = self.context_ready() && self.input_area.is_some_and(|area| area.contains(Position { x, y }));
        self.context = on_input.then_some((x, y));
    }

    /// The conversation's (row, column) under a point, clamped into it; `None` outside it.
    fn chat_point(&self, x: u16, y: u16, clamp: bool) -> Option<(usize, u16)> {
        let area = self.chat_area?;
        if !clamp && !area.contains(Position { x, y }) {
            return None;
        }
        let y = y.clamp(area.top(), area.bottom().saturating_sub(1));
        let x = x.clamp(area.left(), area.right().saturating_sub(1));
        let row = self.view_start + usize::from(y - area.y);
        (row < self.rows.len()).then_some((row, x - area.x))
    }

    /// Anything clickable but the conversation acts at once; in the conversation a press may
    /// start a selection, so a click there acts on release. Two clicks select a word, three a line.
    fn mouse_down(&mut self, x: u16, y: u16, now: Instant) {
        self.last_key = now;
        // The open menu takes a click on one of its items; any other click closes it and stops there.
        if self.context.is_some() {
            return match self.hit_at(x, y) {
                Some(hit @ (Hit::Copy | Hit::Paste | Hit::SelectAll | Hit::DeleteText)) => self.click(hit, now),
                _ => self.context = None,
            };
        }
        let hit = self.hit_at(x, y);
        // A click away from the field gives up whatever was selected in it.
        if !self.input_area.is_some_and(|area| area.contains(Position { x, y })) {
            self.input.unselect();
        }
        // What lies in the conversation acts on release, so a drag that starts on it selects text instead.
        if let Some(hit) = hit.filter(|h| !matches!(h, Hit::Item(_) | Hit::Undo(_))) {
            return self.click(hit, now);
        }
        // A dialog is modal: a click off its buttons neither selects nor opens anything behind it.
        if self.session.asks.front().is_some() {
            return;
        }
        let Some(point) = self.chat_point(x, y, false) else {
            self.selection = None;
            return;
        };
        let count = match self.last_click {
            Some((at, (lx, ly), n)) if now.saturating_duration_since(at) < MULTI_CLICK && (lx, ly) == (x, y) => n % 3 + 1,
            _ => 1,
        };
        self.last_click = Some((now, (x, y), count));
        self.press = Some(Press { at: point, dragged: false });
        match count {
            2 => self.select_word(point, now),
            3 => self.select_line(point.0, now),
            _ => self.selection = None,
        }
    }

    fn mouse_drag(&mut self, x: u16, y: u16) {
        if self.press.is_some() {
            self.drag_to(x, y);
        }
    }

    fn drag_to(&mut self, x: u16, y: u16) {
        let Some(point) = self.chat_point(x, y, true) else { return };
        let Some(press) = self.press.as_mut() else { return };
        press.dragged = true;
        self.selection = Some(Selection { anchor: press.at, head: point });
    }

    fn mouse_up(&mut self, x: u16, y: u16, now: Instant) {
        let Some(press) = self.press.take() else { return };
        if press.dragged {
            return self.copy_selection(now);
        }
        if self.last_click.is_some_and(|(_, _, n)| n > 1) {
            return;
        }
        if let Some(hit) = self.hit_at(x, y) {
            self.click(hit, now);
        }
    }

    /// The characters of a conversation row by column, as drawn.
    fn row_cells(&self, row: usize) -> Vec<(u16, char)> {
        let Some(row) = self.rows.get(row) else { return Vec::new() };
        let mut col = row.x;
        let mut out = Vec::new();
        for span in &row.line.spans {
            for ch in span.content.chars() {
                out.push((col, ch));
                col += unicode_width::UnicodeWidthChar::width(ch).unwrap_or(0) as u16;
            }
        }
        out
    }

    /// The selected text, one line per row, without the spaces that end a row.
    pub fn selected_text(&self) -> String {
        let Some(selection) = self.selection else { return String::new() };
        let ((top_row, top_col), (bottom_row, bottom_col)) = selection.ordered();
        let mut lines = Vec::new();
        for row in top_row..=bottom_row.min(self.rows.len().saturating_sub(1)) {
            let from = if row == top_row { top_col } else { 0 };
            let to = if row == bottom_row { bottom_col } else { u16::MAX };
            let text: String = self.row_cells(row).into_iter().filter(|(c, _)| *c >= from && *c <= to).map(|(_, ch)| ch).collect();
            lines.push(text.replace('\u{a0}', " ").trim_end().to_string());
        }
        lines.join("\n")
    }

    fn select_word(&mut self, (row, col): (usize, u16), now: Instant) {
        let cells = self.row_cells(row);
        let Some(at) = cells.iter().rposition(|(c, _)| *c <= col) else { return };
        let word = |ch: char| !ch.is_whitespace() && ch != '\u{a0}';
        if !word(cells[at].1) {
            return;
        }
        let start = (0..=at).rev().take_while(|i| word(cells[*i].1)).last().unwrap_or(at);
        let end = (at..cells.len()).take_while(|i| word(cells[*i].1)).last().unwrap_or(at);
        self.selection = Some(Selection { anchor: (row, cells[start].0), head: (row, cells[end].0) });
        self.copy_selection(now);
    }

    fn select_line(&mut self, row: usize, now: Instant) {
        let width = self.chat_area.map_or(u16::MAX, |a| a.width.saturating_sub(1));
        self.selection = Some(Selection { anchor: (row, 0), head: (row, width) });
        self.copy_selection(now);
    }

    /// The conversation's selection, else the message's: what Ctrl+Shift+C and the menu's copy take.
    fn copy_any(&mut self, now: Instant) {
        if self.selection.is_some() {
            return self.copy_selection(now);
        }
        if let Some((start, end)) = self.input.selection() {
            let text = self.input.text.get(start..end).unwrap_or_default().to_string();
            self.copy_text(&text, now);
        }
    }

    /// Claude Code copies a selection when the mouse is released (and on Ctrl+C).
    fn copy_selection(&mut self, now: Instant) {
        let text = self.selected_text();
        self.copy_text(&text, now);
    }

    /// The text goes to the system clipboard, and to the terminal when nothing there takes it.
    fn copy_text(&mut self, text: &str, now: Instant) {
        if text.trim().is_empty() {
            return;
        }
        match clipboard::copy(text) {
            Ok(()) => self.notify(strings().copied.to_string(), now),
            Err(error) => self.toast(error, true, now),
        }
    }

    fn wheel(&mut self, x: u16, y: u16, up: bool) {
        let step = |value: usize| if up { value + WHEEL_ROWS } else { value.saturating_sub(WHEEL_ROWS) };
        if let Some(viewer) = self.viewer.as_mut() {
            viewer.scroll = if up { viewer.scroll.saturating_sub(WHEEL_ROWS) } else { viewer.scroll + WHEEL_ROWS };
            return;
        }
        if self.session.asks.front().is_some() && self.dialog_area.is_some_and(|a| a.contains(Position { x, y })) {
            self.dialog_scroll = if up { self.dialog_scroll.saturating_sub(WHEEL_ROWS) } else { self.dialog_scroll + WHEEL_ROWS };
            return;
        }
        if self.btw_area.is_some_and(|a| a.contains(Position { x, y })) {
            return self.scroll_btw(if up { -(WHEEL_ROWS as isize) } else { WHEEL_ROWS as isize });
        }
        if self.context.is_none() && self.session.asks.is_empty() && self.sidebar_scroll.wheel(x, y, up) {
            return;
        }
        if let Some(&(_, index)) = self.block_hits.iter().find(|(rect, _)| rect.contains(Position { x, y })) {
            let moved = match self.session.items.get_mut(index) {
                Some(Item::Tool(tool)) => tool.stream.as_mut().is_some_and(|block| block.scroll(up)),
                _ => false,
            };
            if moved {
                self.session.revision += 1;
            }
            return;
        }
        self.scroll = step(self.scroll);
    }

    pub(crate) fn click(&mut self, hit: Hit, now: Instant) {
        match hit {
            Hit::Item(index) => self.toggle(index, now),
            Hit::Undo(index) => self.undo_remembered(index, now),
            Hit::Context(index) => self.open_context(index, now),
            Hit::Helper(row) => self.open_listed(row, now),
            Hit::Helpers => self.toggle_helpers(),
            Hit::Leave => self.leave_helpers(),
            Hit::Tasks => self.fold_tasks(),
            Hit::File(index) => self.show_file(index),
            Hit::Choice(index) => {
                self.dialog_selected = index;
                self.answer_front(true, now);
            }
            Hit::Yes => {
                self.dialog_selected = 0;
                self.answer_front(true, now);
            }
            Hit::No | Hit::Always => {
                let buttons = self.session.asks.front().map(confirm_buttons).unwrap_or_default();
                self.dialog_selected = buttons.iter().position(|b| *b == hit).unwrap_or(0);
                self.answer_front(true, now);
            }
            Hit::Slash(index) => {
                self.pick = index;
                self.enter(now);
            }
            Hit::Stop => self.stop(now),
            Hit::Bottom => self.scroll = 0,
            // Only the list of sessions draws these, and it takes its own clicks.
            Hit::Session(_) | Hit::Back => {}
            Hit::Copy => {
                self.context = None;
                self.copy_any(now);
            }
            Hit::Paste => {
                self.context = None;
                self.paste_from_clipboard(now);
            }
            Hit::SelectAll => {
                self.context = None;
                self.input.select_all();
            }
            Hit::DeleteText => {
                self.context = None;
                self.input.delete_selection();
            }
        }
    }

    fn fold_tasks(&mut self) {
        self.session.tasks.folded = !self.session.tasks.folded;
    }

    /// A click in the conversation: a call or a thought opens in place, a helper's rows open its session.
    fn toggle(&mut self, index: usize, now: Instant) {
        let session = helpers::shown_mut(&mut self.session, &mut self.helpers);
        let helper = match session.items.get_mut(index) {
            Some(Item::Tool(tool)) => {
                tool.open = !tool.open;
                None
            }
            Some(Item::Thought { open, .. }) => {
                *open = !*open;
                None
            }
            Some(Item::Compaction(block)) => {
                block.open = block.foldable() && !block.open;
                None
            }
            Some(Item::Agent(agent)) => Some(agent.session.clone()),
            Some(Item::Ended { session, .. }) => Some(session.clone()),
            _ => return,
        };
        match helper {
            Some(name) => self.open_helper(&name, now),
            None => session.revision += 1,
        }
    }

    fn undo_remembered(&mut self, index: usize, now: Instant) {
        if let Some(request) = helpers::shown_mut(&mut self.session, &mut self.helpers).ask_undo(index) {
            self.send(&request, now);
        }
    }

    fn show_file(&mut self, index: usize) {
        let Some(file) = self.session.files.get(index) else { return };
        let text = if file.patches.is_empty() {
            format!("+{}{}", file.added, crate::sidebar::removed_suffix(file.removed))
        } else {
            file.patches.join("\n")
        };
        self.viewer = Some(Viewer::new(file.path.clone(), text));
    }

    pub(crate) fn on_key(&mut self, key: KeyEvent, now: Instant) {
        let ctrl = key.modifiers.contains(KeyModifiers::CONTROL);
        let alt = key.modifiers.contains(KeyModifiers::ALT);
        let shift = key.modifiers.contains(KeyModifiers::SHIFT);
        // Esc twice is one gesture: anything typed between the presses starts it over.
        if key.code != KeyCode::Esc {
            self.clear_at = None;
        }
        // Any key takes the input's menu away; Esc only closes it.
        if self.context.take().is_some() && key.code == KeyCode::Esc {
            return;
        }
        if ctrl && shift && matches!(key.code, KeyCode::Char('c' | 'C')) {
            return self.copy_any(now);
        }
        if ctrl && key.code == KeyCode::Char('c') {
            return self.interrupt(now);
        }
        // There is nothing to the left of an empty input but the other sessions.
        if self.hub && key.code == KeyCode::Left && key.modifiers.is_empty() && self.left_is_free() {
            return self.show_list(now);
        }
        if !self.session.ready {
            return self.starting_key(key, now);
        }
        if !keeps_selection(&key) {
            self.selection = None;
        }
        if self.viewer.is_some() {
            return self.viewer_key(key);
        }
        if self.session.asks.front().is_some() {
            return self.dialog_key(key, now);
        }
        if self.btw.panel().is_some() {
            return self.btw_key(key, now);
        }
        if self.helpers.is_some() {
            return self.helpers_key(key, now);
        }
        if self.session.closed.is_some() {
            return self.closed_key(key, now);
        }
        if shell_key(&mut self.input, &key) {
            self.pick = 0;
            return;
        }
        if self.beside.is_none() && !ctrl && !alt && (key.code == KeyCode::BackTab || (shift && key.code == KeyCode::Tab)) {
            return self.toggle_background(now);
        }
        if shift && !ctrl && !alt && matches!(key.code, KeyCode::Up | KeyCode::Down) {
            return self.step_effort(key.code == KeyCode::Up, now);
        }
        // Glass's command list: the arrows walk it round, Tab completes the name, Enter runs the chosen one.
        let shown = self.menu().len();
        if shown > 0 && !ctrl && !alt {
            match key.code {
                KeyCode::Up | KeyCode::Down => {
                    self.pick = slash::step(shown, self.chosen(), if key.code == KeyCode::Up { -1 } else { 1 });
                    return;
                }
                KeyCode::Tab => {
                    let name = &self.menu()[self.chosen()].name;
                    self.input.set(&crate::mentions::filled(&self.input.text, name));
                    self.pick = 0;
                    return;
                }
                KeyCode::Esc => {
                    self.input.take();
                    self.pick = 0;
                    return;
                }
                _ => {}
            }
        }
        match key.code {
            KeyCode::Esc => self.escape(now),
            KeyCode::Enter if !(alt || shift || ctrl) => self.enter(now),
            KeyCode::PageUp => self.scroll += 10,
            KeyCode::PageDown => self.scroll = self.scroll.saturating_sub(10),
            KeyCode::End if ctrl => self.scroll = 0,
            KeyCode::Home if ctrl => self.scroll = usize::MAX / 2,
            KeyCode::Char('d') if ctrl && self.input.is_empty() => self.quit = true,
            KeyCode::Char('n') if ctrl => self.run_slash("new", Vec::new(), now),
            KeyCode::Char('t') if ctrl => self.fold_tasks(),
            KeyCode::Up if !(ctrl || alt) && self.input.is_empty() && !self.queued.is_empty() => self.recall_queued(now),
            // As in OpenCode: ↓ with nowhere to go in the message opens the helpers.
            KeyCode::Down if !(ctrl || alt) && self.input.at_end() => self.toggle_helpers(),
            _ => self.write_key(key, now),
        }
    }

    /// Whether ← has nothing else to do here: an empty field, or a dialog with nothing to its left.
    pub(crate) fn left_is_free(&self) -> bool {
        if self.viewer.is_some() || self.context.is_some() {
            return false;
        }
        match self.session.asks.front().map(|ask| ask.kind) {
            Some(AskKind::Choice) => true,
            // The buttons stand side by side: ← leaves from the first one.
            Some(AskKind::Confirm) => self.dialog_selected == 0,
            Some(AskKind::Text | AskKind::Secret) => self.answer.is_empty(),
            None => self.btw.panel().is_none() && self.helpers.is_none() && self.input.is_empty() && !self.input.shell,
        }
    }

    /// The keys that write the message, the same before and after the core is up.
    pub(crate) fn write_key(&mut self, key: KeyEvent, now: Instant) {
        let ctrl = key.modifiers.contains(KeyModifiers::CONTROL);
        let alt = key.modifiers.contains(KeyModifiers::ALT);
        match key.code {
            KeyCode::Char('v' | 'V') if ctrl => self.paste_from_clipboard(now),
            KeyCode::Insert if key.modifiers.contains(KeyModifiers::SHIFT) => self.paste_from_clipboard(now),
            // Backspace over a selection takes all of it, before any marker of one picture is considered.
            KeyCode::Backspace if !ctrl && !alt && self.input.has_selection() => {
                self.input.delete_selection();
            }
            KeyCode::Backspace if !ctrl && !alt && attach::marker_before(&self.input.text, self.input.cursor).is_some() => {
                let start = attach::marker_before(&self.input.text, self.input.cursor).unwrap_or(self.input.cursor);
                self.input.text.replace_range(start..self.input.cursor, "");
                self.input.cursor = start;
            }
            // Only a modified Enter gets here: a new line.
            KeyCode::Enter => self.input.insert("\n"),
            KeyCode::Char('j') if ctrl => self.input.insert("\n"),
            KeyCode::Up => self.input.up(),
            KeyCode::Down => self.input.down(),
            _ => edit(&mut self.input, key, true),
        }
        if matches!(key.code, KeyCode::Char(_) | KeyCode::Backspace | KeyCode::Delete) {
            self.pick = 0;
        }
        self.input.absorb_mark();
    }

    /// The core is still starting: the message can be written already, and Enter holds it until hello.
    fn starting_key(&mut self, key: KeyEvent, now: Instant) {
        // A core that failed to start will take nothing.
        if self.core_error.is_some() {
            return;
        }
        let ctrl = key.modifiers.contains(KeyModifiers::CONTROL);
        let modified = key.modifiers.intersects(KeyModifiers::SHIFT | KeyModifiers::ALT | KeyModifiers::CONTROL);
        if shell_key(&mut self.input, &key) {
            self.send_when_ready = false;
            return;
        }
        match key.code {
            KeyCode::Enter if !modified => self.send_when_ready = self.input.message().is_some(),
            KeyCode::Esc => self.send_when_ready = false,
            KeyCode::Char('d') if ctrl && self.input.is_empty() => self.quit = true,
            _ => {
                self.send_when_ready = false;
                self.write_key(key, now);
            }
        }
    }

    /// Sends what Enter held while the core was starting, once it is up.
    fn send_held(&mut self, now: Instant) {
        if self.send_when_ready && self.session.ready {
            self.send_when_ready = false;
            self.enter(now);
        }
    }

    /// A closed session takes no typing: Enter opens a new one, the conversation can still be read.
    fn closed_key(&mut self, key: KeyEvent, now: Instant) {
        let ctrl = key.modifiers.contains(KeyModifiers::CONTROL);
        match key.code {
            // Beside the list the closed one may have no core to answer a command.
            KeyCode::Enter if self.beside.is_some() => self.wish = Some(Wish::Move(None)),
            KeyCode::Enter => self.run_slash("new", Vec::new(), now),
            KeyCode::Char('n') if ctrl => self.run_slash("new", Vec::new(), now),
            KeyCode::Char('d') if ctrl => self.quit = true,
            KeyCode::Down => self.toggle_helpers(),
            KeyCode::PageUp => self.scroll += 10,
            KeyCode::PageDown => self.scroll = self.scroll.saturating_sub(10),
            KeyCode::End if ctrl => self.scroll = 0,
            KeyCode::Home if ctrl => self.scroll = usize::MAX / 2,
            _ => {}
        }
    }

    /// Shift+Tab: the original stars instead of the winter scene, and back again,
    /// cross-fading over six hundred milliseconds.
    fn toggle_background(&mut self, now: Instant) {
        use crate::winter::Mode;
        let next = if self.winter.mode == Mode::Stars {
            self.background_restore.take().unwrap_or(Mode::Animated)
        } else {
            self.background_restore = Some(self.winter.mode);
            Mode::Stars
        };
        self.winter.set_mode_at(next, Some(now));
    }

    /// `/snow`: the snowy landscape or the stars, kept for the next launches (Shift+Tab switches only this one).
    fn toggle_snow(&mut self, now: Instant) {
        use crate::winter::Mode;
        let on = !matches!(self.winter.mode, Mode::Animated | Mode::Static);
        self.background_restore = None;
        self.winter.set_mode_at(if on { Mode::Animated } else { Mode::Stars }, Some(now));
        match crate::season::save_snow(on) {
            Ok(()) => self.notify(if on { strings().snow_on } else { strings().snow_off }.to_string(), now),
            Err(error) => self.toast(format!("{}: {error}", strings().snow_not_saved), true, now),
        }
    }

    /// Shift+↑ / Shift+↓: one reasoning-effort level up or down (the core's `effort` command). The new
    /// level shows at once, so quick presses add up; the core's answer confirms or corrects it.
    /// During a turn the request in flight keeps its level, and the next one goes with the new.
    fn step_effort(&mut self, up: bool, now: Instant) {
        if self.beside.is_some() && !self.session.serves("effort") {
            return self.toast(strings().list_open_first.to_string(), true, now);
        }
        if !self.session.takes_now("effort") {
            return self.toast(strings().effort_busy.to_string(), true, now);
        }
        // "persistent" is costly and unattended: chosen with /effort, never reached by stepping.
        // It sits one past the end here, so only a step down leaves it.
        let unknown = if self.session.effort == "persistent" { EFFORTS.len() } else { 2 };
        let at = EFFORTS.iter().position(|e| *e == self.session.effort).unwrap_or(unknown);
        let next = if up { (at + 1).min(EFFORTS.len() - 1).max(at) } else { at.saturating_sub(1) };
        if next == at {
            return;
        }
        self.session.effort = EFFORTS[next].to_string();
        self.run_slash("effort", vec![EFFORTS[next].to_string()], now);
    }

    /// Enter: while the command list is open it runs (or completes) the chosen command; otherwise it sends.
    fn enter(&mut self, now: Instant) {
        match crate::mentions::enter(&self.input.text, &self.mentions, &self.paths, self.chosen()) {
            Enter::Fill(text) => {
                self.input.set(&text);
                self.pick = 0;
            }
            Enter::Submit(text) => {
                self.input.set(&text);
                self.pick = 0;
                self.submit(now);
            }
        }
    }

    /// Ctrl+C, as in Claude Code: a selection is copied; otherwise an open dialog or file is closed,
    /// text in the input is cleared, and an empty input asks for a second press within five seconds to quit.
    fn interrupt(&mut self, now: Instant) {
        if self.selection.is_some() {
            return self.copy_selection(now);
        }
        if self.viewer.take().is_some() {
            return;
        }
        if self.session.asks.front().is_some() {
            return self.answer_front(false, now);
        }
        if self.btw.panel().is_some() {
            return self.close_btw(now);
        }
        if self.helpers.is_some() {
            return self.leave_helpers();
        }
        if !self.input.is_empty() {
            self.input.take();
            self.pick = 0;
            return;
        }
        if self.quit_armed(now) {
            self.quit = true;
            return;
        }
        self.quit_at = Some(now);
        self.notify(strings().quit_again.to_string(), now);
    }

    /// Esc: stops a running turn at once, as in Claude Code; otherwise the second press on a filled
    /// message clears it, so one Esc never loses what was written.
    fn escape(&mut self, now: Instant) {
        if self.can_stop() {
            self.clear_at = None;
            return self.stop(now);
        }
        if self.just_stopped(now) {
            return;
        }
        if self.input.is_empty() {
            self.clear_at = None;
            return;
        }
        if self.clear_armed(now) {
            self.clear_at = None;
            self.input.take();
            self.pick = 0;
        } else {
            self.clear_at = Some(now);
        }
    }

    /// A compaction between turns and a reading are stopped like a turn: the core's `cancel` ends them.
    pub fn can_stop(&self) -> bool {
        self.session.busy || self.session.compacting() || self.reading
    }

    /// Stops what runs. The task, its conversation and what works in the background stay, and a message that
    /// waited goes next; one that nothing has come of yet returns to the input (`unsent`).
    fn stop(&mut self, now: Instant) {
        if !self.can_stop() || self.just_stopped(now) {
            return;
        }
        self.stop_at = Some(now);
        if self.session.busy && self.session.interrupts {
            return self.send(&json!({"type": "interrupt", "unsend": true}), now);
        }
        self.cancel(now);
    }

    /// The second Esc of a quick double press: it must not stop the turn a waiting message has just begun.
    fn just_stopped(&self, now: Instant) -> bool {
        self.stop_at.is_some_and(|at| now.saturating_duration_since(at) < STOP_AGAIN)
    }

    fn viewer_key(&mut self, key: KeyEvent) {
        let Some(viewer) = self.viewer.as_mut() else { return };
        match key.code {
            KeyCode::Esc | KeyCode::Char('q') | KeyCode::Enter => self.viewer = None,
            KeyCode::Up => viewer.scroll = viewer.scroll.saturating_sub(1),
            KeyCode::Down => viewer.scroll += 1,
            KeyCode::PageUp => viewer.scroll = viewer.scroll.saturating_sub(20),
            KeyCode::PageDown | KeyCode::Char(' ') => viewer.scroll += 20,
            KeyCode::Home => viewer.scroll = 0,
            KeyCode::End => viewer.scroll = usize::MAX / 2,
            _ => {}
        }
    }

    /// Keys while the `/btw` panel is in the input's place. None of them reaches the running turn.
    fn btw_key(&mut self, key: KeyEvent, now: Instant) {
        let modified = key.modifiers.intersects(KeyModifiers::CONTROL | KeyModifiers::ALT);
        match key.code {
            KeyCode::Esc => self.close_btw(now),
            // The same key on the Russian layout types a Cyrillic letter.
            KeyCode::Char('c' | 'с') if !modified => {
                let answer = self.btw.panel().map(|panel| panel.answer.clone()).unwrap_or_default();
                self.copy_text(&answer, now);
            }
            KeyCode::Up => self.scroll_btw(-1),
            KeyCode::Down => self.scroll_btw(1),
            KeyCode::PageUp => self.scroll_btw(-10),
            KeyCode::PageDown => self.scroll_btw(10),
            _ => {}
        }
    }

    /// The drawing keeps the line inside the answer.
    fn scroll_btw(&mut self, rows: isize) {
        if let Some(panel) = self.btw.panel_mut() {
            panel.scroll = panel.scroll.saturating_add_signed(rows);
        }
    }

    fn close_btw(&mut self, now: Instant) {
        // One Esc stops a turn: the second of a quick double press must not reach past the panel to it.
        self.stop_at = Some(now);
        self.btw_area = None;
        if let Some(stop) = self.btw.close() {
            self.send(&stop, now);
        }
    }

    fn dialog_key(&mut self, key: KeyEvent, now: Instant) {
        let Some(ask) = self.session.asks.front() else { return };
        let kind = ask.kind;
        let count = match kind {
            AskKind::Choice => ask.choices.len(),
            AskKind::Confirm => confirm_buttons(ask).len(),
            _ => 0,
        };
        match key.code {
            KeyCode::Esc => self.answer_front(false, now),
            KeyCode::Enter => self.answer_front(true, now),
            KeyCode::PageUp => self.dialog_scroll = self.dialog_scroll.saturating_sub(10),
            KeyCode::PageDown => self.dialog_scroll += 10,
            KeyCode::Up | KeyCode::Left | KeyCode::BackTab if count > 0 => {
                self.dialog_selected = (self.dialog_selected + count - 1) % count;
            }
            KeyCode::Down | KeyCode::Right | KeyCode::Tab if count > 0 => {
                self.dialog_selected = (self.dialog_selected + 1) % count;
            }
            KeyCode::Char('y') if kind == AskKind::Confirm => {
                self.dialog_selected = 0;
                self.answer_front(true, now);
            }
            KeyCode::Char('a') if kind == AskKind::Confirm && count == 3 => {
                self.dialog_selected = 1;
                self.answer_front(true, now);
            }
            KeyCode::Char('n') if kind == AskKind::Confirm => {
                self.dialog_selected = count - 1;
                self.answer_front(true, now);
            }
            // The same key on a Russian layout types a Cyrillic letter.
            KeyCode::Char(c) if !key.modifiers.contains(KeyModifiers::CONTROL)
                && ask.choices.iter().any(|choice| choice.key == Some(latin(c))) => {
                self.dialog_selected = ask.choices.iter().position(|choice| choice.key == Some(latin(c))).unwrap_or(0);
                self.answer_front(true, now);
            }
            KeyCode::Char(c) if kind == AskKind::Choice && c.is_ascii_digit() => {
                let index = c.to_digit(10).unwrap_or(0) as usize;
                if (1..=count).contains(&index) {
                    self.dialog_selected = index - 1;
                    self.answer_front(true, now);
                }
            }
            KeyCode::Char('v') if self.text_dialog() && key.modifiers.contains(KeyModifiers::CONTROL) => self.paste_from_clipboard(now),
            KeyCode::Insert if self.text_dialog() && key.modifiers.contains(KeyModifiers::SHIFT) => self.paste_from_clipboard(now),
            _ if matches!(kind, AskKind::Text | AskKind::Secret) => edit(&mut self.answer, key, kind == AskKind::Text),
            _ => {}
        }
    }

    /// Opens the front question fresh when it changed: the cursor on its current value.
    pub(crate) fn prepare_dialog(&mut self) {
        let Some(ask) = self.session.asks.front() else {
            if !self.dialog_id.is_empty() { self.context = None; }
            self.dialog_id.clear();
            return;
        };
        if ask.id == self.dialog_id {
            return;
        }
        self.context = None;
        self.dialog_id = ask.id.clone();
        self.dialog_scroll = 0;
        self.dialog_selected = ask.choices.iter().position(|c| c.value == ask.current).unwrap_or(0);
        self.answer = Input::default();
        if ask.kind == AskKind::Text {
            self.answer.set(&ask.current);
        }
    }

    /// Answers the front question: with the selection (`take`) or as cancelled.
    fn answer_front(&mut self, take: bool, now: Instant) {
        let Some(ask) = self.session.asks.pop_front() else { return };
        self.session.revision += 1;
        if ask.id == INTERFACE_REQUEST {
            let chosen = take.then(|| ask.choices.get(self.dialog_selected).map(|c| c.value.clone())).flatten();
            if let Some(chosen) = chosen.filter(|c| c != "space") {
                self.write_switch(format!("{chosen}\n{}", self.folder_to_name()), now);
            }
            return;
        }
        let reply = match (ask.kind, take) {
            (AskKind::Confirm, take) => {
                let answer = confirm_buttons(&ask).get(self.dialog_selected).copied().filter(|_| take).unwrap_or(Hit::No);
                json!({"request_id": ask.id, "approved": answer != Hit::No, "remember": answer == Hit::Always})
            }
            (AskKind::Choice, true) => json!({"request_id": ask.id, "value": ask.choices.get(self.dialog_selected).map(|c| c.value.clone())}),
            (AskKind::Text | AskKind::Secret, true) => json!({"request_id": ask.id, "value": self.answer.take()}),
            (_, false) => json!({"request_id": ask.id, "value": Value::Null}),
        };
        self.answer = Input::default();
        self.send(&reply, now);
    }

    fn submit(&mut self, now: Instant) {
        let Some(text) = self.input.message() else { return };
        // A bare `/btw` waits for its question.
        if text.trim() == "/btw" && self.session.serves("btw") {
            return self.input.set("/btw ");
        }
        self.input.take();
        self.input.remember(&text);
        if self.beside.is_some() && !self.sends_from_beside(&text) {
            self.input.set(&text);
            return self.toast(strings().list_open_first.to_string(), true, now);
        }
        if let Some(core) = &self.core {
            core.remember_input(&text);
        }
        self.scroll = 0;
        if let Some(command) = text.strip_prefix('/') {
            let mut words = command.split_whitespace();
            let name = slash::canonical(words.next().unwrap_or(""));
            // Asked beside the work: sent at once whatever runs, with the question as one piece.
            if name == "btw" && self.session.serves("btw") {
                let question = command.split_once(char::is_whitespace).map_or("", |(_, rest)| rest.trim());
                for message in self.btw.ask(question) {
                    self.send(&message, now);
                }
                // Nothing will answer a question asked of a core that has stopped.
                if self.core_error.is_some() {
                    self.btw.abandon(strings().core_gone);
                }
                return;
            }
            let args: Vec<String> = words.map(str::to_string).collect();
            // This window's own: the list is in the command list the way a plugin is.
            if name == "agents" {
                self.wish = Some(Wish::List);
                return;
            }
            // `council`, `best-of`, `/website` and the plugins are turns: their line goes as a request,
            // which shows it as asked.
            let goal = matches!(name.as_str(), "council" | "best-of") || slash::is_goal(&name);
            if !goal && self.local_or_core(&name, &args, now) {
                return;
            }
        }
        // The core runs what it has queued even after a stop, so the message waits here for the turn to end
        // (or for the compaction between turns: the core would hold it too, but then the person could not take it back).
        if self.session.busy || self.session.compacting() {
            return self.queue(text, now);
        }
        self.send_goal(text, now);
        self.drop_attachments();
    }

    /// Whether a line can go to a session from beside the list: a message, or a command its core
    /// serves. What belongs to a window of its own (`/btw`, `/tui`) cannot.
    fn sends_from_beside(&self, text: &str) -> bool {
        let Some(command) = text.strip_prefix('/') else { return true };
        let name = slash::canonical(command.split_whitespace().next().unwrap_or(""));
        let own = matches!(name.as_str(), "help" | "copy" | "clear" | "quit" | "agents");
        own || (name != "btw" && (self.session.serves(&name) || slash::is_goal(&name)))
    }

    /// A message written while Kvist works: offered to the running turn when the core takes such words.
    /// One with pictures needs a turn of its own.
    fn queue(&mut self, text: String, now: Instant) {
        let offered = self.session.busy && self.session.steers && attach::markers(&text).is_empty();
        self.next_steer += 1;
        let id = format!("s{}", self.next_steer);
        if offered {
            self.send(&json!({"type": "steer", "id": id, "text": text}), now);
        }
        self.queued.push(Waiting { id, text, state: if offered { WaitState::Offered } else { WaitState::Held } });
    }

    /// The core's word on an offered message: the run has it, or it is this interface's again.
    fn steer_answered(&mut self, event: &Value, now: Instant) {
        let id = event.get("id").and_then(Value::as_str).unwrap_or("");
        let Some(at) = self.queued.iter().position(|waiting| waiting.id == id) else { return };
        if event.get("state").and_then(Value::as_str) == Some("taken") {
            self.queued.remove(at);
            return;
        }
        if self.queued[at].state == WaitState::Recalled {
            let text = self.queued.remove(at).text;
            self.back_to_input(&text);
        } else {
            self.queued[at].state = WaitState::Held;
        }
        if !self.session.busy && !self.session.compacting() {
            self.send_queued(now);
        }
    }

    /// ↑ in an empty input: what waits comes back to be edited, unless the run has it by then.
    fn recall_queued(&mut self, now: Instant) {
        let mut kept = Vec::new();
        for mut waiting in std::mem::take(&mut self.queued) {
            match waiting.state {
                WaitState::Held => self.back_to_input(&waiting.text),
                WaitState::Offered => {
                    self.send(&json!({"type": "unsteer", "id": waiting.id}), now);
                    waiting.state = WaitState::Recalled;
                    kept.push(waiting);
                }
                WaitState::Recalled => kept.push(waiting),
            }
        }
        self.queued = kept;
    }

    /// Under what is in the input already, in the order it was written.
    fn back_to_input(&mut self, text: &str) {
        let written = if self.input.is_empty() { text.to_string() } else { format!("{}\n{text}", self.input.text) };
        self.input.set(&written);
    }

    /// Enter was pressed too early and Esc came in time: the message is in the input again, as if never sent.
    /// Whatever was written after it belongs behind it.
    fn take_message_back(&mut self, event: &Value) {
        // Behind the hub the words go back to the window that stopped them; the others are told without them.
        if event.get("text").and_then(Value::as_str) == Some("") {
            self.last_sent = None;
            return;
        }
        let (text, pictures) = self.last_sent.take().unwrap_or_else(|| {
            (event.get("text").and_then(Value::as_str).unwrap_or("").to_string(), Vec::new())
        });
        for picture in pictures {
            if self.pictures && let Err(error) = picture.upload(&mut io::stdout()) {
                eprintln!("kvist-space: could not show a picture again: {error}");
            }
            self.attachments.push(picture);
        }
        let draft = self.input.text.clone();
        self.input.set(&text);
        if !draft.trim().is_empty() {
            self.back_to_input(&draft);
        }
        for waiting in std::mem::take(&mut self.queued) {
            match waiting.state {
                WaitState::Held => self.back_to_input(&waiting.text),
                // The turn is over, so the core gives these back in a moment.
                _ => self.queued.push(Waiting { state: WaitState::Recalled, ..waiting }),
            }
        }
        self.scroll = 0;
    }

    pub(crate) fn send_goal(&mut self, text: String, now: Instant) {
        let goal = attach::pack(&text, &self.attached_in(&text));
        self.last_sent = Some((text.clone(), self.attached_in(&text).into_iter().cloned().collect()));
        self.session.items.push(Item::User(text));
        self.session.tasks.next_request();
        self.session.start_turn(now);
        self.session.revision += 1;
        self.send(&json!({"type": "goal", "text": goal}), now);
    }

    /// The turn is over: the oldest message that waited for it goes now, with the plain ones after it.
    fn send_queued(&mut self, now: Instant) {
        // The core still has to say of some whether the turn took them.
        let settled = self.queued.iter().all(|waiting| waiting.state == WaitState::Held);
        if self.queued.is_empty() || !settled || self.session.closed.is_some() {
            return;
        }
        let mut text = self.queued.remove(0).text;
        while plain(&text) && self.queued.first().is_some_and(|next| plain(&next.text)) {
            text = format!("{text}\n\n{}", self.queued.remove(0).text);
        }
        self.send_goal(text.clone(), now);
        self.release_attachments(&text);
    }

    /// Stops a compaction, a reading, or the turn of a core without `interrupt`. Messages still waiting
    /// for it go back into the input, never to the core.
    fn cancel(&mut self, now: Instant) {
        self.send(&json!({"type": "cancel"}), now);
        if self.queued.is_empty() {
            return self.notify(strings().stopped.to_string(), now);
        }
        let waited: Vec<String> = std::mem::take(&mut self.queued).into_iter().map(|waiting| waiting.text).collect();
        let mut text = waited.join("\n");
        if !self.input.is_empty() {
            text = format!("{text}\n{}", self.input.text);
        }
        self.input.set(&text);
        self.notify(strings().stopped_returned.to_string(), now);
    }

    /// A command this interface or the core carries out; false when the line is a request after all.
    fn local_or_core(&mut self, name: &str, args: &[String], now: Instant) -> bool {
        match name {
            "quit" => {
                self.quit = true;
                true
            }
            "help" => {
                self.session.items.push(Item::Said { text: slash::help_text(), stream: None, tone: crate::state::Tone::Muted });
                self.session.revision += 1;
                true
            }
            "snow" => {
                self.toggle_snow(now);
                true
            }
            "copy" => {
                self.copy_answer(args, now);
                true
            }
            "clear" => {
                self.session.items.clear();
                self.session.revision += 1;
                self.selection = None;
                self.scroll = 0;
                true
            }
            "tui" => {
                match args.first() {
                    Some(chosen) if chosen != "space" => self.write_switch(format!("{chosen}\n{}", self.folder_to_name()), now),
                    Some(_) => {}
                    None => self.ask_interface(),
                }
                true
            }
            _ if self.session.serves(name) => {
                self.run_slash(name, args.to_vec(), now);
                true
            }
            _ => false,
        }
    }

    /// `/copy [N]`: the last answer of the agent, or the Nth from the end.
    fn copy_answer(&mut self, args: &[String], now: Instant) {
        let back = args.first().and_then(|n| n.parse::<usize>().ok()).unwrap_or(1).max(1);
        let answers: Vec<&str> = self
            .session
            .items
            .iter()
            .filter_map(|item| match item {
                Item::Said { text, tone: crate::state::Tone::Plain, .. } => Some(text.as_str()),
                _ => None,
            })
            .collect();
        let Some(text) = answers.len().checked_sub(back).and_then(|i| answers.get(i)).map(|t| t.to_string()) else { return };
        self.copy_text(&text, now);
    }

    fn run_slash(&mut self, name: &str, args: Vec<String>, now: Instant) {
        self.reading = name == "memory";
        self.send(&json!({"type": "command", "name": name, "args": args}), now);
    }

    /// `/tui`: the terminal interfaces the launcher can start, this one first.
    fn ask_interface(&mut self) {
        let ru = strings().russian;
        let choices = [
            ("space", "Space", if ru { "звёзды, чат и панель справа; любой терминал и TTY" } else { "stars, a chat and a side panel; any terminal and the TTY" }),
            ("glass", "Classic", if ru { "фото и стекло; kitty или Ghostty" } else { "a photo and glass; kitty or Ghostty" }),
            ("tui", "Ink", if ru { "терминал на Node.js" } else { "the Node.js terminal" }),
            ("claude", "Claude-style", if ru { "как Claude Code, с белкой" } else { "like Claude Code, with the squirrel" }),
            ("claude-full", "Claude-style full screen", if ru { "как Claude Code, на весь экран" } else { "like Claude Code, full screen" }),
            ("opencode", "OpenCode", if ru { "интерфейс OpenCode; нужен Bun" } else { "OpenCode's interface; needs Bun" }),
            ("codex", "Codex CLI", if ru { "в прокрутке терминала" } else { "in the terminal's scrollback" }),
            ("codex-full", "Codex CLI full screen", if ru { "на весь экран" } else { "full screen" }),
            ("voice", "Voice", if ru { "голос; kitty или Ghostty" } else { "voice; kitty or Ghostty" }),
            ("terminal", "Classic Legacy", if ru { "старый терминал на Python" } else { "the old Python terminal" }),
        ];
        let ask = Ask {
            id: INTERFACE_REQUEST.into(),
            kind: AskKind::Choice,
            title: strings().interface_title.into(),
            body: String::new(),
            choices: choices.iter().map(|&(value, label, detail)| Choice { value: value.into(), label: label.into(), detail: detail.into(), key: None }).collect(),
            current: "space".into(),
            help: String::new(),
            remember: false,
        };
        self.session.asks.push_front(ask);
    }

    /// This window goes to another session, of this folder or another one. The one it leaves
    /// works on: behind the hub a core is not a window's.
    pub(crate) fn move_to(&mut self, workspace: PathBuf, session: Option<String>, now: Instant) {
        self.hand_over_queued();
        self.close_btw(now);
        let left = self.here();
        if !self.input.is_empty() {
            let draft = Draft { text: std::mem::take(&mut self.input.text), attachments: std::mem::take(&mut self.attachments) };
            self.drafts.insert(left, draft);
        }
        self.core = None;
        self.reset_for(workspace);
        if let Some(name) = &session {
            self.restore_draft(&Key { workspace: self.here().workspace, session: name.clone() });
        }
        self.start_core(session);
    }

    pub(crate) fn restore_draft(&mut self, key: &Key) {
        if let Some(draft) = self.drafts.remove(key) {
            self.input.set(&draft.text);
            self.attachments = draft.attachments;
        }
    }

    /// Messages still waiting in this window go to the session being left, whose core holds them until
    /// its turn ends; one asked back for editing stays with the draft.
    fn hand_over_queued(&mut self) {
        let mut going = Vec::new();
        for waiting in std::mem::take(&mut self.queued) {
            match waiting.state {
                WaitState::Recalled => self.back_to_input(&waiting.text),
                WaitState::Held => going.push(waiting.text),
                // Nobody would be here to send it again should the turn end without taking it.
                WaitState::Offered => {
                    self.send(&json!({"type": "unsteer", "id": waiting.id}), Instant::now());
                    going.push(waiting.text);
                }
            }
        }
        if going.is_empty() || self.session.closed.is_some() {
            return;
        }
        let text = going.join("\n\n");
        let goal = attach::pack(&text, &self.attached_in(&text));
        self.release_attachments(&text);
        self.send(&json!({"type": "goal", "text": goal}), Instant::now());
    }

    /// Forgets everything that belonged to the session on screen.
    fn reset_for(&mut self, workspace: PathBuf) {
        self.session = Session::new();
        self.session.workspace = Some(workspace);
        self.input = Input::default();
        self.answer = Input::default();
        self.core_error = None;
        self.send_when_ready = false;
        self.copy_when_ready = false;
        self.history = None;
        self.input_history = None;
        self.rows.clear();
        self.layout_key = (u64::MAX, 0, 0, 0);
        self.typewriter = Typewriter::default();
        self.scroll = 0;
        self.sidebar_scroll = Default::default();
        self.dialog_selected = 0;
        self.dialog_scroll = 0;
        self.dialog_id.clear();
        self.pick = 0;
        self.mentions.clear();
        self.paths = Default::default();
        self.viewer = None;
        self.btw = Btw::default();
        self.helpers = None;
        self.stop_at = None;
        self.reading = false;
        self.clear_at = None;
        self.selection = None;
        self.press = None;
        self.context = None;
        self.queued.clear();
        self.last_sent = None;
        self.attachments.clear();
        self.was_busy = false;
        self.sparks.clear();
        self.winter.unshade();
    }

    /// Starts a core for this window's folder on a thread: the screen and the input are there before it is.
    fn start_core(&mut self, session: Option<String>) {
        let (sender, starting) = mpsc::channel();
        let (argv, folder) = (self.argv.clone(), self.session.workspace.clone().unwrap_or_default());
        std::thread::spawn(move || {
            // The receiver is gone when the person has moved on again: the core then ends with its handle.
            let _ = sender.send(Core::spawn(&argv, &folder, session.as_deref()).map_err(|error| error.to_string()));
        });
        self.starting = Some(starting);
    }

    fn serve_wish(&mut self, now: Instant) {
        match self.wish.take() {
            Some(Wish::List) => self.show_list(now),
            Some(Wish::Move(session)) => {
                let folder = self.session.workspace.clone().unwrap_or_default();
                self.move_to(folder, session, now);
            }
            None => {}
        }
    }

    /// The folder the next interface starts in, when the list of sessions can have led this window away from the
    /// launcher's own; "" leaves that one.
    fn folder_to_name(&self) -> String {
        let folder = self.here().workspace;
        if self.hub && !folder.contains('\n') { folder } else { String::new() }
    }

    fn write_switch(&mut self, contents: String, now: Instant) {
        let Some(path) = std::env::var_os("KVIST_SWITCH_FILE") else {
            return self.notify(strings().needs_launcher.to_string(), now);
        };
        match std::fs::write(&path, contents) {
            Ok(()) => {
                self.exit_code = SWITCH_FRONTEND;
                self.quit = true;
            }
            Err(error) => self.notify(error.to_string(), now),
        }
    }
}

/// A message that waits while Kvist works.
#[derive(Debug)]
pub(crate) struct Waiting {
    pub(crate) id: String,
    pub(crate) text: String,
    pub(crate) state: WaitState,
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) enum WaitState {
    /// Kept here until the turn ends.
    Held,
    /// The core has it and will say whether the run took it.
    Offered,
    /// Asked back from the core, for the input.
    Recalled,
}

/// Words, not a line that runs something of its own.
fn plain(text: &str) -> bool {
    !text.starts_with(['!', '/'])
}

/// The commands the manifest says this core carries out (`via: "core"`), with the description the list shows.
fn served_commands(manifest: &Value) -> Vec<(String, String)> {
    let field = |entry: &Value, key: &str| entry.get(key).and_then(Value::as_str).unwrap_or("").to_string();
    let all = manifest.get("slash_commands").and_then(Value::as_array).cloned().unwrap_or_default();
    all.iter()
        .filter(|entry| field(entry, "via") == "core")
        // The manifest's description is English only; /compact has a plain one in both languages here.
        .map(|entry| match field(entry, "name") {
            name if name == "compact" => (name, strings().compact_menu.to_string()),
            name => (name, field(entry, "description")),
        })
        .collect()
}

/// The core names the commands it carries out (`via: "core"`) and the plugins; the list offers those.
fn take_manifest(manifest: &Value, lists_sessions: bool) {
    let list = |key: &str| manifest.get(key).and_then(Value::as_array).cloned().unwrap_or_default();
    let field = |entry: &Value, key: &str| entry.get(key).and_then(Value::as_str).unwrap_or("").to_string();
    slash::set_core(&served_commands(manifest));
    let mut plugins: Vec<(String, String)> = list("plugin_commands").iter().map(|entry| (field(entry, "name"), field(entry, "description"))).collect();
    // `/agents` is this window's own; the shared list takes it where it takes the plugins.
    if lists_sessions {
        plugins.push(("agents".to_string(), strings().list_menu.to_string()));
    }
    slash::set_plugins(&plugins);
}

/// Claude Code keeps a selection through Esc, paging, jumping and modified arrows; any other key clears it.
fn keeps_selection(key: &KeyEvent) -> bool {
    let modified = key.modifiers.intersects(KeyModifiers::SHIFT | KeyModifiers::ALT | KeyModifiers::SUPER);
    let ctrl = key.modifiers.contains(KeyModifiers::CONTROL);
    match key.code {
        KeyCode::Esc | KeyCode::PageUp | KeyCode::PageDown => true,
        KeyCode::Home | KeyCode::End => ctrl || modified,
        KeyCode::Up | KeyCode::Down | KeyCode::Left | KeyCode::Right => modified,
        _ => false,
    }
}

/// The buttons of a confirmation: yes, "always" when the core offers it, no.
pub fn confirm_buttons(ask: &Ask) -> Vec<Hit> {
    if ask.remember { vec![Hit::Yes, Hit::Always, Hit::No] } else { vec![Hit::Yes, Hit::No] }
}

/// Shell mode's own keys: "!" into the empty field enters it; Backspace, Esc or Ctrl+U on the empty field leave it.
fn shell_key(input: &mut Input, key: &KeyEvent) -> bool {
    let ctrl = key.modifiers.contains(KeyModifiers::CONTROL);
    let alt = key.modifiers.contains(KeyModifiers::ALT);
    match key.code {
        KeyCode::Char(SHELL_MARK) if !ctrl && !alt => input.enter_shell(),
        KeyCode::Backspace | KeyCode::Esc => input.leave_shell(),
        KeyCode::Char('u') if ctrl => input.leave_shell(),
        _ => false,
    }
}

/// The editing keys shared by the message and a dialog's text answer.
fn edit(input: &mut Input, key: KeyEvent, smart_dashes: bool) {
    let ctrl = key.modifiers.contains(KeyModifiers::CONTROL);
    let alt = key.modifiers.contains(KeyModifiers::ALT);
    match key.code {
        KeyCode::Char('a') if ctrl => input.home(),
        KeyCode::Char('e') if ctrl => input.end(),
        KeyCode::Char('u') if ctrl => input.kill_to_start(),
        KeyCode::Char('k') if ctrl => input.kill_to_end(),
        KeyCode::Char('w') if ctrl => input.delete_word(),
        KeyCode::Backspace if ctrl || alt => input.delete_word(),
        KeyCode::Char('h') if ctrl => input.backspace(),
        KeyCode::Char('b') if alt => input.word_left(),
        KeyCode::Char('f') if alt => input.word_right(),
        KeyCode::Left if ctrl || alt => input.word_left(),
        KeyCode::Right if ctrl || alt => input.word_right(),
        KeyCode::Char(c) if !ctrl => {
            if smart_dashes {
                input.type_char(c);
            } else {
                let mut buffer = [0u8; 4];
                input.insert(c.encode_utf8(&mut buffer));
            }
        }
        KeyCode::Backspace => input.backspace(),
        KeyCode::Delete => input.delete(),
        KeyCode::Left => input.left(),
        KeyCode::Right => input.right(),
        KeyCode::Home => input.home(),
        KeyCode::End => input.end(),
        _ => {}
    }
}

pub fn run(workspace: &Path, resume: Option<String>) -> io::Result<u8> {
    let argv = core::command(std::env::var("KVIST_CORE_CMD").ok().as_deref()).map_err(io::Error::other)?;
    let now = Instant::now();
    let mut app = App::new(Palette::from_env(), now);
    app.session.workspace = Some(workspace.to_path_buf());
    app.hub = core::has_hub(&argv);
    app.argv = argv.clone();
    app.start_core(resume);

    term::enter()?;
    mascot::prepare_sixel();
    let mut out = io::stdout();
    if let Err(error) = mascot::squirrel().upload(&mut out) {
        app.notify(error.to_string(), now);
    }
    if app.pictures && let Err(error) = crate::model_icon::upload(&mut out) {
        app.notify(error.to_string(), now);
    }
    let mut terminal = Terminal::new(CrosstermBackend::new(io::stdout()))?;
    terminal.clear()?;
    let result = run_loop(&mut app, &mut terminal);
    // Closing the windows of the hub's sessions; their work goes on there.
    app.screen = None;
    drop(app.core.take());
    app.winter.forget(&mut out)?;
    if app.pictures { crate::model_icon::forget(&mut out)?; }
    mascot::forget(&mut out)?;
    term::leave()?;
    result?;
    // Switching interfaces keeps the terminal busy; only a real exit says goodbye, as every Kvist
    // interface does: the wordmark, "Kvist agent stopped." and the session to come back to.
    if app.exit_code != SWITCH_FRONTEND {
        match app.hub {
            true => app.say_farewell(),
            false => crate::farewell::print(&core::session_command_for(&argv), workspace),
        }
    }
    Ok(app.exit_code)
}

impl App {
    /// Behind the hub the session to come back to is this window's, not the folder's last one,
    /// and one still at work has not stopped.
    fn say_farewell(&self) {
        let used = !self.session.items.is_empty() && !self.session.name.is_empty();
        let columns = crossterm::terminal::size().map(|(columns, _)| columns).unwrap_or(80);
        let text = crate::farewell::text(used.then_some(self.session.name.as_str()), columns);
        // The shared farewell says the agent stopped, which it has not when a turn goes on in the hub.
        let goes_on = match (self.can_stop(), self.session.asks.is_empty()) {
            (_, false) => "is waiting for you.",
            (true, true) => "is still working.",
            (false, true) => "stopped.",
        };
        print!("{}", text.replace("stopped.", goes_on));
    }
}

/// Ratatui writes the changed cells of the composed frame. Hide the cursor while it
/// moves between them and let supporting terminals present the update all at once.
fn draw_frame(terminal: &mut Terminal<CrosstermBackend<io::Stdout>>, app: &mut App) -> io::Result<()> {
    crossterm::execute!(io::stdout(), crossterm::terminal::BeginSynchronizedUpdate, crossterm::cursor::Hide)?;
    let drawn = terminal.draw(|frame| app.draw(frame))?;
    mascot::paint_sixel(&mut io::stdout(), drawn.buffer, drawn.area)?;
    let focused = app.focused;
    app.winter.paint_native(&mut io::stdout(), drawn.area, Instant::now(), focused)?;
    crossterm::execute!(io::stdout(), crossterm::terminal::EndSynchronizedUpdate)
}

fn is_answer(event: &Value) -> bool {
    matches!(event.get("type").and_then(Value::as_str), Some("command_result" | "input_request"))
}

fn run_loop(app: &mut App, terminal: &mut Terminal<CrosstermBackend<io::Stdout>>) -> io::Result<()> {
    let mut next_frame = Instant::now();
    while !app.quit {
        let now = Instant::now();
        app.session.tick(now);
        let answered = app.poll_core(now) | app.poll_list(now);
        app.serve_wish(now);
        app.prepare_dialog();
        if answered || now >= next_frame {
            draw_frame(terminal, app)?;
            app.flush_title()?;
            let drawn_at = Instant::now();
            let mut next = app.winter.next_frame(drawn_at).unwrap_or_else(|| {
                now + if app.focused { FRAME } else { Duration::from_millis(250) }
            });
            // A streaming block opening or folding moves at a smoother beat than the backdrop.
            if app.focused && app.session.streaming_moves(drawn_at) {
                next = next.min(drawn_at + Duration::from_millis(33));
            }
            next_frame = next;
        }
        let wait = next_frame.saturating_duration_since(Instant::now()).min(CORE_POLL);
        if event::poll(wait)? {
            // Everything waiting is taken before the next frame, so a paste or a fast typist is not drawn key by key.
            loop {
                let event = event::read()?;
                app.on_event(event, Instant::now());
                app.serve_wish(Instant::now());
                app.prepare_dialog();
                if !event::poll(Duration::ZERO)? {
                    break;
                }
            }
            // Input shows at once rather than at the next star frame.
            next_frame = Instant::now();
        }
    }
    Ok(())
}

/// The Latin letter of a key: the same one types a Cyrillic letter on a Russian layout.
fn latin(typed: char) -> char {
    if matches!(typed, 'с' | 'С') { 'c' } else { typed.to_ascii_lowercase() }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn app() -> App {
        let mut app = App::new(Palette::new(crate::palette::Depth::True), Instant::now());
        app.session.apply(&json!({"type": "hello", "session": "s", "commands": ["new", "role"]}), Instant::now(), false);
        app
    }

    #[test]
    fn typing_three_dashes_makes_a_long_dash_in_the_message_and_text_answers() {
        let now = Instant::now();
        {
            let mut app = app();
            for c in "ну---вот".chars() {
                app.on_key(key(KeyCode::Char(c)), now);
            }
            assert_eq!(app.input.text, "ну—вот");
        }
        {
            let mut app = app();
            app.on_core(&json!({"type":"input_request","kind":"text","request_id":"q","title":"Answer"}), now);
            app.prepare_dialog();
            for c in "---".chars() {
                app.on_key(key(KeyCode::Char(c)), now);
            }
            assert_eq!(app.answer.text, "—");
        }
        {
            let mut app = app();
            app.on_core(&json!({"type":"input_request","kind":"secret","request_id":"q","title":"Answer"}), now);
            app.prepare_dialog();
            for c in "---".chars() {
                app.on_key(key(KeyCode::Char(c)), now);
            }
            assert_eq!(app.answer.text, "---", "a password keeps what was typed");
        }
    }

    #[test]
    fn a_switched_sessions_title_survives_its_history_and_names_the_window() {
        let mut app = app();
        assert_eq!(app.window_title(), "Kvist");
        app.session.apply(&json!({"type": "session", "session": "old", "title": "Fix the parser"}), Instant::now(), false);
        app.replay(History { events: vec![json!({"type": "user", "text": "hi"})], has_more: false }, Instant::now());
        assert_eq!(app.window_title(), "Kvist | Fix the parser");
    }

    #[test]
    fn a_second_esc_clears_a_filled_message_and_a_lone_esc_keeps_it() {
        let now = Instant::now();
        let mut app = app();
        app.input.set("draft");
        app.on_key(key(KeyCode::Esc), now);
        assert_eq!(app.input.text, "draft", "one Esc keeps what was written");
        app.on_key(key(KeyCode::Char('x')), now);
        app.on_key(key(KeyCode::Esc), now);
        assert_eq!(app.input.text, "draftx", "typing between the presses starts the gesture over");
        app.on_key(key(KeyCode::Esc), now + Duration::from_secs(4));
        assert_eq!(app.input.text, "draftx", "too late: this press arms the gesture again");
        app.on_key(key(KeyCode::Esc), now + Duration::from_secs(5));
        assert!(app.input.is_empty(), "the second press within the window clears it");
    }

    #[test]
    fn with_an_older_core_a_waiting_message_comes_back_on_a_stop() {
        let now = Instant::now();
        let mut app = app();
        app.session.apply(&json!({"type": "user", "text": "build it"}), now, false);
        app.input.set("and without checks");
        app.on_key(key(KeyCode::Enter), now);
        assert_eq!((app.queued[0].text.as_str(), app.session.items.len()), ("and without checks", 1), "not sent yet");

        app.on_key(key(KeyCode::Esc), now);
        assert!(app.queued.is_empty());
        assert_eq!(app.input.text, "and without checks");
        app.on_core(&json!({"type": "turn_end"}), now);
        assert_eq!(app.session.items.len(), 1, "a stopped turn sends nothing by itself");
    }

    /// A running turn of a core that takes `interrupt` and `steer`.
    fn steered_app(goal: &str, now: Instant) -> App {
        let mut app = app();
        app.on_core(&json!({"type": "manifest", "interrupt": true, "steer": true}), now);
        app.send_goal(goal.to_string(), now);
        app
    }

    fn write(app: &mut App, text: &str, now: Instant) {
        app.input.set(text);
        app.on_key(key(KeyCode::Enter), now);
    }

    fn answer(app: &mut App, at: usize, state: &str, now: Instant) {
        let (id, text) = (app.queued[at].id.clone(), app.queued[at].text.clone());
        app.on_core(&json!({"type": "steer", "id": id, "state": state, "text": text}), now);
    }

    fn users(app: &App) -> Vec<&str> {
        app.session.items.iter().filter_map(|item| if let Item::User(text) = item { Some(text.as_str()) } else { None }).collect()
    }

    #[test]
    fn words_for_a_running_turn_enter_the_conversation_when_the_model_gets_them() {
        let now = Instant::now();
        let mut app = steered_app("build it", now);
        write(&mut app, "without checks", now);
        assert_eq!((users(&app), app.queued[0].state), (vec!["build it"], WaitState::Offered));
        answer(&mut app, 0, "taken", now);
        assert_eq!(users(&app), ["build it", "without checks"]);
        app.on_core(&json!({"type": "turn_end"}), now);
        assert!(app.queued.is_empty() && !app.session.busy, "nothing is sent twice");
    }

    #[test]
    fn what_the_turn_did_not_take_goes_as_one_request_after_it() {
        let now = Instant::now();
        let mut app = steered_app("build it", now);
        write(&mut app, "without checks", now);
        write(&mut app, "and quickly", now);
        app.on_key(key(KeyCode::Esc), now);
        assert_eq!(app.queued.len(), 2, "a stop sends what waits, it does not drop it");
        app.on_core(&json!({"type": "turn_end"}), now);
        assert!(!app.session.busy, "the core has not said yet whether the turn took them");
        answer(&mut app, 0, "returned", now);
        assert!(!app.session.busy);
        answer(&mut app, 1, "returned", now);
        assert_eq!(users(&app), ["build it", "without checks\n\nand quickly"]);
        assert!(app.session.busy && app.queued.is_empty());
        app.on_key(key(KeyCode::Esc), now + Duration::from_millis(200));
        assert_eq!(app.stop_at, Some(now), "the second Esc of a double press does not stop the new turn");
    }

    #[test]
    fn up_in_the_empty_input_takes_waiting_words_back() {
        let now = Instant::now();
        let mut app = steered_app("build it", now);
        write(&mut app, "withuot checks", now);
        app.on_key(key(KeyCode::Up), now);
        assert!(app.input.is_empty(), "the run may have taken them");
        answer(&mut app, 0, "returned", now);
        assert_eq!((app.input.text.as_str(), app.queued.len()), ("withuot checks", 0));
        assert_eq!(users(&app), ["build it"]);
    }

    #[test]
    fn a_message_stopped_in_time_is_in_the_input_again_as_if_never_sent() {
        let now = Instant::now();
        let mut app = steered_app("hello", now);
        app.on_core(&json!({"type": "turn_end"}), now);
        write(&mut app, "a mesage", now);
        app.on_core(&json!({"type": "reasoning_start", "stream_id": "a"}), now);
        write(&mut app, "one more thing", now);
        app.input.set("a draft");
        app.on_key(key(KeyCode::Esc), now);
        app.on_core(&json!({"type": "final", "message": "Stopped."}), now);
        app.on_core(&json!({"type": "unsent", "text": "a mesage"}), now);
        assert_eq!(app.session.items.len(), 1, "only the first message is left");
        app.on_core(&json!({"type": "turn_end"}), now);
        answer(&mut app, 0, "returned", now);
        assert_eq!(app.input.text, "a mesage\na draft\none more thing");
        assert!(!app.session.busy && app.queued.is_empty());
        app.on_key(key(KeyCode::Esc), now + Duration::from_millis(200));
        assert!(!app.clear_armed(now), "the same gesture does not go on to clear the message");
    }

    #[test]
    fn a_waiting_message_goes_when_the_turn_ends() {
        let now = Instant::now();
        let mut app = app();
        app.session.apply(&json!({"type": "user", "text": "build it"}), now, false);
        app.input.set("then test it");
        app.on_key(key(KeyCode::Enter), now);
        app.on_core(&json!({"type": "turn_end"}), now);
        assert!(app.queued.is_empty() && app.session.busy);
        assert!(matches!(app.session.items.last(), Some(Item::User(text)) if text == "then test it"));
    }

    #[test]
    fn the_window_title_drops_control_characters() {
        let mut app = app();
        app.session.title = "a\u{7}b\u{1b}".to_string();
        assert_eq!(app.window_title(), "Kvist | ab");
    }

    fn hit_of(app: &App, wanted: Hit) -> Option<Rect> {
        app.hits.iter().find(|(_, hit)| *hit == wanted).map(|(rect, _)| *rect)
    }

    fn right_click(x: u16, y: u16) -> MouseEvent {
        MouseEvent { kind: MouseEventKind::Down(MouseButton::Right), column: x, row: y, modifiers: KeyModifiers::NONE }
    }

    #[test]
    fn a_right_click_on_the_input_opens_its_menu_and_elsewhere_takes_it_away() {
        let mut app = app();
        let mut terminal = Terminal::new(ratatui::backend::TestBackend::new(60, 20)).unwrap();
        terminal.draw(|frame| app.draw(frame)).unwrap();
        let area = app.input_area.expect("the input is drawn");
        app.on_mouse(right_click(area.x + 2, area.y + 1), Instant::now());
        assert!(app.context.is_some());
        app.on_mouse(right_click(area.x + 2, 0), Instant::now());
        assert!(app.context.is_none(), "a right click outside the field closes it");
    }

    #[test]
    fn the_menu_offers_selection_only_for_a_message_that_has_one() {
        let mut app = app();
        let mut terminal = Terminal::new(ratatui::backend::TestBackend::new(60, 20)).unwrap();
        terminal.draw(|frame| app.draw(frame)).unwrap();
        let area = app.input_area.expect("the input");
        app.on_mouse(right_click(area.x + 1, area.y + 1), Instant::now());
        terminal.draw(|frame| app.draw(frame)).unwrap();
        assert!(hit_of(&app, Hit::Paste).is_some());
        assert!(hit_of(&app, Hit::SelectAll).is_none(), "nothing to select");
        assert!(hit_of(&app, Hit::DeleteText).is_none(), "nothing selected");
        app.input.set("привет");
        terminal.draw(|frame| app.draw(frame)).unwrap();
        assert!(hit_of(&app, Hit::SelectAll).is_some());
        assert!(hit_of(&app, Hit::DeleteText).is_none(), "there is text, but nothing is selected");
        assert!(hit_of(&app, Hit::Copy).is_none(), "nothing selected to copy");
        app.input.select_all();
        terminal.draw(|frame| app.draw(frame)).unwrap();
        assert!(hit_of(&app, Hit::Copy).is_some(), "a selected message can be copied");
    }

    #[test]
    fn ctrl_shift_c_copies_the_message_and_leaves_it_alone() {
        let now = Instant::now();
        let mut app = app();
        app.input.set("привет мир");
        app.input.select_all();
        app.on_key(KeyEvent::new(KeyCode::Char('C'), KeyModifiers::CONTROL | KeyModifiers::SHIFT), now);
        assert_eq!(app.input.text, "привет мир", "a copy is not a cut");
        assert!(app.input.has_selection());
    }

    #[test]
    fn select_all_and_delete_from_the_menu_take_the_whole_message() {
        let now = Instant::now();
        let mut app = app();
        app.input.set("привет мир");
        let mut terminal = Terminal::new(ratatui::backend::TestBackend::new(60, 20)).unwrap();
        terminal.draw(|frame| app.draw(frame)).unwrap();
        let area = app.input_area.expect("the input");
        app.on_mouse(right_click(area.x + 1, area.y + 1), now);
        terminal.draw(|frame| app.draw(frame)).unwrap();
        let row = hit_of(&app, Hit::SelectAll).expect("select all is offered");
        app.mouse_down(row.x + 1, row.y, now);
        assert!(app.context.is_none(), "the menu closes on its item");
        assert_eq!(app.input.selection(), Some((0, app.input.text.len())));
        app.on_mouse(right_click(area.x + 1, area.y + 1), now);
        terminal.draw(|frame| app.draw(frame)).unwrap();
        let row = hit_of(&app, Hit::DeleteText).expect("the selection can be deleted");
        app.mouse_down(row.x + 1, row.y, now);
        assert!(app.input.is_empty() && !app.input.has_selection());
    }

    #[test]
    fn the_item_under_the_pointer_takes_the_grey() {
        let now = Instant::now();
        let mut app = app();
        app.input.set("hi");
        let mut terminal = Terminal::new(ratatui::backend::TestBackend::new(60, 20)).unwrap();
        terminal.draw(|frame| app.draw(frame)).unwrap();
        let area = app.input_area.expect("the input");
        app.on_mouse(right_click(area.x + 1, area.y + 1), now);
        terminal.draw(|frame| app.draw(frame)).unwrap();
        let row = hit_of(&app, Hit::SelectAll).expect("select all is offered");
        app.on_mouse(MouseEvent { kind: MouseEventKind::Moved, column: row.x + 1, row: row.y, modifiers: KeyModifiers::NONE }, now);
        terminal.draw(|frame| app.draw(frame)).unwrap();
        assert_eq!(terminal.backend().buffer()[(row.x + 1, row.y)].bg, app.palette.hover);
        assert_ne!(terminal.backend().buffer()[(row.x + 1, row.y + 1)].bg, app.palette.hover, "only the item under the pointer");
    }

    fn remembering_app() -> App {
        let mut app = app();
        let now = Instant::now();
        app.on_core(&json!({"type": "user", "text": "write full paths"}), now);
        app.on_core(&json!({"type": "remembered", "line_id": "w_1", "state": "kept", "message": "noted: write full paths"}), now);
        app
    }

    fn screen(terminal: &Terminal<ratatui::backend::TestBackend>, row: Rect) -> String {
        (row.left()..row.right()).map(|x| terminal.backend().buffer()[(x, row.y)].symbol()).collect()
    }

    #[test]
    fn a_click_on_the_word_asks_once_to_take_the_remembered_line_back() {
        let now = Instant::now();
        let mut app = remembering_app();
        let mut terminal = Terminal::new(ratatui::backend::TestBackend::new(30, 20)).unwrap();
        terminal.draw(|f| app.draw(f)).unwrap();
        let word = hit_of(&app, Hit::Undo(1)).expect("the word can be clicked");
        assert_eq!(screen(&terminal, word), strings().undo);
        assert!(app.hit_at(word.x - 3, word.y).is_none(), "the text beside the word takes no click");

        app.on_mouse(MouseEvent { kind: MouseEventKind::Moved, column: word.x, row: word.y, modifiers: KeyModifiers::NONE }, now);
        terminal.draw(|f| app.draw(f)).unwrap();
        assert_eq!(terminal.backend().buffer()[(word.x, word.y)].bg, app.palette.hover);

        // No core runs here, so a request that is sent shows as the notice that it is gone.
        app.mouse_down(word.x, word.y, now);
        assert!(app.toasts.is_empty(), "a press alone may become a selection");
        app.mouse_up(word.x, word.y, now);
        assert_eq!(app.toasts.len(), 1);
        terminal.draw(|f| app.draw(f)).unwrap();
        assert!(hit_of(&app, Hit::Undo(1)).is_none(), "nothing to press while waiting");
        app.mouse_down(word.x, word.y, now + MULTI_CLICK);
        app.mouse_up(word.x, word.y, now + MULTI_CLICK);
        assert_eq!(app.toasts.len(), 1, "not asked twice");
    }

    #[test]
    fn an_overlay_over_the_word_takes_its_click_away() {
        let mut app = remembering_app();
        let mut terminal = Terminal::new(ratatui::backend::TestBackend::new(60, 20)).unwrap();
        terminal.draw(|f| app.draw(f)).unwrap();
        assert!(hit_of(&app, Hit::Undo(1)).is_some());
        app.viewer = Some(Viewer::new("report".into(), "a line".into()));
        terminal.draw(|f| app.draw(f)).unwrap();
        assert!(hit_of(&app, Hit::Undo(1)).is_none());
    }

    #[test]
    fn a_stored_session_draws_the_remembered_line_as_the_live_one_did() {
        let events = vec![
            json!({"type": "user", "text": "write full paths"}),
            json!({"type": "remembered", "line_id": "w_1", "state": "kept", "message": "noted: write full paths"}),
            json!({"type": "remembered", "line_id": "w_2", "state": "kept", "message": "noted: ask first"}),
            json!({"type": "turn_end"}),
            json!({"type": "remembered", "line_id": "w_1", "state": "undone", "message": "forgot: write full paths"}),
        ];
        let drawn = |app: &mut App| {
            let mut terminal = Terminal::new(ratatui::backend::TestBackend::new(30, 30)).unwrap();
            terminal.draw(|f| app.draw(f)).unwrap();
            let chat = app.chat_area.expect("the conversation is drawn");
            (chat.top()..chat.bottom()).map(|y| screen(&terminal, Rect::new(chat.x, y, chat.width, 1))).collect::<Vec<_>>()
        };
        let mut live = app();
        for event in &events {
            live.on_core(event, Instant::now());
        }
        let mut stored = app();
        stored.replay(History { events, has_more: false }, Instant::now());
        let shown = drawn(&mut live);
        assert_eq!(drawn(&mut stored), shown);
        let text = shown.join(" ");
        assert!(text.contains("forgot:") && text.contains("ask first"), "{shown:?}");
        assert_eq!(text.matches(strings().undo).count(), 1, "{shown:?}");
    }

    #[test]
    fn a_confirmation_dialog_holds_the_pointer_and_leaves_nothing_behind_it_live() {
        use crate::state::{FileStat, Source, SourceKind};
        let now = Instant::now();
        let mut app = app();
        app.session.items.push(Item::User("hi".into()));
        for n in 0..10 {
            app.session.sources.push(Source { kind: SourceKind::Search, text: format!("source{n}") });
            app.session.files.push(FileStat { path: format!("path{n}"), created: true, added: 147, removed: 0, patches: vec![] });
        }
        let mut terminal = Terminal::new(ratatui::backend::TestBackend::new(120, 40)).unwrap();
        terminal.draw(|f| app.draw(f)).unwrap();
        let file = hit_of(&app, Hit::File(0)).expect("the side panel is clickable without a dialog");
        let chat = app.chat_area.expect("the conversation is drawn");
        app.on_core(&json!({"type":"input_request","kind":"confirm","request_id":"q","title":"Sure?","body":""}), now);
        app.prepare_dialog();
        terminal.draw(|f| app.draw(f)).unwrap();
        assert!(hit_of(&app, Hit::File(0)).is_none(), "the dialog takes every hit behind it");
        app.on_mouse(MouseEvent { kind: MouseEventKind::Moved, column: file.x + 1, row: file.y, modifiers: KeyModifiers::NONE }, now);
        terminal.draw(|f| app.draw(f)).unwrap();
        assert_ne!(terminal.backend().buffer()[(file.x + 1, file.y)].bg, app.palette.hover, "nothing behind the dialog lights up");
        app.mouse_down(file.x + 1, file.y, now);
        app.mouse_up(file.x + 1, file.y, now);
        assert!(app.viewer.is_none(), "a click behind the dialog opens nothing");
        app.mouse_down(chat.x, chat.y, now);
        assert!(app.press.is_none(), "a click in the conversation behind the dialog starts no selection");
        let no = hit_of(&app, Hit::No).expect("the dialog's own buttons stay clickable");
        app.on_mouse(MouseEvent { kind: MouseEventKind::Moved, column: no.x + 1, row: no.y, modifiers: KeyModifiers::NONE }, now);
        terminal.draw(|f| app.draw(f)).unwrap();
        assert_eq!(terminal.backend().buffer()[(no.x + 1, no.y)].bg, app.palette.hover, "the dialog's own button lights up");
        app.mouse_down(no.x + 1, no.y, now);
        assert!(app.session.asks.is_empty(), "clicking the button answers the dialog");
    }

    #[test]
    fn a_choice_with_a_key_is_taken_by_it_on_either_layout() {
        for typed in ['c', 'C', 'с', 'С'] {
            let now = Instant::now();
            let mut app = app();
            app.on_core(&json!({"type": "input_request", "kind": "choice", "request_id": "q", "title": "Waiting",
                "options": [{"value": "guest", "label": "Go on"}, {"value": "copy", "label": "Copy the link (C)", "key": "c"}]}), now);
            app.prepare_dialog();
            app.on_key(key(KeyCode::Char('g')), now);
            assert_eq!(app.session.asks.len(), 1, "no other letter answers");
            app.on_key(key(KeyCode::Char(typed)), now);
            assert!(app.session.asks.is_empty(), "{typed}");
            assert_eq!(app.dialog_selected, 1);
        }
    }

    #[test]
    fn dialog_paste_menu_belongs_only_to_the_answer() {
        let now = Instant::now();
        for kind in ["text", "secret", "confirm", "choice"] {
            let mut app = app();
            app.input.set("chat draft");
            app.on_core(&json!({"type":"input_request","kind":kind,"request_id":"q","title":"Answer"}), now);
            app.prepare_dialog();
            let mut terminal = Terminal::new(ratatui::backend::TestBackend::new(80, 24)).unwrap();
            terminal.draw(|f| app.draw(f)).unwrap();
            if matches!(kind, "confirm" | "choice") {
                assert!(app.input_area.is_none());
                continue;
            }
            let field = app.input_area.unwrap();
            app.on_mouse(right_click(field.x + 1, field.y + 1), now);
            terminal.draw(|f| app.draw(f)).unwrap();
            assert!(hit_of(&app, Hit::Paste).is_some());
            assert!(hit_of(&app, Hit::SelectAll).is_none());
            app.on_key(key(KeyCode::Esc), now);
            assert!(app.context.is_none() && app.text_dialog());
            app.on_event(Event::Paste("answer sample".into()), now);
            assert_eq!(app.answer.text, "answer sample");
            assert_eq!(app.input.text, "chat draft");
        }
    }

    #[test]
    fn wheel_and_click_address_visible_sidebar_rows_only() {
        use crate::state::{FileStat, Source, SourceKind};
        let now = Instant::now();
        let mut app = app();
        app.session.items.push(Item::User("hi".into()));
        for n in 0..10 {
            app.session.sources.push(Source { kind: SourceKind::Search, text: format!("source{n}") });
            app.session.files.push(FileStat { path: format!("path{n}"), created: true, added: 147, removed: 0, patches: vec![] });
        }
        let mut terminal = Terminal::new(ratatui::backend::TestBackend::new(120, 40)).unwrap();
        terminal.draw(|f| app.draw(f)).unwrap();
        let source_row = (0..40).find(|&y| (80..120).map(|x| terminal.backend().buffer()[(x,y)].symbol()).collect::<String>().contains("source7")).unwrap();
        let files = hit_of(&app, Hit::File(0)).unwrap();
        assert!(hit_of(&app, Hit::File(3)).is_none());
        app.wheel(files.x, source_row, true);
        app.wheel(files.x, files.y, false);
        terminal.draw(|f| app.draw(f)).unwrap();
        let grid = terminal.backend().buffer();
        let row = |y| (80..120).map(|x| grid[(x,y)].symbol()).collect::<String>();
        assert!(row(source_row).contains("source6"));
        assert!(row(files.y).contains("path1") && !row(files.y).contains("−0"));
        assert!(hit_of(&app, Hit::File(0)).is_none() && hit_of(&app, Hit::File(3)).is_some());
        assert_eq!(app.scroll, 0);
        app.mouse_down(files.x, files.y, now);
        assert_eq!(app.viewer.as_ref().unwrap().title, "path1");
    }

    /// A running compaction between turns, as the core's events leave the screen.
    fn compacting_app() -> App {
        let mut app = app();
        app.session.apply(&json!({"type": "compaction", "id": "c1", "state": "started", "tokens_before": 90_000, "limit": 128_000}), Instant::now(), false);
        app
    }

    #[test]
    fn esc_stops_a_compaction_between_turns_too() {
        let now = Instant::now();
        let mut app = compacting_app();
        assert!(!app.session.busy && app.session.compacting());
        app.on_key(key(KeyCode::Esc), now);
        assert!(app.live_toasts(now).iter().any(|t| t.text == strings().core_gone), "a `cancel` was sent (there is no core in a test to take it)");
        let idle = &mut App::new(Palette::new(crate::palette::Depth::True), now);
        idle.on_key(key(KeyCode::Esc), now);
        assert!(idle.live_toasts(now).is_empty(), "nothing runs, nothing to stop");
    }

    #[test]
    fn esc_stops_a_reading_and_the_answer_ends_it() {
        let now = Instant::now();
        let mut app = app();
        app.run_slash("effort", vec!["high".into()], now);
        assert!(!app.can_stop(), "a command that is over at once has nothing to stop");
        app.run_slash("memory", vec!["meet".into()], now);
        app.on_key(key(KeyCode::Esc), now);
        assert!(app.can_stop(), "stopped once; the core still has to say what it found");
        app.on_core(&json!({"type": "command_result", "name": "memory", "ok": true, "message": ""}), now);
        assert!(!app.can_stop());
    }

    #[test]
    fn a_message_during_a_compaction_waits_and_goes_when_it_ends() {
        let now = Instant::now();
        let mut app = compacting_app();
        app.input.set("and then run the tests");
        app.on_key(key(KeyCode::Enter), now);
        assert_eq!((app.queued.len(), app.session.busy), (1, false), "it waits and does not start a turn");
        assert!(!app.session.items.iter().any(|item| matches!(item, Item::User(_))));
        app.on_core(&json!({"type": "compaction", "id": "c1", "state": "progress", "part": 1, "parts": 2, "tokens": 5, "cuts": 0}), now);
        assert_eq!(app.queued.len(), 1, "a compaction that goes on holds it");
        app.on_core(&json!({"type": "compaction", "id": "c1", "state": "finished", "message": "m", "tokens_before": 9, "tokens_after": 5, "changed": 1, "cost_usd": null, "seconds": 3.0, "items": []}), now);
        assert!(app.queued.is_empty() && app.session.busy, "it is sent once the compaction is over");
        assert!(matches!(app.session.items.last(), Some(Item::User(text)) if text == "and then run the tests"));
    }

    #[test]
    fn a_compaction_during_a_turn_leaves_the_queue_to_the_turns_end() {
        let now = Instant::now();
        let mut app = app();
        app.session.apply(&json!({"type": "user", "text": "build it"}), now, false);
        app.input.set("then test it");
        app.on_key(key(KeyCode::Enter), now);
        app.on_core(&json!({"type": "compaction", "id": "c1", "state": "queued"}), now);
        app.on_core(&json!({"type": "compaction", "id": "c1", "state": "cancelled", "message": "stopped"}), now);
        assert_eq!(app.queued.len(), 1, "the turn is still running");
        app.on_core(&json!({"type": "turn_end"}), now);
        assert!(app.queued.is_empty());
    }

    #[test]
    fn a_stopped_compaction_gives_the_waiting_message_back() {
        let now = Instant::now();
        let mut app = compacting_app();
        app.input.set("wait for me");
        app.on_key(key(KeyCode::Enter), now);
        app.on_key(key(KeyCode::Esc), now);
        assert_eq!((app.input.text.as_str(), app.queued.len()), ("wait for me", 0));
        app.on_core(&json!({"type": "compaction", "id": "c1", "state": "cancelled", "message": "stopped"}), now);
        assert!(!app.session.busy, "a stopped compaction sends nothing by itself");
    }

    fn finished_app() -> App {
        let mut app = app();
        let now = Instant::now();
        app.on_core(&json!({"type": "manifest", "compaction_context": true}), now);
        app.on_core(&json!({"type": "compaction", "id": "c3", "state": "finished", "message": "m", "tokens_before": 9000, "tokens_after": 4000, "changed": 1, "cost_usd": 0.01, "seconds": 5.0,
            "items": [{"number": 1, "kind": "output", "label": "a", "state": "dropped", "tokens_before": 5000, "tokens_after": 0, "note": "n", "archive": "x"}]}), now);
        app
    }

    #[test]
    fn the_context_text_opens_from_the_unfolded_block_and_comes_page_by_page() {
        let now = Instant::now();
        let mut app = finished_app();
        let mut terminal = Terminal::new(ratatui::backend::TestBackend::new(80, 24)).unwrap();
        terminal.draw(|f| app.draw(f)).unwrap();
        let head = hit_of(&app, Hit::Item(0)).expect("the folded line is clickable");
        app.mouse_down(head.x + 1, head.y, now);
        app.mouse_up(head.x + 1, head.y, now);
        terminal.draw(|f| app.draw(f)).unwrap();
        let open = hit_of(&app, Hit::Context(0)).expect("the unfolded block offers the text");
        app.click(Hit::Context(0), now);
        assert!(app.viewer.as_ref().is_some_and(|v| v.title == "Context after c3" && v.paging.as_ref().is_some_and(|p| p.loading)), "{open:?}");
        app.on_core(&json!({"type": "compaction_context", "id": "c3", "ok": true, "text": "══ You ══\n- a list item\n", "offset": 0, "next_offset": 24, "total": 60}), now);
        let viewer = app.viewer.as_mut().unwrap();
        assert_eq!(viewer.text, "══ You ══\n- a list item\n");
        assert!(viewer.paging.as_ref().is_some_and(|p| !p.loading));
        viewer.shape = (30, 20);
        viewer.scroll = 25;
        assert_eq!(viewer.wants_page(), Some(24), "scrolled near the end with more to come");
        viewer.scroll = 0;
        viewer.shape = (500, 20);
        assert_eq!(viewer.wants_page(), None, "far from the end nothing is asked");
        viewer.shape = (30, 20);
        viewer.take_page(&json!({"type": "compaction_context", "id": "c3", "ok": true, "text": "again", "offset": 0, "next_offset": 5, "total": 5}));
        assert_eq!(viewer.text, "══ You ══\n- a list item\n", "a page that is not the next one is not added twice");
        let before = viewer.text.clone();
        viewer.take_page(&json!({"type": "compaction_context", "id": "other", "ok": true, "text": "x", "offset": 24, "next_offset": null, "total": 25}));
        assert_eq!(viewer.text, before, "another compaction's page is ignored");
        viewer.take_page(&json!({"type": "compaction_context", "id": "c3", "ok": true, "text": "last\u{1b}[0m", "offset": 24, "next_offset": null, "total": 28}));
        assert!(viewer.text.ends_with("last[0m") && viewer.wants_page().is_none(), "{:?}", viewer.text);
    }

    #[test]
    fn a_refused_context_text_says_why_and_a_missing_flag_offers_nothing() {
        let now = Instant::now();
        let mut app = finished_app();
        app.click(Hit::Context(0), now);
        app.on_core(&json!({"type": "compaction_context", "id": "c3", "ok": false, "error": "no such compaction in this session"}), now);
        assert!(app.viewer.as_ref().is_some_and(|v| v.text == "The text cannot be shown: no such compaction in this session"));
        app.viewer = None;
        app.session.reads_context = false;
        app.click(Hit::Context(0), now);
        assert!(app.viewer.is_none(), "without the manifest's flag the core is never asked");
    }

    #[test]
    fn switching_the_session_closes_the_text_of_the_old_ones_compaction() {
        let now = Instant::now();
        let mut app = finished_app();
        app.click(Hit::Context(0), now);
        app.on_core(&json!({"type": "session", "session": "other"}), now);
        assert!(app.viewer.is_none());
    }

    #[test]
    fn a_relaunch_or_a_restart_asks_the_launcher_to_start_this_interface_again() {
        let now = Instant::now();
        let file = std::env::temp_dir().join(format!("kvist-space-switch-{}", std::process::id()));
        // SAFETY: no other test of this crate reads or writes this variable.
        unsafe { std::env::set_var("KVIST_SWITCH_FILE", &file) };
        let mut relaunched = app();
        relaunched.on_core(&json!({"type": "command_result", "name": "machines", "ok": true,
            "effects": {"relaunch": {"switch": "@machine\twork\t/srv/app\t", "label": "work"}}}), now);
        assert_eq!(std::fs::read_to_string(&file).unwrap(), "space\n\n@machine\twork\t/srv/app\t");
        assert!(relaunched.quit && relaunched.exit_code == SWITCH_FRONTEND);
        std::fs::remove_file(&file).ok();
        // The restart exits with the same code, which is how `run` knows to skip the farewell.
        let mut restarted = app();
        restarted.on_core(&json!({"type": "command_result", "name": "restart", "ok": true,
            "effects": {"restart": {"switch": "@restart\twork-1"}}}), now);
        unsafe { std::env::remove_var("KVIST_SWITCH_FILE") };
        let written = std::fs::read_to_string(&file).unwrap_or_default();
        std::fs::remove_file(&file).ok();
        assert_eq!(written, "space\n\n@restart\twork-1");
        assert!(restarted.quit && restarted.exit_code == SWITCH_FRONTEND);
    }

    #[test]
    fn compact_is_listed_with_a_plain_description_whatever_the_manifest_says() {
        let manifest = json!({"slash_commands": [
            {"name": "compact", "description": "Cut the conversation down", "via": "core"},
            {"name": "diff", "description": "Show"}, {"name": "role", "description": "Role", "via": "core"}]});
        assert_eq!(served_commands(&manifest), [("compact".to_string(), strings().compact_menu.to_string()), ("role".to_string(), "Role".to_string())]);
    }

    fn key(code: KeyCode) -> KeyEvent {
        KeyEvent::new(code, KeyModifiers::NONE)
    }

    fn starting_app(typed: &str) -> App {
        let mut app = App::new(Palette::new(crate::palette::Depth::True), Instant::now());
        for c in typed.chars() {
            app.on_key(key(KeyCode::Char(c)), Instant::now());
        }
        app
    }

    fn say_hello(app: &mut App) {
        app.session.apply(&json!({"type": "hello", "session": "s", "commands": ["new"]}), Instant::now(), false);
        app.send_held(Instant::now());
    }

    #[test]
    fn a_message_can_be_written_while_the_core_starts() {
        let mut app = starting_app("hi");
        assert_eq!(app.input.text, "hi");
        say_hello(&mut app);
        assert_eq!(app.input.text, "hi", "without Enter it stays in the field");
        assert!(app.session.items.is_empty());
    }

    #[test]
    fn enter_before_hello_sends_once_the_core_is_up() {
        let mut app = starting_app("hi");
        app.on_key(key(KeyCode::Enter), Instant::now());
        assert!(app.send_when_ready && app.session.items.is_empty());
        say_hello(&mut app);
        assert!(matches!(&app.session.items[0], Item::User(t) if t == "hi"));
        assert!(app.input.is_empty() && !app.send_when_ready);
    }

    #[test]
    fn editing_or_esc_takes_back_a_held_enter() {
        for back in [KeyCode::Char('!'), KeyCode::Backspace, KeyCode::Esc] {
            let mut app = starting_app("hi");
            app.on_key(key(KeyCode::Enter), Instant::now());
            app.on_key(key(back), Instant::now());
            say_hello(&mut app);
            assert!(app.session.items.is_empty(), "{back:?} sent the message anyway");
        }
    }

    #[test]
    fn ctrl_c_works_while_the_core_starts() {
        let mut app = starting_app("");
        let ctrl_c = KeyEvent::new(KeyCode::Char('c'), KeyModifiers::CONTROL);
        app.on_key(ctrl_c, Instant::now());
        app.on_key(ctrl_c, Instant::now());
        assert!(app.quit);
    }

    #[test]
    fn a_typed_message_is_shown_and_the_turn_starts() {
        let mut app = app();
        for c in "hi".chars() {
            app.on_key(key(KeyCode::Char(c)), Instant::now());
        }
        app.on_key(key(KeyCode::Enter), Instant::now());
        assert!(matches!(&app.session.items[0], Item::User(t) if t == "hi"));
        assert!(app.session.busy);
        assert!(app.input.is_empty());
    }

    #[test]
    fn bang_in_the_empty_field_is_shell_mode_and_the_command_goes_with_its_bang() {
        let mut app = app();
        app.on_key(key(KeyCode::Char('!')), Instant::now());
        assert!(app.input.shell && app.input.is_empty());
        for c in "ls /".chars() {
            app.on_key(key(KeyCode::Char(c)), Instant::now());
        }
        assert!(app.menu().is_empty(), "a path in a command is not a slash command");
        app.on_key(key(KeyCode::Enter), Instant::now());
        assert!(matches!(&app.session.items[0], Item::User(t) if t == "!ls /"));
        assert!(!app.input.shell);
    }

    #[test]
    fn backspace_or_esc_on_the_empty_shell_field_leaves_it_without_stopping() {
        for back in [KeyCode::Backspace, KeyCode::Esc] {
            let mut app = app();
            app.on_key(key(KeyCode::Char('!')), Instant::now());
            app.on_key(key(back), Instant::now());
            assert!(!app.input.shell, "{back:?} kept shell mode");
        }
        let mut app = app();
        for c in "hi!".chars() {
            app.on_key(key(KeyCode::Char(c)), Instant::now());
        }
        assert!(!app.input.shell && app.input.text == "hi!");
    }

    #[test]
    fn a_pasted_bang_line_and_a_recalled_command_come_in_shell_mode() {
        let mut app = app();
        app.paste("!git status", Instant::now());
        assert!(app.input.shell && app.input.text == "git status");
        app.input.take();
        app.input.set_history(vec!["!npm test".to_string()]);
        app.on_key(key(KeyCode::Up), Instant::now());
        assert!(app.input.shell && app.input.text == "npm test");
        app.on_key(key(KeyCode::Down), Instant::now());
        app.on_key(key(KeyCode::Down), Instant::now());
        assert!(!app.input.shell && app.input.is_empty());
    }

    #[test]
    fn text_that_comes_to_start_with_a_bang_by_an_edit_is_shell_mode() {
        let mut app = app();
        for code in [KeyCode::Char('@'), KeyCode::Char('!'), KeyCode::Left, KeyCode::Backspace, KeyCode::Char('l'), KeyCode::Char('s')] {
            app.on_key(key(code), Instant::now());
        }
        assert!(app.input.shell && app.input.text == "ls", "{:?}", app.input.text);
        app.on_key(key(KeyCode::Enter), Instant::now());
        assert!(matches!(&app.session.items[0], Item::User(t) if t == "!ls"));
    }

    #[test]
    fn a_closed_session_takes_no_typing() {
        let mut app = app();
        app.session.apply(&json!({"type": "session_ended", "closed_notice": "over"}), Instant::now(), false);
        app.on_key(key(KeyCode::Char('x')), Instant::now());
        app.paste("pasted", Instant::now());
        app.on_key(key(KeyCode::Enter), Instant::now());
        assert!(app.input.is_empty() && app.session.items.is_empty() && !app.session.busy);
    }

    #[test]
    fn a_command_the_core_serves_is_not_a_message() {
        let mut app = app();
        app.input.set("/role coder");
        app.on_key(key(KeyCode::Enter), Instant::now());
        assert!(app.session.items.is_empty());
        app.input.set("/council what now");
        app.on_key(key(KeyCode::Enter), Instant::now());
        assert_eq!(app.session.items.len(), 1, "a council is a turn");
    }

    #[test]
    fn a_confirm_dialog_answers_with_y_and_closes() {
        let mut app = app();
        app.session.apply(&json!({"type": "input_request", "request_id": "r", "kind": "confirm", "title": "Run?"}), Instant::now(), false);
        app.prepare_dialog();
        app.on_key(key(KeyCode::Char('y')), Instant::now());
        assert!(app.session.asks.is_empty());
    }

    #[test]
    fn the_interface_picker_is_answered_here() {
        let mut app = app();
        app.input.set("/tui");
        app.on_key(key(KeyCode::Enter), Instant::now());
        assert_eq!(app.session.asks.front().map(|a| a.id.as_str()), Some(INTERFACE_REQUEST));
        app.on_key(key(KeyCode::Esc), Instant::now());
        assert!(app.session.asks.is_empty() && !app.quit);
    }

    #[test]
    fn ctrl_c_copies_then_clears_then_asks_before_it_quits() {
        let mut app = app();
        let ctrl_c = KeyEvent::new(KeyCode::Char('c'), KeyModifiers::CONTROL);
        let start = Instant::now();
        app.input.set("draft");
        app.on_key(ctrl_c, start);
        assert!(app.input.is_empty() && !app.quit, "text in the input is cleared");
        app.on_key(ctrl_c, start);
        assert!(!app.quit && app.live_toasts(start).iter().any(|t| t.text == strings().quit_again), "an empty input asks first");
        app.on_key(ctrl_c, start + Duration::from_secs(6));
        assert!(!app.quit, "the question went away after five seconds, so this press asks again");
        app.on_key(ctrl_c, start + Duration::from_secs(7));
        assert!(app.quit);
    }

    #[test]
    fn a_drag_in_the_conversation_selects_text_as_it_reads() {
        let mut app = app();
        app.session.apply(&json!({"type": "message", "markdown": "first line\n\nsecond line"}), Instant::now(), false);
        app.rows = crate::chat::layout(&app.session, 40, &app.palette, Instant::now());
        app.chat_area = Some(Rect::new(10, 2, 40, 20));
        let now = Instant::now();
        app.mouse_down(16, 2, now);
        app.mouse_drag(15, 4);
        assert_eq!(app.selected_text(), "line\n\nsecond");
        app.mouse_up(15, 4, now);
        assert!(app.selection.is_some(), "the selection stays after the release");
        app.on_key(key(KeyCode::Esc), now);
        assert!(app.selection.is_some(), "Esc keeps it");
        app.on_key(key(KeyCode::Char('x')), now);
        assert!(app.selection.is_none(), "typing clears it");
    }

    #[test]
    fn two_clicks_select_a_word() {
        let mut app = app();
        app.session.apply(&json!({"type": "message", "markdown": "open src/main.rs now"}), Instant::now(), false);
        app.rows = crate::chat::layout(&app.session, 40, &app.palette, Instant::now());
        app.chat_area = Some(Rect::new(0, 0, 40, 10));
        let now = Instant::now();
        app.mouse_down(8, 0, now);
        app.mouse_up(8, 0, now);
        app.mouse_down(8, 0, now + Duration::from_millis(100));
        assert_eq!(app.selected_text(), "src/main.rs");
    }

    #[test]
    fn shift_tab_switches_to_the_stars_and_back() {
        let mut app = app();
        app.winter.set_mode(crate::winter::Mode::Animated);
        let now = Instant::now();
        app.on_key(KeyEvent::new(KeyCode::Tab, KeyModifiers::SHIFT), now);
        assert_eq!(app.winter.mode, crate::winter::Mode::Stars);
        app.on_key(KeyEvent::new(KeyCode::BackTab, KeyModifiers::SHIFT), now);
        assert_eq!(app.winter.mode, crate::winter::Mode::Animated);
        assert!(app.input.is_empty());
    }

    #[test]
    fn shift_tab_with_the_command_list_open_switches_the_background() {
        let mut app = app();
        app.winter.set_mode(crate::winter::Mode::Animated);
        app.input.set("/ne");
        let now = Instant::now();
        app.on_key(KeyEvent::new(KeyCode::Tab, KeyModifiers::SHIFT), now);
        assert_eq!(app.winter.mode, crate::winter::Mode::Stars);
        assert_eq!(app.input.text, "/ne", "the command list does not complete it");
        app.on_key(key(KeyCode::Tab), now);
        assert_eq!(app.input.text, "/new ", "plain Tab still completes");
    }

    #[test]
    fn shift_arrows_step_the_effort_and_stop_at_the_ends() {
        let mut app = app();
        app.session.effort = "high".into();
        let shift = |code| KeyEvent::new(code, KeyModifiers::SHIFT);
        app.on_key(shift(KeyCode::Up), Instant::now());
        app.on_key(shift(KeyCode::Up), Instant::now());
        app.on_key(shift(KeyCode::Up), Instant::now());
        assert_eq!(app.session.effort, "max");
        for _ in 0..7 {
            app.on_key(shift(KeyCode::Down), Instant::now());
        }
        assert_eq!(app.session.effort, "false");
    }

    #[test]
    fn shift_arrows_change_the_effort_of_a_running_turn_when_the_core_takes_it() {
        let now = Instant::now();
        let mut app = app();
        app.session.effort = "low".into();
        app.session.start_turn(now);
        let up = KeyEvent::new(KeyCode::Up, KeyModifiers::SHIFT);
        app.on_key(up, now);
        assert_eq!(app.session.effort, "low", "an older core refuses commands during a turn");
        app.on_core(&json!({"type": "manifest", "slash_commands": [{"name": "effort", "via": "core", "live": true}, {"name": "new", "via": "core"}]}), now);
        app.on_key(up, now);
        app.on_key(up, now);
        assert_eq!((app.session.effort.as_str(), app.session.busy), ("high", true));
        assert!(!app.session.takes_now("new"));
    }

    #[test]
    fn a_dropped_picture_path_becomes_a_marker_sent_in_the_image_envelope() {
        let mut app = app();
        let path = std::env::temp_dir().join(format!("kvist-space-app-{}.png", std::process::id()));
        image::RgbaImage::from_pixel(8, 8, image::Rgba([0, 0, 255, 255])).save(&path).expect("a temporary picture");
        app.paste(&path.display().to_string(), Instant::now());
        assert_eq!(app.input.text, "[Image #1] ");
        assert_eq!(app.attached().len(), 1);
        app.on_key(key(KeyCode::Backspace), Instant::now());
        app.on_key(key(KeyCode::Backspace), Instant::now());
        assert!(app.input.text.is_empty() && app.attached().is_empty(), "one Backspace after the space takes the marker");
        app.paste(&path.display().to_string(), Instant::now());
        app.input.insert("what is this?");
        app.on_key(key(KeyCode::Enter), Instant::now());
        assert!(matches!(&app.session.items[0], Item::User(t) if t == "[Image #2] what is this?"));
        assert!(app.attachments.is_empty(), "sent pictures are let go");
    }

    #[test]
    fn the_command_list_walks_round_and_enter_runs_the_chosen_one() {
        let mut app = app();
        app.input.set("/ne");
        assert_eq!(app.menu().first().map(|c| c.name.as_str()), Some("/new"));
        app.on_key(key(KeyCode::Up), Instant::now());
        assert_eq!(app.chosen(), app.menu().len() - 1, "up from the first row goes round to the last");
    }

    /// A turn is running, the core serves `/btw` and the backdrop is off.
    fn working_app() -> App {
        let mut app = App::new(Palette::new(crate::palette::Depth::True), Instant::now());
        app.winter.set_mode_at(crate::winter::Mode::Off, Some(Instant::now() - Duration::from_secs(1)));
        app.on_core(&json!({"type": "hello", "session": "s", "commands": ["new", "role", "btw"]}), Instant::now());
        app.on_core(&json!({"type": "user", "text": "fix the parser"}), Instant::now());
        app
    }

    fn ask(app: &mut App, question: &str) {
        app.input.set(&format!("/btw {question}"));
        app.on_key(key(KeyCode::Enter), Instant::now());
    }

    fn btw(app: &mut App, id: &str, state: &str, text: &str) {
        app.on_core(&json!({"type": "btw", "btw_id": id, "question": "q", "state": state, "text": text}), Instant::now());
    }

    /// The frame as text, a line a row, the stars taken out.
    fn frame(app: &mut App, width: u16, height: u16) -> String {
        let mut terminal = Terminal::new(ratatui::backend::TestBackend::new(width, height)).unwrap();
        app.field = Field::new(1);
        terminal.draw(|frame| app.draw(frame)).unwrap();
        let buffer = terminal.backend().buffer();
        let row = |y| (0..width).map(|x| buffer[(x, y)].symbol()).collect::<String>().trim_end().to_string();
        (0..height).map(row).collect::<Vec<_>>().join("\n")
    }

    #[test]
    fn a_question_during_a_turn_opens_a_panel_and_leaves_the_turn_alone() {
        let mut app = working_app();
        ask(&mut app, "how is it going");
        assert_eq!(app.sent, [json!({"type": "command", "name": "btw", "args": ["how is it going"]})]);
        assert!(app.input.is_empty() && app.queued.is_empty() && app.session.busy);
        assert_eq!(app.session.items.len(), 1, "nothing is added to the conversation");
        let asking = frame(&mut app, 80, 24);
        assert!(asking.contains("/btw how is it going") && asking.contains(strings().thinking), "{asking}");
        assert!(!asking.contains(strings().placeholder_busy), "the panel is in the input's place: {asking}");
        assert!(!asking.contains(strings().stop_hint), "Esc closes the panel now");

        btw(&mut app, "a", "started", "");
        btw(&mut app, "a", "delta", "I am reading **the parser**");
        app.on_core(&json!({"type": "usage", "kind": "btw", "side": true, "model": "", "context_tokens": 500, "context_limit": 1000}), Instant::now());
        app.on_core(&json!({"type": "command_result", "name": "btw", "ok": true, "message": "I am reading", "effects": {"btw_id": "a"}}), Instant::now());
        let shown = frame(&mut app, 80, 24);
        println!("{shown}");
        assert!(shown.contains("I am reading the parser") && shown.contains(strings().btw_keys), "{shown}");
        assert!(app.live_toasts(Instant::now()).iter().all(|toast| !toast.text.contains("I am reading")), "no notice repeats it");
        assert_eq!(app.session.context, (500, 1000), "the core's figure for the conversation");
    }

    #[test]
    fn esc_closes_the_panel_stops_the_answer_and_not_the_turn() {
        let mut app = working_app();
        ask(&mut app, "status");
        btw(&mut app, "a", "started", "");
        app.on_key(key(KeyCode::Esc), Instant::now());
        app.on_key(key(KeyCode::Esc), Instant::now());
        assert!(app.btw.panel().is_none() && app.session.busy);
        assert_eq!(app.sent.last(), Some(&json!({"type": "btw_stop", "btw_id": "a"})));
        assert_eq!(app.sent.len(), 2, "neither press reaches the turn");
    }

    #[test]
    fn a_dialog_of_the_turn_comes_before_the_panel_and_the_panel_after_it() {
        let mut app = working_app();
        ask(&mut app, "status");
        app.on_core(&json!({"type": "input_request", "request_id": "r", "kind": "confirm", "title": "Run it?", "body": "rm x"}), Instant::now());
        app.prepare_dialog();
        let asked = frame(&mut app, 80, 24);
        assert!(asked.contains("Run it?") && !asked.contains("/btw status"), "{asked}");
        app.on_key(key(KeyCode::Char('y')), Instant::now());
        assert_eq!(app.sent.last(), Some(&json!({"request_id": "r", "approved": true, "remember": false})));
        assert!(frame(&mut app, 80, 24).contains("/btw status"));
    }

    #[test]
    fn a_long_answer_scrolls_inside_a_panel_of_three_fifths_of_the_screen() {
        let mut app = working_app();
        ask(&mut app, "status");
        btw(&mut app, "a", "started", "");
        let answer: String = (1..=40).map(|n| format!("- line {n}\n")).collect();
        btw(&mut app, "a", "done", &answer);
        let top = frame(&mut app, 80, 20);
        let panel = app.btw_area.expect("the panel is drawn");
        assert_eq!(panel.height, 12);
        assert!(top.contains("line 1") && !top.contains("line 40") && top.contains(strings().btw_scroll), "{top}");
        app.on_key(key(KeyCode::PageDown), Instant::now());
        app.wheel(panel.x + 4, panel.y + 4, false);
        app.on_key(key(KeyCode::Down), Instant::now());
        let lower = frame(&mut app, 80, 20);
        assert!(lower.contains("line 15") && !lower.contains("line 1 "), "{lower}");
        for _ in 0..9 {
            app.on_key(key(KeyCode::PageDown), Instant::now());
        }
        assert!(frame(&mut app, 80, 20).contains("line 40"), "the end is the last row");
        for (width, height) in [(120, 8), (40, 6), (16, 4), (8, 2)] {
            frame(&mut app, width, height);
        }
    }

    #[test]
    fn a_bare_btw_waits_for_its_question_and_a_failure_before_an_answer_is_a_notice() {
        let mut app = working_app();
        app.input.set("/bt");
        assert_eq!(app.menu().first().map(|c| c.name.as_str()), Some("/btw"));
        app.on_key(key(KeyCode::Enter), Instant::now());
        assert_eq!(app.input.text, "/btw ");
        app.on_key(key(KeyCode::Enter), Instant::now());
        assert!(app.input.text == "/btw " && app.sent.is_empty() && app.btw.panel().is_none());

        ask(&mut app, "status");
        app.reading = true;
        app.on_core(&json!({"type": "command_result", "name": "btw", "ok": false, "message": "Not installed. / Не установлена.", "effects": {}}), Instant::now());
        assert!(app.btw.panel().is_none() && app.reading && app.session.busy, "nothing else is touched");
        assert!(app.live_toasts(Instant::now()).iter().any(|toast| toast.text == crate::core::localized("Not installed. / Не установлена.", strings().russian)));
    }

    #[test]
    fn the_wheel_over_a_streamed_write_scrolls_the_block_and_not_the_conversation() {
        let mut app = app();
        app.winter.set_mode_at(crate::winter::Mode::Off, Some(Instant::now() - Duration::from_secs(1)));
        let past = Instant::now() - Duration::from_secs(1);
        let code: String = (1..=40).map(|n| format!("v{n} = {n}\n")).collect();
        app.on_core(&json!({"type": "call_stream", "call_id": "w1", "tool": {"kind": "write", "name": {"en": "Write file", "ru": "Создание файла"}}, "path": "a.py", "field": "content", "line": 0, "text": code}), past);
        let mut terminal = Terminal::new(ratatui::backend::TestBackend::new(80, 30)).unwrap();
        terminal.draw(|frame| app.draw(frame)).unwrap();
        assert_eq!(app.block_hits.len(), crate::code::MAX_BODY + 2, "header, ellipsis and ten code rows");
        for (rect, index) in &app.block_hits {
            assert_eq!(*index, 0);
            for x in rect.x..rect.right() {
                assert_eq!(terminal.backend().buffer()[(x, rect.y)].bg, app.palette.black, "the block is black across the column at x={x}");
            }
        }
        let (rect, index) = app.block_hits.first().copied().expect("the block is on screen");
        assert_eq!(index, 0);
        app.wheel(rect.x + 2, rect.y, true);
        let Some(Item::Tool(tool)) = app.session.items.first() else { panic!("the call row") };
        assert_eq!(tool.stream.as_ref().map(|b| b.up), Some(3));
        assert_eq!(app.scroll, 0, "the conversation did not move");
        app.wheel(0, 0, true);
        assert_eq!(app.scroll, 3, "the wheel outside the block scrolls the conversation");
    }

    #[test]
    fn a_streamed_block_widens_with_the_terminal() {
        let code: String = (1..=12).map(|n| format!("v{n} = {n}\n")).collect();
        let mut sizes = Vec::new();
        for width in [60u16, 160u16] {
            let mut app = app();
            app.winter.set_mode_at(crate::winter::Mode::Off, Some(Instant::now() - Duration::from_secs(1)));
            let past = Instant::now() - Duration::from_secs(1);
            app.on_core(&json!({"type": "call_stream", "call_id": "w1", "tool": {"kind": "write", "name": {"en": "Write file", "ru": "Создание файла"}}, "path": "a.py", "field": "content", "line": 0, "text": code.as_str()}), past);
            let mut terminal = Terminal::new(ratatui::backend::TestBackend::new(width, 30)).unwrap();
            terminal.draw(|frame| app.draw(frame)).unwrap();
            let (rect, _) = *app.block_hits.first().expect("the block is on screen");
            assert!(rect.x + rect.width <= width, "the block stays on screen: {rect:?}");
            for x in rect.x..rect.right() {
                assert_eq!(terminal.backend().buffer()[(x, rect.y)].bg, app.palette.black, "the block is black across its span: width={width} x={x}");
            }
            sizes.push((rect.width, app.chat_area.expect("the column is drawn").width));
        }
        assert_eq!(sizes, [(56, 56), (114, 100)], "narrow: as wide as the column; wide: the main area");
    }

    /// Whatever the core sends and however small the window, a frame is drawn without a panic: a
    /// write past the buffer is a crash of the whole interface (it once happened with /permissions).
    #[test]
    fn oversized_content_never_runs_past_the_screen() {
        let sizes = [(1, 1), (4, 3), (12, 5), (20, 8), (30, 9), (40, 12), (80, 24), (109, 20), (110, 30), (160, 45), (250, 15)];
        let long_line = "word ".repeat(400);
        let tall = (0..300).map(|n| format!("line {n} of a long rule")).collect::<Vec<_>>().join("\n");
        let options: Vec<Value> = (0..40).map(|n| json!({"value": n.to_string(), "label": format!("choice {n} {long_line}"), "description": long_line})).collect();
        let asks = [
            json!({"type": "input_request", "request_id": "c", "kind": "choice", "title": long_line, "body": tall, "help_text": tall, "options": options}),
            json!({"type": "input_request", "request_id": "y", "kind": "confirm", "title": tall, "body": tall, "help_text": tall, "remember_pattern": "x"}),
            json!({"type": "input_request", "request_id": "t", "kind": "text", "title": tall, "body": tall, "help_text": tall}),
            json!({"type": "input_request", "request_id": "s", "kind": "secret", "title": long_line, "help_text": long_line}),
        ];
        let mut screens: Vec<App> = Vec::new();
        screens.push(App::new(Palette::new(crate::palette::Depth::True), Instant::now()));
        screens.push(app());
        let mut busy = app();
        busy.input.set(&tall);
        busy.session.apply(&json!({"type": "message", "markdown": format!("{long_line}\n\n```\n{tall}\n```")}), Instant::now(), false);
        busy.toast(long_line.clone(), true, Instant::now());
        busy.toast(tall.clone(), false, Instant::now());
        screens.push(busy);
        for ask in &asks {
            let mut asking = app();
            asking.session.apply(&json!({"type": "message", "markdown": "hi"}), Instant::now(), false);
            asking.session.apply(ask, Instant::now(), false);
            asking.prepare_dialog();
            screens.push(asking);
        }
        for app in &mut screens {
            for (width, height) in sizes {
                let mut terminal = Terminal::new(ratatui::backend::TestBackend::new(width, height)).unwrap();
                terminal.draw(|frame| app.draw(frame)).unwrap_or_else(|e| panic!("{width}x{height}: {e}"));
            }
        }
    }
}
