// Derived from OpenAI Codex, codex-rs/tui/src/style.rs (rust-v0.57.0, and from
// the latest main for `accent_color`, `accent_style`, `selection_style`,
// `secondary_text_style`, `history_prompt_style` and the input's shade), Apache-2.0.
// Modified for Kvist: the latest version's contrast module is replaced by the
// palette's nearest colour.

use crate::color::blend;
use crate::color::is_light;
use crate::terminal_palette::best_color;
use crate::terminal_palette::default_bg;
use crate::terminal_palette::default_fg;
use ratatui::style::Color;
use ratatui::style::Style;
use ratatui::style::Stylize;

/// The accent of the title and the pickers on a dark background.
const UI_ACCENT: (u8, u8, u8) = (99, 168, 248);
/// The same on a light background, where the light blue would not read.
const LIGHT_BG_ACCENT_RGB: (u8, u8, u8) = (28, 100, 200);
/// The selection fill on a light background.
const CHATGPT_BLUE_100: (u8, u8, u8) = (164, 205, 251);
/// Text on the selection fill.
const SELECTION_TEXT: (u8, u8, u8) = (0, 0, 46);

pub fn user_message_style() -> Style {
    user_message_style_for(default_bg())
}

/// Returns the style for a user-authored message using the provided terminal background.
pub fn user_message_style_for(terminal_bg: Option<(u8, u8, u8)>) -> Style {
    match terminal_bg {
        Some(bg) => Style::default().bg(user_message_bg(bg)),
        None => Style::default(),
    }
}

/// The input's and the dialogs' surface: the latest Codex's shade.
#[allow(clippy::disallowed_methods)]
pub fn user_message_bg(terminal_bg: (u8, u8, u8)) -> Color {
    let (top, alpha) = if is_light(terminal_bg) { ((0, 0, 0), 0.04) } else { ((255, 255, 255), 0.12) };
    best_color(blend(top, terminal_bg, alpha))
}

/// A sent message in the conversation: a little stronger than the input, as
/// the latest Codex draws it.
pub(crate) fn history_prompt_style() -> Style {
    let Some(background) = default_bg() else {
        return history_prompt_fallback();
    };
    let (top, alpha) = if is_light(background) { ((0, 0, 0), 0.02) } else { ((255, 255, 255), 0.16) };
    Style::default().bg(best_color(blend(top, background, alpha)))
}

/// With the terminal's background unknown (tmux often does not say), Codex's
/// light-on-gray band: both are exact xterm palette grays, 8.4:1 apart.
fn history_prompt_fallback() -> Style {
    match (best_color((238, 238, 238)), best_color((68, 68, 68))) {
        (Color::Reset, _) | (_, Color::Reset) => Style::default(),
        (fg, bg) => Style::default().fg(fg).bg(bg),
    }
}

/// The accent colour, chosen for the terminal's background; plain blue when
/// the terminal cannot show it.
pub(crate) fn accent_color() -> Color {
    let preferred = if default_bg().is_some_and(is_light) { LIGHT_BG_ACCENT_RGB } else { UI_ACCENT };
    match best_color(preferred) {
        Color::Reset => Color::Blue,
        color => color,
    }
}

/// The accent as text: the selected row of a dialog.
pub(crate) fn accent_style() -> Style {
    Style::default().fg(accent_color()).bold()
}

/// The full-width fill of the selected row in the command popup: the accent
/// blue under dark navy text; reversed colours where no fill can be drawn.
pub(crate) fn selection_style() -> Style {
    let fallback = Style::default().bold().not_dim().reversed();
    let Some(background) = default_bg() else {
        return fallback;
    };
    let preferred = if is_light(background) { CHATGPT_BLUE_100 } else { UI_ACCENT };
    match best_color(preferred) {
        Color::Reset => fallback,
        fill => Style::default().fg(best_color(SELECTION_TEXT)).bg(fill).bold().not_dim().not_reversed(),
    }
}

/// Secondary text uses a measured foreground instead of terminal-dependent dimming.
pub(crate) fn secondary_text_style() -> Style {
    let blended = default_fg().zip(default_bg()).map(|(fg, bg)| best_color(blend(fg, bg, 0.6)));
    match blended {
        Some(color) if color != Color::Reset => Style::default().fg(color).not_dim().not_bold(),
        _ => Style::default().dim(),
    }
}
