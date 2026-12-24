// What the interface's widgets ask the app to do. Codex routes these through
// codex-rs/tui/src/app_event.rs with its own protocol's operations; Kvist's
// set is small and speaks the core's stdio-multi messages (docs/UI_API.md §8c).

use serde_json::Value;

use crate::history_cell::HistoryCell;

pub(crate) enum AppEvent {
    /// Add a finished cell to the conversation (scrollback or transcript).
    InsertHistoryCell(Box<dyn HistoryCell>),
    /// One JSON message for the core, as it is.
    SendToCore(Value),
    /// Record a submitted input in the workspace's history.
    RememberInput(String),
    /// Stop the turn and everything it started (`cancel`, §8f).
    Interrupt,
    /// Streaming: start or stop the commit animation that releases lines.
    StartCommitAnimation,
    StopCommitAnimation,
    CommitTick,
    /// Open a read-only pager over these lines (a long dialog body).
    ShowPager { title: String, lines: Vec<ratatui::text::Line<'static>> },
    /// Leave for another interface (`/tui`); the value is its name.
    SwitchFrontend(String),
    /// The core asked for this program to start again (`effects.restart` / `effects.relaunch`); the value is its `switch`.
    Relaunch(String),
    /// Show every session (`/agents`, `←` in an empty input).
    ShowAgents,
    /// Go to a session of this folder, or to a new one; the one on the screen goes on without this window.
    OpenSession(Option<String>),
    ExitRequest,
}
