// Derived from OpenAI Codex, codex-rs/tui/src/bottom_pane/status_line_style.rs
// (latest main, Nov 2026), Apache-2.0. Modified for Kvist: the segments are the
// three of Codex's default status line (model with reasoning, folder, thread
// name), coloured as Codex's default syntax theme colours them (Catppuccin
// Mocha, Latte on a light background) and softened as Codex softens them; the
// terminal's own colours where it has no RGB; hyperlinks, per-thread colours
// and extension lines are left out.

use ratatui::style::Color;
use ratatui::style::Style;
use ratatui::style::Styled;
use ratatui::text::Line;
use ratatui::text::Span;

use crate::color::is_light;
use crate::style::secondary_text_style;
use crate::terminal_palette::best_color;
use crate::terminal_palette::default_bg;

pub(crate) const STATUS_LINE_SEPARATOR: &str = " · ";
const STATUS_LINE_COLOR_SATURATION_PERCENT: u16 = 85;
const STATUS_LINE_COLOR_BRIGHTNESS_PERCENT: u16 = 100;

/// What a segment of the status line shows, which decides its colour.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(crate) enum StatusLineAccent {
    Model,
    Path,
    Thread,
}

impl StatusLineAccent {
    /// What Codex's default theme gives the segment's scopes: `entity.name.type`
    /// (yellow), `string` (green); mauve for the session title.
    fn theme_rgb(self, light: bool) -> (u8, u8, u8) {
        match (self, light) {
            (Self::Model, false) => (0xf9, 0xe2, 0xaf),
            (Self::Path, false) => (0xa6, 0xe3, 0xa1),
            (Self::Thread, false) => (0xcb, 0xa6, 0xf7),
            (Self::Model, true) => (0xdf, 0x8e, 0x1d),
            (Self::Path, true) => (0x40, 0xa0, 0x2b),
            (Self::Thread, true) => (0x88, 0x39, 0xef),
        }
    }

    /// The colour on this terminal: the softened theme colour, or the
    /// terminal's own when it cannot show RGB.
    fn color(self) -> Color {
        let (r, g, b) = self.theme_rgb(default_bg().is_some_and(is_light));
        let Color::Rgb(r, g, b) = soften_status_line_color(Color::Rgb(r, g, b)) else {
            return self.fallback_color();
        };
        match best_color((r, g, b)) {
            Color::Reset => self.fallback_color(),
            color => color,
        }
    }

    pub(crate) fn fallback_color(self) -> Color {
        match self {
            Self::Model => Color::Yellow,
            Self::Path => Color::Green,
            Self::Thread => Color::Magenta,
        }
    }
}

/// The segments joined by Codex's separator; `None` when there is nothing to show.
pub(crate) fn status_line_from_segments<I>(segments: I) -> Option<Line<'static>>
where
    I: IntoIterator<Item = (StatusLineAccent, String)>,
{
    let mut line = Line::default();
    for (accent, mut text) in segments {
        // Paragraph skips control characters; they must not reach this single row.
        text.retain(|ch| !ch.is_control());
        if text.trim().is_empty() {
            continue;
        }
        if !line.spans.is_empty() {
            line.push_span(STATUS_LINE_SEPARATOR.set_style(secondary_text_style()));
        }
        let style = Style::default().fg(accent.color());
        line.push_span(Span::styled(text, style));
    }
    (!line.spans.is_empty()).then_some(line)
}

#[allow(clippy::disallowed_methods)]
fn soften_status_line_color(color: Color) -> Color {
    match color {
        Color::Rgb(r, g, b) => {
            let luma = weighted_luma(r, g, b);
            Color::Rgb(
                soften_rgb_channel(r, luma),
                soften_rgb_channel(g, luma),
                soften_rgb_channel(b, luma),
            )
        }
        Color::LightRed => Color::Red,
        Color::LightGreen => Color::Green,
        Color::LightYellow => Color::Yellow,
        Color::LightBlue => Color::Blue,
        Color::LightMagenta => Color::Magenta,
        Color::LightCyan => Color::Cyan,
        Color::White => Color::Gray,
        other => other,
    }
}

fn weighted_luma(r: u8, g: u8, b: u8) -> u16 {
    (77 * u16::from(r) + 150 * u16::from(g) + 29 * u16::from(b)) / 256
}

fn soften_rgb_channel(channel: u8, luma: u16) -> u8 {
    let channel = u16::from(channel);
    let softened = (channel * STATUS_LINE_COLOR_SATURATION_PERCENT
        + luma * (100 - STATUS_LINE_COLOR_SATURATION_PERCENT)
        + 50)
        / 100;

    ((softened * STATUS_LINE_COLOR_BRIGHTNESS_PERCENT + 50) / 100) as u8
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_model_and_the_folder_read_as_codexs_status_line() {
        let line = status_line_from_segments([
            (StatusLineAccent::Model, "deepseek-v4.1-flash xhigh".to_string()),
            (StatusLineAccent::Path, "~/.kvist/workspace".to_string()),
            (StatusLineAccent::Thread, String::new()),
        ])
        .unwrap();
        let text: String = line.spans.iter().map(|s| s.content.as_ref()).collect();
        assert_eq!(text, "deepseek-v4.1-flash xhigh · ~/.kvist/workspace");
        assert_eq!(line.spans[0].style.fg, Some(StatusLineAccent::Model.color()));
        assert_eq!(line.spans[2].style.fg, Some(StatusLineAccent::Path.color()));
    }

    #[test]
    fn the_theme_colours_are_softened_as_codex_softens_them() {
        // Measured on Codex 0.172 in kitty: the model (246,226,183), the folder (171,223,167).
        let soft = |accent: StatusLineAccent| {
            let (r, g, b) = accent.theme_rgb(false);
            soften_status_line_color(Color::Rgb(r, g, b))
        };
        assert_eq!(soft(StatusLineAccent::Model), Color::Rgb(246, 226, 183));
        assert_eq!(soft(StatusLineAccent::Path), Color::Rgb(171, 223, 167));
    }

    #[test]
    fn nothing_to_show_is_no_line() {
        assert!(status_line_from_segments([(StatusLineAccent::Model, " ".to_string())]).is_none());
    }
}
