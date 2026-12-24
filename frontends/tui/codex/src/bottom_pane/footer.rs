// Derived from OpenAI Codex, codex-rs/tui/src/bottom_pane/footer.rs (rust-v0.57.0,
// with the latest main's layout: the status line above the hints, secondary
// text by measured colour), Apache-2.0. Modified for Kvist: the shortcuts are Kvist's (no `@` file
// paths, image paste or Esc-Esc backtracking, which Kvist's core has no
// counterpart for; the full-screen mode scrolls instead of opening a
// transcript), and the words are bilingual.

use crate::key_hint;
use crate::key_hint::KeyBinding;
use crate::render::line_utils::prefix_lines;
use crate::strings::Strings;
use crate::strings::strings;
use crate::style::secondary_text_style;
use crate::ui_consts::FOOTER_INDENT_COLS;
use crossterm::event::KeyCode;
use ratatui::buffer::Buffer;
use ratatui::layout::Rect;
use ratatui::style::Stylize;
use ratatui::text::Line;
use ratatui::text::Span;
use ratatui::widgets::Paragraph;
use ratatui::widgets::Widget;

#[derive(Clone, Debug)]
pub(crate) struct FooterProps {
    pub(crate) mode: FooterMode,
    pub(crate) use_shift_enter_hint: bool,
    pub(crate) is_task_running: bool,
    pub(crate) context_window_percent: Option<i64>,
    /// The full-screen mode: the conversation scrolls in place.
    pub(crate) scrolls_in_place: bool,
    /// The latest Codex's status line: model, folder, session (`None` before the core said).
    pub(crate) status_line: Option<Line<'static>>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(crate) enum FooterMode {
    CtrlCReminder,
    ShortcutSummary,
    ShortcutOverlay,
    ContextOnly,
}

pub(crate) fn toggle_shortcut_mode(current: FooterMode, ctrl_c_hint: bool) -> FooterMode {
    if ctrl_c_hint && matches!(current, FooterMode::CtrlCReminder) {
        return current;
    }

    match current {
        FooterMode::ShortcutOverlay | FooterMode::CtrlCReminder => FooterMode::ShortcutSummary,
        _ => FooterMode::ShortcutOverlay,
    }
}

pub(crate) fn reset_mode_after_activity(current: FooterMode) -> FooterMode {
    match current {
        FooterMode::ShortcutOverlay | FooterMode::CtrlCReminder | FooterMode::ContextOnly => {
            FooterMode::ShortcutSummary
        }
        other => other,
    }
}

pub(crate) fn footer_height(props: &FooterProps) -> u16 {
    footer_lines(props).len() as u16
}

pub(crate) fn render_footer(area: Rect, buf: &mut Buffer, props: &FooterProps) {
    Paragraph::new(prefix_lines(
        footer_lines(props),
        " ".repeat(FOOTER_INDENT_COLS).into(),
        " ".repeat(FOOTER_INDENT_COLS).into(),
    ))
    .render(area, buf);
}

fn footer_lines(props: &FooterProps) -> Vec<Line<'static>> {
    // Show the context indicator on the left, appended after the primary hint
    // (e.g., "? for shortcuts"). Keep it visible even when typing (i.e., when
    // the shortcut hint is hidden). Hide it only for the multi-line
    // ShortcutOverlay.
    // As the latest Codex: the status line above, the hints under it; the
    // context is shown once some of it is used.
    let with_status = |line: Line<'static>| match &props.status_line {
        Some(status) => vec![status.clone(), line],
        None => vec![line],
    };
    match props.mode {
        FooterMode::CtrlCReminder => with_status(ctrl_c_reminder_line(props.is_task_running)),
        FooterMode::ShortcutSummary => {
            let mut line = Line::from(vec![
                key_hint::plain(KeyCode::Char('?')).into(),
                Span::styled(format!(" {} · ", strings().for_shortcuts), secondary_text_style()),
                key_hint::plain(KeyCode::Left).into(),
                Span::styled(format!(" {}", strings().for_sessions), secondary_text_style()),
            ]);
            if let Some(context) = context_window_spans(props.context_window_percent) {
                line.push_span(Span::styled(" · ", secondary_text_style()));
                line.extend(context);
            }
            with_status(line)
        }
        FooterMode::ShortcutOverlay => shortcut_overlay_lines(props),
        FooterMode::ContextOnly => {
            let context = context_window_spans(props.context_window_percent).unwrap_or_default();
            with_status(Line::from(context))
        }
    }
}

fn ctrl_c_reminder_line(is_task_running: bool) -> Line<'static> {
    let s = strings();
    let action = if is_task_running { s.again_to_interrupt } else { s.again_to_quit };
    Line::from(vec![key_hint::ctrl(KeyCode::Char('c')).into(), format!(" {action}").into()]).dim()
}

fn shortcut_overlay_lines(props: &FooterProps) -> Vec<Line<'static>> {
    let s = strings();
    let ordered: Vec<Line<'static>> = SHORTCUTS
        .iter()
        .filter_map(|descriptor| descriptor.overlay_entry(props, s))
        .collect();
    build_columns(ordered)
}

fn build_columns(entries: Vec<Line<'static>>) -> Vec<Line<'static>> {
    if entries.is_empty() {
        return Vec::new();
    }

    const COLUMNS: usize = 2;
    const COLUMN_PADDING: [usize; COLUMNS] = [4, 4];
    const COLUMN_GAP: usize = 4;

    let rows = entries.len().div_ceil(COLUMNS);
    let target_len = rows * COLUMNS;
    let mut entries = entries;
    if entries.len() < target_len {
        entries.extend(std::iter::repeat_n(
            Line::from(""),
            target_len - entries.len(),
        ));
    }

    let mut column_widths = [0usize; COLUMNS];

    for (idx, entry) in entries.iter().enumerate() {
        let column = idx % COLUMNS;
        column_widths[column] = column_widths[column].max(entry.width());
    }

    for (idx, width) in column_widths.iter_mut().enumerate() {
        *width += COLUMN_PADDING[idx];
    }

    entries
        .chunks(COLUMNS)
        .map(|chunk| {
            let mut line = Line::from("");
            for (col, entry) in chunk.iter().enumerate() {
                line.extend(entry.spans.clone());
                if col < COLUMNS - 1 {
                    let target_width = column_widths[col];
                    let padding = target_width.saturating_sub(entry.width()) + COLUMN_GAP;
                    line.push_span(Span::from(" ".repeat(padding)));
                }
            }
            line.dim()
        })
        .collect()
}

/// "N% context left", once the core reported a size below the whole window.
fn context_window_spans(percent: Option<i64>) -> Option<Vec<Span<'static>>> {
    let percent = percent.filter(|p| *p < 100)?.clamp(0, 100);
    Some(vec![Span::styled(strings().context_left.replace("{n}", &percent.to_string()), secondary_text_style())])
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
struct ShortcutBinding {
    key: KeyBinding,
    condition: DisplayCondition,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum DisplayCondition {
    Always,
    WhenShiftEnterHint,
    WhenNotShiftEnterHint,
    WhenScrollsInPlace,
    WhenNotScrollsInPlace,
}

impl DisplayCondition {
    fn matches(self, props: &FooterProps) -> bool {
        match self {
            DisplayCondition::Always => true,
            DisplayCondition::WhenShiftEnterHint => props.use_shift_enter_hint,
            DisplayCondition::WhenNotShiftEnterHint => !props.use_shift_enter_hint,
            DisplayCondition::WhenScrollsInPlace => props.scrolls_in_place,
            DisplayCondition::WhenNotScrollsInPlace => !props.scrolls_in_place,
        }
    }
}

struct ShortcutDescriptor {
    bindings: &'static [ShortcutBinding],
    label: fn(&Strings) -> &'static str,
}

impl ShortcutDescriptor {
    fn overlay_entry(&self, props: &FooterProps, s: &Strings) -> Option<Line<'static>> {
        let binding = self.bindings.iter().find(|binding| binding.condition.matches(props))?;
        Some(Line::from(vec![binding.key.into(), format!(" {}", (self.label)(s)).into()]))
    }
}

const SHORTCUTS: &[ShortcutDescriptor] = &[
    ShortcutDescriptor {
        bindings: &[ShortcutBinding {
            key: key_hint::plain(KeyCode::Char('/')),
            condition: DisplayCondition::Always,
        }],
        label: |s| s.for_commands,
    },
    ShortcutDescriptor {
        bindings: &[
            ShortcutBinding {
                key: key_hint::shift(KeyCode::Enter),
                condition: DisplayCondition::WhenShiftEnterHint,
            },
            ShortcutBinding {
                key: key_hint::ctrl(KeyCode::Char('j')),
                condition: DisplayCondition::WhenNotShiftEnterHint,
            },
        ],
        label: |s| s.for_newline,
    },
    ShortcutDescriptor {
        bindings: &[ShortcutBinding {
            key: key_hint::plain(KeyCode::Up),
            condition: DisplayCondition::Always,
        }],
        label: |s| s.for_history,
    },
    ShortcutDescriptor {
        bindings: &[ShortcutBinding {
            key: key_hint::plain(KeyCode::Esc),
            condition: DisplayCondition::Always,
        }],
        label: |s| s.to_stop,
    },
    ShortcutDescriptor {
        bindings: &[ShortcutBinding {
            key: key_hint::ctrl(KeyCode::Char('c')),
            condition: DisplayCondition::Always,
        }],
        label: |s| s.to_exit,
    },
    ShortcutDescriptor {
        bindings: &[
            ShortcutBinding {
                key: key_hint::ctrl(KeyCode::Char('t')),
                condition: DisplayCondition::WhenNotScrollsInPlace,
            },
            ShortcutBinding {
                key: key_hint::plain(KeyCode::PageUp),
                condition: DisplayCondition::WhenScrollsInPlace,
            },
        ],
        label: |s| s.to_view_transcript,
    },
];

#[cfg(test)]
mod tests {
    use super::*;

    fn props(mode: FooterMode, scrolls_in_place: bool) -> FooterProps {
        FooterProps {
            mode,
            use_shift_enter_hint: true,
            is_task_running: false,
            context_window_percent: Some(72),
            scrolls_in_place,
            status_line: Some(Line::from("fake-smart high · ~/w")),
        }
    }

    #[test]
    fn the_status_line_sits_above_the_hints_and_a_full_context_is_not_mentioned() {
        let lines = footer_lines(&props(FooterMode::ShortcutSummary, false));
        assert_eq!(text(&lines[..1]), "fake-smart high · ~/w");
        let mut fresh = props(FooterMode::ShortcutSummary, false);
        fresh.context_window_percent = None;
        assert!(!text(&footer_lines(&fresh)).contains('%'));
    }

    fn text(lines: &[Line<'_>]) -> String {
        lines.iter().map(|l| l.spans.iter().map(|s| s.content.as_ref()).collect::<String>()).collect::<Vec<_>>().join("\n")
    }

    #[test]
    fn the_summary_shows_the_context_left_and_the_shortcut_key() {
        let shown = text(&footer_lines(&props(FooterMode::ShortcutSummary, false)));
        assert!(shown.contains("72"), "{shown}");
        assert!(shown.contains('?'), "{shown}");
    }

    #[test]
    fn the_overlay_offers_the_transcript_inline_and_scrolling_full_screen() {
        let inline = text(&footer_lines(&props(FooterMode::ShortcutOverlay, false)));
        assert!(inline.contains("ctrl + t"), "{inline}");
        let full = text(&footer_lines(&props(FooterMode::ShortcutOverlay, true)));
        assert!(full.contains("pgup") && !full.contains("ctrl + t"), "{full}");
    }
}
