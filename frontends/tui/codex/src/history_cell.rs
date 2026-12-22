// Derived from OpenAI Codex, codex-rs/tui/src/history_cell.rs (rust-v0.57.0),
// Apache-2.0. Modified for Kvist: only the cells Kvist's events need are kept
// (user prompt, reasoning, agent message, plain lines, the session header,
// patches, the latest Codex's "worked for" line after the answer, plus a tool call modelled on Codex's MCP
// call and whole Markdown messages); the session header shows the
// Kvist core's provider, model, role and folder; MCP, update and Codex config
// cells are gone; the words are bilingual.

use crate::diff_render::FileChange;
use crate::diff_render::create_diff_summary;
use crate::markdown::append_markdown;
use crate::render::line_utils::prefix_lines;
use crate::render::renderable::Renderable;
use crate::strings::strings;
use crate::ui_consts::LIVE_PREFIX_COLS;
use crate::wrapping::RtOptions;
use crate::wrapping::word_wrap_lines;
use ratatui::prelude::*;
use ratatui::style::Style;
use ratatui::style::Stylize;
use ratatui::widgets::Paragraph;
use ratatui::widgets::Wrap;
use std::any::Any;
use std::collections::HashMap;
use std::path::Path;
use std::path::PathBuf;
use std::sync::Arc;
use std::sync::Mutex;
use std::sync::PoisonError;
use std::time::Instant;

/// Represents an event to display in the conversation history. Returns its
/// `Vec<Line<'static>>` representation to make it easier to display in a
/// scrollable list.
pub(crate) trait HistoryCell: std::fmt::Debug + Send + Sync + Any {
    fn display_lines(&self, width: u16) -> Vec<Line<'static>>;

    fn desired_height(&self, width: u16) -> u16 {
        Paragraph::new(Text::from(self.display_lines(width)))
            .wrap(Wrap { trim: false })
            .line_count(width)
            .try_into()
            .unwrap_or(0)
    }

    fn transcript_lines(&self, width: u16) -> Vec<Line<'static>> {
        self.display_lines(width)
    }

    fn desired_transcript_height(&self, width: u16) -> u16 {
        let lines = self.transcript_lines(width);
        // Workaround for ratatui bug: if there's only one line and it's whitespace-only, ratatui gives 2 lines.
        if let [line] = &lines[..]
            && line
                .spans
                .iter()
                .all(|s| s.content.chars().all(char::is_whitespace))
        {
            return 1;
        }

        Paragraph::new(Text::from(lines))
            .wrap(Wrap { trim: false })
            .line_count(width)
            .try_into()
            .unwrap_or(0)
    }

    fn is_stream_continuation(&self) -> bool {
        false
    }
}

impl Renderable for Box<dyn HistoryCell> {
    fn render(&self, area: Rect, buf: &mut Buffer) {
        let lines = self.display_lines(area.width);
        let y = if area.height == 0 {
            0
        } else {
            let overflow = lines.len().saturating_sub(usize::from(area.height));
            u16::try_from(overflow).unwrap_or(u16::MAX)
        };
        Paragraph::new(Text::from(lines))
            .scroll((y, 0))
            .render(area, buf);
    }
    fn desired_height(&self, width: u16) -> u16 {
        HistoryCell::desired_height(self.as_ref(), width)
    }
}

impl dyn HistoryCell {
    pub(crate) fn as_any(&self) -> &dyn Any {
        self
    }
}

#[derive(Debug)]
pub(crate) struct UserHistoryCell {
    pub message: String,
}

impl HistoryCell for UserHistoryCell {
    fn display_lines(&self, width: u16) -> Vec<Line<'static>> {
        let mut lines: Vec<Line<'static>> = Vec::new();

        let wrap_width = width
            .saturating_sub(
                LIVE_PREFIX_COLS + 1, /* keep a one-column right margin for wrapping */
            )
            .max(1);

        let style = crate::style::history_prompt_style();

        let wrapped = word_wrap_lines(
            self.message.lines().map(|l| Line::from(l).style(style)),
            // Wrap algorithm matches textarea.rs.
            RtOptions::new(usize::from(wrap_width))
                .wrap_algorithm(textwrap::WrapAlgorithm::FirstFit),
        );

        lines.push(Line::from("").style(style));
        lines.extend(prefix_lines(wrapped, "› ".bold().dim(), "  ".into()));
        lines.push(Line::from("").style(style));
        lines
    }
}

#[derive(Debug)]
pub(crate) struct ReasoningSummaryCell {
    content: String,
    transcript_only: bool,
}

impl ReasoningSummaryCell {
    pub(crate) fn new(content: String, transcript_only: bool) -> Self {
        Self {
            content,
            transcript_only,
        }
    }

    fn lines(&self, width: u16) -> Vec<Line<'static>> {
        let mut lines: Vec<Line<'static>> = Vec::new();
        append_markdown(
            &self.content,
            Some((width as usize).saturating_sub(2)),
            &mut lines,
        );
        let summary_style = Style::default().dim().italic();
        let summary_lines = lines
            .into_iter()
            .map(|mut line| {
                line.spans = line
                    .spans
                    .into_iter()
                    .map(|span| span.patch_style(summary_style))
                    .collect();
                line
            })
            .collect::<Vec<_>>();

        word_wrap_lines(
            &summary_lines,
            RtOptions::new(width as usize)
                .initial_indent("• ".dim().into())
                .subsequent_indent("  ".into()),
        )
    }
}

impl HistoryCell for ReasoningSummaryCell {
    fn display_lines(&self, width: u16) -> Vec<Line<'static>> {
        if self.transcript_only {
            Vec::new()
        } else {
            self.lines(width)
        }
    }

    fn desired_height(&self, width: u16) -> u16 {
        if self.transcript_only {
            0
        } else {
            self.lines(width).len() as u16
        }
    }

    fn transcript_lines(&self, width: u16) -> Vec<Line<'static>> {
        self.lines(width)
    }

    fn desired_transcript_height(&self, width: u16) -> u16 {
        self.lines(width).len() as u16
    }
}

#[derive(Debug)]
pub(crate) struct AgentMessageCell {
    lines: Vec<Line<'static>>,
    is_first_line: bool,
}

impl AgentMessageCell {
    pub(crate) fn new(lines: Vec<Line<'static>>, is_first_line: bool) -> Self {
        Self {
            lines,
            is_first_line,
        }
    }
}

impl HistoryCell for AgentMessageCell {
    fn display_lines(&self, width: u16) -> Vec<Line<'static>> {
        word_wrap_lines(
            &self.lines,
            RtOptions::new(width as usize)
                .initial_indent(if self.is_first_line {
                    "• ".dim().into()
                } else {
                    "  ".into()
                })
                .subsequent_indent("  ".into()),
        )
    }

    fn is_stream_continuation(&self) -> bool {
        !self.is_first_line
    }
}

#[derive(Debug)]
pub(crate) struct PlainHistoryCell {
    lines: Vec<Line<'static>>,
}

impl HistoryCell for PlainHistoryCell {
    fn display_lines(&self, _width: u16) -> Vec<Line<'static>> {
        self.lines.clone()
    }
}

#[derive(Debug)]
pub(crate) struct PatchHistoryCell {
    changes: HashMap<PathBuf, FileChange>,
    cwd: PathBuf,
}

impl HistoryCell for PatchHistoryCell {
    fn display_lines(&self, width: u16) -> Vec<Line<'static>> {
        create_diff_summary(&self.changes, &self.cwd, width as usize)
    }
}

/// Create a new `PendingPatch` cell that lists the file‑level summary of
/// a proposed patch. The summary lines should already be formatted (e.g.
/// "A path/to/file.rs").
pub(crate) fn new_patch_event(
    changes: HashMap<PathBuf, FileChange>,
    cwd: &Path,
) -> PatchHistoryCell {
    PatchHistoryCell {
        changes,
        cwd: cwd.to_path_buf(),
    }
}

pub(crate) fn new_user_prompt(message: String) -> UserHistoryCell {
    UserHistoryCell { message }
}

pub(crate) fn new_warning_event(message: String) -> PlainHistoryCell {
    PlainHistoryCell {
        lines: vec![vec![format!("⚠ {message}").yellow()].into()],
    }
}

pub(crate) fn new_info_event(message: String, hint: Option<String>) -> PlainHistoryCell {
    let mut line = vec!["• ".dim(), message.into()];
    if let Some(hint) = hint {
        line.push(" ".into());
        line.push(hint.dark_gray());
    }
    let lines: Vec<Line<'static>> = vec![line.into()];
    PlainHistoryCell { lines }
}

pub(crate) fn new_error_event(message: String) -> PlainHistoryCell {
    // Use a hair space (U+200A) to create a subtle, near-invisible separation
    // before the text. VS16 is intentionally omitted to keep spacing tighter
    // in terminals like Ghostty.
    let lines: Vec<Line<'static>> = vec![vec![format!("■ {message}").red()].into()];
    PlainHistoryCell { lines }
}

/// Kvist: a line of the person's page (`remembered`), ending in the command that takes it back while it can
/// be. Nothing here is clickable. Clones share the words: the full-screen conversation redraws its cells and
/// changes the line in place, which the scrollback of inline mode cannot.
#[derive(Clone, Debug)]
pub(crate) struct RememberedCell {
    /// The message and whether it can still be taken back.
    line: Arc<Mutex<(String, bool)>>,
}

impl RememberedCell {
    pub(crate) fn new(message: &str, offered: bool) -> Self {
        Self { line: Arc::new(Mutex::new((plain(message), offered))) }
    }

    /// The line was taken back: these are its new words.
    pub(crate) fn taken_back(&self, message: &str) {
        *self.line.lock().unwrap_or_else(PoisonError::into_inner) = (plain(message), false);
    }

    /// Another line stands for this one now.
    pub(crate) fn close(&self) {
        self.line.lock().unwrap_or_else(PoisonError::into_inner).1 = false;
    }
}

/// Inline mode writes a cell's text to the terminal as it is, so no control character may be left in it.
fn plain(text: &str) -> String {
    text.replace(char::is_control, " ")
}

impl HistoryCell for RememberedCell {
    fn display_lines(&self, width: u16) -> Vec<Line<'static>> {
        let (message, offered) = self.line.lock().unwrap_or_else(PoisonError::into_inner).clone();
        let mut line: Line<'static> = vec!["✓ ".dim(), message.into()].into();
        if offered {
            line.push_span(" · /memory undo".dim());
        }
        // Broken at blanks only: the default would split "/memory" after its slash.
        let options = RtOptions::new(usize::from(width)).word_separator(textwrap::WordSeparator::AsciiSpace);
        word_wrap_lines([line], options.subsequent_indent("  ".into()))
    }
}

/// Kvist: a Markdown block under a bold title, indented like Codex's plan
/// update (`• Updated Plan` / `  └ …`). Used for the plan the model proposes
/// and for the core's notices.
#[derive(Debug)]
pub(crate) struct TitledMarkdownCell {
    title: String,
    markdown: String,
}

impl TitledMarkdownCell {
    pub(crate) fn new(title: String, markdown: String) -> Self {
        Self { title, markdown }
    }
}

impl HistoryCell for TitledMarkdownCell {
    fn display_lines(&self, width: u16) -> Vec<Line<'static>> {
        let mut body: Vec<Line<'static>> = Vec::new();
        append_markdown(&self.markdown, Some((width as usize).saturating_sub(4)), &mut body);
        let mut lines: Vec<Line<'static>> = vec![vec!["• ".dim(), self.title.clone().bold()].into()];
        lines.extend(prefix_lines(body, "  └ ".dim(), "    ".into()));
        lines
    }
}

/// Kvist: a whole Markdown answer that did not stream (`message`, `final`),
/// drawn as Codex draws a streamed one.
#[derive(Debug)]
pub(crate) struct MarkdownMessageCell {
    markdown: String,
}

impl MarkdownMessageCell {
    pub(crate) fn new(markdown: String) -> Self {
        Self { markdown }
    }
}

impl HistoryCell for MarkdownMessageCell {
    fn display_lines(&self, width: u16) -> Vec<Line<'static>> {
        let mut lines: Vec<Line<'static>> = Vec::new();
        append_markdown(&self.markdown, Some((width as usize).saturating_sub(2)), &mut lines);
        AgentMessageCell::new(lines, true).display_lines(width)
    }
}

/// A Kvist tool call that is neither a command nor reading (the web, helpers,
/// skills, …), drawn as Codex draws an MCP tool call: `• Calling label`, then
/// `• Called label` with the result's first lines under it.
#[derive(Debug)]
pub(crate) struct ToolCallCell {
    call_id: String,
    label: String,
    start_time: Instant,
    result: Option<Result<String, String>>,
}

impl ToolCallCell {
    pub(crate) fn new(call_id: String, label: String) -> Self {
        Self { call_id, label, start_time: Instant::now(), result: None }
    }

    pub(crate) fn call_id(&self) -> &str {
        &self.call_id
    }

    pub(crate) fn complete(&mut self, result: Result<String, String>) {
        self.result = Some(result);
    }

    pub(crate) fn is_active(&self) -> bool {
        self.result.is_none()
    }

    pub(crate) fn mark_failed(&mut self) {
        if self.result.is_none() {
            self.result = Some(Err(strings().failed.to_string()));
        }
    }
}

impl HistoryCell for ToolCallCell {
    fn display_lines(&self, width: u16) -> Vec<Line<'static>> {
        let s = strings();
        let mut lines: Vec<Line<'static>> = Vec::new();
        let status = self.result.as_ref().map(Result::is_ok);
        let bullet = match status {
            Some(true) => "•".green().bold(),
            Some(false) => "•".red().bold(),
            None => crate::exec_cell::spinner(Some(self.start_time)),
        };
        let header_text = if status.is_some() { s.called } else { s.calling };

        let label_line = Line::from(self.label.clone());
        let mut header = Line::from(vec![bullet, " ".into(), header_text.bold(), " ".into()]);
        let reserved = header.width();
        let opts = RtOptions::new((width as usize).saturating_sub(reserved).max(1))
            .initial_indent("".into())
            .subsequent_indent("".into());
        let mut wrapped = word_wrap_lines(std::iter::once(label_line), opts).into_iter();
        if let Some(first) = wrapped.next() {
            header.extend(first.spans);
        }
        lines.push(header);
        let rest: Vec<Line<'static>> = wrapped.collect();
        lines.extend(prefix_lines(rest, "    ".into(), "    ".into()));

        let detail_wrap_width = (width as usize).saturating_sub(4).max(1);
        let detail = match &self.result {
            Some(Ok(output)) => output.clone(),
            Some(Err(error)) => error.clone(),
            None => String::new(),
        };
        let shown = crate::text_formatting::format_and_truncate_tool_result(
            detail.trim(),
            crate::exec_cell::TOOL_CALL_MAX_LINES,
            width as usize,
        );
        if !shown.is_empty() {
            let detail_lines: Vec<Line<'static>> = shown
                .split('\n')
                .flat_map(|segment| {
                    word_wrap_lines(
                        std::iter::once(Line::from(segment.to_string().dim())),
                        RtOptions::new(detail_wrap_width),
                    )
                })
                .collect();
            lines.extend(prefix_lines(detail_lines, "  └ ".dim(), "    ".into()));
        }
        lines
    }
}

/// The latest Codex's completion line after the answer: how long the turn
/// worked and when it finished ("Worked for 12s • 11:40 PM"), dim and indented.
#[derive(Debug)]
pub struct FinalMessageSeparator {
    elapsed_seconds: Option<u64>,
    completed_at: String,
}
impl FinalMessageSeparator {
    pub(crate) fn new(elapsed_seconds: Option<u64>, completed_at: String) -> Self {
        Self { elapsed_seconds, completed_at }
    }

    fn label(&self) -> String {
        let elapsed = self.elapsed_seconds.map(|seconds| match seconds {
            0 => format!("{} <1s", strings().worked_for),
            seconds => format!("{} {}", strings().worked_for, super::status_indicator_widget::fmt_elapsed_compact(seconds)),
        });
        [elapsed, Some(self.completed_at.clone()).filter(|at| !at.is_empty())]
            .into_iter()
            .flatten()
            .collect::<Vec<_>>()
            .join(" • ")
    }
}
impl HistoryCell for FinalMessageSeparator {
    fn display_lines(&self, width: u16) -> Vec<Line<'static>> {
        let label = self.label();
        if width == 0 || label.is_empty() {
            return Vec::new();
        }
        let indent = if width > 2 { "  " } else { "" };
        let options = textwrap::Options::new(usize::from(width)).initial_indent(indent).subsequent_indent(indent);
        textwrap::wrap(&label, options).into_iter().map(|line| Line::from(line.into_owned()).dim()).collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn text(cell: &dyn HistoryCell, width: u16) -> Vec<String> {
        cell.display_lines(width).iter().map(|l| l.spans.iter().map(|s| s.content.as_ref()).collect()).collect()
    }

    #[test]
    fn the_turn_ends_with_codexs_worked_for_line() {
        let worked = strings().worked_for;
        let cell = FinalMessageSeparator::new(Some(12), "11:40 PM".to_string());
        assert_eq!(text(&cell, 80), [format!("  {worked} 12s • 11:40 PM")]);
        let quick = FinalMessageSeparator::new(Some(0), String::new());
        assert_eq!(text(&quick, 80), [format!("  {worked} <1s")]);
        assert!(text(&FinalMessageSeparator::new(None, String::new()), 80).is_empty());
    }
}
