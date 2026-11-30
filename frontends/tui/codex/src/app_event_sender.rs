// Derived from OpenAI Codex, codex-rs/tui/src/app_event_sender.rs (rust-v0.57.0),
// Apache-2.0. Modified for Kvist: no session-log recording.

use tokio::sync::mpsc::UnboundedSender;

use crate::app_event::AppEvent;

#[derive(Clone, Debug)]
pub(crate) struct AppEventSender {
    pub app_event_tx: UnboundedSender<AppEvent>,
}

impl AppEventSender {
    pub(crate) fn new(app_event_tx: UnboundedSender<AppEvent>) -> Self {
        Self { app_event_tx }
    }

    /// Send an event to the app event channel. The receiver is gone only
    /// while the app is shutting down, when nothing is left to do with it.
    pub(crate) fn send(&self, event: AppEvent) {
        if self.app_event_tx.send(event).is_err() {
            tracing::debug!("app event dropped: the app is shutting down");
        }
    }
}
