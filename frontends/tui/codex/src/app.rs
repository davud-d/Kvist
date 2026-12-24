// The app: Codex's event loop (codex-rs/tui/src/app.rs, rust-v0.57.0,
// Apache-2.0) around the Kvist core. Three streams meet here: the terminal's
// events, the widgets' requests and the core's events.
//
// Inline mode is Codex's own design: finished cells are written into the
// terminal's scrollback above a small viewport, so it works in any terminal.
// Full-screen mode keeps the conversation on the alternate screen in Codex's
// pager view, scrolled with the wheel and PgUp/PgDn; kitty and Ghostty give it
// the keyboard protocol (Shift+Enter), synchronized output and notifications.

use std::io;
use std::path::Path;
use std::path::PathBuf;
use std::sync::Arc;
use std::sync::atomic::AtomicBool;
use std::sync::atomic::Ordering;
use std::thread;
use std::time::Duration;

use crossterm::event::KeyCode;
use crossterm::event::KeyEvent;
use crossterm::event::KeyEventKind;
use crossterm::event::KeyModifiers;
use ratatui::layout::Rect;
use ratatui::style::Stylize;
use ratatui::text::Line;
use ratatui::widgets::WidgetRef;
use tokio::select;
use tokio::sync::mpsc::UnboundedReceiver;
use tokio::sync::mpsc::unbounded_channel;
use tokio_stream::StreamExt;

use crate::agents::AgentsScreen;
use crate::agents::Wish;
use crate::app_event::AppEvent;
use crate::app_event_sender::AppEventSender;
use crate::bottom_pane::SelectionItem;
use crate::bottom_pane::SelectionViewParams;
use crate::chat::Chat;
use crate::chat::Local;
use crate::core::AgentsLink;
use crate::core::Core;
use crate::core::Message;
use crate::history_cell::HistoryCell;
use crate::pager_overlay::ConversationView;
use crate::pager_overlay::Overlay;
use crate::render::renderable::Renderable;
use crate::strings::strings;
use crate::tui;
use crate::tui::Tui;
use crate::tui::TuiEvent;

/// Exit code that tells the launcher to start the interface named in `KVIST_SWITCH_FILE`.
const SWITCH_FRONTEND: u8 = 64;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Mode {
    Inline,
    Full,
}

impl Mode {
    /// The launcher's name for this interface (`kvist --frontend …`).
    fn frontend(self) -> &'static str {
        match self {
            Mode::Inline => "codex",
            Mode::Full => "codex-full",
        }
    }
}

pub async fn run(mode: Mode, workspace: &Path, session: Option<&str>) -> io::Result<u8> {
    let argv = crate::core::command(std::env::var("KVIST_CORE_CMD").ok().as_deref()).map_err(io::Error::other)?;
    // Before the terminal changes, so a core that cannot start says so plainly.
    let (core, core_rx) = Core::spawn(&argv, workspace, session)?;
    core.request_input_history();
    let terminal = tui::init(mode == Mode::Full)?;
    let pet_shown = crate::mascot::shown();
    if pet_shown {
        // Before the event reader starts, as the colour probe; a terminal that
        // cannot take them shows nothing worse than empty cells.
        crate::mascot::upload_pictures(&mut std::io::stdout())?;
    }
    let mut tui = Tui::new(terminal);
    let result = App::run(&mut tui, argv, core, core_rx, mode, workspace.to_path_buf(), pet_shown).await;
    if mode == Mode::Inline {
        // The composer leaves; the conversation stays in the scrollback.
        let _ = tui.terminal.clear();
    }
    tui::restore_after_run()?;
    result
}

/// The launcher's request after a core-initiated start again: this interface's name, the folder
/// (empty: the launcher's), then the core's `switch` (docs/UI_API.md §8g).
fn switch_request(mode: Mode, folder: &str, switch: &str) -> String {
    format!("{}\n{folder}\n{switch}", mode.frontend())
}

struct App {
    mode: Mode,
    argv: Vec<String>,
    /// The folder of the session on the screen; the list of sessions can lead to another.
    workspace: PathBuf,
    pet_shown: bool,
    /// The list of sessions over everything else, while it is open.
    agents: Option<AgentsScreen>,
    /// The events of a core or a list that was just started, for the loop to listen to.
    next_core: Option<UnboundedReceiver<Message>>,
    next_agents: Option<UnboundedReceiver<serde_json::Value>>,
    chat: Chat,
    core: Core,
    core_alive: bool,
    app_event_tx: AppEventSender,
    transcript_cells: Vec<Arc<dyn HistoryCell>>,
    overlay: Option<Overlay>,
    /// Lines that reach the scrollback once the overlay closes (inline mode).
    deferred_history_lines: Vec<Line<'static>>,
    has_emitted_history_lines: bool,
    conversation: ConversationView,
    commit_anim_running: Arc<AtomicBool>,
    exit_code: Option<u8>,
}

impl App {
    async fn run(
        tui: &mut Tui,
        argv: Vec<String>,
        core: Core,
        mut core_rx: UnboundedReceiver<Message>,
        mode: Mode,
        workspace: PathBuf,
        pet_shown: bool,
    ) -> io::Result<u8> {
        let (tx, mut app_event_rx) = unbounded_channel();
        let app_event_tx = AppEventSender::new(tx);
        let chat = Chat::new(
            app_event_tx.clone(),
            tui.frame_requester(),
            tui.enhanced_keys_supported(),
            mode == Mode::Full,
            workspace.clone(),
            pet_shown,
        );
        let mut app = App {
            mode,
            argv,
            workspace,
            pet_shown,
            agents: None,
            next_core: None,
            next_agents: None,
            chat,
            core,
            core_alive: true,
            app_event_tx,
            transcript_cells: Vec::new(),
            overlay: None,
            deferred_history_lines: Vec::new(),
            has_emitted_history_lines: false,
            conversation: ConversationView::new(),
            commit_anim_running: Arc::new(AtomicBool::new(false)),
            exit_code: None,
        };

        let tui_events = tui.event_stream();
        tokio::pin!(tui_events);
        tui.frame_requester().schedule_frame();

        let mut agents_rx: Option<UnboundedReceiver<serde_json::Value>> = None;
        while app.exit_code.is_none() {
            if let Some(next) = app.next_core.take() {
                core_rx = next;
            }
            if let Some(next) = app.next_agents.take() {
                agents_rx = Some(next);
            }
            select! {
                event = next_of(&mut agents_rx) => match (event, app.agents.as_mut()) {
                    (Some(event), Some(agents)) => agents.on_event(&event),
                    (None, agents) => {
                        agents_rx = None;
                        if let Some(agents) = agents {
                            agents.on_gone();
                        }
                    }
                    (Some(_), None) => {}
                },
                Some(event) = app_event_rx.recv() => app.handle_event(tui, event)?,
                Some(event) = tui_events.next() => app.handle_tui_event(tui, event)?,
                Some(message) = core_rx.recv() => app.handle_core_message(message),
            }
        }
        app.commit_anim_running.store(false, Ordering::Release);
        Ok(app.exit_code.unwrap_or(0))
    }

    fn handle_core_message(&mut self, message: Message) {
        match message {
            Message::Event(event) => self.chat.on_core_event(&event),
            Message::History(events) => self.chat.replay_history(&events),
            Message::InputHistory(entries) => self.chat.bottom_pane().set_persistent_history(entries),
            Message::Gone(why) => {
                if self.core_alive {
                    self.core_alive = false;
                    self.chat.on_core_gone(&why, &self.core.log);
                }
            }
        }
    }

    fn handle_event(&mut self, tui: &mut Tui, event: AppEvent) -> io::Result<()> {
        match event {
            AppEvent::InsertHistoryCell(cell) => self.insert_history_cell(tui, cell),
            AppEvent::SendToCore(message) => self.send_to_core(&message),
            AppEvent::RememberInput(text) => self.core.remember_input(&text),
            AppEvent::Interrupt => self.chat.interrupt(),
            AppEvent::StartCommitAnimation => self.start_commit_animation(),
            AppEvent::StopCommitAnimation => self.commit_anim_running.store(false, Ordering::Release),
            AppEvent::CommitTick => self.chat.on_commit_tick(),
            AppEvent::ShowPager { title, lines } => self.open_overlay(tui, Overlay::new_static_with_lines(lines, title)),
            AppEvent::SwitchFrontend(name) => self.switch_frontend(&name),
            AppEvent::Relaunch(switch) => self.leave_for(&switch_request(self.mode, &self.folder_to_name(), &switch)),
            AppEvent::ShowAgents => self.show_agents(tui),
            AppEvent::OpenSession(session) => self.open_session(tui, self.workspace.clone(), session),
            AppEvent::ExitRequest => self.exit_code = Some(0),
        }
        tui.frame_requester().schedule_frame();
        Ok(())
    }

    fn send_to_core(&mut self, message: &serde_json::Value) {
        if !self.core_alive {
            return;
        }
        if let Err(error) = self.core.send(message) {
            self.core_alive = false;
            self.chat.on_core_gone(&error.to_string(), &self.core.log);
        }
    }

    /// Codex's commit animation: a thread ticks while lines wait to be shown.
    fn start_commit_animation(&mut self) {
        if self
            .commit_anim_running
            .compare_exchange(false, true, Ordering::Acquire, Ordering::Relaxed)
            .is_err()
        {
            return;
        }
        let tx = self.app_event_tx.clone();
        let running = self.commit_anim_running.clone();
        thread::spawn(move || {
            while running.load(Ordering::Relaxed) {
                thread::sleep(Duration::from_millis(50));
                tx.send(AppEvent::CommitTick);
            }
        });
    }

    fn insert_history_cell(&mut self, tui: &mut Tui, cell: Box<dyn HistoryCell>) {
        let cell: Arc<dyn HistoryCell> = cell.into();
        if let Some(overlay) = &mut self.overlay {
            overlay.insert_cell(cell.clone());
        }
        self.transcript_cells.push(cell.clone());
        if self.mode == Mode::Full {
            if !cell.display_lines(u16::MAX).is_empty() {
                self.conversation.insert_cell(cell);
            }
            return;
        }
        let mut display = cell.display_lines(tui.terminal.last_known_screen_size.width);
        if display.is_empty() {
            return;
        }
        // Only insert a separating blank line for new cells that are not
        // part of an ongoing stream. Streaming continuations should not
        // accrue extra blank lines between chunks.
        if !cell.is_stream_continuation() {
            if self.has_emitted_history_lines {
                display.insert(0, Line::from(""));
            } else {
                self.has_emitted_history_lines = true;
            }
        }
        if self.overlay.is_some() || self.agents.is_some() {
            self.deferred_history_lines.extend(display);
        } else {
            tui.insert_history_lines(display);
        }
    }

    fn open_overlay(&mut self, tui: &mut Tui, overlay: Overlay) {
        if self.mode == Mode::Inline {
            let _ = tui.enter_alt_screen();
        }
        self.overlay = Some(overlay);
    }

    fn close_overlay(&mut self, tui: &mut Tui) {
        self.overlay = None;
        self.back_to_conversation(tui);
    }

    /// From the alternate screen back over the scrollback, with what was said meanwhile.
    fn back_to_conversation(&mut self, tui: &mut Tui) {
        if self.mode == Mode::Inline {
            let _ = tui.leave_alt_screen();
            let lines = std::mem::take(&mut self.deferred_history_lines);
            if !lines.is_empty() {
                tui.insert_history_lines(lines);
            }
        }
        tui.frame_requester().schedule_frame();
    }

    // --- The list of sessions ---

    fn show_agents(&mut self, tui: &mut Tui) {
        if self.agents.is_some() || self.overlay.is_some() {
            return;
        }
        let notice = |level: &str, text: &str| serde_json::json!({"type": "notice", "level": level, "text": text});
        let (link, events) = match AgentsLink::open(&self.argv, &self.workspace) {
            Ok(Some(opened)) => opened,
            Ok(None) => return self.chat.on_core_event(&notice("warn", strings().agents_unavailable)),
            Err(error) => return self.chat.on_core_event(&notice("error", &error.to_string())),
        };
        self.next_agents = Some(events);
        let current = Some(self.chat.session_name().to_string()).filter(|name| !name.is_empty());
        self.agents = Some(AgentsScreen::new(link, self.workspace.clone(), current, tui.frame_requester()));
        if self.mode == Mode::Inline {
            let _ = tui.enter_alt_screen();
        }
        tui.frame_requester().schedule_frame();
    }

    fn close_agents(&mut self, tui: &mut Tui) {
        self.agents = None;
        self.back_to_conversation(tui);
    }

    fn handle_agents_event(&mut self, tui: &mut Tui, event: TuiEvent) -> io::Result<()> {
        let Some(agents) = self.agents.as_mut() else { return Ok(()) };
        let wish = match event {
            TuiEvent::Key(key) => agents.on_key(key),
            TuiEvent::Paste(pasted) => {
                agents.on_paste(pasted.replace('\r', "\n"));
                Wish::None
            }
            TuiEvent::Mouse(mouse) => {
                agents.on_mouse(tui, mouse);
                Wish::None
            }
            TuiEvent::Draw => {
                agents.draw(tui)?;
                Wish::None
            }
        };
        match wish {
            Wish::None => {}
            Wish::Close => self.close_agents(tui),
            Wish::New => {
                self.close_agents(tui);
                self.open_session(tui, self.workspace.clone(), None);
            }
            Wish::NewCopy => {
                self.close_agents(tui);
                self.open_session(tui, self.workspace.clone(), None);
                self.chat.make_worktree();
            }
            Wish::Open(workspace, session) => {
                self.close_agents(tui);
                let here = workspace == self.workspace && session == self.chat.session_name();
                if !here || !self.core_alive {
                    self.open_session(tui, workspace, Some(session));
                }
            }
        }
        Ok(())
    }

    /// This window goes to another session. The one it leaves works on: the hub holds it, not the window.
    fn open_session(&mut self, tui: &mut Tui, workspace: PathBuf, session: Option<String>) {
        let (core, events) = match Core::spawn(&self.argv, &workspace, session.as_deref()) {
            Ok(started) => started,
            Err(error) => {
                self.chat.on_core_event(&serde_json::json!({"type": "notice", "level": "error", "text": error.to_string()}));
                return;
            }
        };
        self.core = core;
        self.core_alive = true;
        self.core.request_input_history();
        self.next_core = Some(events);
        self.workspace = workspace;
        self.commit_anim_running.store(false, Ordering::Release);
        self.transcript_cells.clear();
        self.conversation = ConversationView::new();
        self.chat = Chat::new(
            self.app_event_tx.clone(),
            tui.frame_requester(),
            tui.enhanced_keys_supported(),
            self.mode == Mode::Full,
            self.workspace.clone(),
            self.pet_shown,
        );
        tui.frame_requester().schedule_frame();
    }

    fn handle_tui_event(&mut self, tui: &mut Tui, event: TuiEvent) -> io::Result<()> {
        if self.agents.is_some() {
            return self.handle_agents_event(tui, event);
        }
        if let Some(overlay) = &mut self.overlay {
            overlay.handle_event(tui, event)?;
            if overlay.is_done() {
                self.close_overlay(tui);
            }
            return Ok(());
        }
        match event {
            TuiEvent::Key(key_event) => self.handle_key_event(tui, key_event),
            // Many terminals turn newlines into \r when pasting.
            TuiEvent::Paste(pasted) => self.chat.handle_paste(pasted.replace('\r', "\n")),
            TuiEvent::Mouse(mouse) if self.mode == Mode::Full => {
                if self.chat.bottom_pane().aside.wheel(mouse) {
                    tui.frame_requester().schedule_frame();
                } else {
                    self.conversation.handle_mouse_event(tui, mouse);
                }
            }
            TuiEvent::Mouse(_) => {}
            TuiEvent::Draw => self.draw(tui)?,
        }
        Ok(())
    }

    fn handle_key_event(&mut self, tui: &mut Tui, key_event: KeyEvent) {
        // The kitty keyboard protocol reports releases too.
        if key_event.kind == KeyEventKind::Release {
            return;
        }
        self.chat.note_key();
        let ctrl = key_event.modifiers.contains(KeyModifiers::CONTROL);
        if ctrl && key_event.code == KeyCode::Char('t') {
            let overlay = Overlay::new_transcript(self.transcript_cells.clone());
            self.open_overlay(tui, overlay);
            tui.frame_requester().schedule_frame();
            return;
        }
        if ctrl && key_event.code == KeyCode::Char('c') {
            if self.chat.on_ctrl_c() {
                self.exit_code = Some(0);
            }
            tui.frame_requester().schedule_frame();
            return;
        }
        // As in Codex: there is nothing to the left of an empty input but the other sessions.
        if key_event.code == KeyCode::Left && key_event.modifiers.is_empty() && self.chat.bottom_pane().left_is_free() {
            self.show_agents(tui);
            return;
        }
        // The `/btw` panel's arrows and pages are its own.
        let conversation_keys = self.mode == Mode::Full && !self.chat.bottom_pane().aside_has_keys();
        if conversation_keys && self.conversation.handle_key_event(tui, key_event) {
            return;
        }
        if conversation_keys && key_event.code == KeyCode::End && self.conversation.scrolled_back().is_some() {
            self.conversation.scroll_to_end();
            tui.frame_requester().schedule_frame();
            return;
        }
        match self.chat.handle_key_event(key_event) {
            Local::None => {}
            Local::Quit => self.exit_code = Some(0),
            Local::ChooseFrontend => self.choose_frontend(),
        }
        tui.frame_requester().schedule_frame();
    }

    /// `/tui`: Kvist's interfaces, this one marked; the launcher starts the pick.
    fn choose_frontend(&mut self) {
        let s = strings();
        let current = self.mode.frontend();
        let choices = [
            ("codex", "Codex CLI", s.frontend_codex),
            ("codex-full", "Codex CLI full screen", s.frontend_codex_full),
            ("glass", "Classic", s.frontend_glass),
            ("tui", "Ink", s.frontend_ink),
            ("claude", "Claude-style", s.frontend_claude),
            ("claude-full", "Claude-style full screen", s.frontend_claude_full),
            ("opencode", "OpenCode", s.frontend_opencode),
            ("voice", "Voice", s.frontend_voice),
            ("terminal", "Classic Legacy", s.frontend_classic),
        ];
        let items = choices
            .iter()
            .map(|&(value, label, description)| SelectionItem {
                name: label.to_string(),
                description: Some(description.to_string()),
                is_current: value == current,
                actions: vec![Box::new(move |tx: &AppEventSender| tx.send(AppEvent::SwitchFrontend(value.to_string())))],
                dismiss_on_select: true,
                ..Default::default()
            })
            .collect();
        self.chat.bottom_pane().show_selection_view(SelectionViewParams {
            title: Some(s.frontend_title.to_string()),
            footer_hint: Some(crate::bottom_pane::popup_consts::standard_popup_hint_line()),
            items,
            ..Default::default()
        });
    }

    /// Leaves for another interface: the launcher reads its name from
    /// `KVIST_SWITCH_FILE` when this program exits with code 64.
    fn switch_frontend(&mut self, chosen: &str) {
        if chosen == self.mode.frontend() {
            return;
        }
        self.leave_for(&format!("{chosen}\n{}", self.folder_to_name()));
    }

    /// The folder the next interface starts in, when the list of sessions can have led this window away from the
    /// launcher's own; "" leaves that one.
    fn folder_to_name(&self) -> String {
        let folder = self.workspace.display().to_string();
        if crate::core::has_hub(&self.argv) && !folder.contains('\n') { folder } else { String::new() }
    }

    /// Writes what the launcher reads and exits with code 64; nothing is printed on the way out.
    fn leave_for(&mut self, request: &str) {
        let Some(path) = std::env::var_os("KVIST_SWITCH_FILE") else {
            self.chat.on_core_event(&serde_json::json!({"type": "notice", "level": "warn", "text": strings().frontend_needs_launcher}));
            return;
        };
        match std::fs::write(&path, request) {
            Ok(()) => self.exit_code = Some(SWITCH_FRONTEND),
            Err(error) => self.chat.on_core_event(&serde_json::json!({"type": "notice", "level": "error", "text": error.to_string()})),
        }
    }

    fn draw(&mut self, tui: &mut Tui) -> io::Result<()> {
        if let Some(message) = self.chat.take_notification() {
            tui.notify(message);
        }
        if self.chat.flush_paste_burst_if_due() {
            tui.frame_requester().schedule_frame();
            return Ok(());
        }
        let rows = tui.terminal.size()?.height;
        self.chat.bottom_pane().aside.set_screen_rows(rows);
        match self.mode {
            Mode::Inline => self.draw_inline(tui),
            Mode::Full => self.draw_full(tui),
        }
    }

    fn draw_inline(&mut self, tui: &mut Tui) -> io::Result<()> {
        let width = tui.terminal.size()?.width;
        let chat = &self.chat;
        tui.draw(chat.desired_height(width), |frame| {
            chat.render(frame.area(), frame.buffer);
            if let Some((x, y)) = chat.cursor_pos(frame.area()) {
                frame.set_cursor_position((x, y));
            }
        })
    }

    /// The conversation above, the active cells and the composer below.
    fn draw_full(&mut self, tui: &mut Tui) -> io::Result<()> {
        let size = tui.terminal.size()?;
        let chat = &self.chat;
        let conversation = &mut self.conversation;
        tui.draw(size.height, |frame| {
            let area = frame.area();
            let bottom_height = chat.desired_height(area.width).min(area.height.saturating_sub(1));
            let top = Rect::new(area.x, area.y, area.width, area.height - bottom_height);
            let bottom = Rect::new(area.x, top.bottom(), area.width, bottom_height);
            conversation.render(top, frame.buffer);
            if let Some(rows) = conversation.scrolled_back()
                && top.height > 0
            {
                let note = strings().scrolled_back.replace("{n}", &rows.to_string());
                let row = Rect::new(top.x, top.bottom() - 1, top.width, 1);
                Line::from(note.dim()).render_ref(row, frame.buffer);
            }
            chat.render(bottom, frame.buffer);
            if let Some((x, y)) = chat.cursor_pos(bottom) {
                frame.set_cursor_position((x, y));
            }
        })
    }
}

/// The next event of a list that is open; without one it never comes.
async fn next_of(events: &mut Option<UnboundedReceiver<serde_json::Value>>) -> Option<serde_json::Value> {
    match events {
        Some(events) => events.recv().await,
        None => std::future::pending().await,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_restart_request_names_this_interface_then_the_switch() {
        assert_eq!(switch_request(Mode::Inline, "", "@restart\twork"), "codex\n\n@restart\twork");
        assert_eq!(switch_request(Mode::Full, "/other", "@restart\t"), "codex-full\n/other\n@restart\t");
    }
}
