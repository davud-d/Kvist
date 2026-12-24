// The conversation: the Kvist core's events (docs/UI_API.md §7) become
// Codex's history cells, and the person's input becomes the core's messages
// (§8c). Modelled on Codex's ChatWidget (codex-rs/tui/src/chatwidget.rs,
// rust-v0.57.0, Apache-2.0): the active cells above the composer, the
// streamed answer released line by line, the "Worked for" separator before
// an answer that followed work, the reasoning's bold title as the status.

use std::cell::Cell;
use std::collections::HashMap;
use std::collections::VecDeque;
use std::path::PathBuf;

use crossterm::event::KeyEvent;
use ratatui::buffer::Buffer;
use ratatui::layout::Rect;
use serde_json::Value;
use serde_json::json;

use crate::app_event::AppEvent;
use crate::app_event_sender::AppEventSender;
use crate::bottom_pane::BottomPane;
use crate::bottom_pane::BottomPaneParams;
use crate::bottom_pane::CancellationEvent;
use crate::bottom_pane::InputResult;
use crate::calls;
use crate::calls::CallKind;
use crate::core::localized;
use crate::diff_render::FileChange;
use crate::exec_cell::CommandOutput;
use crate::exec_cell::ExecCell;
use crate::exec_cell::new_active_exec_command;
use crate::history_cell;
use crate::history_cell::HistoryCell;
use crate::history_cell::RememberedCell;
use crate::history_cell::ToolCallCell;
use crate::welcome::BUBBLE_ROWS;
use crate::welcome::PET_RESERVE;
use crate::welcome::Pet;
use crate::welcome::WelcomeCell;
use crate::render::Insets;
use crate::render::renderable::FlexRenderable;
use crate::render::renderable::Renderable;
use crate::render::renderable::RenderableExt;
use crate::render::renderable::RenderableItem;
use crate::slash_command::SlashCommand;
use crate::slash_command::SlashKind;
use crate::status_indicator_widget::StatusIndicatorWidget;
use crate::streaming::controller::StreamController;
use crate::strings::strings;
use crate::tui::FrameRequester;

/// What the person asked for while the core was busy; it goes when the core is free.
#[derive(Debug, Clone, PartialEq)]
pub(crate) enum Pending {
    Goal(String),
    Command { name: String, args: Vec<String> },
}

/// What the app does after the person's input.
pub(crate) enum Local {
    None,
    Quit,
    ChooseFrontend,
}

/// A call on screen above the composer, until it can go to the history in order.
enum ActiveCell {
    Exec(ExecCell),
    Tool(ToolCallCell),
    /// Finished, waiting for the cells before it.
    Done(Box<dyn HistoryCell>),
}

impl ActiveCell {
    fn has_call(&self, call_id: &str) -> bool {
        match self {
            ActiveCell::Exec(cell) => cell.iter_calls().any(|c| c.call_id == call_id),
            ActiveCell::Tool(cell) => cell.call_id() == call_id,
            ActiveCell::Done(_) => false,
        }
    }

    fn is_finished(&self) -> bool {
        match self {
            ActiveCell::Exec(cell) => !cell.is_active(),
            ActiveCell::Tool(cell) => !cell.is_active(),
            ActiveCell::Done(_) => true,
        }
    }

    /// Codex keeps an "Explored" group open for more reading.
    fn stays_open(&self) -> bool {
        matches!(self, ActiveCell::Exec(cell) if cell.is_exploring_cell())
    }

    fn into_history(self, failed: bool) -> Box<dyn HistoryCell> {
        match self {
            ActiveCell::Exec(mut cell) => {
                if failed {
                    cell.mark_failed();
                }
                Box::new(cell)
            }
            ActiveCell::Tool(mut cell) => {
                if failed {
                    cell.mark_failed();
                }
                Box::new(cell)
            }
            ActiveCell::Done(cell) => cell,
        }
    }

    fn as_history(&self) -> &dyn HistoryCell {
        match self {
            ActiveCell::Exec(cell) => cell,
            ActiveCell::Tool(cell) => cell,
            ActiveCell::Done(cell) => cell.as_ref(),
        }
    }
}

impl Renderable for ActiveCell {
    fn render(&self, area: Rect, buf: &mut Buffer) {
        let lines = self.as_history().display_lines(area.width);
        // The newest rows matter most when the viewport is short.
        let overflow = lines.len().saturating_sub(usize::from(area.height));
        ratatui::widgets::Paragraph::new(ratatui::text::Text::from(lines))
            .scroll((u16::try_from(overflow).unwrap_or(u16::MAX), 0))
            .render(area, buf);
    }

    fn desired_height(&self, width: u16) -> u16 {
        self.as_history().desired_height(width)
    }
}

use ratatui::widgets::Widget as _;

pub(crate) struct Chat {
    app_event_tx: AppEventSender,
    frame_requester: FrameRequester,
    bottom_pane: BottomPane,
    active: Vec<ActiveCell>,
    stream: Option<StreamController>,
    /// The streamed answer so far, to tell a rewind from more text.
    streamed: String,
    reasoning: String,
    workspace: PathBuf,
    /// Plugin problems already in the history: a second manifest (behind the native gateway) repeats them.
    plugin_problems_shown: Vec<String>,
    turn_running: bool,
    /// The person stopped this turn; the rest of its answer is not shown.
    interrupted: bool,
    /// A command (not a turn) was sent and its `command_result` has not come.
    awaiting_command: bool,
    queued: VecDeque<Pending>,
    last_rendered_width: Cell<Option<usize>>,
    /// Said by the terminal (OSC 9) when the turn ends unseen.
    pending_notification: Option<String>,
    write_labels: HashMap<String, String>,
    /// The squirrel in the corner, where the terminal can show it.
    pet: Option<Pet>,
    /// The footer's status line: the model and its effort (once the core said), the session's title.
    model_label: String,
    session_name: String,
    session_title: String,
    /// The session works in its own copy of the project.
    in_worktree: bool,
    /// Other Kvist sessions in this workspace during a turn, in words.
    nearby: String,
    /// The lines of the person's page that can still be taken back, by their id.
    remembered: HashMap<String, RememberedCell>,
    /// Remembered lines that arrived while an answer was streaming: they follow it, not cut it in two.
    after_stream: Vec<RememberedCell>,
    /// The conversation is redrawn (full screen), not written to the terminal's scrollback.
    redraws_history: bool,
}

impl Chat {
    pub(crate) fn new(
        app_event_tx: AppEventSender,
        frame_requester: FrameRequester,
        enhanced_keys_supported: bool,
        scrolls_in_place: bool,
        workspace: PathBuf,
        pet_shown: bool,
    ) -> Self {
        // The header is the first thing in the conversation, before the core has said anything.
        app_event_tx.send(AppEvent::InsertHistoryCell(Box::new(WelcomeCell::new(workspace.clone()))));
        Self::without_header(app_event_tx, frame_requester, enhanced_keys_supported, scrolls_in_place, workspace, pet_shown)
    }

    /// A session shown beside the list of all of them: its header has no advice on how to begin.
    pub(crate) fn beside(app_event_tx: AppEventSender, frame_requester: FrameRequester, workspace: PathBuf) -> Self {
        app_event_tx.send(AppEvent::InsertHistoryCell(Box::new(WelcomeCell::short(workspace.clone()))));
        Self::without_header(app_event_tx, frame_requester, true, true, workspace, false)
    }

    fn without_header(
        app_event_tx: AppEventSender,
        frame_requester: FrameRequester,
        enhanced_keys_supported: bool,
        scrolls_in_place: bool,
        workspace: PathBuf,
        pet_shown: bool,
    ) -> Self {
        let pet = pet_shown.then(|| Pet::new(frame_requester.clone()));
        let mut bottom_pane = BottomPane::new(BottomPaneParams {
            app_event_tx: app_event_tx.clone(),
            frame_requester: frame_requester.clone(),
            has_input_focus: true,
            enhanced_keys_supported,
            placeholder_text: strings().placeholder.to_string(),
            disable_paste_burst: false,
            scrolls_in_place,
        });
        bottom_pane.set_status_line(status_line("", &workspace, "", "", ""));
        if pet.is_some() {
            bottom_pane.set_right_reserve(PET_RESERVE);
        }
        Self {
            app_event_tx,
            frame_requester,
            bottom_pane,
            active: Vec::new(),
            stream: None,
            streamed: String::new(),
            reasoning: String::new(),
            workspace,
            plugin_problems_shown: Vec::new(),
            turn_running: false,
            interrupted: false,
            awaiting_command: false,
            queued: VecDeque::new(),
            last_rendered_width: Cell::new(None),
            pending_notification: None,
            write_labels: HashMap::new(),
            pet,
            model_label: String::new(),
            session_name: String::new(),
            session_title: String::new(),
            in_worktree: false,
            nearby: String::new(),
            remembered: HashMap::new(),
            after_stream: Vec::new(),
            redraws_history: scrolls_in_place,
        }
    }

    /// A key was pressed: the squirrel stops thinking.
    pub(crate) fn note_key(&mut self) {
        if let Some(pet) = &self.pet {
            pet.note_key();
        }
    }

    /// Rows the thinking squirrel's bubble needs above the input.
    fn pet_rows(&self) -> u16 {
        let shown = self.bottom_pane.no_modal_or_popup_active();
        self.pet.as_ref().filter(|pet| shown && pet.thinking()).map_or(0, |_| BUBBLE_ROWS)
    }

    fn refresh_status_line(&mut self) {
        let place = if self.in_worktree { strings().in_worktree } else { "" };
        let line = status_line(&self.model_label, &self.workspace, place, &self.session_title, &self.nearby);
        self.bottom_pane.set_status_line(line);
    }

    pub(crate) fn session_name(&self) -> &str {
        &self.session_name
    }

    pub(crate) fn bottom_pane(&mut self) -> &mut BottomPane {
        &mut self.bottom_pane
    }

    pub(crate) fn take_notification(&mut self) -> Option<String> {
        self.pending_notification.take()
    }

    fn request_redraw(&self) {
        self.frame_requester.schedule_frame();
    }

    fn send(&self, message: Value) {
        self.app_event_tx.send(AppEvent::SendToCore(message));
    }

    fn add_to_history(&mut self, cell: impl HistoryCell + 'static) {
        self.add_boxed_history(Box::new(cell));
    }

    fn add_boxed_history(&mut self, cell: Box<dyn HistoryCell>) {
        if !cell.display_lines(u16::MAX).is_empty() {
            // Only break exec grouping if the cell renders visible lines.
            self.flush_active_cells(false);
        }
        self.app_event_tx.send(AppEvent::InsertHistoryCell(cell));
    }

    /// Every active cell goes to the history; `failed` marks the unfinished ones.
    fn flush_active_cells(&mut self, failed: bool) {
        for cell in std::mem::take(&mut self.active) {
            self.app_event_tx.send(AppEvent::InsertHistoryCell(cell.into_history(failed)));
        }
    }

    /// The finished cells at the front go to the history, in order; the last
    /// "Explored" group stays for more reading.
    fn flush_finished_cells(&mut self) {
        while let Some(first) = self.active.first() {
            let last = self.active.len() == 1;
            if !first.is_finished() || (last && first.stays_open()) {
                return;
            }
            let cell = self.active.remove(0);
            self.app_event_tx.send(AppEvent::InsertHistoryCell(cell.into_history(false)));
        }
    }

    fn set_status_header(&mut self, header: String) {
        self.bottom_pane.update_status_header(header);
    }

    // --- The person's input ---

    pub(crate) fn handle_key_event(&mut self, key_event: KeyEvent) -> Local {
        match self.bottom_pane.handle_key_event(key_event) {
            InputResult::Submitted(text) => {
                self.submit(Pending::Goal(text));
                Local::None
            }
            InputResult::Command(command, rest) => self.run_command(command, rest),
            InputResult::None => Local::None,
        }
    }

    pub(crate) fn handle_paste(&mut self, pasted: String) {
        self.bottom_pane.handle_paste(pasted);
    }

    pub(crate) fn flush_paste_burst_if_due(&mut self) -> bool {
        let flushed = self.bottom_pane.flush_paste_burst_if_due();
        if self.bottom_pane.is_in_paste_burst() {
            self.bottom_pane.request_redraw_in(crate::bottom_pane::ChatComposer::recommended_paste_flush_delay());
        }
        flushed
    }

    fn run_command(&mut self, command: SlashCommand, rest: String) -> Local {
        match command.kind {
            SlashKind::Local(crate::slash_command::LocalCommand::Quit) => Local::Quit,
            SlashKind::Local(crate::slash_command::LocalCommand::Tui) => Local::ChooseFrontend,
            SlashKind::Local(crate::slash_command::LocalCommand::Agents) => {
                self.app_event_tx.send(AppEvent::ShowAgents);
                Local::None
            }
            // A plain plugin is typed into the goal; the core expands it.
            SlashKind::Plugin => {
                let line = if rest.is_empty() { format!("/{}", command.name) } else { format!("/{} {rest}", command.name) };
                self.submit(Pending::Goal(line));
                Local::None
            }
            // Asked beside the work: never queued, and the core is not busy with it.
            SlashKind::Core if command.name == "btw" => {
                match rest.trim() {
                    "" => self.bottom_pane.fill_composer("/btw "),
                    question => self.bottom_pane.ask_aside(question),
                }
                Local::None
            }
            SlashKind::Core => {
                let args = shlex::split(&rest).unwrap_or_else(|| rest.split_whitespace().map(str::to_string).collect());
                self.submit(Pending::Command { name: command.name, args });
                Local::None
            }
        }
    }

    fn core_busy(&self) -> bool {
        self.turn_running || self.awaiting_command
    }

    /// Asks the core for a copy of the project; before it is up the pipe holds the request.
    pub(crate) fn make_worktree(&mut self) {
        self.submit(Pending::Command { name: "worktree".to_string(), args: vec!["on".to_string()] });
    }

    fn submit(&mut self, pending: Pending) {
        if self.core_busy() {
            self.queued.push_back(pending);
            self.refresh_queued();
            return;
        }
        self.start(pending);
    }

    fn start(&mut self, pending: Pending) {
        match pending {
            Pending::Goal(text) => {
                self.app_event_tx.send(AppEvent::RememberInput(text.clone()));
                self.add_to_history(history_cell::new_user_prompt(text.clone()));
                self.on_turn_started();
                self.send(json!({"type": "goal", "text": text}));
            }
            Pending::Command { name, args } => {
                // `resume`, `council` and `best-of` are turns; the rest are dialogs.
                if matches!(name.as_str(), "resume" | "council" | "best-of") {
                    self.on_turn_started();
                } else {
                    self.awaiting_command = true;
                }
                self.send(json!({"type": "command", "name": name, "args": args}));
            }
        }
        self.request_redraw();
    }

    fn refresh_queued(&mut self) {
        let shown = self
            .queued
            .iter()
            .map(|pending| match pending {
                Pending::Goal(text) => text.clone(),
                Pending::Command { name, args } => format!("/{name} {}", args.join(" ")).trim_end().to_string(),
            })
            .collect();
        self.bottom_pane.set_queued_user_messages(shown);
    }

    fn maybe_send_next_queued(&mut self) {
        if self.core_busy() {
            return;
        }
        if let Some(next) = self.queued.pop_front() {
            self.refresh_queued();
            self.start(next);
        }
    }

    /// Ctrl+C: a dialog or the composer first, then the turn, then (twice) the app.
    pub(crate) fn on_ctrl_c(&mut self) -> bool {
        if self.bottom_pane.on_ctrl_c() == CancellationEvent::Handled {
            return false;
        }
        if self.turn_running {
            self.bottom_pane.show_ctrl_c_quit_hint();
            self.interrupt();
            return false;
        }
        if self.bottom_pane.ctrl_c_quit_hint_visible() {
            return true;
        }
        self.bottom_pane.show_ctrl_c_quit_hint();
        false
    }

    /// Stops the turn and everything it started (`cancel`, §8f). What already
    /// arrived is written out first; what the stream sends after the stop is
    /// not, so the note stays the last word of the turn's work.
    pub(crate) fn interrupt(&mut self) {
        if !self.turn_running || self.interrupted {
            return;
        }
        self.interrupted = true;
        self.send(json!({"type": "cancel"}));
        self.finish_stream();
        self.flush_active_cells(true);
        self.add_to_history(history_cell::new_error_event(strings().interrupted.to_string()));
    }

    // --- The core's events ---

    /// Draws an earlier conversation from the session's journal (`--session-op history`), the way the
    /// events were drawn live, with no turn running afterwards and no notification for its end.
    pub(crate) fn replay_history(&mut self, events: &[Value]) {
        if self.turn_running {
            return;
        }
        let mut answered = String::new();
        for event in events {
            let kind = event.get("type").and_then(Value::as_str).unwrap_or("");
            let words = |key: &str| event.get(key).and_then(Value::as_str).unwrap_or("");
            match kind {
                "stream_commit" | "message" => answered = words(if kind == "message" { "markdown" } else { "text" }).to_string(),
                // The journal keeps both the committed answer and the final; the screen shows it once.
                "final" if flag(event, "shown") || words("message") == answered => continue,
                "user" => answered.clear(),
                _ => {}
            }
            self.on_core_event(event);
        }
        self.pending_notification = None;
    }

    pub(crate) fn on_core_event(&mut self, event: &Value) {
        let text = |key: &str| event.get(key).and_then(Value::as_str).unwrap_or("").to_string();
        // A side question is not the session's: its events and its result change nothing but its panel.
        if let Some(notice) = self.bottom_pane.take_aside_event(event) {
            if let Some(notice) = notice {
                // Sent as it is: `add_to_history` would move the running calls to the history.
                self.app_event_tx.send(AppEvent::InsertHistoryCell(Box::new(history_cell::new_error_event(notice))));
            }
            self.request_redraw();
            return;
        }
        let kind = text("type");
        if matches!(kind.as_str(), "hello" | "session") {
            self.session_name = text("session");
            self.session_title = text("title");
            self.refresh_status_line();
        }
        match kind.as_str() {
            "hello" => self.on_hello(event),
            "manifest" => self.on_manifest(event),
            "wake" => self.on_turn_started(),
            "history" => self.replay_history(event.get("events").and_then(Value::as_array).map(Vec::as_slice).unwrap_or_default()),
            // A turn begun in another window of this session, or running when this one came.
            "user" if flag(event, "live") => {
                if !text("text").is_empty() {
                    self.add_to_history(history_cell::new_user_prompt(text("text")));
                }
                self.on_turn_started();
            }
            "user" if !text("text").is_empty() => self.add_to_history(history_cell::new_user_prompt(text("text"))),
            "reasoning_start" => self.set_status_header(strings().thinking.to_string()),
            "reasoning_chunk" => self.on_reasoning_chunk(&text("text"), flag(event, "append")),
            "reasoning_commit" => self.on_reasoning_commit(),
            "aside" if flag(event, "done") && !text("text").trim().is_empty() => self.set_status_header(text("text")),
            "stream_chunk" => self.on_stream_chunk(&text("text"), flag(event, "append")),
            "stream_commit" => self.on_stream_commit(&text("text")),
            "step" => self.on_step(event),
            "action_result" => self.on_action_result(event),
            "plan" => self.add_to_history(history_cell::TitledMarkdownCell::new(strings().plan_title.to_string(), text("markdown"))),
            "message" => self.on_message(&text("markdown"), &text("source")),
            "final" if !flag(event, "shown") => self.on_agent_message(text("message")),
            "error" => self.on_error(text("message")),
            "turn_end" => self.on_turn_end(),
            "task_state" => self.on_task_state(&text("state")),
            "usage" | "context" => self.on_context(event),
            "input_request" => crate::dialogs::open(self.app_event_tx.clone(), &mut self.bottom_pane, event),
            "input_closed" => self.bottom_pane.close_request(&text("request_id")),
            "command_result" => self.on_command_result(event),
            "session" => self.on_session(event),
            "session_title" if text("session") == self.session_name => {
                self.session_title = text("title");
                self.refresh_status_line();
            }
            "session_ended" => self.add_to_history(history_cell::new_warning_event(non_empty(text("closed_notice"), strings().session_closed))),
            "notice" => self.on_notice(&text("text"), &text("level")),
            "sandbox_notice" => self.add_to_history(history_cell::new_warning_event(text("note"))),
            "helper" => self.on_helper(event),
            "neighbors" => {
                let number = |key: &str| event.get(key).and_then(Value::as_u64).unwrap_or(0);
                self.nearby = crate::strings::nearby(number("count"), number("overlap"));
                self.refresh_status_line();
            }
            "neighbor_note" => {
                self.add_info(crate::strings::neighbor_note(&text("title"), &text("text"), flag(event, "late")), None);
            }
            "remembered" => self.on_remembered(&text("line_id"), &text("state"), &text("message"), &text("replaces")),
            "job_started" => self.on_job_started(event),
            "job_finished" => self.on_job_finished(event),
            "artifact" => self.add_info(strings().saved_file.replace("{name}", &text("name")), Some(text("path"))),
            "image_job" => self.on_image_job(event),
            _ => {}
        }
        self.request_redraw();
    }

    fn on_hello(&mut self, event: &Value) {
        // Applied every time: behind the native gateway a second hello can correct the first.
        let id = event.pointer("/models/smart").and_then(Value::as_str).unwrap_or("");
        let model = event.get("model_names").and_then(|names| names.get(id)).and_then(Value::as_str).unwrap_or(id);
        let effort = event.get("effort").and_then(Value::as_str).filter(|e| !e.is_empty() && *e != "false");
        self.model_label = match effort {
            Some(effort) => format!("{model} {effort}"),
            None => model.to_string(),
        };
        self.in_worktree = event.get("worktree").is_some_and(Value::is_object);
        self.refresh_status_line();
    }

    fn on_manifest(&mut self, manifest: &Value) {
        self.bottom_pane.set_commands(crate::slash_command::from_manifest(manifest));
        let problems = manifest.get("plugin_problems").and_then(Value::as_array).cloned().unwrap_or_default();
        for problem in problems.iter().filter_map(Value::as_str) {
            if self.plugin_problems_shown.iter().any(|shown| shown == problem) {
                continue;
            }
            self.plugin_problems_shown.push(problem.to_string());
            self.add_to_history(history_cell::new_warning_event(problem.to_string()));
        }
    }

    fn on_turn_started(&mut self) {
        self.turn_running = true;
        self.interrupted = false;
        self.bottom_pane.clear_ctrl_c_quit_hint();
        self.bottom_pane.set_task_running(true);
        self.set_status_header(strings().working.to_string());
        self.reasoning.clear();
    }

    fn on_reasoning_chunk(&mut self, text: &str, append: bool) {
        if !append {
            self.reasoning.clear();
        }
        self.reasoning.push_str(text);
        let header = extract_first_bold(&self.reasoning).unwrap_or_else(|| strings().thinking.to_string());
        self.set_status_header(header);
    }

    /// The whole thought goes to the transcript (Ctrl+T), as Codex keeps a
    /// reasoning summary there and not in the scrollback.
    fn on_reasoning_commit(&mut self) {
        let thought = std::mem::take(&mut self.reasoning);
        if !thought.trim().is_empty() {
            self.app_event_tx.send(AppEvent::InsertHistoryCell(Box::new(history_cell::ReasoningSummaryCell::new(thought, true))));
        }
        self.set_status_header(strings().working.to_string());
    }

    /// Before the answer streams, the calls go to the history.
    fn begin_answer(&mut self) {
        self.flush_active_cells(false);
    }

    fn on_stream_chunk(&mut self, text: &str, append: bool) {
        if self.interrupted {
            return;
        }
        let delta = if append {
            text.to_string()
        } else if let Some(more) = text.strip_prefix(self.streamed.as_str()) {
            more.to_string()
        } else {
            // A rewind: what reached the scrollback stays; the rest starts over.
            self.stream = None;
            self.streamed.clear();
            text.to_string()
        };
        if delta.is_empty() {
            return;
        }
        if self.stream.is_none() {
            self.begin_answer();
            let width = self.last_rendered_width.get().map(|w| w.saturating_sub(2));
            self.stream = Some(StreamController::new(width));
        }
        self.streamed.push_str(&delta);
        if let Some(stream) = self.stream.as_mut()
            && stream.push(&delta)
        {
            self.app_event_tx.send(AppEvent::StartCommitAnimation);
        }
    }

    fn on_stream_commit(&mut self, text: &str) {
        if self.interrupted {
            return;
        }
        if text.is_empty() {
            // Taken back: what did not reach the scrollback goes away.
            self.stream = None;
            self.streamed.clear();
            return;
        }
        if self.stream.is_none() {
            self.on_agent_message(text.to_string());
            return;
        }
        if let Some(more) = text.strip_prefix(self.streamed.as_str())
            && !more.is_empty()
            && let Some(stream) = self.stream.as_mut()
        {
            stream.push(more);
        }
        self.finish_stream();
    }

    fn finish_stream(&mut self) {
        self.streamed.clear();
        if let Some(mut stream) = self.stream.take()
            && let Some(cell) = stream.finalize()
        {
            self.app_event_tx.send(AppEvent::InsertHistoryCell(cell));
        }
        for cell in std::mem::take(&mut self.after_stream) {
            self.app_event_tx.send(AppEvent::InsertHistoryCell(Box::new(cell)));
        }
    }

    /// Periodic tick to commit at most one queued line to history with a small delay,
    /// animating the output.
    pub(crate) fn on_commit_tick(&mut self) {
        let Some(stream) = self.stream.as_mut() else { return };
        let (cell, is_idle) = stream.on_commit_tick();
        if let Some(cell) = cell {
            self.app_event_tx.send(AppEvent::InsertHistoryCell(cell));
        }
        if is_idle {
            self.app_event_tx.send(AppEvent::StopCommitAnimation);
        }
    }

    /// A whole answer that did not stream.
    fn on_agent_message(&mut self, message: String) {
        if message.trim().is_empty() {
            return;
        }
        self.finish_stream();
        self.begin_answer();
        self.app_event_tx.send(AppEvent::InsertHistoryCell(Box::new(history_cell::MarkdownMessageCell::new(message))));
    }

    fn on_message(&mut self, markdown: &str, source: &str) {
        if source == "notice" {
            self.add_info(markdown.trim().to_string(), None);
            return;
        }
        self.on_agent_message(markdown.to_string());
    }

    fn on_step(&mut self, event: &Value) {
        let words = event.get("user_message").and_then(Value::as_str).unwrap_or("");
        if !words.trim().is_empty() {
            self.on_agent_message(words.to_string());
        }
        // A step with no `tool` is the model's words only.
        let Some(tool) = event.get("tool") else { return };
        self.finish_stream();
        let call_id = calls::call_id(event);
        let label = calls::label(tool, crate::strings::russian());
        self.set_status_header(strings().working.to_string());
        match calls::classify(tool) {
            CallKind::Exec { command, parsed } => self.begin_exec(call_id, command, parsed),
            CallKind::Write => {
                self.write_labels.insert(call_id.clone(), label.clone());
                self.active.push(ActiveCell::Tool(ToolCallCell::new(call_id, label)));
            }
            CallKind::Tool => self.active.push(ActiveCell::Tool(ToolCallCell::new(call_id, label))),
        }
    }

    fn begin_exec(&mut self, call_id: String, command: Vec<String>, parsed: Vec<crate::parse_command::ParsedCommand>) {
        if let Some(ActiveCell::Exec(last)) = self.active.last_mut()
            && let Some(joined) = last.with_added_call(call_id.clone(), command.clone(), parsed.clone(), false)
        {
            *last = joined;
            return;
        }
        self.active.push(ActiveCell::Exec(new_active_exec_command(call_id, command, parsed, false)));
    }

    fn on_action_result(&mut self, event: &Value) {
        let call_id = calls::call_id(event);
        let ok = flag(event, "ok");
        let text = |key: &str| event.get(key).and_then(Value::as_str).unwrap_or("").to_string();
        let Some(index) = self.active.iter().position(|cell| cell.has_call(&call_id)) else { return };
        let write_label = self.write_labels.remove(&call_id);
        match &mut self.active[index] {
            ActiveCell::Exec(cell) => {
                let exit_code = event.get("exit_code").and_then(Value::as_i64).map_or(if ok { 0 } else { 1 }, |c| c as i32);
                let output = non_empty(text("output"), &text("summary"));
                let started = cell.iter_calls().find(|c| c.call_id == call_id).and_then(|c| c.start_time);
                let duration = started.map(|s| s.elapsed()).unwrap_or_default();
                let output = CommandOutput { exit_code, aggregated_output: output.clone(), formatted_output: output };
                cell.complete_call(&call_id, output, duration);
            }
            ActiveCell::Tool(cell) => {
                let patch = text("patch");
                if ok && write_label.is_some() && !patch.is_empty() {
                    self.active[index] = ActiveCell::Done(Box::new(patch_cell(&text("path"), &patch, &self.workspace)));
                } else {
                    let detail = non_empty(text("output"), &text("summary"));
                    cell.complete(if ok { Ok(detail) } else { Err(detail) });
                }
            }
            ActiveCell::Done(_) => {}
        }
        self.flush_finished_cells();
    }

    fn on_error(&mut self, message: String) {
        self.finish_stream();
        self.flush_active_cells(true);
        self.add_to_history(history_cell::new_error_event(message));
    }

    fn on_turn_end(&mut self) {
        self.finish_stream();
        self.flush_active_cells(true);
        if self.turn_running {
            // As the latest Codex: how long it worked and when, under the answer.
            let elapsed = self.bottom_pane.status_widget().map(StatusIndicatorWidget::elapsed_seconds);
            let finished = chrono::Local::now().format(strings().clock_format).to_string();
            self.add_to_history(history_cell::FinalMessageSeparator::new(elapsed, finished));
        }
        self.turn_running = false;
        self.interrupted = false;
        self.bottom_pane.set_task_running(false);
        self.pending_notification = Some(strings().working.to_string());
        self.maybe_send_next_queued();
    }

    fn on_task_state(&mut self, state: &str) {
        match state {
            "pause_requested" => self.set_status_header(strings().pausing.to_string()),
            "paused" => self.set_status_header(strings().paused.to_string()),
            _ => {}
        }
    }

    /// The footer's "N% context left" from the size of the last prompt.
    fn on_context(&mut self, event: &Value) {
        let tokens = event.get("context_tokens").and_then(Value::as_u64);
        let limit = event.get("context_limit").and_then(Value::as_u64).filter(|l| *l > 0);
        let (Some(tokens), Some(limit)) = (tokens, limit) else { return };
        let left = 100 - (tokens.min(limit) * 100 / limit) as i64;
        self.bottom_pane.set_context_window_percent(Some(left));
    }

    fn on_command_result(&mut self, event: &Value) {
        self.awaiting_command = false;
        if let Some(worktree) = event.pointer("/effects/worktree") {
            self.in_worktree = worktree.is_object();
            self.refresh_status_line();
        }
        if let Some(switch) = relaunch_switch(event) {
            // The program ends here; its words would only flash past.
            self.app_event_tx.send(AppEvent::Relaunch(switch.to_string()));
            return;
        }
        // Another session is another core: the window goes there, and this one works on.
        if let Some(open) = event.pointer("/effects/open") {
            self.app_event_tx.send(AppEvent::OpenSession(open.get("session").and_then(Value::as_str).map(str::to_string)));
            return;
        }
        if event.pointer("/effects/agents").and_then(Value::as_bool) == Some(true) {
            self.app_event_tx.send(AppEvent::ShowAgents);
            self.maybe_send_next_queued();
            return;
        }
        let message = event.get("message").and_then(Value::as_str).unwrap_or("");
        let shown = localized(message, strings().ru).trim().to_string();
        if !shown.is_empty() {
            if flag(event, "ok") {
                self.add_info(shown, None);
            } else {
                self.add_to_history(history_cell::new_error_event(shown));
            }
        }
        self.maybe_send_next_queued();
    }

    fn on_session(&mut self, event: &Value) {
        let name = event.get("session").and_then(Value::as_str).unwrap_or("");
        if flag(event, "closed") {
            let notice = event.get("closed_notice").and_then(Value::as_str).unwrap_or("").to_string();
            self.add_to_history(history_cell::new_warning_event(non_empty(notice, strings().session_closed)));
            return;
        }
        if !name.is_empty() {
            self.add_info(strings().session_now.replace("{name}", name), None);
        }
    }

    fn on_notice(&mut self, text: &str, level: &str) {
        match level {
            "warn" => self.add_to_history(history_cell::new_warning_event(text.to_string())),
            "error" => self.add_to_history(history_cell::new_error_event(text.to_string())),
            _ => self.add_info(text.to_string(), None),
        }
    }

    fn on_helper(&mut self, event: &Value) {
        let text = |key: &str| event.get(key).and_then(Value::as_str).unwrap_or("").to_string();
        let s = strings();
        match text("event").as_str() {
            "started" => self.add_info(s.helper_started.replace("{id}", &text("agent_id")).replace("{task}", &text("task")), None),
            "done" | "failed" | "stopped" => {
                let line = s
                    .helper_ended
                    .replace("{id}", &text("agent_id"))
                    .replace("{state}", &text("event"))
                    .replace("{summary}", &text("summary"));
                self.add_info(line, None);
            }
            _ => {}
        }
    }

    /// Taking a line back rewrites the very line in full screen; inline mode tells it anew, for what is in
    /// the scrollback stays. The line goes to the history without ending the running calls.
    fn on_remembered(&mut self, id: &str, state: &str, message: &str, replaces: &str) {
        if message.is_empty() {
            return;
        }
        let undone = state == "undone";
        if let Some(earlier) = self.remembered.remove(if undone { id } else { replaces }) {
            if undone && self.redraws_history {
                earlier.taken_back(message);
                return;
            }
            earlier.close();
        }
        let offered = !id.is_empty() && matches!(state, "kept" | "changed");
        let cell = RememberedCell::new(message, offered);
        if offered {
            self.remembered.insert(id.to_string(), cell.clone());
        }
        if self.stream.is_some() {
            self.after_stream.push(cell);
            return;
        }
        self.app_event_tx.send(AppEvent::InsertHistoryCell(Box::new(cell)));
    }

    fn on_job_started(&mut self, event: &Value) {
        let purpose = event.get("purpose").and_then(Value::as_str).unwrap_or("").to_string();
        let command = event
            .get("command")
            .and_then(Value::as_array)
            .map(|argv| argv.iter().filter_map(Value::as_str).collect::<Vec<_>>().join(" "))
            .unwrap_or_default();
        self.add_info(strings().job_started.replace("{what}", &non_empty(purpose, &command)), None);
    }

    fn on_job_finished(&mut self, event: &Value) {
        let text = |key: &str| event.get(key).and_then(Value::as_str).unwrap_or("").to_string();
        let line = strings().job_finished.replace("{id}", &text("job_id")).replace("{status}", &text("status"));
        self.add_info(line, None);
    }

    fn on_image_job(&mut self, event: &Value) {
        let text = |key: &str| event.get(key).and_then(Value::as_str).unwrap_or("").to_string();
        match text("state").as_str() {
            "generating" => self.add_info(strings().drawing.replace("{name}", &text("name")), None),
            "failed" => self.add_to_history(history_cell::new_error_event(text("error"))),
            _ => {}
        }
    }

    fn add_info(&mut self, message: String, hint: Option<String>) {
        if message.is_empty() {
            return;
        }
        self.add_to_history(history_cell::new_info_event(message, hint.filter(|h| !h.is_empty())));
    }

    /// The core stopped: the turn cannot finish, and the person should know why.
    pub(crate) fn on_core_gone(&mut self, why: &str, log: &std::path::Path) {
        self.finish_stream();
        self.flush_active_cells(true);
        self.turn_running = false;
        self.awaiting_command = false;
        self.bottom_pane.set_task_running(false);
        self.bottom_pane.aside.abandon(&strings().core_gone.replace("{why}", why));
        let hint = strings().core_log.replace("{path}", &log.display().to_string());
        self.add_to_history(history_cell::new_error_event(strings().core_gone.replace("{why}", why)));
        self.add_info(hint, None);
    }

    // --- Drawing ---

    fn as_renderable(&self) -> RenderableItem<'_> {
        let mut flex = FlexRenderable::new();
        // Room for the thinking squirrel's bubble, above the input.
        let bubble_rows = self.pet_rows();
        if bubble_rows > 0 {
            let blank: Vec<ratatui::text::Line<'static>> = vec![ratatui::text::Line::default(); bubble_rows as usize];
            flex.push(0, RenderableItem::Owned(Box::new(ratatui::widgets::Paragraph::new(blank))));
        }
        for cell in &self.active {
            flex.push(1, RenderableItem::Borrowed(cell).inset(Insets::tlbr(1, 0, 0, 0)));
        }
        flex.push(0, RenderableItem::Borrowed(&self.bottom_pane).inset(Insets::tlbr(1, 0, 0, 0)));
        RenderableItem::Owned(Box::new(flex))
    }
}

impl Renderable for Chat {
    fn render(&self, area: Rect, buf: &mut Buffer) {
        self.as_renderable().render(area, buf);
        if let Some(pet) = self.pet.as_ref().filter(|_| self.bottom_pane.no_modal_or_popup_active()) {
            pet.render_over(area, buf);
        }
        self.last_rendered_width.set(Some(area.width as usize));
    }

    fn desired_height(&self, width: u16) -> u16 {
        self.as_renderable().desired_height(width)
    }

    fn cursor_pos(&self, area: Rect) -> Option<(u16, u16)> {
        self.as_renderable().cursor_pos(area)
    }
}

/// The latest Codex's default status line: the model with its effort, the
/// folder, the session's title; what is not known yet is left out.
fn status_line(model: &str, workspace: &std::path::Path, place: &str, title: &str, nearby: &str) -> Option<ratatui::text::Line<'static>> {
    use crate::bottom_pane::status_line_style::{StatusLineAccent, status_line_from_segments};
    let folder = match crate::exec_command::relativize_to_home(workspace) {
        Some(rel) if rel.as_os_str().is_empty() => "~".to_string(),
        Some(rel) => format!("~{}{}", std::path::MAIN_SEPARATOR, rel.display()),
        None => workspace.display().to_string(),
    };
    status_line_from_segments([
        (StatusLineAccent::Model, model.to_string()),
        (StatusLineAccent::Path, folder),
        (StatusLineAccent::Path, place.to_string()),
        (StatusLineAccent::Thread, title.to_string()),
        (StatusLineAccent::Model, nearby.to_string()),
    ])
}

/// What the core asks the launcher to start again with: `effects.restart.switch` (`/restart`) or
/// `effects.relaunch.switch` (another machine or folder).
fn relaunch_switch(event: &Value) -> Option<&str> {
    let effects = event.get("effects")?;
    ["restart", "relaunch"]
        .iter()
        .filter_map(|key| effects.get(key)?.get("switch")?.as_str())
        .find(|switch| !switch.is_empty())
}

fn flag(event: &Value, key: &str) -> bool {
    event.get(key).and_then(Value::as_bool).unwrap_or(false)
}

fn non_empty(text: String, otherwise: &str) -> String {
    if text.trim().is_empty() { otherwise.to_string() } else { text }
}

/// A write's diff as Codex shows an applied patch.
fn patch_cell(path: &str, patch: &str, workspace: &std::path::Path) -> history_cell::PatchHistoryCell {
    let change = FileChange::from_kvist_patch(path, patch);
    history_cell::new_patch_event(HashMap::from([(PathBuf::from(path), change)]), workspace)
}

/// The first `**bold**` run of a thought, which Codex shows as the status.
fn extract_first_bold(s: &str) -> Option<String> {
    let start = s.find("**")? + 2;
    let end = s[start..].find("**")? + start;
    let inner = s[start..end].trim();
    (!inner.is_empty()).then(|| inner.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_first_bold_run_of_a_thought_is_its_title() {
        assert_eq!(extract_first_bold("**Reading the parser** then more").as_deref(), Some("Reading the parser"));
        assert_eq!(extract_first_bold("no title yet **half"), None);
        assert_eq!(extract_first_bold("****"), None);
    }

    #[test]
    fn the_status_line_ends_with_the_neighbors() {
        let text = |nearby: &str| -> String {
            let line = status_line("m", std::path::Path::new("/w"), "", "title", nearby).unwrap();
            line.spans.iter().map(|s| s.content.as_ref()).collect()
        };
        let nearby = crate::strings::nearby(3, 1);
        assert!(nearby.contains('3') && text(&nearby).ends_with(&nearby), "{}", text(&nearby));
        assert!(text(&crate::strings::nearby(0, 0)).ends_with("title"));
    }

    #[test]
    fn a_kvist_patch_becomes_a_diff_with_its_line_counts() {
        let cell = patch_cell("src/a.py", "@@ -1 +1,2 @@\n-x\n+y\n+z", std::path::Path::new("/w"));
        let lines: Vec<String> = cell
            .display_lines(80)
            .iter()
            .map(|l| l.spans.iter().map(|s| s.content.as_ref()).collect())
            .collect();
        assert!(lines[0].contains("src/a.py") && lines[0].contains("+2") && lines[0].contains("-1"), "{lines:?}");
        assert!(lines.iter().any(|l| l.contains('z')), "the added line is shown: {lines:?}");
    }

    #[test]
    fn a_new_file_is_added_not_edited() {
        // As kernel/sandbox/executor.py's unified_patch writes a new file.
        let patch = "--- /dev/null\n+++ b/b.py\n@@ -0,0 +1,2 @@\n+one\n+two";
        let lines: Vec<String> = patch_cell("b.py", patch, std::path::Path::new("/w"))
            .display_lines(80)
            .iter()
            .map(|l| l.spans.iter().map(|s| s.content.as_ref()).collect())
            .collect();
        assert!(lines[0].contains(strings().added) && lines[0].contains("+2"), "{lines:?}");
        assert!(lines.iter().any(|l| l.contains("one")) && !lines.iter().any(|l| l.contains("b/b.py")), "{lines:?}");
    }

    #[test]
    fn a_step_without_a_tool_draws_no_card_and_a_skill_call_reads_skill_name_target() {
        use crate::history_cell::HistoryCell;
        let (tx, _rx) = tokio::sync::mpsc::unbounded_channel();
        let mut chat = Chat::new(AppEventSender::new(tx), FrameRequester::detached(), false, false, PathBuf::from("/w"), false);
        chat.on_core_event(&json!({"type": "step", "call_id": "c0", "user_message": "Done."}));
        assert!(chat.active.is_empty(), "the model's words only: no card");
        chat.on_core_event(&json!({"type": "step", "call_id": "c1", "tool": {"kind": "skill",
            "name": {"en": "Open page", "ru": "Открытие страницы"}, "skill": {"en": "Browser", "ru": "Браузер"},
            "target": "https://x.org", "input": {}}}));
        let ActiveCell::Tool(cell) = &chat.active[0] else { panic!("a tool cell") };
        let text: String = cell.display_lines(80).iter().flat_map(|l| l.spans.iter().map(|s| s.content.to_string())).collect();
        let expected = if crate::strings::russian() { "Браузер · Открытие страницы https://x.org" } else { "Browser · Open page https://x.org" };
        assert!(text.contains(expected), "{text:?}");
    }

    #[test]
    fn titles_follow_only_the_active_session() {
        let (tx, _rx) = tokio::sync::mpsc::unbounded_channel();
        let mut chat = Chat::new(AppEventSender::new(tx), FrameRequester::detached(), false, false, PathBuf::from("/w"), false);
        chat.on_core_event(&json!({"type":"session", "session":"one", "title":"First"}));
        assert_eq!(chat.session_title, "First");
        chat.on_core_event(&json!({"type":"session_title", "session":"one", "title":"Updated"}));
        assert_eq!(chat.session_title, "Updated");
        chat.on_core_event(&json!({"type":"session", "session":"two", "title":"Second"}));
        chat.on_core_event(&json!({"type":"session_title", "session":"one", "title":"Late"}));
        assert_eq!(chat.session_title, "Second");
    }

    /// Every goal waits for this question on a folder whose `.kvist` is not Kvist's own: the early hello has no
    /// session, the confirm can be answered, and the `session` event after it names the real one.
    #[test]
    fn a_foreign_state_question_is_answered_and_the_session_arrives_after_it() {
        use crate::app_event::AppEvent;
        use crossterm::event::{KeyCode, KeyEvent, KeyModifiers};
        let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel();
        let mut chat = Chat::new(AppEventSender::new(tx), FrameRequester::detached(), false, false, PathBuf::from("/w"), false);
        chat.on_core_event(&json!({"type": "hello", "protocol_version": 1, "session": "", "has_checkpoint": false,
            "state_pending": true, "models": {"smart": "m"}, "commands": ["new", "resume"]}));
        chat.on_core_event(&json!({"type": "input_request", "request_id": "q", "kind": "confirm", "purpose": "foreign_state",
            "title": "Foreign history", "body": "Keep it?"}));
        assert!(!chat.bottom_pane.no_modal_or_popup_active(), "the question is on screen");
        chat.handle_key_event(KeyEvent::new(KeyCode::Char('y'), KeyModifiers::NONE));
        let mut answers = Vec::new();
        while let Ok(event) = rx.try_recv() {
            if let AppEvent::SendToCore(value) = event {
                answers.push(value);
            }
        }
        assert_eq!(answers, [json!({"request_id": "q", "approved": true, "remember": false})]);
        assert!(chat.bottom_pane.no_modal_or_popup_active());
        chat.on_core_event(&json!({"type": "manifest", "commands": []}));
        chat.on_core_event(&json!({"type": "session", "session": "real-1", "has_checkpoint": false}));
        assert!(!chat.turn_running);
    }

    /// Behind the native gateway the core's own `hello` and `manifest` can follow the early ones (docs/UI_API.md).
    #[test]
    fn a_second_hello_corrects_the_model_and_a_second_manifest_repeats_no_problem() {
        let (tx, _rx) = tokio::sync::mpsc::unbounded_channel();
        let mut chat = Chat::new(AppEventSender::new(tx), FrameRequester::detached(), false, false, PathBuf::from("/w"), false);
        chat.on_core_event(&json!({"type": "hello", "protocol_version": 1, "session": "s", "models": {"smart": "m"}}));
        assert_eq!(chat.model_label, "m");
        chat.on_core_event(&json!({"type": "hello", "protocol_version": 1, "session": "s", "models": {"smart": "n"}, "effort": "high"}));
        assert_eq!((chat.model_label.as_str(), chat.session_name.as_str()), ("n high", "s"));
        chat.on_core_event(&json!({"type": "hello", "protocol_version": 1, "session": "s", "models": {"smart": "gpt-6-sol"}, "model_names": {"gpt-6-sol": "GPT-6 Sol"}}));
        assert_eq!(chat.model_label, "GPT-6 Sol");
        chat.on_core_event(&json!({"type": "manifest", "plugin_problems": ["a: broken"]}));
        chat.on_core_event(&json!({"type": "manifest", "plugin_problems": ["a: broken", "b: broken"]}));
        assert_eq!(chat.plugin_problems_shown, ["a: broken", "b: broken"]);
    }

    #[test]
    fn a_relaunch_effect_asks_the_app_to_leave_with_its_switch() {
        use crate::app_event::AppEvent;
        let restart = json!({"type": "command_result", "name": "restart", "ok": true, "message": "bye",
            "effects": {"restart": {"switch": "@restart\twork"}}});
        let relaunch = json!({"type": "command_result", "ok": true, "effects": {"relaunch": {"switch": "@machine\tw\t/srv\t"}}});
        let empty = json!({"type": "command_result", "ok": true, "effects": {"restart": {"switch": ""}}});
        assert_eq!(relaunch_switch(&restart), Some("@restart\twork"));
        assert_eq!(relaunch_switch(&relaunch), Some("@machine\tw\t/srv\t"));
        assert_eq!(relaunch_switch(&empty), None);
        let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel();
        let mut chat = Chat::new(AppEventSender::new(tx), FrameRequester::detached(), false, false, PathBuf::from("/w"), false);
        while rx.try_recv().is_ok() {}
        chat.on_core_event(&restart);
        let mut sent = Vec::new();
        while let Ok(event) = rx.try_recv() {
            match event {
                AppEvent::Relaunch(switch) => sent.push(switch),
                AppEvent::InsertHistoryCell(_) => panic!("the farewell text must not be drawn"),
                _ => {}
            }
        }
        assert_eq!(sent, ["@restart\twork"]);
    }

    use crate::app_event::AppEvent;

    type Events = tokio::sync::mpsc::UnboundedReceiver<AppEvent>;

    fn chat_of(full_screen: bool) -> (Chat, Events) {
        let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel();
        let chat = Chat::new(AppEventSender::new(tx), FrameRequester::detached(), false, full_screen, PathBuf::from("/w"), false);
        while rx.try_recv().is_ok() {}
        (chat, rx)
    }

    fn inserted(rx: &mut Events) -> Vec<Box<dyn HistoryCell>> {
        let mut cells = Vec::new();
        while let Ok(event) = rx.try_recv() {
            if let AppEvent::InsertHistoryCell(cell) = event {
                cells.push(cell);
            }
        }
        cells
    }

    fn words(cell: &dyn HistoryCell, width: u16) -> String {
        let lines = cell.display_lines(width);
        lines.iter().map(|l| l.spans.iter().map(|s| s.content.as_ref()).collect::<String>()).collect::<Vec<_>>().join("\n")
    }

    fn shown(rx: &mut Events) -> Vec<String> {
        inserted(rx).iter().map(|cell| words(cell.as_ref(), 80)).collect()
    }

    fn remembered(id: &str, state: &str, message: &str) -> Value {
        json!({"type": "remembered", "line_id": id, "state": state, "text": "t", "quote": "q", "everywhere": false, "message": message})
    }

    #[test]
    fn full_screen_rewrites_the_line_that_was_taken_back() {
        let (mut chat, mut rx) = chat_of(true);
        chat.on_core_event(&remembered("w_1", "kept", "noted: full paths"));
        let cells = inserted(&mut rx);
        assert_eq!(cells.len(), 1);
        assert_eq!(words(cells[0].as_ref(), 80), "✓ noted: full paths · /memory undo");
        chat.on_core_event(&remembered("w_1", "undone", "forgot: full paths"));
        assert!(shown(&mut rx).is_empty(), "no second line");
        assert_eq!(words(cells[0].as_ref(), 80), "✓ forgot: full paths");
    }

    #[test]
    fn inline_mode_tells_a_taken_back_line_anew_and_a_line_not_on_screen_plainly() {
        let (mut chat, mut rx) = chat_of(false);
        chat.on_core_event(&remembered("w_1", "kept", "noted: a\u{1b}[2J"));
        assert_eq!(shown(&mut rx), ["✓ noted: a [2J · /memory undo"], "no control character reaches the terminal");
        chat.on_core_event(&remembered("w_1", "undone", "forgot: a"));
        assert_eq!(shown(&mut rx), ["✓ forgot: a"]);
        chat.on_core_event(&remembered("w_9", "undone", "forgot: b"));
        assert_eq!(shown(&mut rx), ["✓ forgot: b"]);
    }

    #[test]
    fn a_line_that_was_replaced_stops_offering_to_be_taken_back() {
        let (mut chat, mut rx) = chat_of(true);
        chat.on_core_event(&remembered("w_1", "kept", "noted: a"));
        let first = inserted(&mut rx);
        chat.on_core_event(&json!({"type": "remembered", "line_id": "w_2", "state": "changed", "message": "changed: b", "replaces": "w_1"}));
        assert_eq!(words(first[0].as_ref(), 80), "✓ noted: a");
        assert_eq!(shown(&mut rx), ["✓ changed: b · /memory undo"]);
    }

    #[test]
    fn a_remembered_line_waits_for_the_streamed_answer_and_leaves_running_calls_running() {
        let (mut chat, mut rx) = chat_of(false);
        chat.on_core_event(&json!({"type": "step", "step": 1, "call_id": "c1", "user_message": "",
            "tool": {"kind": "terminal", "name": {"en": "Terminal", "ru": "Терминал"}, "target": "ls", "purpose": "list", "input": {"command": "ls"}}}));
        chat.on_core_event(&remembered("w_1", "kept", "noted: a"));
        assert_eq!(shown(&mut rx), ["✓ noted: a · /memory undo"]);
        assert_eq!(chat.active.len(), 1, "the command still waits for its result");

        chat.on_core_event(&json!({"type": "stream_chunk", "text": "Done", "append": true}));
        inserted(&mut rx);
        chat.on_core_event(&remembered("w_2", "kept", "noted: b"));
        assert!(shown(&mut rx).is_empty());
        chat.on_core_event(&json!({"type": "stream_commit", "text": "Done"}));
        let after = shown(&mut rx);
        assert!(after[0].contains("Done"), "{after:?}");
        assert_eq!(after.last().unwrap(), "✓ noted: b · /memory undo");
    }

    // -- /btw, asked beside the work --

    fn press(chat: &mut Chat, code: crossterm::event::KeyCode) {
        chat.handle_key_event(KeyEvent::new(code, crossterm::event::KeyModifiers::NONE));
    }

    /// A turn is running and the core serves `/btw`.
    fn working_chat() -> (Chat, Events) {
        let (mut chat, mut rx) = chat_of(false);
        chat.on_core_event(&json!({"type": "manifest", "slash_commands": [{"name": "btw", "description": "Ask how the work goes", "via": "core"}]}));
        chat.on_core_event(&json!({"type": "wake"}));
        while rx.try_recv().is_ok() {}
        (chat, rx)
    }

    fn type_line(chat: &mut Chat, line: &str) {
        chat.handle_paste(line.to_string());
        press(chat, crossterm::event::KeyCode::Enter);
    }

    /// What went to the core, and how many cells to the conversation.
    fn sent(rx: &mut Events) -> (Vec<Value>, usize) {
        let (mut messages, mut cells) = (Vec::new(), 0);
        while let Ok(event) = rx.try_recv() {
            match event {
                AppEvent::SendToCore(message) => messages.push(message),
                AppEvent::InsertHistoryCell(_) => cells += 1,
                _ => {}
            }
        }
        (messages, cells)
    }

    fn btw_event(chat: &mut Chat, id: &str, state: &str, text: &str) {
        chat.on_core_event(&json!({"type": "btw", "btw_id": id, "question": "q", "state": state, "text": text}));
    }

    /// The composer's place and what is above it, as drawn.
    fn frame(chat: &Chat, width: u16) -> String {
        let area = Rect::new(0, 0, width, chat.desired_height(width));
        let mut buf = Buffer::empty(area);
        chat.render(area, &mut buf);
        let row = |y| (0..width).map(|x| buf[(x, y)].symbol()).collect::<String>().trim_end().to_string();
        (0..area.height).map(row).collect::<Vec<_>>().join("\n")
    }

    #[test]
    fn a_question_during_a_turn_opens_a_panel_and_leaves_the_turn_alone() {
        let (mut chat, mut rx) = working_chat();
        assert!(frame(&chat, 80).contains("to interrupt"));
        type_line(&mut chat, "/btw how is  it going");
        assert_eq!(sent(&mut rx), (vec![json!({"type": "command", "name": "btw", "args": ["how is  it going"]})], 0));
        assert!(chat.turn_running && chat.queued.is_empty() && !chat.awaiting_command);
        let asking = frame(&chat, 80);
        assert!(asking.contains("/btw how is  it going") && asking.contains(strings().thinking), "{asking}");
        assert!(!asking.contains(strings().placeholder) && !asking.contains("to interrupt"), "{asking}");

        btw_event(&mut chat, "a", "started", "");
        btw_event(&mut chat, "a", "delta", "I am reading **the parser**");
        chat.awaiting_command = true;
        chat.on_core_event(&json!({"type": "command_result", "name": "btw", "ok": true, "message": "I am reading", "effects": {"btw_id": "a"}}));
        assert!(chat.awaiting_command && chat.turn_running, "nothing else is unlocked");
        assert_eq!(sent(&mut rx), (vec![], 0), "the answer is no part of the conversation");
        let shown = frame(&chat, 80);
        println!("{shown}");
        assert!(shown.contains("I am reading the parser") && shown.contains(strings().btw_close), "{shown}");
    }

    #[test]
    fn esc_and_ctrl_c_close_the_panel_stop_the_answer_and_not_the_turn() {
        let (mut chat, mut rx) = working_chat();
        for close in [true, false] {
            type_line(&mut chat, "/btw status");
            btw_event(&mut chat, "a", "started", "");
            press(&mut chat, crossterm::event::KeyCode::Char('x'));
            sent(&mut rx);
            if close {
                press(&mut chat, crossterm::event::KeyCode::Esc);
            } else {
                assert!(!chat.on_ctrl_c());
            }
            assert_eq!(sent(&mut rx), (vec![json!({"type": "btw_stop", "btw_id": "a"})], 0));
            assert!(!chat.bottom_pane.aside.is_open() && chat.turn_running && !chat.interrupted);
            let after = frame(&chat, 80);
            assert!(after.contains("to interrupt") && !after.contains("/btw status"), "{after}");
        }
    }

    #[test]
    fn a_dialog_of_the_turn_comes_before_the_panel_and_the_panel_after_it() {
        let (mut chat, mut rx) = working_chat();
        type_line(&mut chat, "/btw status");
        sent(&mut rx);
        chat.on_core_event(&json!({"type": "input_request", "request_id": "r", "kind": "confirm", "title": "Run it?", "body": "rm x"}));
        let asked = frame(&chat, 80);
        assert!(asked.contains("Run it?") && !asked.contains("/btw status"), "{asked}");
        press(&mut chat, crossterm::event::KeyCode::Char('y'));
        assert_eq!(sent(&mut rx).0, [json!({"request_id": "r", "approved": true, "remember": false})]);
        assert!(frame(&chat, 80).contains("/btw status"));
    }

    #[test]
    fn a_long_answer_scrolls_inside_the_panel_and_c_copies_the_whole_of_it() {
        let (mut chat, _rx) = working_chat();
        chat.bottom_pane.aside.set_screen_rows(30);
        // A test must not write the person's clipboard: this one only says what it was given.
        chat.bottom_pane.aside.set_copy(|text| Err(format!("{} lines", text.lines().count())));
        type_line(&mut chat, "/btw status");
        btw_event(&mut chat, "a", "started", "");
        let answer: String = (1..=60).map(|n| format!("- line {n}\n")).collect();
        btw_event(&mut chat, "a", "done", &answer);
        assert_eq!(chat.bottom_pane.aside.desired_height(80), 30 * 3 / 5);
        let top = frame(&chat, 80);
        assert!(top.contains("line 1") && !top.contains("line 60") && top.contains(strings().btw_scroll), "{top}");
        press(&mut chat, crossterm::event::KeyCode::PageDown);
        press(&mut chat, crossterm::event::KeyCode::Down);
        let lower = frame(&chat, 80);
        assert!(lower.contains("line 12") && !lower.contains("line 1\n"), "{lower}");
        for _ in 0..9 {
            press(&mut chat, crossterm::event::KeyCode::PageDown);
        }
        assert!(frame(&chat, 80).contains("line 60"), "the end is the last row");
        press(&mut chat, crossterm::event::KeyCode::Char('c'));
        assert!(frame(&chat, 80).contains("60 lines · esc"), "what the copy said takes the key's place");
        for (width, rows) in [(20, 8), (9, 4), (4, 1)] {
            chat.bottom_pane.aside.set_screen_rows(rows);
            frame(&chat, width);
        }
    }

    #[test]
    fn a_bare_btw_waits_for_its_question_and_a_failure_before_an_answer_is_a_notice() {
        let (mut chat, mut rx) = working_chat();
        type_line(&mut chat, "/btw");
        assert_eq!(sent(&mut rx), (vec![], 0));
        assert!(!chat.bottom_pane.aside.is_open() && frame(&chat, 80).contains("› /btw"));
        type_line(&mut chat, "done?");
        assert_eq!(sent(&mut rx).0, [json!({"type": "command", "name": "btw", "args": ["done?"]})], "the caret was after the space");
        chat.on_core_event(&json!({"type": "command_result", "name": "btw", "ok": false, "message": "Not installed. / Не установлена.", "effects": {}}));
        assert!(!chat.bottom_pane.aside.is_open() && chat.turn_running);
        let told = shown(&mut rx);
        let words = crate::core::localized("Not installed. / Не установлена.", strings().ru);
        assert!(told.len() == 1 && told[0].contains(&words), "{told:?}");
    }

    #[test]
    fn a_narrow_window_wraps_the_remembered_line_under_its_text() {
        let cell = RememberedCell::new("noted: write the full path", true);
        let rows = words(&cell, 20);
        assert!(rows.lines().skip(1).all(|row| row.starts_with("  ")), "{rows}");
        assert!(rows.lines().all(|row| row.chars().count() <= 20), "{rows}");
        assert!(rows.replace("\n  ", " ").ends_with("path · /memory undo"), "{rows}");
    }

    #[test]
    fn a_replayed_journal_draws_the_conversation_once_and_leaves_the_chat_idle() {
        use crate::app_event::AppEvent;
        let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel();
        let mut chat = Chat::new(AppEventSender::new(tx), FrameRequester::detached(), false, false, PathBuf::from("/w"), false);
        while rx.try_recv().is_ok() {}
        chat.replay_history(&[
            json!({"type": "user", "text": "hi"}),
            json!({"type": "stream_commit", "text": "hello"}),
            json!({"type": "final", "message": "hello", "outcome": "done"}),
            json!({"type": "turn_end"}),
        ]);
        let mut cells = 0;
        let mut sent = false;
        while let Ok(event) = rx.try_recv() {
            match event {
                AppEvent::InsertHistoryCell(_) => cells += 1,
                AppEvent::SendToCore(_) => sent = true,
                _ => {}
            }
        }
        assert_eq!(cells, 2, "the question and the answer, once");
        assert!(!sent && !chat.turn_running && chat.take_notification().is_none());
    }
}
