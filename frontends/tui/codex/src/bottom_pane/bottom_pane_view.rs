// Derived from OpenAI Codex, codex-rs/tui/src/bottom_pane/bottom_pane_view.rs
// (rust-v0.57.0), Apache-2.0. Modified for Kvist: a view may belong to one of
// the core's requests, so the core can close it (`input_closed`); Codex's
// approval-request hand-off is gone.

use crate::render::renderable::Renderable;
use crossterm::event::KeyEvent;

use super::CancellationEvent;

/// Trait implemented by every view that can be shown in the bottom pane.
pub(crate) trait BottomPaneView: Renderable {
    /// Handle a key event while the view is active. A redraw is always
    /// scheduled after this call.
    fn handle_key_event(&mut self, _key_event: KeyEvent) {}

    /// Return `true` if the view has finished and should be removed.
    fn is_complete(&self) -> bool {
        false
    }

    /// Handle Ctrl-C while this view is active.
    fn on_ctrl_c(&mut self) -> CancellationEvent {
        CancellationEvent::NotHandled
    }

    /// Optional paste handler. Return true if the view modified its state and
    /// needs a redraw.
    fn handle_paste(&mut self, _pasted: String) -> bool {
        false
    }

    /// Whether the arrow to the left moves something here; else it leads to the list of sessions.
    fn uses_left(&self) -> bool {
        false
    }

    /// The core's request this view answers, if any.
    fn request_id(&self) -> Option<&str> {
        None
    }
}
