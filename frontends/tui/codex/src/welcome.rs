// The start of the conversation as the latest Codex draws it: `>_ Kvist (vX)`
// over the folder, then the commands to start with. It goes into the history
// the moment the interface opens, before the core has said anything.
//
// The pet: the squirrel of the Claude-style skin in the lower right corner,
// over the input's right edge, where the latest Codex keeps its own pet. It
// greets, keeps its seasonal habits (crate::mascot), and after two idle
// minutes thinks aloud in a bubble above itself.

use std::cell::Cell;
use std::path::PathBuf;
use std::time::{Duration, Instant};

use ratatui::buffer::Buffer;
use ratatui::layout::Rect;
use ratatui::style::{Style, Stylize};
use ratatui::text::{Line, Span};
use ratatui::widgets::{Paragraph, Widget};
use unicode_width::UnicodeWidthStr;

use crate::exec_command::relativize_to_home;
use crate::history_cell::HistoryCell;
use crate::mascot::{self, Pose};
use crate::strings::strings;
use crate::style::{accent_color, secondary_text_style};
use crate::terminal_palette::best_color;
use crate::tui::FrameRequester;

/// Columns between the pet and the right edge.
const PET_MARGIN: u16 = 2;
/// Rows between the pet and the bottom: as Codex's, it stands on the footer's
/// first row, over the input's lower right corner.
const PET_LIFT: u16 = 1;
/// Columns the input and the footer leave to the pet, as Codex reserves its
/// pet's width and a gap of two.
pub(crate) const PET_RESERVE: u16 = mascot::COLUMNS + PET_MARGIN + 2;
/// Rows the thought bubble takes above the pet.
pub(crate) const BUBBLE_ROWS: u16 = 3;

/// The header and the commands to start with, as Codex's session header cell.
#[derive(Debug)]
pub(crate) struct WelcomeCell {
    directory: PathBuf,
    /// Whether the commands to start with stand under the header.
    advice: bool,
}

impl WelcomeCell {
    pub(crate) fn new(directory: PathBuf) -> Self {
        Self { directory, advice: true }
    }

    pub(crate) fn short(directory: PathBuf) -> Self {
        Self { directory, advice: false }
    }
}

impl HistoryCell for WelcomeCell {
    fn display_lines(&self, width: u16) -> Vec<Line<'static>> {
        let width = usize::from(width);
        let mut lines = vec![
            Line::default(),
            Line::from(vec![
                "  ".into(),
                Span::styled(">_ ", Style::default().fg(accent_color())),
                "Kvist".bold(),
                Span::styled(format!(" (v{})", env!("CARGO_PKG_VERSION")), secondary_text_style()),
            ]),
            Line::from(Span::styled(
                format!("     {}", directory_label(&self.directory, width.saturating_sub(5))),
                secondary_text_style(),
            )),
        ];
        if mascot::heist_day() {
            lines.push(Line::from(vec![
                "     ".into(),
                Span::styled(mascot::HEIST_STARS, Style::default().fg(best_color((0xff, 0xd2, 0x3f)))),
                Span::styled(format!(" {}", strings().heist_line), secondary_text_style()),
            ]));
        }
        if self.advice {
            lines.push(Line::default());
            lines.extend(help_lines());
        }
        lines
    }
}

/// `~/…` for a folder in the home directory, cut in the middle to `max_width`, as Codex writes it.
fn directory_label(directory: &std::path::Path, max_width: usize) -> String {
    let formatted = match relativize_to_home(directory) {
        Some(rel) if rel.as_os_str().is_empty() => "~".to_string(),
        Some(rel) => format!("~{}{}", std::path::MAIN_SEPARATOR, rel.display()),
        None => directory.display().to_string(),
    };
    if UnicodeWidthStr::width(formatted.as_str()) <= max_width {
        return formatted;
    }
    crate::text_formatting::center_truncate_path(&formatted, max_width)
}

fn help_lines() -> Vec<Line<'static>> {
    let s = strings();
    let command = |name: &'static str, what: &'static str| {
        Line::from(vec!["  ".into(), name.into(), Span::styled(format!(" - {what}"), secondary_text_style())])
    };
    vec![
        Line::from(Span::styled(format!("  {}", s.get_started), secondary_text_style())),
        Line::default(),
        command("/models", s.help_models),
        command("/role", s.help_role),
        command("/mode", s.help_mode),
        command("/session", s.help_session),
        command("/tui", s.cmd_tui),
    ]
}

/// The thought in Ink's bubble: a frame of block characters, the way the
/// pixels of the picture look.
fn bubble(thought: &str) -> Vec<Line<'static>> {
    let style = Style::default().fg(best_color(mascot::BUBBLE_COLOR));
    let width = UnicodeWidthStr::width(thought) + 2;
    vec![
        Line::from(Span::styled(format!("▛{}▜", "▀".repeat(width)), style)),
        Line::from(Span::styled(format!("▌ {thought} ▐"), style)),
        Line::from(Span::styled(format!("▙{}▟", "▄".repeat(width)), style)),
    ]
}

/// The squirrel in the corner: it keeps the time and asks for the frames it needs.
pub(crate) struct Pet {
    shown_at: Instant,
    last_key: Cell<Instant>,
    seed: usize,
    frame_requester: FrameRequester,
}

impl Pet {
    pub(crate) fn new(frame_requester: FrameRequester) -> Self {
        let now = Instant::now();
        // Ink starts the thoughts at a random one; the clock is random enough here.
        let seed = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map_or(0, |d| d.subsec_nanos() as usize);
        Self { shown_at: now, last_key: Cell::new(now), seed, frame_requester }
    }

    /// A key was pressed: the squirrel stops thinking.
    pub(crate) fn note_key(&self) {
        self.last_key.set(Instant::now());
    }

    fn idle_for(&self, now: Instant) -> Duration {
        now.saturating_duration_since(self.last_key.get())
    }

    pub(crate) fn thinking(&self) -> bool {
        self.idle_for(Instant::now()) >= mascot::IDLE_AFTER
    }

    /// What to show now, and when to look again.
    fn state(&self, now: Instant) -> (Pose, Option<String>, Duration) {
        let idle_for = self.idle_for(now);
        if idle_for >= mascot::IDLE_AFTER {
            return (Pose::Thinking, Some(mascot::thought(idle_for, self.seed)), Duration::from_secs(1));
        }
        let (index, next) = mascot::frame_at(now.saturating_duration_since(self.shown_at));
        let until_idle = mascot::IDLE_AFTER - idle_for;
        (Pose::Frame(index), None, next.map_or(until_idle, |next| next.min(until_idle)))
    }

    /// Draws the pet over the lower right corner of `area`, its bubble above it.
    pub(crate) fn render_over(&self, area: Rect, buf: &mut Buffer) {
        let (pose, thought, wait) = self.state(Instant::now());
        self.frame_requester.schedule_frame_in(wait);
        let width = mascot::COLUMNS + PET_MARGIN;
        if area.width < width + 20 || area.height < mascot::ROWS + PET_LIFT {
            return;
        }
        let top = area.bottom() - mascot::ROWS - PET_LIFT;
        let pet = Rect::new(area.right() - width, top, mascot::COLUMNS, mascot::ROWS);
        Paragraph::new(mascot::rows(pose)).render(pet, buf);
        let Some(thought) = thought else { return };
        let lines = bubble(&thought);
        let bubble_width = (lines[0].width() as u16).min(area.width);
        if pet.y < area.y + BUBBLE_ROWS {
            return;
        }
        let x = (area.right().saturating_sub(PET_MARGIN + bubble_width)).max(area.x);
        let above = Rect::new(x, pet.y - BUBBLE_ROWS, bubble_width, BUBBLE_ROWS);
        Paragraph::new(lines).render(above, buf);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn text(lines: &[Line<'_>]) -> Vec<String> {
        lines.iter().map(|l| l.spans.iter().map(|s| s.content.as_ref()).collect()).collect()
    }

    #[test]
    fn the_header_reads_as_the_latest_codexs_with_kvists_name() {
        let lines = text(&WelcomeCell::new("/srv/app".into()).display_lines(80));
        assert_eq!(lines[0], "");
        assert!(lines[1].starts_with("  >_ Kvist (v"), "{lines:?}");
        assert_eq!(lines[2], "     /srv/app");
        assert!(lines.iter().any(|l| l.starts_with("  /models")));
        assert!(!lines.iter().any(|l| l.contains("Codex") || l.contains("OpenAI")));
    }

    #[test]
    fn a_long_folder_is_cut_in_the_middle() {
        let lines = text(&WelcomeCell::new(format!("/srv/{}/app", "x".repeat(80)).into()).display_lines(40));
        assert!(lines[2].contains('…') && lines[2].chars().count() <= 40, "{lines:?}");
    }

    #[test]
    fn a_thought_is_framed_like_inks_bubble() {
        assert_eq!(text(&bubble("Ищу орех."))[1], "▌ Ищу орех. ▐");
    }
}
