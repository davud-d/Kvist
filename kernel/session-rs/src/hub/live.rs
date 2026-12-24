//! One session at work: its core, and every window that shows it.
//!
//! All windows of a session see the same events and any of them may write. What the core cannot know, because it
//! believes it has one frontend, is settled here: a message typed in one window is shown in the others (`user` with
//! `live: true`), a dialog answered in one is closed in the others (`input_closed`), a command's own dialogs and its
//! result go only to the window that sent it, and what it changed reaches the rest as a corrected `hello`.
//!
//! A window that joins gets `hello`, `manifest`, the conversation so far (`history`, from the journal up to the turn
//! that runs), the events of that turn, and the dialogs still open. The core goes on when the last window leaves.

use std::collections::{HashSet, VecDeque};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::SyncSender;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use crate::btw::context::{object, text_of};
use crate::journal;
use crate::json::{self, Object, Value};
use crate::sessions;
use crate::store;
use crate::tool_view;

use super::Hub;

/// Starts a line that is about the connection and not an event of the core.
pub const CONTROL: char = '\u{1}';
/// How much of the conversation a joining window gets, as a frontend asks of `--session-op history`.
pub const JOIN_EVENTS: usize = 500;
/// A list cuts a title to its width; this only keeps a pasted page out of every line it is sent.
const FIRST_WORDS: usize = 120;
/// Events that are only worth something at the moment they happen, or that a joining window gets in another way.
const NOT_KEPT: [&str; 17] = [
    "status", "live_start", "live_stop", "debug", "call_begin", "call_stream", "helper_activity", "helper_reasoning", "job_output",
    "hello", "manifest", "session", "session_title", "input_request", "input_closed", "command_result", "paths",
];
/// Effects of a command that a later `hello` would carry under the same key.
const HELLO_EFFECTS: [&str; 8] = ["provider", "models", "model_names", "effort", "role", "auto_approval", "person", "worktree"];

/// Commands that run as a turn: what they ask is everybody's, as in any turn.
const TURN_COMMANDS: [&str; 3] = ["resume", "council", "best-of"];

pub fn held<T>(lock: &Mutex<T>) -> MutexGuard<'_, T> {
    lock.lock().unwrap_or_else(PoisonError::into_inner)
}

/// Where one window's lines go. A full queue means a window that stopped reading: it is dropped.
pub struct Window {
    pub id: u64,
    pub out: SyncSender<String>,
    /// A preview in a list of agents: it only reads, and its lines carry the session they belong to.
    pub preview: Option<String>,
}

impl Window {
    fn send(&self, line: &str) -> bool {
        let line = match &self.preview {
            Some(_) if line.starts_with(CONTROL) => return true,
            Some(address) => format!("{{\"type\": \"watched\", {address}, \"event\": {line}}}"),
            None => line.to_string(),
        };
        self.out.try_send(line).is_ok()
    }
}

/// `"workspace": …, "session": …` for the lines of a preview.
pub fn address(workspace: &Path, session: &str) -> String {
    let text = |value: &str| Value::from(value).to_compact();
    format!("\"workspace\": {}, \"session\": {}", text(&workspace.to_string_lossy()), text(session))
}

struct Dialog {
    id: String,
    line: String,
    title: String,
    /// The window whose command asks; `None`: the turn asks, and any window may answer.
    owner: Option<u64>,
}

#[derive(Default)]
struct State {
    session: String,
    title: String,
    /// The first line of its first message, shown in a list until the session has a title.
    first_words: String,
    hello: Option<Object>,
    manifest: Option<String>,
    windows: Vec<Window>,
    running: bool,
    /// The journal's last turn when the running one began: the rest of the journal is what a joining window reads.
    turns_before: i64,
    turn: Vec<(String, String)>,
    /// Messages the core holds until the running turn ends, with the window each came from.
    waiting: VecDeque<(u64, String)>,
    dialogs: Vec<Dialog>,
    /// Commands the core has not answered: the window, and whether the command is a turn of its own.
    commands: VecDeque<(u64, bool)>,
    /// Questions of one window that are answered by an event (`paths`, `compaction_context`).
    askers: VecDeque<(String, u64)>,
    unsend_by: Option<u64>,
    jobs: HashSet<String>,
    helpers: HashSet<String>,
    doing: Value,
    unseen: bool,
    /// Whether the session holds anything; an untouched new one ends with its window.
    used: bool,
    updated: f64,
    idle_since: Option<Instant>,
    restarted_by: Option<u64>,
}

pub struct Live {
    pub workspace: PathBuf,
    hub: Arc<Hub>,
    /// Taken before `state` whenever both are needed, so two windows' lines reach the core in the order they are counted.
    core: Mutex<Option<Box<dyn Write + Send>>>,
    state: Mutex<State>,
    ending: AtomicBool,
}

/// What becomes of a window's line.
enum Fate {
    ToCore,
    Dropped,
}

pub fn event_line<const N: usize>(pairs: [(&str, Value); N]) -> String {
    Value::Object(object(pairs)).to_compact()
}

/// The conversation as a `history` event; `None` when there is none.
pub fn history_line(workspace: &Path, session: &str, limit: usize, last_turn: Option<i64>) -> Option<String> {
    let path = sessions::journal_path(workspace, session).ok()?;
    let page = journal::read_history(&path, workspace, limit, None, None).ok()?;
    let page = tool_view::present_history(&page);
    let events: Vec<Value> = page
        .get("events")?
        .as_array()?
        .iter()
        .filter_map(Value::as_object)
        .filter(|record| last_turn.is_none_or(|last| record.get("turn").and_then(Value::as_int).is_some_and(|turn| turn <= last)))
        .filter_map(|record| record.get("event").cloned())
        .collect();
    let more = page.get("has_more").cloned().unwrap_or_default();
    (!events.is_empty()).then(|| event_line([("type", "history".into()), ("events", Value::Array(events)), ("has_more", more)]))
}

impl State {
    fn broadcast(&mut self, line: &str) {
        self.windows.retain(|window| window.send(line));
    }

    fn send_to(&mut self, id: u64, line: &str) {
        self.windows.retain(|window| window.id != id || window.send(line));
    }

    fn send_except(&mut self, id: u64, line: &str) {
        self.windows.retain(|window| window.id == id || window.send(line));
    }

    fn watched_by_a_person(&self) -> bool {
        self.windows.iter().any(|window| window.preview.is_none())
    }

    fn busy(&self) -> bool {
        self.running || !self.commands.is_empty() || !self.jobs.is_empty() || !self.helpers.is_empty() || !self.dialogs.is_empty()
    }

    fn hello_line(&self) -> Option<String> {
        let mut hello = self.hello.clone()?;
        hello.set("session", self.session.as_str().into());
        if !self.title.is_empty() {
            hello.set("title", self.title.as_str().into());
        }
        Some(Value::Object(hello).to_compact())
    }

    fn begin_turn(&mut self, workspace: &Path, from: u64, text: &str) {
        self.running = true;
        self.used = true;
        self.unseen = false;
        self.updated = sessions::now();
        self.doing = Value::Null;
        self.turn.clear();
        self.turns_before = sessions::journal_path(workspace, &self.session).ok().map_or(0, |path| journal::last_turn(&path));
        if text.is_empty() {
            return;
        }
        if self.first_words.is_empty() {
            let words = text.lines().map(str::trim).find(|line| !line.is_empty()).unwrap_or_default();
            self.first_words = words.chars().take(FIRST_WORDS).collect();
        }
        let line = event_line([("type", "user".into()), ("text", text.into()), ("live", true.into())]);
        self.send_except(from, &line);
        self.turn.push(("user".to_string(), line));
    }

    fn end_turn(&mut self, workspace: &Path) {
        self.running = false;
        self.updated = sessions::now();
        self.doing = Value::Null;
        self.turn.clear();
        self.dialogs.retain(|dialog| dialog.owner.is_some());
        self.unseen = !self.watched_by_a_person();
        self.idle_since = Some(Instant::now());
        // The core starts the next message it holds by itself.
        if let Some((from, text)) = self.waiting.pop_front() {
            self.begin_turn(workspace, from, &text);
        }
    }

    /// Keeps what a window that joins now has to be told about the running turn.
    fn keep(&mut self, kind: &str, line: &str) {
        if !self.running || NOT_KEPT.contains(&kind) {
            return;
        }
        match kind {
            "stream_commit" => self.turn.retain(|(kept, _)| kept != "stream_chunk"),
            "action_result" => self.turn.retain(|(kept, _)| kept != "action_output"),
            "reasoning_commit" => self.join_thought(),
            _ => {}
        }
        self.turn.push((kind.to_string(), line.to_string()));
    }

    /// A finished thought is one event, not the thousands it arrived in.
    fn join_thought(&mut self) {
        let mut whole: Option<Object> = None;
        let mut words = String::new();
        self.turn.retain(|(kind, line)| {
            if kind != "reasoning_chunk" {
                return true;
            }
            let Some(Value::Object(chunk)) = json::parse(line) else { return false };
            if !chunk.get("append").is_some_and(Value::is_true) {
                words.clear();
            }
            words.push_str(text_of(&chunk, "text"));
            whole = Some(chunk);
            false
        });
        if let Some(mut chunk) = whole {
            chunk.set("text", words.into());
            chunk.set("append", false.into());
            // Marked as the commit is, so the next thought does not swallow it.
            self.turn.push(("reasoning_whole".to_string(), Value::Object(chunk).to_compact()));
        }
    }
}

impl Live {
    pub fn new(hub: Arc<Hub>, workspace: PathBuf, session: &str, existing: bool, core: Box<dyn Write + Send>) -> Arc<Live> {
        let title = store::stored_title(&workspace, session);
        let state = State {
            session: session.to_string(),
            title,
            used: existing,
            updated: sessions::now(),
            idle_since: Some(Instant::now()),
            ..State::default()
        };
        Arc::new(Live { workspace, hub, core: Mutex::new(Some(core)), state: Mutex::new(state), ending: AtomicBool::new(false) })
    }

    pub fn session(&self) -> String {
        held(&self.state).session.clone()
    }

    /// Whether the core was told to finish: a window that wants the session waits for the next core.
    pub fn ending(&self) -> bool {
        self.ending.load(Ordering::Acquire)
    }

    /// The core's input ends, which is its signal to finish.
    pub fn close_core(&self) {
        self.ending.store(true, Ordering::Release);
        *held(&self.core) = None;
    }

    // --- Windows -----------------------------------------------------------------

    /// Shows the session in one more window, from what the person has to know to what happens now.
    pub fn join(&self, window: Window, with_history: bool) {
        let mut state = held(&self.state);
        let last = state.running.then_some(state.turns_before);
        let mut lines: Vec<String> = Vec::new();
        lines.extend(state.hello_line());
        lines.extend(state.manifest.clone());
        if with_history && state.used {
            lines.extend(history_line(&self.workspace, &state.session, JOIN_EVENTS, last));
        }
        if state.running && !state.turn.iter().any(|(kind, _)| kind == "user" || kind == "wake") {
            // A turn nobody typed (`/resume`): the window still has to know that one runs.
            lines.push(event_line([("type", "user".into()), ("text", "".into()), ("live", true.into())]));
        }
        lines.extend(state.turn.iter().map(|(_, line)| line.clone()));
        lines.extend(state.dialogs.iter().filter(|dialog| dialog.owner.is_none()).map(|dialog| dialog.line.clone()));
        if window.preview.is_none() {
            state.unseen = false;
            state.idle_since = None;
        }
        if lines.iter().all(|line| window.send(line)) {
            state.windows.push(window);
        }
        drop(state);
        self.hub.changed();
    }

    /// A window is gone; the work is not. Dialogs its own command opened have nobody left to answer them.
    pub fn leave(&self, id: u64) {
        let mut core = held(&self.core);
        let (cancelled, untouched) = {
            let mut state = held(&self.state);
            state.windows.retain(|window| window.id != id);
            let running = state.running;
            let mut cancelled = Vec::new();
            let mut handed = Vec::new();
            state.dialogs.retain_mut(|dialog| {
                if dialog.owner != Some(id) {
                    return true;
                }
                if running {
                    // Beside a turn the question may be the turn's own: the other windows get it.
                    dialog.owner = None;
                    handed.push(dialog.line.clone());
                    return true;
                }
                cancelled.push(dialog.id.clone());
                false
            });
            for line in handed {
                state.broadcast(&line);
            }
            let alone = !state.watched_by_a_person();
            if alone {
                state.idle_since = Some(Instant::now());
            }
            (cancelled, alone && !state.used && !state.running)
        };
        if let Some(input) = core.as_mut() {
            for request in cancelled {
                let answer = event_line([("request_id", request.into()), ("value", Value::Null), ("approved", false.into())]);
                let _ = writeln!(input, "{answer}").and_then(|()| input.flush());
            }
        }
        drop(core);
        if untouched {
            self.close_core();
        }
        self.hub.changed();
    }

    /// Whether nobody looks at the session and it has had nothing to do for that long.
    pub fn idle_for(&self, limit: Duration) -> bool {
        let state = held(&self.state);
        !state.watched_by_a_person() && !state.busy() && state.idle_since.is_some_and(|since| since.elapsed() >= limit)
    }

    // --- From a window to the core -------------------------------------------------

    /// One line of a window (`from`), or of a list of agents, which is no window of this session (`from` 0).
    pub fn take(&self, from: u64, line: &str) {
        let line = line.trim();
        if line.is_empty() {
            return;
        }
        let mut core = held(&self.core);
        let fate = {
            let mut state = held(&self.state);
            match json::parse(line) {
                Some(Value::Object(message)) => self.take_message(&mut state, from, &message),
                _ => self.take_goal(&mut state, from, line),
            }
        };
        if let (Fate::ToCore, Some(input)) = (fate, core.as_mut())
            && writeln!(input, "{line}").and_then(|()| input.flush()).is_err()
        {
            // The core is gone; its reader sees the end of its output and says so.
            *core = None;
        }
        drop(core);
        self.hub.changed();
    }

    fn take_goal(&self, state: &mut State, from: u64, text: &str) -> Fate {
        if state.running {
            state.waiting.push_back((from, text.to_string()));
        } else {
            state.begin_turn(&self.workspace, from, text);
        }
        Fate::ToCore
    }

    fn take_message(&self, state: &mut State, from: u64, message: &Object) -> Fate {
        if message.get("request_id").is_some() {
            return self.take_answer(state, from, text_of(message, "request_id"));
        }
        match text_of(message, "type") {
            "goal" if !text_of(message, "text").trim().is_empty() => self.take_goal(state, from, text_of(message, "text")),
            "command" => self.take_command(state, from, message),
            kind @ ("paths" | "compaction_context") => {
                state.askers.push_back((kind.to_string(), from));
                Fate::ToCore
            }
            "interrupt" => {
                state.unsend_by = message.get("unsend").is_some_and(Value::is_true).then_some(from);
                Fate::ToCore
            }
            _ => Fate::ToCore,
        }
    }

    fn take_answer(&self, state: &mut State, from: u64, request: &str) -> Fate {
        let Some(at) = state.dialogs.iter().position(|dialog| dialog.id == request) else {
            // Another window was faster; its answer stands.
            return Fate::Dropped;
        };
        let owner = state.dialogs.remove(at).owner;
        if owner.is_none() {
            let closed = event_line([("type", "input_closed".into()), ("request_id", request.into()), ("reason", "answered".into())]);
            state.send_except(from, &closed);
        }
        Fate::ToCore
    }

    /// A command that would move this core to another session is answered here: a session has one core, and the
    /// window goes to it instead.
    fn take_command(&self, state: &mut State, from: u64, message: &Object) -> Fate {
        let name = text_of(message, "name").trim().trim_start_matches('/').to_ascii_lowercase();
        let args: Vec<&str> = message.get("args").and_then(Value::as_array).unwrap_or_default().iter().filter_map(Value::as_str).collect();
        let open = |session: Option<&str>| ("open", Value::Object(object([("session", session.map_or(Value::Null, Value::from))])));
        let effect = match (name.as_str(), args.as_slice()) {
            ("new", _) | ("session", ["new", ..]) => Some(open(None)),
            ("session", ["switch", name]) => Some(open(Some(&name.trim().to_lowercase()))),
            ("session", []) => Some(("agents", true.into())),
            // Another session's interrupted run is continued in its own window.
            ("resume", []) if !self.has_checkpoint(state) => Some(("agents", true.into())),
            _ => None,
        };
        let Some(effect) = effect else {
            state.commands.push_back((from, TURN_COMMANDS.contains(&name.as_str())));
            return Fate::ToCore;
        };
        let answer = event_line([
            ("type", "command_result".into()),
            ("name", name.as_str().into()),
            ("ok", true.into()),
            ("message", "".into()),
            ("effects", Value::Object(object([effect]))),
        ]);
        state.send_to(from, &answer);
        Fate::Dropped
    }

    fn has_checkpoint(&self, state: &State) -> bool {
        sessions::peek_checkpoint(&self.workspace, &state.session).is_ok_and(|checkpoint| checkpoint != Value::Null)
    }

    // --- From the core to the windows ----------------------------------------------

    pub fn on_core_line(self: &Arc<Self>, line: &str) {
        let Some(line) = tool_view::present_line(line) else { return };
        let Some(Value::Object(event)) = json::parse(&line) else {
            held(&self.state).broadcast(&line);
            return;
        };
        let kind = text_of(&event, "type").to_string();
        let moved = {
            let mut state = held(&self.state);
            self.on_event(&mut state, &kind, &event, &line)
        };
        if let Some((before, now)) = moved {
            self.hub.renamed(self, &before, &now);
        }
        // Streamed words change nothing a list of agents shows.
        if !matches!(kind.as_str(), "stream_chunk" | "reasoning_chunk" | "action_output" | "status" | "call_stream") {
            self.hub.changed();
        }
    }

    /// Returns the session's name before and now when the core moved to another.
    fn on_event(&self, state: &mut State, kind: &str, event: &Object, line: &str) -> Option<(String, String)> {
        match kind {
            "hello" => {
                state.hello = Some(event.clone());
                let moved = self.now_in(state, text_of(event, "session"));
                let hello = state.hello_line().unwrap_or_default();
                state.broadcast(&hello);
                return moved;
            }
            "manifest" => state.manifest = Some(line.to_string()),
            "session" => {
                let moved = self.now_in(state, text_of(event, "session"));
                state.title = text_of(event, "title").to_string();
                if let Some(hello) = state.hello.as_mut() {
                    hello.set("has_checkpoint", event.get("has_checkpoint").cloned().unwrap_or_else(|| false.into()));
                }
                state.broadcast(line);
                return moved;
            }
            "session_title" if text_of(event, "session") == state.session => state.title = text_of(event, "title").to_string(),
            "input_request" => return self.on_dialog(state, event, line),
            "input_closed" => state.dialogs.retain(|dialog| dialog.id != text_of(event, "request_id")),
            "command_result" => return self.on_command_result(state, event, line),
            "paths" | "compaction_context" => {
                if let Some(at) = state.askers.iter().position(|(asked, _)| asked == kind)
                    && let Some((_, id)) = state.askers.remove(at)
                {
                    state.send_to(id, line);
                }
                return None;
            }
            "unsent" => return self.on_unsent(state, event, line),
            "wake" => state.begin_turn(&self.workspace, 0, ""),
            // A turn that no goal opened: `/resume`, `/council`, `/best-of`.
            "task_state" if text_of(event, "state") == "running" && !state.running => {
                state.begin_turn(&self.workspace, 0, "");
                let from = state.commands.front().map_or(0, |(id, _)| *id);
                state.send_except(from, &event_line([("type", "user".into()), ("text", "".into()), ("live", true.into())]));
            }
            _ => {}
        }
        note_activity(state, kind, event);
        state.keep(kind, line);
        state.broadcast(line);
        if kind == "turn_end" {
            state.end_turn(&self.workspace);
            if state.unseen {
                self.hub.remember_unseen(&self.workspace, &state.session, true);
            }
        }
        None
    }

    fn now_in(&self, state: &mut State, session: &str) -> Option<(String, String)> {
        if session.is_empty() || session == state.session {
            return None;
        }
        let before = std::mem::replace(&mut state.session, session.to_string());
        Some((before, session.to_string()))
    }

    fn on_dialog(&self, state: &mut State, event: &Object, line: &str) -> Option<(String, String)> {
        // The model's own questions and the approvals of a turn are everybody's; a command's dialogs are its window's.
        let asking = state.commands.front().filter(|(_, turn)| !turn).map(|(id, _)| *id);
        let owner = asking.filter(|id| state.windows.iter().any(|window| window.id == *id));
        state.dialogs.push(Dialog {
            id: text_of(event, "request_id").to_string(),
            line: line.to_string(),
            title: text_of(event, "title").to_string(),
            owner,
        });
        match owner {
            Some(id) => state.send_to(id, line),
            None => state.broadcast(line),
        }
        None
    }

    fn on_command_result(&self, state: &mut State, event: &Object, line: &str) -> Option<(String, String)> {
        let from = state.commands.pop_front().map(|(id, _)| id);
        match from {
            Some(id) => state.send_to(id, line),
            None => state.broadcast(line),
        }
        let effects = event.get("effects").and_then(Value::as_object)?;
        if effects.get("restart").is_some() {
            state.restarted_by = Some(from.unwrap_or(0));
            return None;
        }
        let mut changed = false;
        if let Some(hello) = state.hello.as_mut() {
            for key in HELLO_EFFECTS {
                if let Some(value) = effects.get(key).filter(|value| hello.get(key) != Some(*value)) {
                    hello.set(key, value.clone());
                    changed = true;
                }
            }
            // A copy of the project is something to come back to, even before a word was said.
            state.used |= hello.get("worktree").is_some_and(Value::is_truthy);
            if let Some(mode) = effects.get("mode").filter(|mode| hello.get("edit_mode") != Some(*mode)) {
                hello.set("edit_mode", mode.clone());
                changed = true;
            }
        }
        if let Some(title) = effects.get("title").and_then(Value::as_str).filter(|title| *title != state.title) {
            state.title = title.to_string();
            changed = true;
        }
        if changed && let Some(hello) = state.hello_line() {
            state.broadcast(&hello);
        }
        None
    }

    /// The words of a message taken back return to the input they were typed in, not to every window's.
    fn on_unsent(&self, state: &mut State, event: &Object, line: &str) -> Option<(String, String)> {
        let from = state.unsend_by.take().unwrap_or(0);
        state.send_to(from, line);
        let mut elsewhere = event.clone();
        elsewhere.set("text", "".into());
        state.send_except(from, &Value::Object(elsewhere).to_compact());
        state.turn.clear();
        None
    }

    /// Whether a command asked for a new core in this session; true once, for the reader that closes this one.
    pub fn restart_asked(&self) -> bool {
        held(&self.state).restarted_by.is_some()
    }

    pub fn on_core_error_text(&self, text: &str) {
        held(&self.state).broadcast(&format!("{CONTROL}err {text}"));
    }

    /// The core ended: every window is told, and one that did not ask for a restart opens the session again.
    pub fn finish(&self, code: u8) {
        self.ending.store(true, Ordering::Release);
        *held(&self.core) = None;
        let mut state = held(&self.state);
        let restarted_by = state.restarted_by;
        for window in std::mem::take(&mut state.windows) {
            let again = restarted_by.is_some_and(|id| id != window.id);
            window.send(&if again { format!("{CONTROL}again") } else { format!("{CONTROL}exit {code}") });
        }
        if !state.used {
            // Nothing was said in it: a new session that was only looked at leaves no trace.
            let _ = sessions::discard_if_empty(&self.workspace, &state.session, "");
        }
    }

    /// The session as a list of agents shows it.
    pub fn row(&self) -> Object {
        let state = held(&self.state);
        let question = state.dialogs.iter().find(|dialog| dialog.owner.is_none());
        let status = if question.is_some() {
            "needs_you"
        } else if state.running || !state.jobs.is_empty() || !state.helpers.is_empty() {
            "working"
        } else {
            "ready"
        };
        let hello = |key: &str| state.hello.as_ref().and_then(|hello| hello.get(key)).cloned().unwrap_or_default();
        let model = hello("models").as_object().and_then(|models| models.get("smart")).cloned().unwrap_or_default();
        let named = model.as_str().and_then(|id| hello("model_names").as_object()?.get(id).cloned());
        let windows = state.windows.iter().filter(|window| window.preview.is_none()).count();
        object([
            ("workspace", self.workspace.to_string_lossy().as_ref().into()),
            ("session", state.session.as_str().into()),
            ("title", if state.title.is_empty() { &state.first_words } else { &state.title }.as_str().into()),
            ("state", status.into()),
            ("doing", state.doing.clone()),
            ("question", question.map_or(Value::Null, |dialog| dialog.title.as_str().into())),
            ("model", named.unwrap_or(model)),
            ("effort", hello("effort")),
            ("updated_at", Value::float(state.updated)),
            ("unseen", state.unseen.into()),
            ("windows", windows.into()),
            ("used", state.used.into()),
            ("worktree", hello("worktree").is_truthy().into()),
        ])
    }
}

/// What the agent does now, for a list of agents: the call as a person reads it, a skill taken up, or thinking.
fn note_activity(state: &mut State, kind: &str, event: &Object) {
    let id = |key: &str| text_of(event, key).to_string();
    match kind {
        "reasoning_start" => state.doing = Value::Object(object([("kind", "thinking".into())])),
        "stream_start" => state.doing = Value::Object(object([("kind", "answer".into())])),
        "step" => {
            let Some(tool) = event.get("tool").and_then(Value::as_object) else { return };
            // Everything but the data of a card: a write's whole text has no place in a list.
            let shown = tool.iter().filter(|(key, _)| key != "input").cloned().collect();
            state.doing = Value::Object(Object::from_pairs(shown));
        }
        "skill" if text_of(event, "state") == "attached" => {
            state.doing = Value::Object(object([("kind", "skill".into()), ("target", text_of(event, "name").into())]));
        }
        "job_started" => {
            state.jobs.insert(id("job_id"));
        }
        "job_finished" => {
            state.jobs.remove(&id("job_id"));
            state.idle_since = Some(Instant::now());
        }
        "helper" => {
            if matches!(text_of(event, "state"), "starting" | "running") {
                state.helpers.insert(id("agent_id"));
            } else {
                state.helpers.remove(&id("agent_id"));
                state.idle_since = Some(Instant::now());
            }
        }
        _ => {}
    }
}
