//! Shared popup-related constants for bottom pane widgets.
// Derived from OpenAI Codex, codex-rs/tui/src/bottom_pane/popup_consts.rs
// (rust-v0.57.0), Apache-2.0. Modified for Kvist: the latest Codex's compact
// picker hint ("enter select · esc back"), in both languages.

use crossterm::event::KeyCode;
use ratatui::text::Line;

use ratatui::text::Span;

use crate::key_hint;
use crate::strings::strings;
use crate::style::secondary_text_style;

/// Maximum number of rows any popup should attempt to display.
/// Keep this consistent across all popups for a uniform feel.
pub(crate) const MAX_POPUP_ROWS: usize = 8;

/// The hint under a list: Enter picks, Esc goes back.
pub(crate) fn standard_popup_hint_line() -> Line<'static> {
    popup_hint_line(strings().hint_select)
}

/// The hint under a list or a prompt, Enter doing `action`.
pub(crate) fn popup_hint_line(action: &str) -> Line<'static> {
    let quiet = |text: String| Span::styled(text, secondary_text_style());
    Line::from(vec![
        key_hint::plain(KeyCode::Enter).into(),
        quiet(format!(" {action}")),
        quiet(" · ".to_string()),
        key_hint::plain(KeyCode::Esc).into(),
        quiet(format!(" {}", strings().hint_back)),
    ])
}
