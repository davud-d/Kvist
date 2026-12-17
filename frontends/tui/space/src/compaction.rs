// A compaction of the context as one block of the conversation: the `compaction` events of one id
// (docs/UI_API.md, "compaction") update it in place. While it runs it says what is happening, the part and
// size so far, and a clock that ticks; once it is over it is one quiet line, and unfolded it lists every item
// of the conversation with what became of it. Nothing here is a percentage: the core invents none.

use std::time::Instant;

use ratatui::style::{Modifier, Style};
use ratatui::text::{Line, Span};
use serde_json::Value;
use unicode_width::UnicodeWidthStr;

use crate::chat::{Row, duration};
use crate::glyphs::glyphs;
use crate::markdown::wrap;
use crate::palette::Palette;
use crate::sidebar::fit;
use crate::state::{count, text_of};
use crate::strings::strings;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Phase {
    /// Asked for during a turn: it happens before the turn's next model request.
    Queued,
    Running,
    Finished,
    Failed,
    Cancelled,
}

/// What became of an item of the conversation.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Fate {
    Kept,
    Trimmed,
    Dropped,
}

#[derive(Debug)]
pub struct Cut {
    pub kind: String,
    pub label: String,
    pub fate: Fate,
    pub before: u64,
    pub after: u64,
    /// The surgeon's words; empty for a kept item.
    pub note: String,
}

#[derive(Debug)]
pub struct Compaction {
    pub id: String,
    pub phase: Phase,
    /// When this interface first saw it run: the clock of the running block counts from here.
    pub since: Option<Instant>,
    pub limit: u64,
    pub tokens_before: u64,
    /// Part k of n, what the conversation comes to now (0: not known yet) and the cuts so far.
    pub part: (u64, u64),
    pub tokens_now: u64,
    pub cuts: u64,
    pub tokens_after: u64,
    pub changed: u64,
    pub cost: Option<f64>,
    pub seconds: f64,
    pub items: Vec<Cut>,
    /// The core's own line, in the person's language: what it says when there is nothing to cut or it stopped.
    pub message: String,
    pub error: String,
    pub open: bool,
}

/// Text from the conversation or the core, safe to put on a terminal: no escape sequences or other control
/// characters (a line break stays in text that has lines; a tab is a space).
pub(crate) fn clean(text: &str, lines: bool) -> String {
    text.chars()
        .filter_map(|c| match c {
            '\n' if lines => Some('\n'),
            '\n' | '\t' => Some(' '),
            c if c.is_control() => None,
            c => Some(c),
        })
        .collect()
}

fn fate_of(state: &str) -> Fate {
    match state {
        "trimmed" => Fate::Trimmed,
        "dropped" => Fate::Dropped,
        _ => Fate::Kept,
    }
}

impl Compaction {
    pub fn new(id: String) -> Compaction {
        Compaction {
            id,
            phase: Phase::Queued,
            since: None,
            limit: 0,
            tokens_before: 0,
            part: (0, 0),
            tokens_now: 0,
            cuts: 0,
            tokens_after: 0,
            changed: 0,
            cost: None,
            seconds: 0.0,
            items: Vec::new(),
            message: String::new(),
            error: String::new(),
            open: false,
        }
    }

    /// Asked for or going on: the person can stop it.
    pub fn running(&self) -> bool {
        matches!(self.phase, Phase::Queued | Phase::Running)
    }

    /// Finished having cut something: the conversation is smaller now.
    pub fn cut(&self) -> bool {
        self.phase == Phase::Finished && self.changed > 0
    }

    pub fn apply(&mut self, event: &Value, now: Instant) {
        let state = text_of(event, "state");
        // An earlier step that arrives late never undoes how it ended.
        if !self.running() && matches!(state.as_str(), "queued" | "started" | "progress") {
            return;
        }
        let message = clean(&text_of(event, "message"), false);
        match state.as_str() {
            "queued" => self.phase = Phase::Queued,
            "started" => {
                self.phase = Phase::Running;
                self.since.get_or_insert(now);
                self.tokens_before = count(event, "tokens_before").unwrap_or(self.tokens_before);
                self.limit = count(event, "limit").unwrap_or(self.limit);
            }
            "progress" => {
                self.phase = Phase::Running;
                self.since.get_or_insert(now);
                self.part = (count(event, "part").unwrap_or(0), count(event, "parts").unwrap_or(0));
                self.tokens_now = count(event, "tokens").unwrap_or(0);
                self.cuts = count(event, "cuts").unwrap_or(0);
            }
            "finished" => self.finish(event, message),
            "failed" => {
                self.phase = Phase::Failed;
                self.error = clean(&text_of(event, "error"), false);
                self.message = message;
            }
            "cancelled" => {
                self.phase = Phase::Cancelled;
                self.message = message;
            }
            _ => {}
        }
    }

    fn finish(&mut self, event: &Value, message: String) {
        self.phase = Phase::Finished;
        self.message = message;
        self.tokens_before = count(event, "tokens_before").unwrap_or(self.tokens_before);
        self.tokens_after = count(event, "tokens_after").unwrap_or(self.tokens_before);
        self.changed = count(event, "changed").unwrap_or(0);
        self.cost = event.get("cost_usd").and_then(Value::as_f64);
        self.seconds = event.get("seconds").and_then(Value::as_f64).unwrap_or(0.0);
        self.items = event
            .get("items")
            .and_then(Value::as_array)
            .map(|all| {
                all.iter()
                    .map(|item| Cut {
                        kind: text_of(item, "kind"),
                        label: clean(&text_of(item, "label"), false),
                        fate: fate_of(&text_of(item, "state")),
                        before: count(item, "tokens_before").unwrap_or(0),
                        after: count(item, "tokens_after").unwrap_or(0),
                        note: clean(&text_of(item, "note"), true),
                    })
                    .collect()
            })
            .unwrap_or_default();
    }

    /// The core went away while it ran.
    pub fn abandon(&mut self, why: &str) {
        if self.running() {
            self.phase = Phase::Failed;
            self.error = clean(why, false);
        }
    }

    /// The folded line has an unfolded form: there are cuts to list.
    pub fn foldable(&self) -> bool {
        self.cut() && !self.items.is_empty()
    }

    /// The text of the running block's title line, without the clock.
    fn running_title(&self) -> String {
        strings().compact_running.to_string()
    }

    /// The second line of the running block: what is going on and how far.
    fn running_detail(&self) -> String {
        let s = strings();
        if self.phase == Phase::Queued {
            return s.compact_queued.to_string();
        }
        if self.tokens_now == 0 && self.part.1 == 0 {
            return s.compact_first.replace("{used}", &size(self.tokens_before));
        }
        let template = if self.part.1 > 1 { s.compact_part } else { s.compact_one_part };
        template
            .replace("{k}", &self.part.0.to_string())
            .replace("{n}", &self.part.1.to_string())
            .replace("{tokens}", &size(self.tokens_now))
            .replace("{cuts}", &self.cuts.to_string())
    }

    /// "Context compacted 78k → 40k · 9 cut · $0.02 · 36s"; an unknown price is left out.
    fn summary(&self) -> String {
        let s = strings();
        let mut parts = vec![
            s.compact_done.replace("{before}", &size(self.tokens_before)).replace("{after}", &size(self.tokens_after)),
            s.compact_cut.replace("{n}", &self.changed.to_string()),
        ];
        if let Some(cost) = self.cost {
            parts.push(money(cost));
        }
        if self.seconds > 0.0 {
            parts.push(duration(self.seconds));
        }
        parts.join(" · ")
    }
}

/// 950 → "950", 4200 → "4.2k", 78400 → "78k", 1.2 million → "1.2M".
pub fn size(tokens: u64) -> String {
    match tokens {
        0..=999 => tokens.to_string(),
        1_000..=9_949 => {
            let text = format!("{:.1}", tokens as f64 / 1000.0);
            format!("{}k", text.strip_suffix(".0").unwrap_or(&text))
        }
        9_950..=999_499 => format!("{}k", (tokens + 500) / 1000),
        _ => format!("{:.1}M", tokens as f64 / 1_000_000.0),
    }
}

/// Dollars with as many places as a small sum needs.
fn money(cost: f64) -> String {
    let places = if cost >= 0.01 { 2 } else if cost >= 0.001 { 3 } else { 4 };
    format!("${cost:.places$}")
}

fn kind_word(kind: &str) -> &str {
    let s = strings();
    match kind {
        "person" => s.kind_person,
        "agent" => s.kind_agent,
        "call" => s.kind_call,
        "output" => s.kind_output,
        "runtime" => s.kind_runtime,
        other => other,
    }
}

fn row(line: Line<'static>, target: Option<usize>) -> Row {
    Row { line, x: 0, fill: None, target, spin: false, context: false }
}

/// A line under a mark, wrapped with its continuation lines under the text.
fn marked(rows: &mut Vec<Row>, mark: &str, spans: &[(String, Style)], width: u16, target: Option<usize>) {
    let pad = " ".repeat(mark.width());
    let style = spans.first().map_or_else(Style::default, |(_, style)| *style);
    for line in wrap(spans, usize::from(width), &[(mark.to_string(), style)], &[(pad, style)]) {
        rows.push(row(line, target));
    }
}

/// The block's rows. `reads_context`: the core can show the text the context holds now.
pub fn rows(rows: &mut Vec<Row>, index: usize, block: &Compaction, width: u16, palette: &Palette, reads_context: bool) {
    let g = glyphs();
    let gray = Style::default().fg(palette.gray);
    match block.phase {
        Phase::Queued => marked(rows, &format!("{} ", g.bullet), &[(block.running_detail(), gray)], width, None),
        Phase::Running => running(rows, index, block, width, palette),
        Phase::Failed => {
            let why = if block.error.is_empty() { block.message.clone() } else { block.error.clone() };
            let text = strings().compact_failed.replace("{why}", why.trim_end_matches('.'));
            crate::chat::note(rows, &text, crate::state::Tone::Error, width, palette);
        }
        Phase::Cancelled => {
            let text = if block.message.is_empty() { strings().compact_stopped } else { &block.message };
            marked(rows, &format!("{} ", g.bullet), &[(text.to_string(), gray)], width, None);
        }
        Phase::Finished if block.changed == 0 => {
            let text = if block.message.is_empty() { strings().compact_nothing } else { &block.message };
            marked(rows, &format!("{} ", g.bullet), &[(text.to_string(), gray)], width, None);
        }
        Phase::Finished => finished(rows, index, block, width, palette, reads_context),
    }
}

/// "⠋ Compacting the context  37s" and under it where it stands. The spinner and the clock are put in while
/// drawing (`view.rs`), so the layout does not have to be made again every second.
fn running(rows: &mut Vec<Row>, index: usize, block: &Compaction, width: u16, palette: &Palette) {
    let g = glyphs();
    let white = Style::default().fg(palette.white);
    let clock = "  0s";
    let room = usize::from(width).saturating_sub("⠋ ".width() + clock.width());
    let title = fit(&format!("{}{}", block.running_title(), g.ellipsis), room.max(1), false);
    let line = Line::from(vec![Span::styled("⠋ ", white), Span::styled(title, white), Span::styled(clock, Style::default().fg(palette.gray))]);
    rows.push(Row { line, x: 0, fill: None, target: Some(index), spin: true, context: false });
    let detail = Style::default().fg(palette.gray);
    marked(rows, &format!("  {} ", g.nested), &[(block.running_detail(), detail)], width, None);
}

fn finished(rows: &mut Vec<Row>, index: usize, block: &Compaction, width: u16, palette: &Palette, reads_context: bool) {
    let g = glyphs();
    let gray = Style::default().fg(palette.gray);
    let mut head = vec![(block.summary(), gray)];
    if block.foldable() {
        head.push((format!(" {}", if block.open { g.opened } else { g.closed }), Style::default().fg(palette.faint)));
    }
    marked(rows, &format!("{} ", g.done), &head, width, block.foldable().then_some(index));
    if !block.open || !block.foldable() {
        return;
    }
    if reads_context {
        let open = [(format!("{} ", g.pointer), Style::default().fg(palette.white)), (strings().compact_read_context.to_string(), gray)];
        for line in wrap(&open, usize::from(width), &[("  ".to_string(), gray)], &[("    ".to_string(), gray)]) {
            rows.push(Row { line, x: 0, fill: None, target: Some(index), spin: false, context: true });
        }
    }
    items(rows, block, width, palette);
}

/// Every item in order. A run of kept ones is one line, so a conversation of thousands stays short to read.
fn items(rows: &mut Vec<Row>, block: &Compaction, width: u16, palette: &Palette) {
    let s = strings();
    let word_width = s.compact_word_trimmed.width().max(s.compact_word_dropped.width());
    let mut at = 0;
    while at < block.items.len() {
        let item = &block.items[at];
        if item.fate == Fate::Kept {
            let run = block.items[at..].iter().take_while(|next| next.fate == Fate::Kept).count();
            let tokens: u64 = block.items[at..at + run].iter().map(|kept| kept.before).sum();
            kept_run(rows, run, tokens, width, palette);
            at += run;
            continue;
        }
        cut_item(rows, item, word_width, width, palette);
        at += 1;
    }
}

fn kept_run(rows: &mut Vec<Row>, run: usize, tokens: u64, width: u16, palette: &Palette) {
    let faint = Style::default().fg(palette.gray);
    let text = format!("{} · {}", strings().compact_kept.replace("{n}", &run.to_string()), size(tokens));
    marked(rows, "  = ", &[(text, faint)], width, None);
}

/// A trimmed or dropped item: its mark and word say what happened (the colour only adds to them), then
/// what it was and its size before and after, and the surgeon's note under it.
fn cut_item(rows: &mut Vec<Row>, item: &Cut, word_width: usize, width: u16, palette: &Palette) {
    let s = strings();
    let (mark, word, color) = match item.fate {
        Fate::Dropped => (glyphs().minus, s.compact_word_dropped, palette.red),
        _ => ("~", s.compact_word_trimmed, palette.white),
    };
    let lead = format!("  {mark} {word}{} ", " ".repeat(word_width.saturating_sub(word.width())));
    let strong = Style::default().fg(color).add_modifier(Modifier::BOLD);
    let sizes = format!("  {} → {}", size(item.before), size(item.after));
    let spans = [(format!("{} · {}", kind_word(&item.kind), item.label), Style::default().fg(palette.white)), (sizes, Style::default().fg(palette.gray))];
    let pad = " ".repeat(lead.width());
    for line in wrap(&spans, usize::from(width), &[(lead, strong)], &[(pad.clone(), strong)]) {
        rows.push(row(line, None));
    }
    if item.note.trim().is_empty() {
        return;
    }
    let gray = Style::default().fg(palette.gray);
    for line in wrap(&[(item.note.trim().to_string(), gray)], usize::from(width), &[(pad.clone(), gray)], &[(pad, gray)]) {
        rows.push(row(line, None));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::palette::Depth;
    use crate::state::{Item, Session};
    use serde_json::json;

    fn text(rows: &[Row]) -> Vec<String> {
        rows.iter().map(|r| r.line.spans.iter().map(|s| s.content.as_ref()).collect()).collect()
    }

    fn layout(session: &Session, width: u16) -> Vec<Row> {
        crate::chat::layout(session, width, &Palette::new(Depth::True))
    }

    fn feed(session: &mut Session, events: &[Value]) {
        let now = Instant::now();
        for event in events {
            session.apply(event, now, false);
        }
    }

    fn item(state: &str, label: &str, before: u64, after: u64, note: &str) -> Value {
        json!({"number": 1, "kind": "output", "label": label, "state": state, "tokens_before": before, "tokens_after": after, "note": note, "archive": ""})
    }

    fn finished(items: Vec<Value>, changed: u64, cost: Value) -> Value {
        json!({"type": "compaction", "id": "c1", "state": "finished", "reason": "command", "message": "Conversation compacted.",
            "tokens_before": 78_000, "tokens_after": 40_000, "changed": changed, "cost_usd": cost, "seconds": 36.4, "items": items})
    }

    fn blocks(session: &Session) -> usize {
        session.items.iter().filter(|item| matches!(item, Item::Compaction(_))).count()
    }

    #[test]
    fn the_events_of_one_id_make_one_block_updated_in_place() {
        let mut s = Session::new();
        feed(&mut s, &[
            json!({"type": "compaction", "id": "c1", "state": "queued", "message": "queued"}),
            json!({"type": "compaction", "id": "c1", "state": "started", "tokens_before": 118_000, "limit": 128_000, "message": "x"}),
            json!({"type": "compaction", "id": "c1", "state": "progress", "part": 2, "parts": 5, "tokens": 84_000, "cuts": 12, "message": "x"}),
        ]);
        assert_eq!(blocks(&s), 1);
        assert!(s.compacting());
        let rows = text(&layout(&s, 80));
        assert_eq!(rows.len(), 2, "{rows:?}");
        assert!(rows[0].contains("Compacting the context"), "{rows:?}");
        assert!(rows[1].contains("part 2 of 5") && rows[1].contains("~84k tokens now") && rows[1].contains("12 cut so far"), "{rows:?}");
        assert!(!rows.concat().contains('%'), "no percentage is invented");
        feed(&mut s, &[finished(vec![], 9, json!(0.0213))]);
        assert_eq!(blocks(&s), 1);
        assert!(!s.compacting());
        assert_eq!(text(&layout(&s, 80)), ["✓ Context compacted 78k → 40k · 9 cut · $0.02 · 36s"]);
    }

    #[test]
    fn a_running_block_has_a_spinner_and_a_clock_that_are_put_in_while_drawing() {
        let mut s = Session::new();
        feed(&mut s, &[json!({"type": "compaction", "id": "c1", "state": "started", "tokens_before": 118_000, "limit": 128_000})]);
        let rows = layout(&s, 80);
        assert!(rows[0].spin && rows[0].target == Some(0));
        assert!(text(&rows)[1].contains("~118k tokens in the context"));
        assert!(matches!(&s.items[0], Item::Compaction(block) if block.since.is_some()));
    }

    #[test]
    fn a_queued_compaction_waits_and_does_not_spin() {
        let mut s = Session::new();
        feed(&mut s, &[json!({"type": "compaction", "id": "c1", "state": "queued"})]);
        let rows = layout(&s, 80);
        assert!(!rows[0].spin);
        assert!(text(&rows)[0].contains("queued"));
        assert!(s.compacting(), "it can be stopped");
    }

    #[test]
    fn the_end_states_are_one_honest_line_each() {
        let mut s = Session::new();
        feed(&mut s, &[
            json!({"type": "compaction", "id": "c1", "state": "finished", "message": "Nothing to compact: only ~3k tokens.", "tokens_before": 3000, "tokens_after": 3000, "changed": 0, "cost_usd": null, "seconds": 0.2, "items": [item("kept", "a", 3000, 3000, "")]}),
            json!({"type": "compaction", "id": "c2", "state": "failed", "message": "m", "error": "no model is set for it"}),
            json!({"type": "compaction", "id": "c3", "state": "cancelled", "message": "Compaction stopped; the conversation is as it was."}),
        ]);
        let rows = layout(&s, 120);
        let lines = text(&rows);
        let shown: Vec<&String> = lines.iter().filter(|l| !l.is_empty()).collect();
        assert_eq!(shown.len(), 3, "{lines:?}");
        assert_eq!(shown[0], "• Nothing to compact: only ~3k tokens.");
        assert_eq!(shown[1], "✗ The context could not be compacted: no model is set for it. The run goes on as it was.");
        assert_eq!(shown[2], "• Compaction stopped; the conversation is as it was.");
        assert!(rows.iter().all(|r| r.target.is_none()), "nothing to unfold");
        assert!(!s.compacting());
        assert_eq!(s.context, (0, 0), "a compaction that cut nothing leaves the figure alone");
    }

    #[test]
    fn an_unknown_cost_is_left_out_and_a_small_one_keeps_its_places() {
        let mut s = Session::new();
        feed(&mut s, &[finished(vec![item("dropped", "a", 900, 0, "stale")], 1, Value::Null)]);
        assert_eq!(text(&layout(&s, 80))[0], "✓ Context compacted 78k → 40k · 1 cut · 36s ▸");
        assert_eq!(money(0.0213), "$0.02");
        assert_eq!(money(0.004), "$0.004");
        assert_eq!(money(0.0004), "$0.0004");
    }

    #[test]
    fn unfolded_it_tells_kept_trimmed_and_dropped_apart_without_colour() {
        let mut s = Session::new();
        let items = vec![
            item("kept", "read a.rs", 1000, 1000, ""),
            item("kept", "read b.rs", 2000, 2000, ""),
            item("dropped", "run_shell: pytest", 4200, 0, "a stale test run"),
            item("trimmed", "read big.log", 9000, 800, "only the failing lines matter"),
            item("kept", "your goal", 300, 300, ""),
        ];
        feed(&mut s, &[json!({"type": "manifest", "compaction_context": true}), finished(items, 2, json!(0.02))]);
        if let Item::Compaction(block) = &mut s.items[0] {
            block.open = true;
        }
        let rows = layout(&s, 80);
        let lines = text(&rows);
        assert_eq!(lines[0], "✓ Context compacted 78k → 40k · 2 cut · $0.02 · 36s ▾");
        assert_eq!(lines[1], "  › Read what the context holds now");
        assert!(rows[1].context && rows[1].target == Some(0));
        assert_eq!(lines[2], "  = 2 kept · 3k");
        assert_eq!(lines[3], "  − dropped output · run_shell: pytest  4.2k → 0");
        assert_eq!(lines[4], "            a stale test run");
        assert_eq!(lines[5], "  ~ trimmed output · read big.log  9k → 800");
        assert_eq!(lines[6], "            only the failing lines matter");
        assert_eq!(lines[7], "  = 1 kept · 300");
        let word = |n: usize| &rows[n].line.spans[0];
        assert_eq!(word(3).style.fg, Some(Palette::new(Depth::True).red));
        assert_ne!(word(5).style.fg, word(3).style.fg);
    }

    #[test]
    fn without_the_flag_the_context_text_is_not_offered() {
        let mut s = Session::new();
        feed(&mut s, &[finished(vec![item("dropped", "a", 900, 0, "x")], 1, Value::Null)]);
        if let Item::Compaction(block) = &mut s.items[0] {
            block.open = true;
        }
        assert!(layout(&s, 80).iter().all(|r| !r.context));
        feed(&mut s, &[json!({"type": "manifest", "compaction_context": true})]);
        assert!(layout(&s, 80).iter().any(|r| r.context));
    }

    #[test]
    fn thousands_of_items_fold_their_kept_runs_and_lay_out_fast_enough() {
        let mut items = Vec::new();
        for n in 0..6000 {
            // A cut every 40th item: the rest are kept runs of 39.
            items.push(if n % 40 == 39 { item("trimmed", "read x.rs", 5000, 700, "the rest is noise") } else { item("kept", "read y.rs", 100, 100, "") });
        }
        let mut s = Session::new();
        feed(&mut s, &[finished(items, 150, json!(0.5))]);
        if let Item::Compaction(block) = &mut s.items[0] {
            block.open = true;
        }
        let began = Instant::now();
        let rows = layout(&s, 100);
        let took = began.elapsed();
        assert_eq!(rows.len(), 1 + 150 * 3, "a header, then per cut: a kept run, the cut and its note");
        assert!(took.as_millis() < 400, "a thousand-item block laid out in {took:?}");
    }

    #[test]
    fn nothing_is_wider_than_forty_columns_and_a_long_russian_note_wraps() {
        let note = "Старый вывод тестов: всё, что нужно дальше, — последняя строка с итогом, остальное шум. ".repeat(13);
        assert!(note.chars().count() > 1100);
        let mut s = Session::new();
        let long = "пытаюсь_прочитать_очень_длинное_имя_файла_без_пробелов_в_названии.rs";
        feed(&mut s, &[
            finished(vec![item("trimmed", long, 12_000, 900, &note), item("kept", "x", 10, 10, "")], 1, json!(0.0004)),
            json!({"type": "compaction", "id": "c2", "state": "progress", "part": 10, "parts": 12, "tokens": 1_234_567, "cuts": 3000}),
        ]);
        if let Item::Compaction(block) = &mut s.items[0] {
            block.open = true;
        }
        let rows = layout(&s, 40);
        for line in text(&rows) {
            assert!(line.width() <= 40, "{line:?} is {} wide", line.width());
        }
        assert!(rows.len() > 20, "the note wraps over many rows");
        assert!(text(&rows).iter().any(|l| l.contains("Старый вывод тестов")));
    }

    #[test]
    fn a_replayed_journal_shows_the_finished_block_folded_without_the_live_states() {
        let mut s = Session::new();
        feed(&mut s, &[finished(vec![item("dropped", "a", 900, 0, "x")], 1, json!(0.02)), json!({"type": "compaction", "id": "c1", "state": "progress", "part": 1, "parts": 3})]);
        let Item::Compaction(block) = &s.items[0] else { panic!("a block") };
        assert!(!block.open && block.phase == Phase::Finished, "a late progress does not undo the end");
        assert_eq!(text(&layout(&s, 80)).len(), 1);
        assert_eq!(s.context, (40_000, 0), "the figure follows the cut");
    }

    #[test]
    fn the_side_panels_figure_follows_the_cut_and_keeps_the_limit() {
        let mut s = Session::new();
        feed(&mut s, &[
            json!({"type": "usage", "input_tokens": 1, "output_tokens": 1, "context_tokens": 118_000, "context_limit": 128_000}),
            finished(vec![item("dropped", "a", 900, 0, "x")], 1, Value::Null),
        ]);
        assert_eq!(s.context, (40_000, 128_000));
    }

    #[test]
    fn the_command_result_of_compact_is_not_a_second_notice_but_a_refusal_is() {
        let mut s = Session::new();
        let ok = s.apply(&json!({"type": "command_result", "name": "compact", "ok": true, "message": "Queued"}), Instant::now(), false);
        assert!(ok.is_empty());
        let refused = s.apply(&json!({"type": "command_result", "name": "compact", "ok": false, "message": "A turn is running"}), Instant::now(), false);
        assert_eq!(refused, [crate::state::Effect::Toast("A turn is running".into(), true)]);
    }

    #[test]
    fn escape_sequences_in_labels_and_notes_never_reach_the_terminal() {
        let mut s = Session::new();
        feed(&mut s, &[finished(vec![item("dropped", "a\u{1b}[31mred", 900, 0, "n\u{7}ote\nline two")], 1, Value::Null)]);
        if let Item::Compaction(block) = &mut s.items[0] {
            block.open = true;
        }
        let all = text(&layout(&s, 80)).join("\n");
        assert!(!all.chars().any(|c| c.is_control() && c != '\n'), "{all:?}");
        assert!(all.contains("a[31mred") && all.contains("note") && all.contains("line two"));
    }

    #[test]
    fn a_core_that_goes_away_ends_what_ran() {
        let mut s = Session::new();
        feed(&mut s, &[json!({"type": "compaction", "id": "c1", "state": "started", "tokens_before": 1, "limit": 2})]);
        s.abandon_compaction("the core stopped");
        assert!(!s.compacting());
        assert!(text(&layout(&s, 80))[0].starts_with("✗ The context could not be compacted: the core stopped"));
    }

    #[test]
    fn sizes_read_short() {
        let sizes = [0, 950, 1000, 4200, 9949, 9999, 10_000, 78_400, 999_499, 1_200_000].map(size);
        assert_eq!(sizes, ["0", "950", "1k", "4.2k", "9.9k", "10k", "10k", "78k", "999k", "1.2M"]);
    }
}
