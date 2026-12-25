// What the screen shows, built from the core's events (docs/UI_API.md §7):
// the conversation as a list of items, the side panel's figures (money, the
// context, sources, files), the open dialogs, and who is talking to the core.
// Nothing here draws; `apply` is the only way an event changes it, so a live
// session and a replayed journal end up the same.

use std::collections::VecDeque;
use std::path::PathBuf;
use std::time::{Duration, Instant};

use serde_json::{Value, json};

use crate::code::CodeBlock;
pub use crate::compaction::Compaction;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Run {
    Running,
    Done,
    Failed,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Tone {
    Plain,
    Muted,
    Error,
}

#[derive(Debug)]
pub struct Tool {
    pub call: String,
    /// The card's kind from the core's `tool` object (docs/TOOL_VIEW.md): `terminal`, `write`, ...
    pub kind: String,
    pub label: String,
    pub input: String,
    pub run: Run,
    pub summary: String,
    /// The command's output, live while it runs, or a failure's text.
    pub output: String,
    pub lines: Option<(u32, u32)>,
    pub patch: Option<String>,
    pub open: bool,
    /// A command the person typed after "!" (the core names its call `shell-…`): it shows as their own line's output.
    pub typed: bool,
    /// A write or edit still being typed (`call_stream`), drawn under the call row until it folds.
    pub stream: Option<CodeBlock>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum HelperState {
    Running,
    Paused,
    Done,
    Failed,
    Stopped,
    /// A replayed journal that never says how the helper ended.
    Unknown,
}

impl HelperState {
    /// Still has its task: working, or waiting to go on.
    pub fn active(self) -> bool {
        matches!(self, HelperState::Running | HelperState::Paused)
    }
}

/// A helper agent, drawn as OpenCode draws a subagent's Task.
#[derive(Debug)]
pub struct Agent {
    pub id: String,
    pub role: String,
    pub task: String,
    /// The helper's own session, whose journal holds everything it did.
    pub session: String,
    pub state: HelperState,
    /// Calls seen live, and what the latest one does.
    pub calls: usize,
    pub current: String,
    pub summary: String,
    /// The thought it is writing now (`helper_reasoning`); empty between thoughts.
    pub thought: String,
    pub started: Option<Instant>,
    pub took: Option<Duration>,
}

#[derive(Debug)]
pub enum Item {
    User(String),
    /// The agent's words (Markdown); `stream` names a reply still being written.
    Said { text: String, stream: Option<String>, tone: Tone },
    Thought { stages: crate::typing::Stages, text: String, seconds: Option<f32>, open: bool },
    /// A line a fast model says about the work in the agent's voice (`aside`): not the agent's own words.
    Aside { id: String, text: String },
    Tool(Tool),
    Agent(Agent),
    /// OpenCode's notice that a background subagent is over, where the conversation stood then.
    Ended { session: String, role: String, task: String, state: HelperState },
    Note { text: String, tone: Tone },
    /// A compaction of the context, one block for its whole life (`compaction` events of one id).
    Compaction(Compaction),
    /// A line Kvist put on the person's page, or took off it (`remembered`); `message` is the core's whole text.
    Remembered { id: String, message: String, undo: Undo },
}

/// The word that takes a remembered line back.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Undo {
    Offered,
    /// Pressed; the core has not answered yet.
    Asked,
    /// Nothing to take back: no word is drawn.
    Closed,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Spend {
    pub input: u64,
    pub output: u64,
    pub cache_read: u64,
    pub cache_write: u64,
    pub cost: f64,
    /// Some call had a price.
    pub priced: bool,
    /// Some call was estimated, or had no price while others had one.
    pub approx: bool,
    pub calls: u32,
    /// The subscription calls were spent from ("chatgpt"): they have no bill.
    pub plan: Option<String>,
    /// What the plan's calls would have cost at the vendor's API list price.
    pub api_cost: f64,
    pub api_priced: bool,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SourceKind {
    Search,
    Page,
    Browser,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Source {
    pub kind: SourceKind,
    pub text: String,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct FileStat {
    pub path: String,
    pub created: bool,
    pub added: u32,
    pub removed: u32,
    /// Every patch of the session for this file, oldest first.
    pub patches: Vec<String>,
}

#[derive(Clone, Debug)]
pub struct Choice {
    pub value: String,
    pub label: String,
    pub detail: String,
    /// The letter that takes this choice at once.
    pub key: Option<char>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum AskKind {
    Choice,
    Text,
    Secret,
    Confirm,
}

/// An `input_request` waiting for the person.
#[derive(Clone, Debug)]
pub struct Ask {
    pub id: String,
    pub kind: AskKind,
    pub title: String,
    pub body: String,
    pub choices: Vec<Choice>,
    pub current: String,
    pub help: String,
    /// A command approval that may be remembered ("Always").
    pub remember: bool,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TaskState {
    Waiting,
    Active,
    Done,
}

/// The task list the model keeps for the person (the `tasks` tool): each call sends it whole.
#[derive(Default)]
pub struct Tasks {
    pub items: Vec<(String, TaskState)>,
    /// The active task said as an action, when the model gave it.
    doing: String,
    /// The list was sent for the request being worked on, so its active task really is under way.
    pub live: bool,
    pub folded: bool,
}

impl Tasks {
    fn set(&mut self, tool: &Value) {
        let Some(items) = tool.pointer("/input/items").and_then(Value::as_array) else { return };
        self.items = items
            .iter()
            .map(|item| {
                let state = match text_of(item, "status").as_str() {
                    "done" => TaskState::Done,
                    "in_progress" => TaskState::Active,
                    _ => TaskState::Waiting,
                };
                (text_of(item, "title"), state)
            })
            .collect();
        let current = items.iter().find(|item| text_of(item, "status") == "in_progress");
        self.doing = current.map(|item| text_of(item, "doing")).unwrap_or_default();
        self.live = true;
    }

    /// What is being done right now, for the status line in place of "Working".
    pub fn now_doing(&self) -> Option<&str> {
        let (title, _) = &self.items[self.active().filter(|_| self.live)?];
        Some(if self.doing.is_empty() { title } else { &self.doing })
    }

    pub fn done(&self) -> usize {
        self.items.iter().filter(|(_, state)| *state == TaskState::Done).count()
    }

    pub fn active(&self) -> Option<usize> {
        self.items.iter().position(|(_, state)| *state == TaskState::Active)
    }

    /// A new request: a finished list goes, and an unfinished one stays for one request more, in case
    /// that request continues it.
    pub fn next_request(&mut self) {
        if !self.live || self.done() == self.items.len() {
            self.items.clear();
        }
        self.live = false;
    }
}

#[derive(Default)]
pub struct Session {
    pub items: Vec<Item>,
    pub spend: Spend,
    pub context: (u64, u64),
    /// Other Kvist sessions in this workspace, and how many of them changed the same files.
    pub neighbors: (u64, u64),
    pub tasks: Tasks,
    pub sources: Vec<Source>,
    pub files: Vec<FileStat>,
    pub asks: VecDeque<Ask>,
    pub busy: bool,
    pub busy_since: Option<Instant>,
    /// The agent's words (an answer or an aside) are arriving right now; the "working" spinner
    /// is only for the silent work between them.
    pub talking: bool,
    pub name: String,
    /// The session works in its own copy of the project.
    pub in_worktree: bool,
    pub title: String,
    pub provider: String,
    /// The model's readable name, or its id from a core that sends no name.
    pub model: String,
    pub role: String,
    pub effort: String,
    pub location: String,
    /// The folder Space was started in, for an edit's surrounding context lines.
    pub workspace: Option<PathBuf>,
    pub commands: Vec<String>,
    /// The commands the core takes while a turn runs too (`live` in its manifest); none from an older core.
    pub live_commands: Vec<String>,
    /// The core takes `interrupt` (Esc keeps the task) and `steer` (words for the running turn).
    pub interrupts: bool,
    pub steers: bool,
    pub closed: Option<String>,
    pub ready: bool,
    /// The core's manifest says it serves `compaction_context`: the text the context holds can be opened.
    pub reads_context: bool,
    /// The early `hello` of a foreign `.kvist` had no session: the first `session` event only names it, and what the
    /// person typed while the question was open stays on the screen.
    state_pending: bool,
    /// The fast model the last `hello` named: a repeated one that changes nothing keeps what answered since.
    announced_model: String,
    /// Bumped on every change, so the drawing knows when to lay out again.
    pub revision: u64,
}

/// What an event asks of the program beyond the screen.
#[derive(Debug, PartialEq)]
pub enum Effect {
    /// The active session changed: its journal should be shown.
    Switched(String),
    /// A notice of the core: shown at the top right, never in the conversation. `true`: it reports a failure.
    Toast(String, bool),
    /// A command's report, too long for a notice: its title and text, for the viewer.
    View(String, String),
    /// Behind the hub a session has one core: this window goes to another one (`None`: a new one).
    Open(Option<String>),
    /// Behind the hub: the list of sessions is wanted.
    List,
}

/// What a notice can show: four lines of forty cells.
const TOAST_CHARS: usize = 160;

pub(crate) fn text_of(value: &Value, key: &str) -> String {
    value.get(key).and_then(Value::as_str).unwrap_or("").to_string()
}

pub(crate) fn count(value: &Value, key: &str) -> Option<u64> {
    value.get(key).and_then(Value::as_u64)
}

/// A call's id, or its step number for a core that sends none.
fn call_id(event: &Value) -> String {
    match event.get("call_id").and_then(Value::as_str).filter(|id| !id.is_empty()) {
        Some(id) => id.to_string(),
        None => format!("step-{}", event.get("step").and_then(Value::as_i64).unwrap_or(0)),
    }
}

/// One of the `{"en", "ru"}` words of a `tool` object, in the interface's language.
fn worded(value: Option<&Value>, russian: bool) -> String {
    let Some(value) = value else { return String::new() };
    let (first, second) = if russian { ("ru", "en") } else { ("en", "ru") };
    [first, second]
        .iter()
        .filter_map(|key| value.get(*key).and_then(Value::as_str))
        .find(|text| !text.trim().is_empty())
        .unwrap_or("")
        .to_string()
}

fn kind_of(tool: &Value) -> String {
    text_of(tool, "kind")
}

/// What a call shows: a command's own purpose, else its command, else the name and target
/// (`skill · name target` for a skill's tool). Never built from anything but the `tool` object.
pub(crate) fn view_label(tool: &Value, russian: bool) -> String {
    let target = text_of(tool, "target");
    let purpose = text_of(tool, "purpose");
    if kind_of(tool) == "terminal" {
        if !purpose.trim().is_empty() {
            return purpose;
        }
        if tool.pointer("/input/command").and_then(Value::as_str).is_some_and(|c| !c.trim().is_empty()) {
            return target;
        }
    }
    let name = worded(tool.get("name"), russian);
    let skill = worded(tool.get("skill"), russian);
    let head = if skill.is_empty() { name } else { format!("{skill} · {name}") };
    [head, target].into_iter().filter(|part| !part.is_empty()).collect::<Vec<_>>().join(" ")
}

/// A command as it was sent: the one thing a card opens to show.
fn input_text(tool: &Value) -> String {
    tool.pointer("/input/command").and_then(Value::as_str).unwrap_or("").to_string()
}

pub fn titlecase(word: &str) -> String {
    let mut chars = word.chars();
    chars.next().map(|first| first.to_uppercase().chain(chars).collect()).unwrap_or_default()
}

impl Session {
    pub fn new() -> Session {
        Session::default()
    }

    /// Forgets the conversation and its figures, keeping who the core is.
    pub fn clear(&mut self) {
        self.items.clear();
        self.spend = Spend::default();
        self.context = (0, 0);
        self.tasks.items.clear();
        self.sources.clear();
        self.files.clear();
        self.closed = None;
        self.title.clear();
        self.revision += 1;
    }

    pub fn apply(&mut self, event: &Value, now: Instant, russian: bool) -> Vec<Effect> {
        self.revision += 1;
        let text = |key: &str| text_of(event, key);
        self.note_talking(event);
        match event.get("type").and_then(Value::as_str).unwrap_or("") {
            "hello" => self.hello(event),
            "manifest" => self.reads_context = event.get("compaction_context").and_then(Value::as_bool) == Some(true),
            "compaction" => self.compaction(event, now),
            "user" if !text("text").is_empty() => {
                self.items.push(Item::User(text("text")));
                self.tasks.next_request();
                self.start_turn(now);
            }
            // A turn begun elsewhere that has no words of its own, or one already running when this window came.
            "user" if event.get("live").and_then(Value::as_bool) == Some(true) => self.start_turn(now),
            // What the person wrote during the turn stands where the model got it.
            "steer" if text("state") == "taken" && !text("text").is_empty() => self.items.push(Item::User(text("text"))),
            "unsent" => {
                if let Some(at) = self.items.iter().rposition(|item| matches!(item, Item::User(_))) {
                    self.items.truncate(at);
                }
            }
            "wake" => self.start_turn(now),
            "stream_start" => {}
            "reasoning_start" => {
                let mut stages = crate::typing::Stages::default();
                stages.stream = text("stream_id");
                self.items.push(Item::Thought { stages, text: String::new(), seconds: None, open: false });
            }
            "reasoning_status" => {
                if let Some(Item::Thought { stages, text: history, .. }) = self.last_thought()
                    && stages.stream == text("stream_id")
                {
                    let line = text("text");
                    match text("phase").as_str() {
                        "active" => stages.active(line, now),
                        "completed" => {
                            history.push_str(&format!("**{line}**\n"));
                            stages.complete(line, now);
                        }
                        _ => {}
                    }
                }
            }
            "reasoning_chunk" => self.thinking(&text("text"), event.get("append").and_then(Value::as_bool).unwrap_or(false)),
            "reasoning_commit" => {
                let seconds = event.get("duration_seconds").and_then(Value::as_f64).unwrap_or(0.0) as f32;
                if let Some(Item::Thought { seconds: slot, .. }) = self.last_thought() {
                    *slot = Some(seconds);
                }
            }
            "stream_chunk" => self.stream(&text("stream_id"), &text("text"), event.get("append").and_then(Value::as_bool).unwrap_or(false)),
            "stream_commit" => self.commit(&text("stream_id"), &text("text")),
            "message" => {
                let tone = if text("source") == "notice" { Tone::Muted } else { Tone::Plain };
                self.say(text("markdown"), tone);
            }
            "plan" => self.say(text("markdown"), Tone::Plain),
            "aside" => self.aside(&text("aside_id"), &text("text"), event.get("done").and_then(Value::as_bool) == Some(true)),
            "final" => self.final_answer(event),
            "step" => self.step(event, russian),
            "call_begin" if event.get("tool").is_some_and(|tool| !matches!(kind_of(tool).as_str(), "helper" | "tasks")) => self.call_begin(event, russian),
            "call_stream" => self.call_stream(event, now, russian),
            "action_output" => {
                if let Some(tool) = self.tool_mut(&call_id(event)) {
                    tool.output = text("output");
                }
            }
            "action_result" => self.result(event, now),
            "helper" => self.helper(event, now),
            "helper_activity" => self.helper_activity(event, russian),
            "helper_reasoning" => self.helper_reasoning(event),
            "usage" => self.usage(event),
            "context" => {
                self.context = (count(event, "context_tokens").unwrap_or(0), count(event, "context_limit").unwrap_or(self.context.1));
            }
            "remembered" => self.remembered(event),
            "error" => {
                self.offer_undo_again();
                self.items.push(Item::Note { text: text("message"), tone: Tone::Error });
            }
            "neighbors" => self.neighbors = (count(event, "count").unwrap_or(0), count(event, "overlap").unwrap_or(0)),
            "neighbor_note" => {
                let late = event.get("late").and_then(Value::as_bool) == Some(true);
                let note = crate::strings::neighbor_note(&text("title"), &text("text"), late);
                self.items.push(Item::Note { text: note, tone: Tone::Plain });
            }
            "job_notice" => return vec![Effect::Toast(text("text"), false)],
            "turn_end" => self.end_turn(now),
            "session" => return self.session(event),
            "session_title" if text("session") == self.name || self.name.is_empty() => self.title = text("title"),
            "session_ended" => self.closed = Some(text("closed_notice")),
            "command_result" => return self.command_result(event, russian),
            "notice" => return vec![Effect::Toast(text("text"), text("level") == "error")],
            "input_request" => self.asks.push_back(ask_of(event)),
            "input_closed" => {
                let id = text("request_id");
                self.asks.retain(|ask| ask.id != id);
            }
            "route" if !text("role").is_empty() => self.role = text("role"),
            _ => self.revision -= 1,
        }
        Vec::new()
    }

    /// Words streaming in start the talking; anything the agent does instead (thinks, calls a tool,
    /// finishes) ends it.
    fn note_talking(&mut self, event: &Value) {
        let done = event.get("done").and_then(Value::as_bool) == Some(true);
        match event.get("type").and_then(Value::as_str).unwrap_or("") {
            "stream_chunk" if !text_of(event, "text").is_empty() => self.talking = true,
            "aside" => self.talking = !done,
            "stream_commit" | "reasoning_start" | "step" | "call_begin" | "call_stream" | "action_result" | "helper" | "final" | "turn_end"
            | "input_request" => self.talking = false,
            _ => {}
        }
    }

    /// Taking a line back rewrites the very line that told of it, wherever it stands.
    fn remembered(&mut self, event: &Value) {
        let (id, message, state) = (text_of(event, "line_id"), text_of(event, "message"), text_of(event, "state"));
        if message.is_empty() {
            return;
        }
        if state == "undone" {
            let shown = self.items.iter_mut().rev().find_map(|item| match item {
                Item::Remembered { id: own, message, undo } if *own == id => Some((message, undo)),
                _ => None,
            });
            if let Some((text, undo)) = shown {
                *text = message;
                *undo = Undo::Closed;
                return;
            }
        }
        // The line this one stands for is gone from the page: its word would take back nothing.
        let replaced = text_of(event, "replaces");
        for item in &mut self.items {
            if let Item::Remembered { id: own, undo, .. } = item
                && !replaced.is_empty()
                && *own == replaced
            {
                *undo = Undo::Closed;
            }
        }
        let offered = !id.is_empty() && matches!(state.as_str(), "kept" | "changed");
        let undo = if offered { Undo::Offered } else { Undo::Closed };
        self.items.push(Item::Remembered { id, message, undo });
    }

    /// The request that takes back the line at `index`, once: nothing while the core has not answered.
    pub fn ask_undo(&mut self, index: usize) -> Option<Value> {
        let Some(Item::Remembered { id, undo, .. }) = self.items.get_mut(index) else { return None };
        if *undo != Undo::Offered {
            return None;
        }
        *undo = Undo::Asked;
        let request = json!({"type": "undo_remembered", "line_id": id});
        self.revision += 1;
        Some(request)
    }

    /// An error may be the core's answer to an undo, and it names no line: every unanswered word can be pressed again.
    fn offer_undo_again(&mut self) {
        for item in &mut self.items {
            if let Item::Remembered { undo, .. } = item
                && *undo == Undo::Asked
            {
                *undo = Undo::Offered;
            }
        }
    }

    fn hello(&mut self, event: &Value) {
        self.ready = true;
        self.provider = text_of(event, "provider");
        // A session starts on the fast model; each `usage` then names the model that really answered.
        if let Some(fast) = fast_model_name(event)
            && fast != self.announced_model
        {
            self.announced_model = fast.clone();
            self.model = fast;
        }
        // Behind the hub a window that joins, or one whose session was renamed elsewhere, is told here.
        if !text_of(event, "title").is_empty() {
            self.title = text_of(event, "title");
        }
        self.role = text_of(event, "role");
        self.effort = text_of(event, "effort");
        self.name = text_of(event, "session");
        self.in_worktree = event.get("worktree").is_some_and(Value::is_object);
        self.state_pending = event.get("state_pending").and_then(Value::as_bool) == Some(true);
        self.location = text_of(event, "location");
        self.commands = event
            .get("commands")
            .and_then(Value::as_array)
            .map(|all| all.iter().filter_map(|c| c.as_str().map(str::to_string)).collect())
            .unwrap_or_default();
    }

    pub(crate) fn start_turn(&mut self, now: Instant) {
        self.files.clear(); // file_delta is relative to the start of this request.
        self.busy = true;
        self.busy_since = Some(now);
    }

    fn end_turn(&mut self, now: Instant) {
        self.busy = false;
        self.busy_since = None;
        self.neighbors = (0, 0);
        // A stopped turn leaves calls that will never get a result.
        for item in &mut self.items {
            if let Item::Tool(tool) = item
                && tool.run == Run::Running
            {
                tool.run = Run::Failed;
            }
        }
        self.finish_streams(now);
        for item in &mut self.items {
            if let Item::Said { stream, .. } = item {
                *stream = None;
            }
        }
    }

    /// A call that never got its result (a stopped turn, a core that went away):
    /// its streaming block starts its countdown to folding now.
    pub fn finish_streams(&mut self, now: Instant) {
        for item in &mut self.items {
            if let Item::Tool(tool) = item
                && let Some(block) = &mut tool.stream
            {
                block.finish(now);
            }
        }
    }

    /// Drops blocks that have finished folding, and says whether anything moved.
    pub fn tick(&mut self, now: Instant) {
        let mut dropped = false;
        for item in &mut self.items {
            if let Item::Tool(tool) = item
                && tool.stream.as_ref().is_some_and(|block| block.gone(now))
            {
                tool.stream = None;
                dropped = true;
            }
        }
        if dropped {
            self.revision += 1;
        }
    }

    /// A signature of what the streaming blocks look like right now, so the
    /// conversation is laid out again while one grows or folds.
    pub fn stream_frame(&self, now: Instant) -> u64 {
        let mut sig = 0u64;
        for item in &self.items {
            if let Item::Tool(tool) = item
                && let Some(block) = &tool.stream
            {
                let open = (block.open(now) * 1000.0).round() as u64;
                sig = sig.wrapping_mul(31).wrapping_add(open.wrapping_add((block.up as u64) << 20));
            }
        }
        sig
    }

    /// A block is opening or folding: draw at a faster beat so the motion is smooth.
    pub fn streaming_moves(&self, now: Instant) -> bool {
        self.items.iter().any(|item| matches!(item, Item::Tool(Tool { stream: Some(block), .. }) if block.moving(now)))
    }

    fn call_begin(&mut self, event: &Value, russian: bool) {
        let call = text_of(event, "call_id");
        let Some(tool) = event.get("tool") else { return };
        let label = view_label(tool, russian);
        match self.tool_mut(&call) {
            // A streaming write already made the row; the core's own words replace the stand-in.
            Some(entry) if !label.is_empty() => entry.label = label,
            Some(_) => {}
            None => self.items.push(Item::Tool(new_tool(call, kind_of(tool), label, input_text(tool)))),
        }
    }

    /// Text of a native call still being written: the row appears with the first
    /// words, named the way the core will name it, and grows under it.
    fn call_stream(&mut self, event: &Value, now: Instant, russian: bool) {
        let call = text_of(event, "call_id");
        if call.is_empty() {
            return;
        }
        let tool = event.get("tool").cloned().unwrap_or(Value::Null);
        let kind = kind_of(&tool);
        if kind == "tasks" {
            return;
        }
        let path = text_of(event, "path");
        let workspace = self.workspace.clone();
        if self.tool_mut(&call).is_none() {
            let name = worded(tool.get("name"), russian);
            let label = if path.is_empty() { name } else { format!("{name} {path}") };
            self.items.push(Item::Tool(new_tool(call.clone(), kind.clone(), label, String::new())));
        }
        let Some(entry) = self.tool_mut(&call) else { return };
        let block = entry.stream.get_or_insert_with(|| CodeBlock::new(&kind, &path, now));
        let field = text_of(event, "field");
        let line = count(event, "line").unwrap_or(0) as u32;
        let done = event.get("done").and_then(Value::as_bool).unwrap_or(false);
        block.feed(&field, line, &text_of(event, "text"), done);
        if let Some(workspace) = &workspace {
            block.load_context(workspace);
        }
    }

    fn last_thought(&mut self) -> Option<&mut Item> {
        self.items.iter_mut().rev().find(|item| matches!(item, Item::Thought { seconds: None, .. }))
    }

    fn thinking(&mut self, piece: &str, append: bool) {
        if self.last_thought().is_none() {
            self.items.push(Item::Thought { stages: Default::default(), text: String::new(), seconds: None, open: false });
        }
        if let Some(Item::Thought { text, stages, .. }) = self.last_thought() {
            if !append {
                *stages = Default::default();
                text.clear();
            }
            text.push_str(piece);
        }
    }

    fn stream_mut(&mut self, id: &str) -> Option<&mut String> {
        self.items.iter_mut().rev().find_map(|item| match item {
            Item::Said { text, stream: Some(s), .. } if s == id => Some(text),
            _ => None,
        })
    }

    fn stream(&mut self, id: &str, piece: &str, append: bool) {
        if self.stream_mut(id).is_none() {
            self.items.push(Item::Said { text: String::new(), stream: Some(id.to_string()), tone: Tone::Plain });
        }
        if let Some(text) = self.stream_mut(id) {
            if !append {
                text.clear();
            }
            text.push_str(piece);
        }
    }

    /// The whole answer; an empty one takes back what the stream showed.
    fn commit(&mut self, id: &str, whole: &str) {
        let at = self.items.iter().rposition(|item| matches!(item, Item::Said { stream: Some(s), .. } if s == id));
        match (at, whole.trim().is_empty()) {
            (Some(at), true) => {
                self.items.remove(at);
            }
            (Some(at), false) => {
                self.items[at] = Item::Said { text: whole.to_string(), stream: None, tone: Tone::Plain };
            }
            (None, false) => self.say(whole.to_string(), Tone::Plain),
            (None, true) => {}
        }
    }

    fn say(&mut self, text: String, tone: Tone) {
        if !text.trim().is_empty() {
            self.items.push(Item::Said { text, stream: None, tone });
        }
    }

    /// Pieces are added while it streams; the closing event carries the whole line.
    fn aside(&mut self, id: &str, piece: &str, done: bool) {
        let found = self.items.iter_mut().rev().find_map(|item| match item {
            Item::Aside { id: own, text } if own == id => Some(text),
            _ => None,
        });
        match found {
            Some(text) if done => *text = piece.to_string(),
            Some(text) => text.push_str(piece),
            None => self.items.push(Item::Aside { id: id.to_string(), text: piece.to_string() }),
        }
    }

    fn final_answer(&mut self, event: &Value) {
        if event.get("shown").and_then(Value::as_bool) == Some(true) {
            return;
        }
        // A stop is this interface's word, not the agent's: it stands with what was stopped.
        if event.get("paused").and_then(Value::as_bool) == Some(true) {
            self.items.push(Item::Note { text: text_of(event, "message"), tone: Tone::Muted });
            return;
        }
        self.say(text_of(event, "message"), Tone::Plain);
    }

    fn tool_mut(&mut self, call: &str) -> Option<&mut Tool> {
        self.items.iter_mut().rev().find_map(|item| match item {
            Item::Tool(tool) if tool.call == call => Some(tool),
            _ => None,
        })
    }

    fn step(&mut self, event: &Value, russian: bool) {
        self.say(text_of(event, "user_message"), Tone::Plain);
        // A step with no `tool` is the model's words only.
        let Some(tool) = event.get("tool") else { return };
        // A helper appears with its own `helper` event, as a Task.
        if kind_of(tool) == "helper" {
            return;
        }
        // The list lives in the side panel, not in the conversation.
        if kind_of(tool) == "tasks" {
            return self.tasks.set(tool);
        }
        self.note_source(tool, russian);
        let call = call_id(event);
        let input = input_text(tool);
        let label = view_label(tool, russian);
        let kind = kind_of(tool);
        match self.tool_mut(&call) {
            Some(entry) => {
                entry.kind = kind;
                entry.label = label;
                entry.input = input;
            }
            None => self.items.push(Item::Tool(new_tool(call, kind, label, input))),
        }
    }

    fn note_source(&mut self, tool: &Value, russian: bool) {
        let input = |key: &str| tool.pointer(&format!("/input/{key}")).and_then(Value::as_str).unwrap_or("").to_string();
        match kind_of(tool).as_str() {
            "web" if !input("query").is_empty() => self.add_source(SourceKind::Search, input("query")),
            "web" if !input("url").is_empty() => self.add_source(SourceKind::Page, input("url")),
            "skill" if worded(tool.get("skill"), false).eq_ignore_ascii_case("browser") => {
                let target = text_of(tool, "target");
                let what = if target.is_empty() { worded(tool.get("name"), russian) } else { target };
                self.add_source(SourceKind::Browser, what);
            }
            _ => {}
        }
    }

    fn add_source(&mut self, kind: SourceKind, text: String) {
        let source = Source { kind, text };
        if !self.sources.contains(&source) {
            self.sources.push(source);
        }
    }

    fn result(&mut self, event: &Value, now: Instant) {
        let ok = event.get("ok").and_then(Value::as_bool).unwrap_or(false);
        let lines = match (count(event, "lines_added"), count(event, "lines_removed")) {
            (Some(a), Some(r)) if ok => Some((a as u32, r as u32)),
            _ => None,
        };
        let patch = event.get("patch").and_then(Value::as_str).filter(|p| !p.is_empty()).map(str::to_string);
        if let Some(tool) = self.tool_mut(&call_id(event)) {
            tool.run = if ok { Run::Done } else { Run::Failed };
            tool.summary = text_of(event, "summary");
            tool.output = text_of(event, "output");
            tool.lines = lines;
            tool.patch = patch.clone();
            if let Some(block) = &mut tool.stream {
                block.finish(now);
            }
        }
        let path = text_of(event, "path");
        if let (Some((added, removed)), false) = (lines, path.is_empty()) {
            if let Some(delta) = event.get("file_delta")
                && let (Some(a), Some(r), Some(created), Some(changed)) = (
                    count(delta, "added"), count(delta, "removed"),
                    delta["created"].as_bool(), delta["changed"].as_bool(),
                )
            {
                if !changed {
                    self.files.retain(|f| f.path != path);
                    return;
                }
                let file = self.file_entry(path, created);
                file.created = created;
                file.added = a as u32;
                file.removed = r as u32;
                file.patches.extend(patch);
            } else {
                // Older cores only sent per-action counts; at least a newly created file
                // has a known empty baseline. Keep the individual patches for inspection.
                self.file_changed(path, added, removed, patch);
            }
        }
    }

    fn file_changed(&mut self, path: String, added: u32, removed: u32, patch: Option<String>) {
        let created = patch.as_deref().is_some_and(|p| p.starts_with("--- /dev/null") || p.contains("\n--- /dev/null"));
        let file = self.file_entry(path, created);
        if file.created {
            file.added = file.added.saturating_add(added).saturating_sub(removed);
        } else {
            file.added += added;
            file.removed += removed;
        }
        file.patches.extend(patch);
    }

    fn file_entry(&mut self, path: String, created: bool) -> &mut FileStat {
        let at = self.files.iter().position(|f| f.path == path).unwrap_or_else(|| {
            self.files.push(FileStat { path, created, added: 0, removed: 0, patches: Vec::new() });
            self.files.len() - 1
        });
        &mut self.files[at]
    }

    /// The latest helper of this id: ids start over with each core, so an older one of the same name may be above.
    fn agent_mut(&mut self, id: &str) -> Option<&mut Agent> {
        self.items.iter_mut().rev().find_map(|item| match item {
            Item::Agent(agent) if agent.id == id => Some(agent),
            _ => None,
        })
    }

    /// The helpers of the conversation, in the order they started.
    pub fn agents(&self) -> impl Iterator<Item = &Agent> {
        self.items.iter().filter_map(|item| match item {
            Item::Agent(agent) => Some(agent),
            _ => None,
        })
    }

    /// The helper that works in `session`.
    pub fn agent(&self, session: &str) -> Option<&Agent> {
        self.agents().find(|agent| agent.session == session)
    }

    fn helper(&mut self, event: &Value, now: Instant) {
        let id = text_of(event, "agent_id");
        let session = text_of(event, "session");
        let state = match text_of(event, "state").as_str() {
            "done" => HelperState::Done,
            "failed" => HelperState::Failed,
            "stopped" => HelperState::Stopped,
            "paused" => HelperState::Paused,
            _ => HelperState::Running,
        };
        if !self.agent_mut(&id).is_some_and(|agent| session.is_empty() || agent.session == session) {
            let role = "general".to_string(); // `set_role` replaces it once the journal names the role
            self.items.push(Item::Agent(Agent {
                id: id.clone(),
                role,
                task: text_of(event, "task"),
                session,
                state: HelperState::Running,
                calls: 0,
                current: String::new(),
                summary: String::new(),
                thought: String::new(),
                started: Some(now),
                took: None,
            }));
        }
        let Some(agent) = self.agent_mut(&id) else { return };
        if agent.task.is_empty() {
            agent.task = text_of(event, "task");
        }
        let ended = agent.state.active() && !state.active();
        agent.state = state;
        if !ended {
            return;
        }
        agent.took = agent.started.map(|at| now.saturating_duration_since(at));
        agent.summary = text_of(event, "summary");
        let notice = Item::Ended { session: agent.session.clone(), role: agent.role.clone(), task: agent.task.clone(), state };
        self.items.push(notice);
    }

    fn helper_reasoning(&mut self, event: &Value) {
        let Some(agent) = self.agent_mut(&text_of(event, "agent_id")) else { return };
        if event.get("append").and_then(Value::as_bool) != Some(true) || event.get("done").and_then(Value::as_bool) == Some(true) {
            agent.thought.clear();
        }
        agent.thought.push_str(&text_of(event, "text"));
    }

    /// The thought still being written, at the end of a helper's session: its journal holds
    /// only whole ones, so an unfinished thought here is always this one.
    pub fn set_live_thought(&mut self, live: &str) {
        let shown = match self.items.last() {
            Some(Item::Thought { text, seconds: None, .. }) => text.as_str(),
            _ => "",
        };
        if shown == live {
            return;
        }
        self.drop_live_thought();
        if !live.is_empty() {
            self.items.push(Item::Thought { stages: Default::default(), text: live.to_string(), seconds: None, open: false });
        }
        self.revision += 1;
    }

    pub fn drop_live_thought(&mut self) {
        if matches!(self.items.last(), Some(Item::Thought { seconds: None, .. })) {
            self.items.pop();
            self.revision += 1;
        }
    }

    fn helper_activity(&mut self, event: &Value, russian: bool) {
        let Some(tool) = event.get("tool").filter(|_| text_of(event, "phase") == "step") else { return };
        let label = view_label(tool, russian);
        if let Some(agent) = self.agent_mut(&text_of(event, "agent_id")) {
            agent.calls += 1;
            agent.current = label;
        }
    }

    /// After a replay: none of its helpers still works (leaving a session stops them). A journal that
    /// names no end for one (a core that died, or an older journal) does not say how it ended.
    pub fn settle_helpers(&mut self) {
        for item in &mut self.items {
            if let Item::Agent(agent) = item
                && agent.state.active()
            {
                agent.state = HelperState::Unknown;
            }
        }
    }

    /// A helper's journal names the role the router gave it, which its start did not.
    pub fn set_role(&mut self, session: &str, role: &str) {
        for item in &mut self.items {
            let known = match item {
                Item::Agent(agent) if agent.session == session => &mut agent.role,
                Item::Ended { session: own, role, .. } if own == session => role,
                _ => continue,
            };
            if known != role {
                *known = role.to_string();
                self.revision += 1;
            }
        }
    }

    fn usage(&mut self, event: &Value) {
        let spend = &mut self.spend;
        spend.calls += 1;
        spend.input += count(event, "input_tokens").unwrap_or(0);
        spend.output += count(event, "output_tokens").unwrap_or(0);
        spend.cache_read += count(event, "cache_read_tokens").unwrap_or(0);
        spend.cache_write += count(event, "cache_write_tokens").unwrap_or(0);
        let plan = event.get("plan").and_then(Value::as_str).filter(|p| !p.is_empty());
        if let Some(plan) = plan {
            spend.plan = Some(plan.to_string());
            if let Some(cost) = event.get("api_equivalent_usd").and_then(Value::as_f64) {
                spend.api_cost += cost;
                spend.api_priced = true;
            }
        }
        match event.get("cost_usd").and_then(Value::as_f64) {
            Some(cost) => {
                spend.cost += cost;
                spend.priced = true;
                spend.approx |= event.get("cost_approx").and_then(Value::as_bool) == Some(true);
            }
            // A plan's call has no bill; any other call without a price makes the total a lower bound.
            None if plan.is_some() => {}
            None => spend.approx = true,
        }
        if let Some(tokens) = count(event, "context_tokens") {
            self.context = (tokens, count(event, "context_limit").unwrap_or(self.context.1));
        }
        if event["kind"] != "reasoning_status"
            && let Some(model) = event.get("model").and_then(Value::as_str).filter(|m| !m.is_empty())
        {
            self.model = event.get("model_name").and_then(Value::as_str).unwrap_or(model).to_string();
        }
    }

    fn session(&mut self, event: &Value) -> Vec<Effect> {
        let name = text_of(event, "session");
        // Naming the session after a foreign-state question is not a switch: nothing is cleared, nothing reloaded.
        let named = self.state_pending && !name.is_empty();
        let switched = !name.is_empty() && name != self.name && !named;
        if named || switched {
            self.state_pending = false;
            self.name = name.clone();
        }
        if switched {
            self.clear();
        }
        if event.get("closed").and_then(Value::as_bool) == Some(true) {
            self.closed = Some(text_of(event, "closed_notice"));
        }
        if !text_of(event, "title").is_empty() {
            self.title = text_of(event, "title");
        }
        if switched { vec![Effect::Switched(name)] } else { Vec::new() }
    }

    fn command_result(&mut self, event: &Value, russian: bool) -> Vec<Effect> {
        let effects = event.get("effects").cloned().unwrap_or(Value::Null);
        if let Some(provider) = effects.get("provider").and_then(Value::as_str) {
            self.provider = provider.to_string();
        }
        if let Some(fast) = fast_model_name(&effects) {
            self.model = fast;
        }
        if let Some(role) = effects.get("role").and_then(Value::as_str) {
            self.role = role.to_string();
        }
        if let Some(effort) = effects.get("effort").and_then(Value::as_str) {
            self.effort = effort.to_string();
        }
        if let Some(worktree) = effects.get("worktree") {
            self.in_worktree = worktree.is_object();
        }
        if let Some(title) = effects.get("title").and_then(Value::as_str) {
            self.title = title.to_string();
        }
        // Behind the hub a command that would move this core is answered with where the window goes instead.
        if let Some(open) = effects.get("open") {
            return vec![Effect::Open(open.get("session").and_then(Value::as_str).map(str::to_string))];
        }
        if effects.get("agents").and_then(Value::as_bool) == Some(true) {
            return vec![Effect::List];
        }
        let message = crate::core::localized(&text_of(event, "message"), russian).trim().to_string();
        // A compaction tells its own story as a block; the result line repeats it. A refusal is not repeated anywhere.
        let ok = event.get("ok").and_then(Value::as_bool).unwrap_or(false);
        if ok && text_of(event, "name") == "compact" {
            return Vec::new();
        }
        if effects.get("cancelled").and_then(Value::as_bool) == Some(true) || message.is_empty() {
            return Vec::new();
        }
        // A notice is gone in five seconds: a report (/changes, /doctor) has to stay until it is read.
        if message.contains('\n') || message.chars().count() > TOAST_CHARS {
            return vec![Effect::View(format!("/{}", text_of(event, "name")), message)];
        }
        vec![Effect::Toast(message, !ok)]
    }

    /// A compaction is under way (asked for or running): the person can stop it, and a message waits for it.
    pub fn compacting(&self) -> bool {
        self.items.iter().rev().any(|item| matches!(item, Item::Compaction(block) if block.running()))
    }

    /// The `compaction` events of one id keep one block, which they update in place.
    fn compaction(&mut self, event: &Value, now: Instant) {
        let id = text_of(event, "id");
        if id.is_empty() {
            return;
        }
        let at = match self.items.iter().rposition(|item| matches!(item, Item::Compaction(block) if block.id == id)) {
            Some(at) => at,
            None => {
                self.items.push(Item::Compaction(Compaction::new(id)));
                self.items.len() - 1
            }
        };
        let Item::Compaction(block) = &mut self.items[at] else { return };
        block.apply(event, now);
        // The core sends no `context` after a cut: until the next request the figure is what the cut left.
        if block.cut() {
            self.context = (block.tokens_after, if block.limit > 0 { block.limit } else { self.context.1 });
        }
    }

    /// The core is gone: a compaction it was running will never end.
    pub fn abandon_compaction(&mut self, why: &str) {
        for item in &mut self.items {
            if let Item::Compaction(block) = item {
                block.abandon(why);
            }
        }
        self.revision += 1;
    }

    /// `/name args` for the core, when it serves that command.
    pub fn serves(&self, name: &str) -> bool {
        self.commands.iter().any(|c| c.eq_ignore_ascii_case(name))
    }

    /// Whether the core would take this command now rather than answer that it is busy.
    pub fn takes_now(&self, name: &str) -> bool {
        if self.busy { self.live_commands.iter().any(|c| c == name) } else { !self.compacting() }
    }

    pub fn take_live_commands(&mut self, manifest: &Value) {
        let offers = |key: &str| manifest.get(key).and_then(Value::as_bool) == Some(true);
        (self.interrupts, self.steers) = (offers("interrupt"), offers("steer"));
        let entries = manifest.get("slash_commands").and_then(Value::as_array);
        self.live_commands = entries
            .into_iter()
            .flatten()
            .filter(|entry| entry.get("live").and_then(Value::as_bool) == Some(true))
            .map(|entry| text_of(entry, "name"))
            .collect();
    }
}

fn new_tool(call: String, kind: String, label: String, input: String) -> Tool {
    let typed = call.starts_with("shell-");
    Tool { call, kind, label, input, run: Run::Running, summary: String::new(), output: String::new(), lines: None, patch: None, open: false, typed, stream: None }
}

/// What an approval is about: the command and its reason, or the file of an overwrite and its diff.
fn subject_text(subject: Option<&Value>) -> Option<String> {
    let subject = subject?;
    let field = |key: &str| text_of(subject, key);
    match field("kind").as_str() {
        "command" => Some(format!("$ {}\n{}", field("command"), field("reason")).trim_end().to_string()),
        "overwrite" => Some(format!("{}\n{}", field("path"), field("diff")).trim_end().to_string()),
        _ => None,
    }
}

fn ask_of(event: &Value) -> Ask {
    let kind = match text_of(event, "kind").as_str() {
        "text" => AskKind::Text,
        "secret" => AskKind::Secret,
        "confirm" => AskKind::Confirm,
        _ => AskKind::Choice,
    };
    let choices = event
        .get("options")
        .and_then(Value::as_array)
        .map(|all| {
            all.iter()
                .map(|o| Choice { value: text_of(o, "value"), label: text_of(o, "label"), detail: text_of(o, "description"), key: text_of(o, "key").chars().next() })
                .collect()
        })
        .unwrap_or_default();
    let body = match subject_text(event.get("subject")) {
        Some(subject) => subject,
        None => text_of(event, "body"),
    };
    Ask {
        id: text_of(event, "request_id"),
        kind,
        title: text_of(event, "title"),
        body,
        remember: event.get("remember_pattern").and_then(Value::as_str).is_some_and(|p| !p.is_empty()),
        choices,
        current: text_of(event, "current_value"),
        help: text_of(event, "help_text"),
    }
}

/// What the fast model of a `hello` or a command's effects is called; its id from a core that sends no names.
fn fast_model_name(said: &Value) -> Option<String> {
    let id = said.get("models")?.get("fast")?.as_str()?;
    let name = said.get("model_names").and_then(|names| names.get(id)).and_then(Value::as_str);
    Some(name.unwrap_or(id).to_string())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn feed(session: &mut Session, events: &[Value]) {
        let now = Instant::now();
        for event in events {
            session.apply(event, now, false);
        }
    }

    #[test]
    fn status_usage_counts_without_switching_the_displayed_model() {
        let mut s = Session::new();
        feed(&mut s, &[
            json!({"type":"usage","model":"main"}),
            json!({"type":"usage","model":"fast","kind":"reasoning_status","input_tokens":200}),
        ]);
        assert_eq!(s.model, "main");
        assert_eq!(s.spend.input, 200);
    }

    #[test]
    fn status_survives_commit_and_ignores_other_streams() {
        let mut s = Session::new();
        feed(&mut s, &[
            json!({"type":"reasoning_start","stream_id":"a"}),
            json!({"type":"reasoning_status","stream_id":"a","phase":"active","text":"Checking…"}),
            json!({"type":"reasoning_status","stream_id":"b","phase":"completed","text":"Wrong."}),
            json!({"type":"reasoning_status","stream_id":"a","phase":"completed","text":"Checked."}),
            json!({"type":"reasoning_commit","stream_id":"a","duration_seconds":4}),
        ]);
        let Item::Thought { text, stages, seconds, .. } = &s.items[0] else { panic!() };
        assert_eq!(text, "**Checked.**\n");
        assert_eq!(*seconds, Some(4.0));
        assert_eq!(stages.frame(Instant::now() + Duration::from_secs(1)).unwrap().0, "Checked.");
    }

    #[test]
    fn neighbors_are_counted_until_the_turn_ends_and_their_notes_stay() {
        let mut s = Session::new();
        feed(&mut s, &[
            json!({"type": "neighbors", "count": 3, "overlap": 1}),
            json!({"type": "neighbor_note", "title": "Auth", "run": "r1", "text": "auth.py is mine", "late": false}),
        ]);
        assert_eq!(s.neighbors, (3, 1));
        assert!(matches!(&s.items[0], Item::Note { text, .. } if text.contains("Auth") && text.contains("auth.py is mine")));
        feed(&mut s, &[json!({"type": "turn_end"})]);
        assert!(s.neighbors == (0, 0) && crate::strings::nearby(0, 0).is_empty());
    }

    #[test]
    fn a_turn_streams_its_answer_and_its_calls() {
        let mut s = Session::new();
        feed(&mut s, &[
            json!({"type": "user", "text": "fix it"}),
            json!({"type": "reasoning_start", "stream_id": "a"}),
            json!({"type": "reasoning_chunk", "stream_id": "a", "text": "hm", "append": true}),
            json!({"type": "reasoning_commit", "stream_id": "a", "duration_seconds": 2.5}),
            json!({"type": "step", "call_id": "c1", "tool": {"kind": "read", "name": {"en": "Read file", "ru": "Чтение файла"}, "target": "a.rs", "input": {"path": "a.rs"}}, "user_message": "Looking."}),
            json!({"type": "action_result", "call_id": "c1", "ok": true, "summary": "40 lines"}),
            json!({"type": "stream_chunk", "stream_id": "b", "text": "Do", "append": true}),
            json!({"type": "stream_chunk", "stream_id": "b", "text": "ne", "append": true}),
            json!({"type": "stream_commit", "stream_id": "b", "text": "Done."}),
            json!({"type": "final", "message": "Done.", "shown": true}),
            json!({"type": "turn_end"}),
        ]);
        assert!(!s.busy);
        assert!(matches!(&s.items[0], Item::User(t) if t == "fix it"));
        assert!(matches!(&s.items[1], Item::Thought { text, seconds: Some(_), .. } if text == "hm"));
        assert!(matches!(&s.items[2], Item::Said { text, .. } if text == "Looking."));
        assert!(matches!(&s.items[3], Item::Tool(t) if t.run == Run::Done && t.label == "Read file a.rs"));
        assert!(matches!(&s.items[4], Item::Said { text, stream: None, .. } if text == "Done."));
        assert_eq!(s.items.len(), 5);
    }

    #[test]
    fn money_adds_every_call_and_cache_and_a_missing_price_makes_it_approximate() {
        let mut s = Session::new();
        feed(&mut s, &[
            json!({"type": "usage", "input_tokens": 1000, "output_tokens": 100, "cache_read_tokens": 800, "context_tokens": 1100, "context_limit": 200000, "cost_usd": 0.01, "cost_approx": false}),
            json!({"type": "usage", "input_tokens": 1200, "output_tokens": 50, "cache_read_tokens": 1000, "cache_write_tokens": 100, "context_tokens": 1250, "context_limit": 200000, "cost_usd": 0.02, "cost_approx": false}),
        ]);
        assert_eq!((s.spend.input, s.spend.output, s.spend.cache_read, s.spend.cache_write), (2200, 150, 1800, 100));
        assert!((s.spend.cost - 0.03).abs() < 1e-9 && !s.spend.approx && s.spend.priced);
        assert_eq!(s.context, (1250, 200000), "the context is replaced, not summed");
        feed(&mut s, &[json!({"type": "usage", "input_tokens": 10, "output_tokens": 1, "context_tokens": 11, "context_limit": 200000})]);
        assert!(s.spend.approx);
    }

    #[test]
    fn a_commands_report_opens_in_the_viewer_and_a_short_answer_is_a_notice() {
        let mut s = Session::new();
        let report = "# a.py\n--- a.py\n+++ a.py\n@@ -1 +1 @@\n-x = 1 / 2\n+x = 2";
        let effects = s.apply(&json!({"type": "command_result", "name": "changes", "ok": true, "message": report}), Instant::now(), false);
        assert_eq!(effects, [Effect::View("/changes".into(), report.into())]);
        let effects = s.apply(&json!({"type": "command_result", "name": "role", "ok": true, "message": "Role set to: coder"}), Instant::now(), false);
        assert_eq!(effects, [Effect::Toast("Role set to: coder".into(), false)]);
    }

    #[test]
    fn the_shown_model_starts_fast_and_follows_the_model_that_answered() {
        let mut s = Session::new();
        feed(&mut s, &[json!({"type": "hello", "models": {"fast": "flash", "smart": "pro"}})]);
        assert_eq!(s.model, "flash");
        feed(&mut s, &[json!({"type": "usage", "input_tokens": 1, "output_tokens": 1, "model": "pro"})]);
        assert_eq!(s.model, "pro");
        feed(&mut s, &[json!({"type": "command_result", "name": "models", "ok": true, "message": "x / y", "effects": {"models": {"fast": "mini", "smart": "max"}}})]);
        assert_eq!(s.model, "mini");
        feed(&mut s, &[json!({"type": "hello", "models": {"fast": "gpt-6-sol"}, "model_names": {"gpt-6-sol": "GPT-6 Sol"}})]);
        assert_eq!(s.model, "GPT-6 Sol");
        feed(&mut s, &[json!({"type": "usage", "input_tokens": 1, "output_tokens": 1, "model": "gpt-6-astra", "model_name": "GPT-6 Astra"})]);
        assert_eq!(s.model, "GPT-6 Astra");
    }

    #[test]
    fn the_agent_talks_while_words_stream_and_works_between_them() {
        let mut s = Session::new();
        feed(&mut s, &[json!({"type": "user", "text": "hi"})]);
        assert!(s.busy && !s.talking);
        feed(&mut s, &[json!({"type": "stream_chunk", "stream_id": "a", "text": "Let me", "append": true})]);
        assert!(s.talking);
        feed(&mut s, &[json!({"type": "step", "call_id": "1", "tool": {"kind": "read", "name": {"en": "Read file", "ru": "Чтение файла"}, "target": "a.rs", "input": {"path": "a.rs"}}})]);
        assert!(!s.talking, "a tool call is silent work");
        feed(&mut s, &[json!({"type": "aside", "aside_id": "x", "text": "looking", "done": false})]);
        assert!(s.talking);
        feed(&mut s, &[json!({"type": "aside", "aside_id": "x", "text": "looking around", "done": true})]);
        assert!(!s.talking);
    }

    #[test]
    fn a_plan_call_adds_its_api_price_and_no_bill() {
        let mut s = Session::new();
        feed(&mut s, &[
            json!({"type": "usage", "input_tokens": 1000, "output_tokens": 100, "cache_read_tokens": 600, "plan": "chatgpt", "api_equivalent_usd": 0.02, "api_equivalent_approx": false}),
            json!({"type": "usage", "input_tokens": 1000, "output_tokens": 100, "plan": "chatgpt", "api_equivalent_usd": 0.03, "api_equivalent_approx": false}),
        ]);
        assert_eq!(s.spend.plan.as_deref(), Some("chatgpt"));
        assert!((s.spend.api_cost - 0.05).abs() < 1e-9 && s.spend.api_priced);
        assert!(!s.spend.priced && !s.spend.approx, "a plan is not a bill, nor an unknown one");
        assert_eq!((s.spend.input, s.spend.cache_read, s.spend.output), (2000, 600, 200));
    }

    #[test]
    fn sources_and_files_are_collected_once_each() {
        let mut s = Session::new();
        feed(&mut s, &[
            json!({"type": "step", "call_id": "1", "tool": {"kind": "web", "name": {"en": "Web search", "ru": "Поиск в интернете"}, "target": "\"ratatui\"", "input": {"query": "ratatui"}}}),
            json!({"type": "step", "call_id": "2", "tool": {"kind": "web", "name": {"en": "Web search", "ru": "Поиск в интернете"}, "target": "\"ratatui\"", "input": {"query": "ratatui"}}}),
            json!({"type": "step", "call_id": "3", "tool": {"kind": "web", "name": {"en": "Read web page", "ru": "Чтение страницы"}, "target": "https://docs.rs", "input": {"url": "https://docs.rs"}}}),
            json!({"type": "step", "call_id": "4", "tool": {"kind": "skill", "name": {"en": "Open page", "ru": "Открытие страницы"}, "skill": {"en": "Browser", "ru": "Браузер"}, "target": "https://example.com", "input": {}}}),
            json!({"type": "step", "call_id": "5", "tool": {"kind": "write", "name": {"en": "Write file", "ru": "Создание файла"}, "target": "new.rs", "input": {"path": "new.rs"}}}),
            json!({"type": "action_result", "call_id": "5", "ok": true, "path": "new.rs", "lines_added": 3, "lines_removed": 0, "patch": "--- /dev/null\n+++ b/new.rs\n@@ -0,0 +1,3 @@\n+a\n+b\n+c\n"}),
            json!({"type": "step", "call_id": "6", "tool": {"kind": "edit", "name": {"en": "Edit", "ru": "Изменения"}, "target": "old.rs"}}),
            json!({"type": "action_result", "call_id": "6", "ok": true, "path": "old.rs", "lines_added": 2, "lines_removed": 1, "patch": "--- a/old.rs\n+++ b/old.rs\n"}),
            json!({"type": "step", "call_id": "7", "tool": {"kind": "edit", "name": {"en": "Edit", "ru": "Изменения"}, "target": "old.rs"}}),
            json!({"type": "action_result", "call_id": "7", "ok": true, "path": "old.rs", "lines_added": 1, "lines_removed": 4}),
        ]);
        let kinds: Vec<SourceKind> = s.sources.iter().map(|x| x.kind).collect();
        assert_eq!(kinds, [SourceKind::Search, SourceKind::Page, SourceKind::Browser]);
        assert_eq!(s.files.len(), 2);
        assert!(s.files[0].created && s.files[0].added == 3);
        assert_eq!((s.files[1].created, s.files[1].added, s.files[1].removed), (false, 3, 5));
    }

    #[test]
    fn file_totals_replace_prior_counts_without_changing_the_tool_card() {
        let mut s = Session::new();
        let result = |id, plus, minus, net, changed| json!({"type":"action_result", "call_id":id, "ok":true,
            "path":"new.c", "lines_added":plus, "lines_removed":minus,
            "file_delta":{"added":net,"removed":0,"created":true,"changed":changed}});
        feed(&mut s, &[result(1, 150, 0, 150, true),
            json!({"type":"step","call_id":"edit","tool":{"kind": "edit", "name": {"en": "Edit", "ru": "Изменения"}, "target": "old.rs"}}),
            json!({"call_id":"edit","type":"action_result","ok":true,"path":"new.c","lines_added":0,"lines_removed":3,
                "file_delta":{"added":147,"removed":0,"created":true,"changed":true}})]);
        assert_eq!((s.files[0].added, s.files[0].removed), (147, 0));
        assert_eq!(s.tool_mut("edit").unwrap().lines, Some((0, 3)));
        feed(&mut s, &[result(3, 0, 147, 0, false)]);
        assert!(s.files.is_empty());
        feed(&mut s, &[result(4, 0, 0, 0, true)]);
        assert!(s.files[0].created, "a new empty file is still a change");
        feed(&mut s, &[json!({"type":"user", "text":"next request"})]);
        assert!(s.files.is_empty());
    }

    #[test]
    fn a_helper_becomes_a_task_with_its_calls() {
        let mut s = Session::new();
        let start = Instant::now();
        s.apply(&json!({"type": "step", "call_id": "h", "tool": {"kind": "helper", "name": {"en": "New helper", "ru": "Новая помощница"}, "target": "look", "input": {}}}), start, false);
        s.apply(&json!({"type": "helper", "agent_id": "h1", "session": "helper-s-h1-a", "event": "started", "state": "running", "task": "look around"}), start, false);
        s.apply(&json!({"type": "helper_activity", "agent_id": "h1", "phase": "step", "call_id": "x", "tool": {"kind": "read", "name": {"en": "Read file", "ru": "Чтение файла"}, "target": "a", "input": {"path": "a"}}}), start, false);
        s.apply(&json!({"type": "helper_activity", "agent_id": "h1", "phase": "result", "call_id": "x", "ok": true}), start, false);
        s.apply(&json!({"type": "helper_activity", "agent_id": "h1", "phase": "step", "call_id": "y", "user_message": "answers"}), start, false);
        let done = json!({"type": "helper", "agent_id": "h1", "session": "helper-s-h1-a", "event": "done", "state": "done", "summary": "ok"});
        s.apply(&done, start + Duration::from_secs(5), false);
        s.apply(&done, start + Duration::from_secs(6), false);
        assert_eq!(s.items.len(), 2, "the start call is the Task itself; its end is told once");
        let agent = s.agent("helper-s-h1-a").expect("an agent");
        assert_eq!((agent.role.as_str(), agent.state, agent.calls, agent.current.as_str()), ("general", HelperState::Done, 1, "Read file a"));
        assert_eq!(agent.took, Some(Duration::from_secs(5)));
        assert!(matches!(&s.items[1], Item::Ended { role, state: HelperState::Done, .. } if role == "general"));
    }

    #[test]
    fn a_helpers_live_thought_stays_at_the_end_of_its_session() {
        let mut s = Session::new();
        feed(&mut s, &[
            json!({"type": "helper", "agent_id": "h1", "session": "a", "state": "running", "task": "look"}),
            json!({"type": "helper_reasoning", "agent_id": "h1", "text": "hm", "append": true, "done": false}),
            json!({"type": "helper_reasoning", "agent_id": "h1", "text": "m", "append": true, "done": false}),
        ]);
        let live = s.agent("a").expect("an agent").thought.clone();
        assert_eq!(live, "hmm");
        let mut child = Session::new();
        child.set_live_thought(&live);
        child.set_live_thought(&live);
        assert!(matches!(child.items.as_slice(), [Item::Thought { text, seconds: None, .. }] if text == "hmm"));
        child.set_live_thought("");
        assert!(child.items.is_empty());
        feed(&mut s, &[json!({"type": "helper_reasoning", "agent_id": "h1", "text": "", "append": true, "done": true})]);
        assert!(s.agent("a").expect("an agent").thought.is_empty());
    }

    #[test]
    fn a_new_core_reusing_a_helper_id_gets_its_own_task() {
        let mut s = Session::new();
        feed(&mut s, &[
            json!({"type": "helper", "agent_id": "h1", "session": "old", "state": "done", "task": "first"}),
            json!({"type": "helper", "agent_id": "h1", "session": "new", "state": "running", "task": "second"}),
            json!({"type": "helper_activity", "agent_id": "h1", "phase": "step", "call_id": "x", "tool": {"kind": "read", "name": {"en": "Read file", "ru": "Чтение файла"}, "target": "a", "input": {}}}),
        ]);
        let calls: Vec<(&str, usize)> = s.agents().map(|a| (a.task.as_str(), a.calls)).collect();
        assert_eq!(calls, [("first", 0), ("second", 1)]);
        s.settle_helpers();
        let states: Vec<HelperState> = s.agents().map(|a| a.state).collect();
        assert_eq!(states, [HelperState::Done, HelperState::Unknown], "an end the journal kept stays");
    }

    #[test]
    fn dialogs_queue_and_close_and_a_switch_clears_the_conversation() {
        let mut s = Session::new();
        feed(&mut s, &[
            json!({"type": "hello", "session": "a", "commands": ["new", "role"]}),
            json!({"type": "user", "text": "hi"}),
            json!({"type": "input_request", "request_id": "r1", "kind": "confirm", "title": "Run?"}),
            json!({"type": "input_request", "request_id": "r2", "kind": "choice", "options": [{"value": "x", "label": "X"}]}),
            json!({"type": "input_closed", "request_id": "r1"}),
        ]);
        assert_eq!(s.asks.len(), 1);
        assert_eq!(s.asks[0].choices[0].label, "X");
        s.apply(&json!({"type": "input_request", "request_id": "r3", "kind": "confirm", "title": "Run?",
            "subject": {"kind": "command", "command": "ls", "reason": "look"}, "remember_pattern": "ls *"}), Instant::now(), false);
        assert_eq!((s.asks[1].body.as_str(), s.asks[1].remember), ("$ ls\nlook", true));
        assert!(s.serves("NEW"));
        let effects = s.apply(&json!({"type": "session", "session": "b"}), Instant::now(), false);
        assert_eq!(effects, [Effect::Switched("b".into())]);
        assert!(s.items.is_empty());
    }

    #[test]
    fn the_session_after_a_foreign_state_question_names_the_session_and_keeps_what_was_typed() {
        let mut s = Session::new();
        feed(&mut s, &[
            json!({"type": "hello", "session": "", "has_checkpoint": false, "state_pending": true, "commands": ["new"]}),
            json!({"type": "input_request", "request_id": "q", "kind": "confirm", "purpose": "foreign_state", "title": "Foreign history"}),
        ]);
        assert!(s.ready && s.name.is_empty() && s.asks.len() == 1);
        s.items.push(Item::User("goal typed early".into()));
        let effects = s.apply(&json!({"type": "session", "session": "real-1", "has_checkpoint": false}), Instant::now(), false);
        assert!(effects.is_empty(), "no history is loaded for the first name");
        assert_eq!((s.name.as_str(), s.items.len()), ("real-1", 1));
        let effects = s.apply(&json!({"type": "session", "session": "real-2"}), Instant::now(), false);
        assert_eq!(effects, [Effect::Switched("real-2".into())], "a later change is a switch again");
    }

    #[test]
    fn an_aside_streams_into_one_line_and_the_end_replaces_it() {
        let mut s = Session::new();
        feed(&mut s, &[
            json!({"type": "aside", "aside_id": "a", "text": "looking ", "done": false, "from_model": false}),
            json!({"type": "aside", "aside_id": "a", "text": "arou", "done": false, "from_model": false}),
            json!({"type": "aside", "aside_id": "a", "text": "looking around the parser", "done": true, "from_model": false}),
        ]);
        assert_eq!(s.items.len(), 1);
        assert!(matches!(&s.items[0], Item::Aside { text, .. } if text == "looking around the parser"));
    }

    #[test]
    fn a_write_streams_into_its_call_and_folds_after_its_result() {
        let start = Instant::now();
        let mut s = Session::new();
        s.apply(&json!({"type": "call_stream", "call_id": "w1", "tool": {"kind": "write", "name": {"en": "Write file", "ru": "Создание файла"}}, "path": "a.py", "field": "content", "line": 0, "text": "x = 1\n", "done": false}), start, true);
        assert_eq!(s.items.len(), 1, "the row appears with the first words");
        let Item::Tool(tool) = &s.items[0] else { panic!("a call row") };
        assert_eq!((tool.label.as_str(), tool.stream.as_ref().map(|b| b.open(start + Duration::from_secs(1)))), ("Создание файла a.py", Some(1.0)));
        s.apply(&json!({"type": "call_begin", "call_id": "w1", "tool": {"kind": "write", "name": {"en": "Write file", "ru": "Создание файла"}, "target": "a.py", "input": {"path": "a.py"}}}), start, false);
        assert_eq!(s.items.len(), 1, "the core's call_begin completes the same row");
        assert_eq!(s.tool_mut("w1").unwrap().label, "Write file a.py");
        let result = start + Duration::from_secs(1);
        s.apply(&json!({"type": "action_result", "call_id": "w1", "ok": true, "summary": "Wrote 1 line", "path": "a.py", "lines_added": 1, "lines_removed": 0}), result, false);
        let tool = s.tool_mut("w1").unwrap();
        assert_eq!(tool.run, Run::Done);
        assert_eq!(tool.stream.as_ref().and_then(|b| b.finished), Some(result));
        s.tick(result + Duration::from_millis(2500));
        assert!(s.tool_mut("w1").unwrap().stream.is_none(), "the folded block leaves the row alone");
        assert_eq!(s.items.len(), 1);
    }

    #[test]
    fn an_edit_streams_both_sides_and_a_stopped_turn_finishes_it() {
        let start = Instant::now();
        let mut s = Session::new();
        s.apply(&json!({"type": "call_stream", "call_id": "e1", "tool": {"kind": "edit", "name": {"en": "Edit", "ru": "Изменения"}}, "path": "b.rs", "field": "old_text", "line": 0, "text": "old\n"}), start, false);
        s.apply(&json!({"type": "call_stream", "call_id": "e1", "tool": {"kind": "edit", "name": {"en": "Edit", "ru": "Изменения"}}, "path": "b.rs", "field": "new_text", "line": 0, "text": "new\n"}), start, false);
        let tool = s.tool_mut("e1").unwrap();
        assert_eq!(tool.label, "Edit b.rs");
        assert!(tool.stream.is_some());
        s.apply(&json!({"type": "turn_end"}), start + Duration::from_secs(1), false);
        let tool = s.tool_mut("e1").unwrap();
        assert_eq!(tool.run, Run::Failed, "a call without a result fails with its turn");
        assert_eq!(tool.stream.as_ref().and_then(|b| b.finished), Some(start + Duration::from_secs(1)));
    }

    #[test]
    fn a_taken_back_stream_disappears_and_a_stopped_call_fails() {
        let mut s = Session::new();
        feed(&mut s, &[
            json!({"type": "stream_chunk", "stream_id": "b", "text": "oops", "append": true}),
            json!({"type": "stream_commit", "stream_id": "b", "text": ""}),
            json!({"type": "call_begin", "call_id": "c", "tool": {"kind": "terminal", "name": {"en": "Terminal", "ru": "Терминал"}, "target": "", "purpose": "runs tests", "input": {}}}),
            json!({"type": "turn_end"}),
        ]);
        assert_eq!(s.items.len(), 1);
        assert!(matches!(&s.items[0], Item::Tool(t) if t.run == Run::Failed));
    }

    #[test]
    fn a_streamed_edit_reads_surrounding_lines_from_the_workspace() {
        let dir = std::env::temp_dir().join(format!("kvist-space-state-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("b.rs"), "one\ntwo\nthree\nfour\nfive\nsix\nseven\n").unwrap();
        let start = Instant::now();
        let mut s = Session::new();
        s.workspace = Some(dir.clone());
        let absolute = dir.join("b.rs");
        let path = absolute.to_string_lossy();
        s.apply(&json!({"type": "call_stream", "call_id": "e1", "tool": {"kind": "edit", "name": {"en": "Edit", "ru": "Изменения"}}, "path": path, "field": "old_text", "line": 0, "text": "four\n", "done": true}), start, false);
        s.apply(&json!({"type": "call_stream", "call_id": "e1", "tool": {"kind": "edit", "name": {"en": "Edit", "ru": "Изменения"}}, "path": path, "field": "new_text", "line": 0, "text": "four\nnew\n", "done": true}), start, false);
        let palette = crate::palette::Palette::new(crate::palette::Depth::True);
        let tool = s.tool_mut("e1").unwrap();
        let lines = tool.stream.as_ref().unwrap().lines(80, start + Duration::from_millis(500), &palette);
        let text: Vec<String> = lines.iter().map(|line| line.spans.iter().map(|s| s.content.as_ref()).collect()).collect();
        assert!(text.iter().any(|line| line.matches("two").count() == 2), "{text:?}");
        assert!(text.iter().any(|line| line.matches("seven").count() == 2), "{text:?}");
        assert!(text.iter().any(|line| line.contains("+ new")), "{text:?}");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn an_edit_block_folds_two_seconds_after_its_result() {
        let start = Instant::now();
        let mut s = Session::new();
        s.apply(&json!({"type": "call_stream", "call_id": "e1", "tool": {"kind": "edit", "name": {"en": "Edit", "ru": "Изменения"}}, "path": "b.rs", "field": "old_text", "line": 0, "text": "old\n", "done": true}), start, false);
        s.apply(&json!({"type": "call_stream", "call_id": "e1", "tool": {"kind": "edit", "name": {"en": "Edit", "ru": "Изменения"}}, "path": "b.rs", "field": "new_text", "line": 0, "text": "new\n", "done": true}), start, false);
        let done = start + Duration::from_secs(1);
        s.apply(&json!({"type": "action_result", "call_id": "e1", "ok": true, "summary": "Replaced 1 occurrence", "path": "b.rs", "first_line": 1, "lines_added": 1, "lines_removed": 1}), done, false);
        assert_eq!(s.tool_mut("e1").unwrap().stream.as_ref().and_then(|b| b.finished), Some(done));
        s.tick(done + Duration::from_millis(2400));
        assert!(s.tool_mut("e1").unwrap().stream.is_none(), "the edit block folds away after its linger");
    }

    #[test]
    fn a_step_without_a_tool_shows_only_its_words() {
        let mut s = Session::new();
        feed(&mut s, &[json!({"type": "step", "call_id": "c9", "user_message": "Done, the tests pass."})]);
        assert_eq!(s.items.len(), 1);
        assert!(matches!(&s.items[0], Item::Said { text, .. } if text == "Done, the tests pass."));
    }

    #[test]
    fn a_skill_call_reads_skill_dot_name_target_in_the_interface_language() {
        let step = json!({"type": "step", "call_id": "c1", "tool": {"kind": "skill", "name": {"en": "Open page", "ru": "Открытие страницы"},
            "skill": {"en": "Browser", "ru": "Браузер"}, "target": "https://x.org", "input": {}}});
        let mut s = Session::new();
        s.apply(&step, Instant::now(), false);
        s.apply(&json!({"type": "step", "call_id": "c2", "tool": step["tool"]}), Instant::now(), true);
        assert_eq!(s.tool_mut("c1").unwrap().label, "Browser · Open page https://x.org");
        assert_eq!(s.tool_mut("c2").unwrap().label, "Браузер · Открытие страницы https://x.org");
    }

    #[test]
    fn a_command_shows_its_purpose_else_the_command() {
        let mut s = Session::new();
        let call = |id: &str, purpose: Option<&str>| {
            let mut tool = json!({"kind": "terminal", "name": {"en": "Terminal", "ru": "Терминал"}, "target": "cargo test", "input": {"command": "cargo test"}});
            if let Some(purpose) = purpose {
                tool["purpose"] = json!(purpose);
            }
            json!({"type": "step", "call_id": id, "tool": tool})
        };
        feed(&mut s, &[call("a", Some("run the tests")), call("b", None)]);
        assert_eq!(s.tool_mut("a").unwrap().label, "run the tests");
        assert_eq!(s.tool_mut("b").unwrap().label, "cargo test");
        assert_eq!(s.tool_mut("b").unwrap().input, "cargo test");
    }
}
