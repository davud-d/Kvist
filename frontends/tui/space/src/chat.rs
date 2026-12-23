// The conversation laid out as rows of a column, the way OpenCode lays out a
// session, but as a chat: the person's messages are blue bubbles on the
// right, the agent's words and work run down the left. A call is one inline
// row (an icon and what it does), a helper is a Task row with its current
// call under it, and anything with more to show opens with a click.

use std::time::Instant;

use ratatui::style::{Color, Modifier, Style};
use ratatui::text::{Line, Span};
use unicode_width::UnicodeWidthStr;

use crate::glyphs::glyphs;
use crate::markdown::{self, wrap};
use crate::palette::Palette;
use crate::sidebar::fit;
use crate::state::{Agent, HelperState, Item, Run, Session, Tone, Tool, Undo, titlecase};
use crate::strings::{self, strings};
use crate::typing::heading;

/// One row of the column.
pub struct Row {
    pub line: Line<'static>,
    /// Cells from the column's left edge.
    pub x: u16,
    /// A background over this many cells from `x` (the bubble).
    pub fill: Option<(u16, ratatui::style::Color)>,
    /// The item a click on this row opens or closes.
    pub target: Option<usize>,
    /// The first span is a spinner to turn while drawing.
    pub spin: bool,
    /// A click on this row opens the text the context holds (a compaction's), not the item itself.
    pub context: bool,
    /// The item whose streaming write or edit this row belongs to, for the wheel.
    pub block: Option<usize>,
}

impl Row {
    fn plain(line: Line<'static>) -> Row {
        Row { line, x: 0, fill: None, target: None, spin: false, context: false, block: None }
    }

    fn blank() -> Row {
        Row::plain(Line::default())
    }
}

/// How many cells a line takes.
pub fn line_width(line: &Line) -> usize {
    line.spans.iter().map(|s| s.content.width()).sum()
}

fn icon_of(kind: &str) -> &'static str {
    let g = glyphs();
    match kind {
        "read" | "list" | "git" => g.read,
        "search" => g.search,
        "write" | "edit" | "delete" => g.write,
        "terminal" => g.shell,
        "web" => g.web_search,
        "skill" => g.browser,
        _ => g.other,
    }
}

#[cfg(test)]
pub fn layout(session: &Session, width: u16, palette: &Palette, now: Instant) -> Vec<Row> {
    layout_with(session, width, width, palette, now)
}

/// `block_width` is the width of a streaming code block: on wide screens it
/// uses the room the conversation column leaves, on narrow ones the column's.
pub fn layout_with(session: &Session, width: u16, block_width: u16, palette: &Palette, now: Instant) -> Vec<Row> {
    let mut rows = Vec::new();
    let mut previous: Option<&Item> = None;
    for (index, item) in session.items.iter().enumerate() {
        let stopped = matches!((previous, item), (Some(Item::Tool(_)), Item::Note { tone: Tone::Muted, .. }));
        // A typed command's output hangs right under the person's line, and the word of a stop under the call it ended.
        let tight = stopped || matches!((previous, item), (Some(Item::Tool(_)), Item::Tool(_)) | (Some(Item::User(_)), Item::Tool(Tool { typed: true, .. })));
        if previous.is_some() && !tight {
            rows.push(Row::blank());
        }
        match item {
            Item::User(text) => match text.strip_prefix('!') {
                Some(command) => shell_line(&mut rows, command, width, palette),
                None => bubble(&mut rows, text, width, palette, palette.blue),
            },
            Item::Said { text, tone, .. } => said(&mut rows, text, *tone, width, palette),
            Item::Thought { text, seconds, open, .. } => thought(&mut rows, index, text, *seconds, *open, width, palette),
            Item::Tool(tool) if tool.typed => typed_rows(&mut rows, index, tool, width, palette),
            Item::Tool(tool) => tool_rows(&mut rows, index, tool, width, block_width, palette, now),
            Item::Agent(agent) => agent_rows(&mut rows, index, agent, width, palette),
            Item::Ended { role, task, state, .. } => ended_row(&mut rows, index, role, task, *state, width, palette),
            Item::Note { text, .. } if stopped => stop_line(&mut rows, text, width, palette),
            Item::Note { text, tone } => note(&mut rows, text, *tone, width, palette),
            Item::Compaction(block) => crate::compaction::rows(&mut rows, index, block, width, palette, session.reads_context),
            Item::Aside { text, .. } => aside(&mut rows, text, width, palette),
            Item::Remembered { message, undo, .. } => remembered(&mut rows, index, message, *undo, width, palette),
        }
        previous = Some(item);
    }
    rows
}

/// "Stopped · what instead?" under the call the person stopped.
fn stop_line(rows: &mut Vec<Row>, text: &str, width: u16, palette: &Palette) {
    let style = Style::default().fg(palette.gray);
    let hook = (format!("  {} ", glyphs().hook), style);
    for line in wrap(&[(text.to_string(), style)], usize::from(width), &[hook], &[("    ".into(), style)]) {
        rows.push(Row::plain(line));
    }
}

/// The person's message: a blue bubble against the right edge, its corners
/// softened by half blocks above and below.
fn bubble(rows: &mut Vec<Row>, text: &str, width: u16, palette: &Palette, ground: Color) {
    let most = (usize::from(width) * 3 / 4).max(12);
    let style = Style::default().fg(palette.white).bg(ground);
    let spans = markdown::inline_code_spans(text, palette, style);
    let lines = wrap(&spans, most - 4, &[], &[]);
    let inner = lines.iter().map(line_width).max().unwrap_or(0);
    let outer = (inner + 4) as u16;
    let x = width.saturating_sub(outer);
    let edge = Style::default().fg(ground);
    rows.push(Row { line: Line::from(Span::styled("▄".repeat(usize::from(outer)), edge)), x, fill: None, target: None, spin: false, context: false, block: None });
    for line in lines {
        let mut spans = vec![Span::styled("  ", style)];
        spans.extend(line.spans);
        rows.push(Row { line: Line::from(spans), x, fill: Some((outer, ground)), target: None, spin: false, context: false, block: None });
    }
    rows.push(Row { line: Line::from(Span::styled("▀".repeat(usize::from(outer)), edge)), x, fill: None, target: None, spin: false, context: false, block: None });
}

/// A command the person typed after "!": a terminal's line rather than a bubble, across the column on a raised
/// ground, the "!" in the colour of the shell field.
fn shell_line(rows: &mut Vec<Row>, command: &str, width: u16, palette: &Palette) {
    let ground = Style::default().bg(palette.raised);
    let mark = (" ! ".to_string(), ground.fg(palette.shell).add_modifier(Modifier::BOLD));
    let text = (command.trim().to_string(), ground.fg(palette.white));
    for line in wrap(&[text], usize::from(width.saturating_sub(1)), &[mark], &[("   ".into(), ground)]) {
        rows.push(Row { line, x: 0, fill: Some((width, palette.raised)), target: None, spin: false, context: false, block: None });
    }
}

/// Lines of a typed command's output shown before "… +N lines".
const TYPED_LINES: usize = 10;

/// What a typed command printed, hanging from a hook under the person's line, as Claude Code shows it: while it
/// runs the newest lines and a spinner, once it ends the first lines, the rest a click away.
fn typed_rows(rows: &mut Vec<Row>, index: usize, tool: &Tool, width: u16, palette: &Palette) {
    let g = glyphs();
    let s = strings();
    let running = tool.run == Run::Running;
    let lines: Vec<&str> = tool.output.trim_end().lines().collect();
    let (shown, earlier, later) = match (running, tool.open) {
        (_, true) => (&lines[..], 0, 0),
        (true, false) => {
            let start = lines.len().saturating_sub(TYPED_LINES);
            (&lines[start..], start, 0)
        }
        (false, false) => {
            let end = lines.len().min(TYPED_LINES);
            (&lines[..end], 0, lines.len() - end)
        }
    };
    let hook = (format!("  {} ", g.hook), Style::default().fg(palette.faint));
    let pad = ("    ".to_string(), Style::default());
    let more = Style::default().fg(palette.faint);
    let mut first = true;
    let mut put = |rows: &mut Vec<Row>, text: String, style: Style, target: Option<usize>| {
        let lead = if first { hook.clone() } else { pad.clone() };
        first = false;
        for (n, line) in wrap(&[(markdown::keep_indent(&text), style)], usize::from(width), &[lead], std::slice::from_ref(&pad)).into_iter().enumerate() {
            rows.push(Row { line, x: 0, fill: None, target: if n == 0 { target } else { None }, spin: false, context: false, block: None });
        }
    };
    if earlier > 0 {
        put(rows, format!("{} {earlier} {}", g.ellipsis, s.earlier_lines), more, None);
    }
    for line in shown {
        put(rows, (*line).to_string(), Style::default().fg(palette.white), None);
    }
    if later > 0 {
        put(rows, format!("{} +{later} {} {}", g.ellipsis, s.more_lines, g.closed), more, Some(index));
    } else if tool.open && lines.len() > TYPED_LINES {
        put(rows, g.opened.to_string(), more, Some(index));
    }
    if running {
        // The spinner stands where the next line will come, so a command that prints nothing still shows it works.
        let x = if first { 2 } else { 4 };
        rows.push(Row { line: Line::from(Span::styled(format!("{} ", g.spinners[0][0]), Style::default().fg(palette.shell))), x, fill: None, target: None, spin: true, context: false, block: None });
        return;
    }
    if lines.is_empty() && tool.run == Run::Done {
        put(rows, s.no_output.to_string(), more, None);
    }
    if tool.run == Run::Failed {
        let failure = if tool.summary.is_empty() { s.command_failed.to_string() } else { tool.summary.clone() };
        put(rows, failure, Style::default().fg(palette.red), None);
    }
}

fn said(rows: &mut Vec<Row>, text: &str, tone: Tone, width: u16, palette: &Palette) {
    let base = match tone {
        Tone::Muted => Style::default().fg(palette.gray),
        _ => Style::default().fg(palette.white),
    };
    rows.extend(markdown::render(text, width, palette, base).into_iter().map(Row::plain));
}

/// The aside uses the same Markdown as a reply, with a grey label to tell them apart.
fn aside(rows: &mut Vec<Row>, text: &str, width: u16, palette: &Palette) {
    let base = Style::default().fg(palette.white);
    rows.extend(markdown::render_with_label(text, width, palette, base, Some("· summary")).into_iter().map(Row::plain));
}

pub(crate) fn note(rows: &mut Vec<Row>, text: &str, tone: Tone, width: u16, palette: &Palette) {
    let (prefix, style) = match tone {
        Tone::Error => (format!("{} ", glyphs().error), Style::default().fg(palette.white).add_modifier(Modifier::BOLD)),
        _ => (String::new(), Style::default().fg(palette.gray)),
    };
    let pad = " ".repeat(prefix.width());
    let lines = wrap(&[(text.to_string(), style)], usize::from(width), &[(prefix, style)], &[(pad, style)]);
    rows.extend(lines.into_iter().map(Row::plain));
}

/// "✓ noted: …  undo". Grey is for what can be pressed, so the line itself is white and only the word is grey;
/// the row that holds the word names the item, and `view.rs` makes the word alone clickable.
fn remembered(rows: &mut Vec<Row>, index: usize, message: &str, undo: Undo, width: u16, palette: &Palette) {
    let text = Style::default().fg(palette.white);
    let mark = (format!("{} ", glyphs().done), text);
    let mut lines = wrap(&[(message.to_string(), text)], usize::from(width), &[mark], &[("  ".to_string(), text)]);
    let color = match undo {
        Undo::Offered => palette.gray,
        Undo::Asked => palette.faint,
        Undo::Closed => {
            rows.extend(lines.into_iter().map(Row::plain));
            return;
        }
    };
    append_word(&mut lines, Span::styled(strings().undo, Style::default().fg(color)), usize::from(width), text);
    let last = lines.len() - 1;
    let target = (undo == Undo::Offered).then_some(index);
    rows.extend(lines.into_iter().enumerate().map(|(n, line)| Row { target: target.filter(|_| n == last), ..Row::plain(line) }));
}

/// Puts `word` two cells after the text. Where it does not fit, the text's last word goes down with it, so
/// that the word never stands cut off from what it takes back.
fn append_word(lines: &mut Vec<Line<'static>>, word: Span<'static>, width: usize, style: Style) {
    let two = Span::styled("  ", style);
    let tail = two.width() + word.width();
    let Some(last) = lines.last_mut() else { return };
    if line_width(last) + tail <= width {
        last.spans.extend([two, word]);
        return;
    }
    let mut next = vec![two.clone()];
    // Only a whole word, which has a blank before it: one longer than the line was cut into characters.
    if let [_, .., blank, moved] = last.spans.as_slice()
        && blank.content.trim().is_empty()
        && two.width() + moved.width() + tail <= width
    {
        next.extend([moved.clone(), two]);
        last.spans.truncate(last.spans.len() - 2);
    }
    next.push(word);
    lines.push(Line::from(next));
}

fn thought(rows: &mut Vec<Row>, index: usize, text: &str, seconds: Option<f32>, open: bool, width: u16, palette: &Palette) {
    let s = strings();
    let muted = Style::default().fg(palette.gray).add_modifier(Modifier::ITALIC);
    let bar = (format!("{} ", glyphs().thought), Style::default().fg(palette.faint));
    let head = match seconds {
        None => {
            rows.push(Row { line: Line::from(vec![Span::styled("⠋ ", muted), Span::styled(s.thinking, muted)]), x: 0, fill: None, target: Some(index), spin: true, context: false, block: None });
            // The last few lines of the thought as it is written.
            // The headings are shown on the line above, one at a time.
            let body: Vec<&str> = text.lines().filter(|l| !l.trim().is_empty() && heading(l).is_none()).collect();
            if body.is_empty() {
                return;
            }
            let lines = wrap(&[(body.join("\n"), muted)], usize::from(width), std::slice::from_ref(&bar), std::slice::from_ref(&bar));
            let tail = lines.len().saturating_sub(3);
            rows.extend(lines.into_iter().skip(tail).map(Row::plain));
            return;
        }
        Some(seconds) => format!("{} {}", s.thought_for, duration(seconds as f64)),
    };
    let marker = if text.trim().is_empty() { String::new() } else { format!(" {}", if open { glyphs().opened } else { glyphs().closed }) };
    let target = (!text.trim().is_empty()).then_some(index);
    rows.push(Row { line: Line::from(vec![Span::styled(bar.0.clone(), bar.1), Span::styled(format!("{head}{marker}"), muted)]), x: 0, fill: None, target, spin: false, context: false, block: None });
    if !open {
        return;
    }
    let bright = Style::default().fg(palette.white).add_modifier(Modifier::BOLD);
    for line in text.lines().filter(|l| !l.trim().is_empty()) {
        let span = heading(line).map_or_else(|| (line.to_string(), muted), |title| (title.to_string(), bright));
        let lines = wrap(&[span], usize::from(width), std::slice::from_ref(&bar), std::slice::from_ref(&bar));
        rows.extend(lines.into_iter().map(Row::plain));
    }
}

pub fn duration(seconds: f64) -> String {
    let total = seconds.round() as u64;
    match total {
        0..=59 => format!("{}s", total.max(1)),
        60..=3599 => format!("{}m {}s", total / 60, total % 60),
        _ => format!("{}h {}m", total / 3600, (total % 3600) / 60),
    }
}

fn tool_rows(rows: &mut Vec<Row>, index: usize, tool: &Tool, width: u16, block_width: u16, palette: &Palette, now: Instant) {
    let g = glyphs();
    let running = tool.run == Run::Running;
    let text_style = Style::default().fg(if running { palette.white } else { palette.gray });
    let icon = match tool.run {
        Run::Running => "⠋",
        Run::Failed => g.failed,
        Run::Done => icon_of(&tool.kind),
    };
    let mut spans = vec![Span::styled(format!("{icon} "), text_style), Span::styled(if tool.label == tool.input { tool.label.clone() } else { titlecase(&tool.label) }, text_style)];
    if let Some((added, removed)) = tool.lines {
        spans.push(Span::styled(format!("  +{added}"), Style::default().fg(palette.added)));
        if removed > 0 {
            spans.push(Span::styled(crate::sidebar::removed_suffix(removed), Style::default().fg(palette.red)));
        }
    }
    if tool.run == Run::Failed && !tool.summary.is_empty() {
        spans.push(Span::styled(format!(" · {}", tool.summary), Style::default().fg(palette.white)));
    }
    let has_more = !tool.output.trim().is_empty() || tool.patch.is_some() || tool.input.contains('\n');
    if has_more {
        spans.push(Span::styled(format!(" {}", if tool.open { g.opened } else { g.closed }), Style::default().fg(palette.faint)));
    }
    let first = Line::from(spans);
    // Long labels wrap under the icon.
    let flat: Vec<(String, Style)> = first.spans.iter().skip(1).map(|s| (s.content.to_string(), s.style)).collect();
    let lines = wrap(&flat, usize::from(width), &[(format!("{icon} "), text_style)], &[("  ".into(), text_style)]);
    for (n, line) in lines.into_iter().enumerate() {
        rows.push(Row { line, x: 0, fill: None, target: has_more.then_some(index), spin: n == 0 && running, context: false, block: None });
    }
    // A running command shows its last lines as they come.
    if running && !tool.output.trim().is_empty() && !tool.open {
        let tail: Vec<&str> = tool.output.trim_end().lines().rev().take(3).collect();
        for line in tail.into_iter().rev() {
            block_line(rows, line, Style::default().fg(palette.faint), width, palette);
        }
    }
    if tool.open {
        if !tool.input.is_empty() && tool.kind == "terminal" {
            block_line(rows, &format!("$ {}", tool.input), Style::default().fg(palette.white), width, palette);
        }
        if let Some(patch) = &tool.patch {
            for line in patch.lines() {
                block_line(rows, line, patch_style(line, palette), width, palette);
            }
        } else {
            for line in tool.output.lines() {
                block_line(rows, line, Style::default().fg(palette.gray), width, palette);
            }
        }
    }
    stream_rows(rows, index, tool, block_width, palette, now);
}

/// The code of a write or edit still being typed, under its call row.
fn stream_rows(rows: &mut Vec<Row>, index: usize, tool: &Tool, width: u16, palette: &Palette, now: Instant) {
    let Some(block) = &tool.stream else { return };
    for line in block.lines(width, now, palette) {
        rows.push(Row { line, x: 0, fill: None, target: None, spin: false, context: false, block: Some(index) });
    }
}

pub fn patch_style(line: &str, palette: &Palette) -> Style {
    if line.starts_with("+++") || line.starts_with("---") {
        Style::default().fg(palette.gray).add_modifier(Modifier::BOLD)
    } else if line.starts_with('+') {
        Style::default().fg(palette.added)
    } else if line.starts_with('-') {
        Style::default().fg(palette.red)
    } else if line.starts_with("@@") {
        Style::default().fg(palette.faint)
    } else {
        Style::default().fg(palette.gray)
    }
}

/// A line of a call's opened content, behind a faint bar.
fn block_line(rows: &mut Vec<Row>, text: &str, style: Style, width: u16, palette: &Palette) {
    let bar = (format!("  {} ", glyphs().thought), Style::default().fg(palette.faint));
    for line in wrap(&[(markdown::keep_indent(text), style)], usize::from(width), std::slice::from_ref(&bar), std::slice::from_ref(&bar)) {
        rows.push(Row::plain(line));
    }
}

/// OpenCode's Task row: "Reader Task — what it does", and under it the call it
/// makes now, or when it is over how many calls it made and how long it took.
/// A click opens the helper's own session.
fn agent_rows(rows: &mut Vec<Row>, index: usize, agent: &Agent, width: u16, palette: &Palette) {
    let g = glyphs();
    let s = strings();
    let running = agent.state == HelperState::Running;
    let main = Style::default().fg(if running { palette.white } else { palette.gray });
    let icon = match agent.state {
        HelperState::Running => "⠋",
        HelperState::Paused | HelperState::Unknown => g.bullet,
        HelperState::Done => g.done,
        HelperState::Failed | HelperState::Stopped => g.failed,
    };
    let title = format!("{} {} {} {}", titlecase(&agent.role), s.task, g.dash, agent.task.lines().next().unwrap_or(""));
    let lines = wrap(&[(title, main)], usize::from(width), &[(format!("{icon} "), main)], &[("  ".into(), main)]);
    for (n, line) in lines.into_iter().enumerate() {
        rows.push(Row { line, x: 0, fill: None, target: Some(index), spin: n == 0 && running, context: false, block: None });
    }
    let detail = Style::default().fg(palette.gray);
    let prefix = format!("  {} ", g.nested);
    let pad = " ".repeat(prefix.width());
    for line in wrap(&[(under_task(agent), detail)], usize::from(width), &[(prefix, detail)], &[(pad, detail)]) {
        rows.push(Row { line, x: 0, fill: None, target: Some(index), spin: false, context: false, block: None });
    }
}

/// The second line of a Task. A replayed journal kept no helper's calls, so none are counted then.
fn under_task(agent: &Agent) -> String {
    let s = strings();
    let counted = |rest: &str| match agent.calls {
        0 => rest.to_string(),
        n => format!("{} · {rest}", strings::toolcalls(n)),
    };
    let text = match agent.state {
        HelperState::Running if agent.current.is_empty() => s.delegating.to_string(),
        HelperState::Running => titlecase(&agent.current),
        HelperState::Paused => counted(s.paused),
        HelperState::Done => match agent.took {
            Some(took) if agent.calls > 0 => counted(&duration(took.as_secs_f64())),
            _ => counted(s.finished),
        },
        HelperState::Stopped => counted(s.stopped_state),
        HelperState::Unknown => counted(s.unknown_end),
        HelperState::Failed if agent.summary.is_empty() => counted(s.failed),
        HelperState::Failed => counted(&agent.summary),
    };
    text.trim_end().to_string()
}

/// OpenCode's completion notice: "↳ Reader finished · what it did", one line.
fn ended_row(rows: &mut Vec<Row>, index: usize, role: &str, task: &str, state: HelperState, width: u16, palette: &Palette) {
    let s = strings();
    let (mark, word, color) = match state {
        HelperState::Failed => ("!", s.failed_state, palette.red),
        HelperState::Stopped => ("!", s.stopped_state, palette.white),
        _ => (glyphs().nested, s.finished, palette.white),
    };
    let head = format!("{mark} {} {word}", titlecase(role));
    let room = usize::from(width).saturating_sub(head.width());
    let rest = fit(&format!(" · {}", task.lines().next().unwrap_or("")), room, false);
    let line = Line::from(vec![Span::styled(head, Style::default().fg(color)), Span::styled(rest, Style::default().fg(palette.gray))]);
    rows.push(Row { line, x: 0, fill: None, target: Some(index), spin: false, context: false, block: None });
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::palette::Depth;
    use serde_json::json;
    use std::time::Instant;

    fn text(rows: &[Row]) -> Vec<String> {
        rows.iter().map(|r| r.line.spans.iter().map(|s| s.content.as_ref()).collect()).collect()
    }

    #[test]
    fn the_word_of_a_stop_hangs_under_the_call_it_ended() {
        let palette = Palette::new(Depth::True);
        let mut session = Session::new();
        let now = Instant::now();
        let stop = json!({"type": "final", "message": "Stopped · What now?", "outcome": "incomplete", "paused": true});
        session.apply(&json!({"type": "step", "step": 1, "call_id": "c1", "tool": {"kind": "terminal", "name": {"en": "Terminal", "ru": "Терминал"}, "target": "sleep 30", "input": {"command": "sleep 30"}}, "user_message": ""}), now, false);
        session.apply(&json!({"type": "action_result", "call_id": "c1", "ok": false, "summary": "Command stopped"}), now, false);
        session.apply(&stop, now, false);
        let rows = layout(&session, 60, &palette, now);
        assert_eq!(rows.len(), 2, "no gap between the call and the word");
        assert_eq!(text(&rows)[1], format!("  {} Stopped · What now?", glyphs().hook));
        assert_eq!(rows[1].line.spans.last().unwrap().style.fg, Some(palette.gray));

        let mut session = Session::new();
        session.apply(&json!({"type": "user", "text": "hi"}), now, false);
        session.apply(&stop, now, false);
        assert_eq!(text(&layout(&session, 60, &palette, now)).last().unwrap().trim(), "Stopped · What now?", "with no call it stands alone");
    }

    #[test]
    fn a_typed_command_is_a_line_across_the_column_with_its_output_hanging_under_it() {
        let palette = Palette::new(Depth::True);
        let mut session = Session::new();
        let now = Instant::now();
        session.apply(&json!({"type": "user", "text": "!seq 12"}), now, false);
        session.apply(&json!({"type": "step", "step": 0, "call_id": "shell-1", "tool": {"kind": "terminal", "name": {"en": "Terminal", "ru": "Терминал"}, "target": "seq 12", "input": {"command": "seq 12"}}, "user_message": ""}), now, false);
        session.apply(&json!({"type": "action_output", "step": 0, "call_id": "shell-1", "output": "1\n2"}), now, false);
        let running = layout(&session, 40, &palette, now);
        assert_eq!(running[0].x, 0);
        assert_eq!(running[0].fill, Some((40, palette.raised)));
        assert_eq!(text(&running)[..3], [" ! seq 12".to_string(), format!("  {} 1", glyphs().hook), "    2".to_string()]);
        assert!(running.last().is_some_and(|row| row.spin), "a running command shows a spinner");

        let output: String = (1..=12).map(|n| format!("{n}\n")).collect();
        session.apply(&json!({"type": "action_result", "step": 0, "call_id": "shell-1", "tool": {"kind": "terminal", "name": {"en": "Terminal", "ru": "Терминал"}}, "ok": true, "summary": "", "output": output, "exit_code": 0}), now, false);
        let done = text(&layout(&session, 40, &palette, now));
        assert_eq!(done.len(), 1 + 10 + 1, "the command, ten lines, and the rest folded");
        assert!(done.last().is_some_and(|row| row.contains("+2")));
    }

    #[test]
    fn the_persons_message_sits_right_and_the_agents_left() {
        let palette = Palette::new(Depth::True);
        let mut session = Session::new();
        let now = Instant::now();
        session.apply(&json!({"type": "user", "text": "hello there"}), now, false);
        session.apply(&json!({"type": "message", "markdown": "Hi!"}), now, false);
        let rows = layout(&session, 60, &palette, now);
        assert_eq!(rows[1].x, 60 - 15, "the bubble ends at the right edge");
        assert_eq!(rows[1].fill, Some((15, palette.blue)));
        assert_eq!(text(&rows).last().map(String::as_str), Some("Hi!"));
        assert_eq!(rows.last().map(|r| r.x), Some(0));
    }

    #[test]
    fn backtick_text_has_the_flame_accent_in_messages_and_replies() {
        for depth in [Depth::True, Depth::Indexed, Depth::Basic] {
            let palette = Palette::new(depth);
            let mut session = Session::new();
            let now = Instant::now();
            session.apply(&json!({"type": "user", "text": "`огонь` **как есть** `"}), now, false);
            session.apply(&json!({"type": "message", "markdown": "`огонь`"}), now, false);
            let rows = layout(&session, 60, &palette, now);
            assert_eq!(text(&rows)[1], "  огонь **как есть** `");
            assert_eq!(text(&rows).last().unwrap(), "огонь");
            for row in [&rows[1], rows.last().unwrap()] {
                let code = row.line.spans.iter().find(|span| span.content == "огонь").unwrap();
                assert_eq!(code.style.fg, Some(palette.inline_code));
                assert_eq!(code.style.bg, Some(palette.raised));
            }
        }
    }

    fn remembered_event(id: &str, state: &str, message: &str) -> serde_json::Value {
        json!({"type": "remembered", "line_id": id, "state": state, "text": "write full paths", "quote": "full paths", "everywhere": false, "message": message, "later": 1})
    }

    #[test]
    fn a_remembered_line_offers_its_word_and_taking_it_back_rewrites_that_very_line() {
        let palette = Palette::new(Depth::True);
        let (mut session, now) = (Session::new(), Instant::now());
        let word = strings().undo;
        let done = glyphs().done;
        session.apply(&remembered_event("w_1", "kept", "noted: write full paths"), now, false);
        session.apply(&json!({"type": "message", "markdown": "Fine."}), now, false);
        let rows = layout(&session, 60, &palette, now);
        assert_eq!(text(&rows), [format!("{done} noted: write full paths  {word}"), String::new(), "Fine.".into()]);
        assert_eq!(rows[0].target, Some(0));
        let styles: Vec<_> = rows[0].line.spans.iter().map(|s| (s.content.as_ref(), s.style.fg)).collect();
        assert_eq!(styles.last(), Some(&(word, Some(palette.gray))), "the word is in the grey of what can be pressed");
        assert!(styles[..styles.len() - 1].iter().all(|(_, fg)| *fg != Some(palette.gray)), "{styles:?}");

        let request = session.ask_undo(0);
        assert_eq!(request, Some(json!({"type": "undo_remembered", "line_id": "w_1"})));
        assert_eq!(session.ask_undo(0), None, "asked once while the core has not answered");
        let waiting = layout(&session, 60, &palette, now);
        assert_eq!((waiting[0].target, waiting[0].line.spans.last().and_then(|s| s.style.fg)), (None, Some(palette.faint)));

        session.apply(&remembered_event("w_1", "undone", "forgot: write full paths"), now, false);
        let rows = layout(&session, 60, &palette, now);
        assert_eq!(text(&rows), [format!("{done} forgot: write full paths"), String::new(), "Fine.".into()]);
        assert!(rows.iter().all(|row| row.target.is_none()));
        assert_eq!(session.ask_undo(0), None);
    }

    #[test]
    fn a_line_that_was_replaced_offers_no_way_back_and_its_successor_does() {
        let (mut session, now) = (Session::new(), Instant::now());
        session.apply(&remembered_event("w_1", "kept", "noted: a"), now, false);
        session.apply(&json!({"type": "remembered", "line_id": "w_2", "state": "changed", "message": "changed: b", "replaces": "w_1"}), now, false);
        assert_eq!(session.ask_undo(0), None);
        assert!(session.ask_undo(1).is_some());
    }

    #[test]
    fn a_line_taken_back_that_is_not_on_screen_is_told_plainly() {
        let palette = Palette::new(Depth::True);
        let (mut session, now) = (Session::new(), Instant::now());
        session.apply(&remembered_event("w_1", "changed", "changed: a"), now, false);
        session.apply(&remembered_event("w_9", "undone", "forgot: b"), now, false);
        let rows = layout(&session, 60, &palette, now);
        let done = glyphs().done;
        assert_eq!(text(&rows), [format!("{done} changed: a  {}", strings().undo), String::new(), format!("{done} forgot: b")]);
        assert_eq!(rows.iter().map(|row| row.target).collect::<Vec<_>>(), [Some(0), None, None]);
    }

    #[test]
    fn an_error_from_the_core_lets_the_word_be_pressed_again() {
        let (mut session, now) = (Session::new(), Instant::now());
        session.apply(&remembered_event("w_1", "kept", "noted: a"), now, false);
        assert!(session.ask_undo(0).is_some());
        session.apply(&json!({"type": "error", "message": "the memory is busy"}), now, false);
        assert!(session.ask_undo(0).is_some());
    }

    #[test]
    fn in_a_narrow_window_the_word_goes_down_with_the_last_word_of_the_text() {
        let palette = Palette::new(Depth::True);
        let now = Instant::now();
        let (word, done) = (strings().undo, glyphs().done);
        let mut session = Session::new();
        session.apply(&remembered_event("w_1", "kept", "noted: write full paths"), now, false);
        // The column of a 30-cell window: the text fills its line, the word has no room after it.
        let rows = layout(&session, 26, &palette, now);
        assert_eq!(text(&rows), [format!("{done} noted: write full"), format!("  paths  {word}")]);
        assert_eq!(rows.iter().map(|row| row.target).collect::<Vec<_>>(), [None, Some(0)]);

        // A path longer than the column is cut where the line ends; nothing is lost and the word stays at the end.
        let path = "src/a/very/long/path/that/never/fits/in/one/row.rs";
        for width in 12..48 {
            let mut session = Session::new();
            session.apply(&remembered_event("w_1", "kept", &format!("noted: {path}")), now, false);
            let rows = layout(&session, width, &palette, now);
            assert!(rows.iter().all(|row| line_width(&row.line) <= usize::from(width)), "{width}: {:?}", text(&rows));
            let joined: String = text(&rows).iter().map(|row| row.trim_start()).collect();
            assert!(joined.contains(path) && joined.ends_with(word), "{width}: {joined}");
        }
    }

    #[test]
    fn an_aside_ends_with_a_grey_summary_mark() {
        let palette = Palette::new(Depth::True);
        let mut session = Session::new();
        let now = Instant::now();
        session.apply(&json!({"type": "aside", "aside_id": "a", "text": "checking the tests next", "done": true}), now, false);
        let rows = layout(&session, 60, &palette, now);
        assert_eq!(text(&rows), ["checking the tests next · summary"]);
        assert_eq!(rows[0].line.spans.last().map(|s| s.style.fg), Some(Some(palette.gray)));
    }

    #[test]
    fn streamed_asides_render_markdown_and_keep_the_label_outside_blocks() {
        let palette = Palette::new(Depth::True);
        let mut session = Session::new();
        let now = Instant::now();
        session.apply(&json!({"type": "aside", "aside_id": "a", "text": "opening `src/", "done": false}), now, false);
        session.apply(&json!({"type": "aside", "aside_id": "a", "text": "lib.rs`", "done": false}), now, false);
        let rows = layout(&session, 24, &palette, now);
        assert_eq!(text(&rows), ["opening src/lib.rs", "· summary"]);
        assert!(rows[0].line.spans.iter().any(|span| span.content == "src/lib.rs" && span.style.fg == Some(palette.inline_code)));
        session.apply(&json!({"type": "aside", "aside_id": "a", "text": "### Output\n\n```\nready\n```", "done": true}), now, false);
        let rows = layout(&session, 24, &palette, now);
        assert_eq!(text(&rows), ["Output", "", &format!("{} ready", glyphs().thought), "· summary"]);
        assert!(rows.last().unwrap().line.spans.iter().all(|span| span.style.fg == Some(palette.gray)));
    }

    #[test]
    fn a_streamed_write_shows_its_rows_under_the_call() {
        let palette = Palette::new(Depth::True);
        let mut session = Session::new();
        let now = Instant::now();
        let past = now - std::time::Duration::from_secs(1);
        session.apply(&json!({"type": "call_stream", "call_id": "w1", "tool": {"kind": "write", "name": {"en": "Write file", "ru": "Создание файла"}}, "path": "app/main.py", "field": "content", "line": 0, "text": "import os\nx = 1\n", "done": false}), past, false);
        let rows = layout(&session, 60, &palette, now);
        let texts = text(&rows);
        assert!(texts[0].contains("Write file app/main.py"), "{texts:?}");
        assert!(texts[1].contains("app/main.py") && rows[1].block == Some(0), "{texts:?}");
        assert!(texts.iter().any(|t| t.contains("import os")), "{texts:?}");
        assert!(texts.iter().any(|t| t.contains("x = 1")), "{texts:?}");
    }

    #[test]
    fn a_helper_reads_like_opencodes_task() {
        let palette = Palette::new(Depth::True);
        let mut session = Session::new();
        let now = Instant::now();
        session.apply(&json!({"type": "step", "call_id": "h", "tool": {"kind": "helper", "name": {"en": "New helper", "ru": "Новая помощница"}, "target": "map the parser", "input": {}}}), now, false);
        session.apply(&json!({"type": "helper", "agent_id": "h1", "state": "running", "task": "map the parser"}), now, false);
        session.apply(&json!({"type": "helper_activity", "agent_id": "h1", "phase": "step", "call_id": "1", "tool": {"kind": "read", "name": {"en": "Read file", "ru": "Чтение файла"}, "target": "parser.rs", "input": {"path": "parser.rs"}}}), now, false);
        let rows = text(&layout(&session, 60, &palette, now));
        assert!(rows[0].ends_with("General Task — map the parser"), "{rows:?}");
        assert!(rows[1].contains("↳ Read file parser.rs"), "{rows:?}");
        session.apply(&json!({"type": "helper_activity", "agent_id": "h1", "phase": "result", "call_id": "1", "ok": true}), now, false);
        session.apply(&json!({"type": "helper", "agent_id": "h1", "state": "done"}), now + std::time::Duration::from_secs(12), false);
        let rows = text(&layout(&session, 60, &palette, now));
        assert!(rows[0].starts_with('✓'));
        assert!(rows[1].ends_with("1 toolcall · 12s"), "{rows:?}");
        assert_eq!(rows.last().map(String::as_str), Some("↳ General finished · map the parser"), "{rows:?}");
    }
}
