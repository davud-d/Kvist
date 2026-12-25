// The core's questions (`input_request`, docs/UI_API.md §7) drawn with Codex's
// bottom-pane views: a choice and a confirmation are Codex's selection list
// (the confirmation laid out like Codex's approval request), a text or a
// secret is Codex's prompt view. Every answer, and every cancel, goes back
// with the request's id.

use ratatui::style::Stylize;
use ratatui::text::Line;
use serde_json::Value;
use serde_json::json;

use crate::app_event::AppEvent;
use crate::app_event_sender::AppEventSender;
use crate::bottom_pane::BottomPane;
use crate::bottom_pane::ListSelectionView;
use crate::bottom_pane::SelectionItem;
use crate::bottom_pane::SelectionViewParams;
use crate::bottom_pane::custom_prompt_view::CustomPromptView;
use crate::bottom_pane::popup_consts::standard_popup_hint_line;
use crate::render::renderable::ColumnRenderable;
use crate::render::renderable::Renderable;
use crate::strings::strings;
use crate::style::secondary_text_style;

/// The rows of a body the dialog draws; Ctrl+A opens the whole of it in the pager.
const BODY_ROWS: usize = 12;
/// A "don't ask again" rule longer than this is cut in its answer's one-line
/// name, so it is written out above the answers instead.
const RULE_IN_NAME: usize = 30;
/// The pager counts rows in 16 bits, after wrapping them to the window.
const PAGER_ROWS: usize = 30_000;

/// A long body in full, for the pager: its title and lines.
type FullView = Option<(String, Vec<Line<'static>>)>;

struct Request {
    id: String,
    kind: String,
    title: String,
    body: String,
    help: String,
    current: String,
    timeout: Option<f64>,
    options: Vec<(String, String, String, Option<char>)>,
    /// What a confirmation is about: `{kind: "command", command, reason}` or
    /// `{kind: "overwrite", path, diff}`.
    subject: Option<Value>,
    /// Set when the person may say "don't ask again" for this pattern.
    remember_pattern: Option<String>,
}

impl Request {
    fn parse(event: &Value) -> Request {
        let text = |key: &str| event.get(key).and_then(Value::as_str).unwrap_or("").to_string();
        let options = event
            .get("options")
            .and_then(Value::as_array)
            .map(|all| {
                all.iter()
                    .map(|o| {
                        let field = |key: &str| o.get(key).and_then(Value::as_str).unwrap_or("").to_string();
                        (field("value"), field("label"), field("description"), field("key").chars().next())
                    })
                    .collect()
            })
            .unwrap_or_default();
        Request {
            id: text("request_id"),
            kind: text("kind"),
            title: text("title"),
            body: text("body"),
            help: text("help_text"),
            current: text("current_value"),
            timeout: event.get("timeout_seconds").and_then(Value::as_f64),
            options,
            subject: event.get("subject").filter(|s| s.is_object()).cloned(),
            remember_pattern: Some(text("remember_pattern")).filter(|p| !p.is_empty()),
        }
    }

    fn long_rule(&self) -> Option<&str> {
        self.remember_pattern.as_deref().filter(|rule| rule.chars().count() > RULE_IN_NAME)
    }

    /// What is said under the title: the help, and how long the core waits.
    fn subtitle(&self) -> Option<String> {
        let timeout = self.timeout.map(|t| strings().timeout_note.replace("{n}", &format!("{t:.0}")));
        // The keys are in the hint under the list, as Codex has them; a legend of them here repeats it.
        let help = Some(self.help.clone()).filter(|help| !is_key_legend(help));
        let parts: Vec<String> = [help, timeout].into_iter().flatten().filter(|p| !p.trim().is_empty()).collect();
        (!parts.is_empty()).then(|| parts.join(" · "))
    }
}

/// The core's "↑/↓ — select, Enter — confirm, Esc — cancel".
fn is_key_legend(help: &str) -> bool {
    ["↑/↓ —", "Enter —", "Esc —"].iter().any(|key| help.trim_start().starts_with(key))
}

pub(crate) fn open(tx: AppEventSender, pane: &mut BottomPane, event: &Value) {
    let request = Request::parse(event);
    if request.id.is_empty() {
        return;
    }
    match request.kind.as_str() {
        "confirm" => pane.push_dialog(Box::new(confirm_view(tx, request))),
        "choice" if !request.options.is_empty() => pane.push_dialog(Box::new(choice_view(tx, request))),
        _ => pane.push_dialog(Box::new(prompt_view(tx, request))),
    }
}

fn reply(tx: &AppEventSender, message: Value) {
    tx.send(AppEvent::SendToCore(message));
}

/// Lines wrapped to the width they are drawn at, at most `max_rows` of them.
struct Wrapped {
    lines: Vec<Line<'static>>,
    max_rows: usize,
}

impl Wrapped {
    fn rows(&self, width: u16) -> Vec<Line<'static>> {
        cut(crate::wrapping::word_wrap_lines(&self.lines, width.max(1) as usize), self.max_rows)
    }
}

impl Renderable for Wrapped {
    fn render(&self, area: ratatui::layout::Rect, buf: &mut ratatui::buffer::Buffer) {
        ratatui::widgets::Widget::render(ratatui::widgets::Paragraph::new(self.rows(area.width)), area, buf);
    }

    fn desired_height(&self, width: u16) -> u16 {
        u16::try_from(self.rows(width).len()).unwrap_or(u16::MAX)
    }
}

/// The first `max_rows` rows, the last of them saying how many are left out.
fn cut(mut rows: Vec<Line<'static>>, max_rows: usize) -> Vec<Line<'static>> {
    if rows.len() > max_rows {
        let hidden = rows.len() - (max_rows - 1);
        rows.truncate(max_rows - 1);
        rows.push(Line::from(strings().header_elided.replace("{n}", &hidden.to_string())).dim());
    }
    rows
}

/// The title and the body (a diff, a command and its reason) above the list.
fn header(request: &Request) -> (Box<dyn Renderable>, FullView) {
    let mut column = ColumnRenderable::new();
    let mut head: Vec<Line<'static>> = request.title.lines().map(|line| Line::from(line.to_string().bold())).collect();
    if let Some(subtitle) = request.subtitle() {
        head.push(Line::from(ratatui::text::Span::styled(subtitle, secondary_text_style())));
    }
    column.push(Wrapped { lines: head, max_rows: usize::MAX });
    let overwrite = request
        .subject
        .as_ref()
        .filter(|s| s.get("kind").and_then(Value::as_str) == Some("overwrite"));
    if let Some(subject) = overwrite {
        let mut full = subject_lines(subject).unwrap_or_default();
        if full.len() > PAGER_ROWS {
            let hidden = full.len() - PAGER_ROWS;
            full.truncate(PAGER_ROWS);
            full.push(Line::from(strings().rows_left_out.replace("{n}", &hidden.to_string())).bold());
        }
        column.push(Line::from(""));
        column.push(DiffHeader { subject: subject.clone(), drawn: Default::default() });
        return (Box::new(column), Some((strings().full_text_title.to_string(), full)));
    }
    let mut body = match &request.subject {
        Some(subject) => subject_lines(subject).unwrap_or_else(|| body_lines(&request.body)),
        None => body_lines(&request.body),
    };
    if let Some(rule) = request.long_rule() {
        body.push(Line::from(""));
        body.push(Line::from(strings().rule_to_save.replace("{pattern}", rule)));
    }
    if body.is_empty() {
        return (Box::new(column), None);
    }
    column.push(Line::from(""));
    // Offered even when nothing is cut here: a short window cuts the header too.
    let full_view = Some((strings().full_text_title.to_string(), body.clone()));
    column.push(Wrapped { lines: body, max_rows: BODY_ROWS });
    (Box::new(column), full_view)
}

/// What a confirmation is about, as Codex's approval request shows it: the
/// reason and the command highlighted as bash, or the file's diff.
fn subject_lines(subject: &Value) -> Option<Vec<Line<'static>>> {
    let field = |key: &str| subject.get(key).and_then(Value::as_str).unwrap_or("").to_string();
    match field("kind").as_str() {
        "command" => {
            let mut lines = Vec::new();
            let reason = field("reason");
            if !reason.trim().is_empty() {
                lines.push(Line::from(reason.italic()));
                lines.push(Line::from(""));
            }
            let script = crate::render::highlight::highlight_bash_to_lines(&field("command"));
            lines.extend(crate::render::line_utils::prefix_lines(script, "$ ".dim(), "  ".into()));
            Some(lines)
        }
        "overwrite" => Some(overwrite_diff(subject, DIFF_WIDTH)),
        _ => None,
    }
}

/// The pager's copy of a diff is laid out for this width.
const DIFF_WIDTH: usize = 100;

/// An overwrite's diff as Codex's patch summary, wrapped to `width`.
fn overwrite_diff(subject: &Value, width: usize) -> Vec<Line<'static>> {
    let field = |key: &str| subject.get(key).and_then(Value::as_str).unwrap_or("").to_string();
    let path = field("path");
    let diff = field("diff");
    let change = crate::diff_render::FileChange::from_kvist_patch(&path, &diff);
    // A patch that is cut or does not parse would be drawn as "no change": its text still says what changes.
    let unreadable = matches!(&change, crate::diff_render::FileChange::Update { unified_diff, .. }
        if diff.ends_with("\\ patch truncated") || diffy::Patch::from_str(unified_diff).is_err());
    if unreadable {
        let mut lines = vec![Line::from(path.bold())];
        lines.extend(body_lines(&diff));
        return crate::wrapping::word_wrap_lines(&lines, width.max(1));
    }
    let changes = std::collections::HashMap::from([(std::path::PathBuf::from(&path), change)]);
    crate::diff_render::create_diff_summary(&changes, std::path::Path::new(""), width)
}

/// An overwrite's diff in the dialog: laid out for the width it is drawn at,
/// its first rows only (the whole of it is in the pager).
struct DiffHeader {
    subject: Value,
    /// The rows of the last width: a long diff is costly to lay out, and a frame asks several times.
    drawn: std::cell::RefCell<(u16, Vec<Line<'static>>)>,
}

impl DiffHeader {
    fn rows(&self, width: u16) -> Vec<Line<'static>> {
        let mut drawn = self.drawn.borrow_mut();
        if drawn.0 != width || drawn.1.is_empty() {
            *drawn = (width, cut(overwrite_diff(&self.subject, width.max(8) as usize), BODY_ROWS));
        }
        drawn.1.clone()
    }
}

impl Renderable for DiffHeader {
    fn render(&self, area: ratatui::layout::Rect, buf: &mut ratatui::buffer::Buffer) {
        ratatui::widgets::Widget::render(ratatui::widgets::Paragraph::new(self.rows(area.width)), area, buf);
    }

    fn desired_height(&self, width: u16) -> u16 {
        self.rows(width).len() as u16
    }
}

/// A body as lines; a diff gets Codex's colours for added and removed lines.
fn body_lines(body: &str) -> Vec<Line<'static>> {
    let is_diff = body.lines().any(|l| l.starts_with("@@"));
    body.lines()
        .map(|line| {
            // A tab has no width in a cell: the text after it would move left, or be lost.
            let owned = line.replace('\t', "    ");
            match (is_diff, line.chars().next()) {
                (true, Some('+')) => Line::from(owned.green()),
                (true, Some('-')) => Line::from(owned.red()),
                (true, Some('@')) => Line::from(owned.cyan()),
                _ => Line::from(owned),
            }
        })
        .collect()
}

/// Codex's approval choices: yes, yes and don't ask again (when the core
/// offers it), no. "No" is highlighted first, as in Kvist's other interfaces:
/// an approval is never one stray Enter away.
fn confirm_view(tx: AppEventSender, request: Request) -> ListSelectionView {
    let s = strings();
    let (header, full_view) = header(&request);
    let answer = |approved: bool, remember: bool, id: String| -> crate::bottom_pane::SelectionAction {
        Box::new(move |tx: &AppEventSender| {
            reply(tx, json!({"request_id": id, "approved": approved, "remember": remember}))
        })
    };
    let item = |name: String, key: char, action: crate::bottom_pane::SelectionAction| SelectionItem {
        name,
        display_shortcut: Some(crate::key_hint::plain(crossterm::event::KeyCode::Char(key))),
        actions: vec![action],
        dismiss_on_select: true,
        ..Default::default()
    };
    let mut items = vec![item(s.yes.to_string(), 'y', answer(true, false, request.id.clone()))];
    if let Some(pattern) = &request.remember_pattern {
        let name = match request.long_rule() {
            Some(_) => s.yes_always_this.to_string(),
            None => s.yes_always.replace("{pattern}", pattern),
        };
        items.push(item(name, 'a', answer(true, true, request.id.clone())));
    }
    items.push(item(s.no.to_string(), 'n', answer(false, false, request.id.clone())));
    let params = SelectionViewParams {
        footer_hint: Some(standard_popup_hint_line()),
        initial_selected_idx: Some(items.len() - 1),
        items,
        header,
        on_cancel: Some(answer(false, false, request.id.clone())),
        request_id: Some(request.id),
        full_view,
        ..Default::default()
    };
    ListSelectionView::new(params, tx)
}

fn choice_view(tx: AppEventSender, request: Request) -> ListSelectionView {
    let (header, full_view) = header(&request);
    let searchable = request.options.len() > 9;
    let items = request
        .options
        .iter()
        .map(|(value, label, description, key)| {
            let id = request.id.clone();
            let chosen = value.clone();
            SelectionItem {
                name: if label.is_empty() { value.clone() } else { label.clone() },
                description: (!description.is_empty()).then(|| description.clone()),
                is_current: !request.current.is_empty() && *value == request.current,
                actions: vec![Box::new(move |tx: &AppEventSender| reply(tx, json!({"request_id": id, "value": chosen})))],
                dismiss_on_select: true,
                display_shortcut: key.map(|key| crate::key_hint::plain(crossterm::event::KeyCode::Char(key))),
                search_value: Some(format!("{label} {value}")),
                ..Default::default()
            }
        })
        .collect();
    let id = request.id.clone();
    let params = SelectionViewParams {
        footer_hint: Some(standard_popup_hint_line()),
        items,
        header,
        is_searchable: searchable,
        on_cancel: Some(Box::new(move |tx: &AppEventSender| reply(tx, json!({"request_id": id, "value": null})))),
        request_id: Some(request.id),
        full_view,
        ..Default::default()
    };
    ListSelectionView::new(params, tx)
}

fn prompt_view(tx: AppEventSender, request: Request) -> CustomPromptView {
    let s = strings();
    let secret = request.kind == "secret";
    let placeholder = if secret { s.secret_placeholder } else { s.answer_placeholder };
    let id = request.id.clone();
    let submit_tx = tx.clone();
    let on_submit = Box::new(move |text: String| reply(&submit_tx, json!({"request_id": id, "value": text})));
    let cancel_id = request.id.clone();
    let on_cancel = Box::new(move || reply(&tx, json!({"request_id": cancel_id, "value": null})));
    let context = [request.subtitle(), (!request.body.is_empty()).then(|| request.body.clone())]
        .into_iter()
        .flatten()
        .collect::<Vec<_>>()
        .join("\n");
    CustomPromptView::new(request.title.clone(), placeholder.to_string(), (!context.is_empty()).then_some(context), on_submit)
        .for_request(request.id, on_cancel)
        .masked(secret)
        .with_text(if secret { "" } else { &request.current })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::bottom_pane::BottomPaneView;
    use crossterm::event::KeyCode;
    use crossterm::event::KeyEvent;
    use crossterm::event::KeyModifiers;
    use tokio::sync::mpsc::unbounded_channel;

    fn sent(rx: &mut tokio::sync::mpsc::UnboundedReceiver<AppEvent>) -> Vec<Value> {
        let mut out = Vec::new();
        while let Ok(event) = rx.try_recv() {
            if let AppEvent::SendToCore(value) = event {
                out.push(value);
            }
        }
        out
    }

    fn key(code: KeyCode) -> KeyEvent {
        KeyEvent::new(code, KeyModifiers::NONE)
    }

    #[test]
    fn a_choice_answers_with_the_chosen_value_and_a_cancel_with_null() {
        let (tx, mut rx) = unbounded_channel();
        let event = json!({"type": "input_request", "request_id": "r1", "kind": "choice", "title": "Role",
            "options": [{"value": "auto", "label": "Auto"}, {"value": "coder", "label": "Coder"}], "current_value": "auto"});
        let mut view = choice_view(AppEventSender::new(tx.clone()), Request::parse(&event));
        assert_eq!(view.request_id(), Some("r1"));
        view.handle_key_event(key(KeyCode::Down));
        view.handle_key_event(key(KeyCode::Enter));
        assert_eq!(sent(&mut rx), [json!({"request_id": "r1", "value": "coder"})]);
        assert!(view.is_complete());

        let mut view = choice_view(AppEventSender::new(tx), Request::parse(&event));
        view.handle_key_event(key(KeyCode::Esc));
        assert_eq!(sent(&mut rx), [json!({"request_id": "r1", "value": null})]);
    }

    #[test]
    fn a_choice_with_a_key_is_taken_by_it_on_either_layout() {
        for typed in ['c', 'с'] {
            let (tx, mut rx) = unbounded_channel();
            let event = json!({"type": "input_request", "request_id": "r1", "kind": "choice", "title": "Waiting",
                "options": [{"value": "guest", "label": "Go on"}, {"value": "copy", "label": "Copy the link (C)", "key": "c"}]});
            let mut view = choice_view(AppEventSender::new(tx), Request::parse(&event));
            view.handle_key_event(key(KeyCode::Char(typed)));
            assert_eq!(sent(&mut rx), [json!({"request_id": "r1", "value": "copy"})], "{typed}");
        }
    }

    #[test]
    fn a_confirmation_starts_on_no_answers_with_y_and_a_cancel_is_a_no() {
        let (tx, mut rx) = unbounded_channel();
        let event = json!({"type": "input_request", "request_id": "w", "kind": "confirm", "title": "Overwrite a.py?",
            "subject": {"kind": "overwrite", "path": "a.py", "diff": "--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x\n+y"}});
        let mut view = confirm_view(AppEventSender::new(tx.clone()), Request::parse(&event));
        view.handle_key_event(key(KeyCode::Enter));
        assert_eq!(sent(&mut rx), [json!({"request_id": "w", "approved": false, "remember": false})], "Enter alone is no");

        let mut view = confirm_view(AppEventSender::new(tx.clone()), Request::parse(&event));
        view.handle_key_event(key(KeyCode::Char('y')));
        assert_eq!(sent(&mut rx), [json!({"request_id": "w", "approved": true, "remember": false})]);

        let mut view = confirm_view(AppEventSender::new(tx), Request::parse(&event));
        view.handle_key_event(key(KeyCode::Esc));
        assert_eq!(sent(&mut rx), [json!({"request_id": "w", "approved": false, "remember": false})]);
    }

    #[test]
    fn a_command_can_be_allowed_for_good_when_the_core_offers_it() {
        let (tx, mut rx) = unbounded_channel();
        let event = json!({"type": "input_request", "request_id": "c", "kind": "confirm", "title": "Run a command?",
            "subject": {"kind": "command", "command": "python3 -c 'print(1)'", "reason": "checks the sum"},
            "remember_pattern": "python3 -c *"});
        let request = Request::parse(&event);
        let lines: Vec<String> = subject_lines(request.subject.as_ref().unwrap())
            .unwrap()
            .iter()
            .map(|l| l.spans.iter().map(|s| s.content.as_ref()).collect())
            .collect();
        assert_eq!(lines, ["checks the sum", "", "$ python3 -c 'print(1)'"]);
        let mut view = confirm_view(AppEventSender::new(tx), request);
        view.handle_key_event(key(KeyCode::Char('a')));
        assert_eq!(sent(&mut rx), [json!({"request_id": "c", "approved": true, "remember": true})]);
    }

    #[test]
    fn a_secret_is_answered_as_typed_and_an_empty_answer_counts() {
        let (tx, mut rx) = unbounded_channel();
        let event = json!({"type": "input_request", "request_id": "k", "kind": "secret", "title": "API key"});
        let mut view = prompt_view(AppEventSender::new(tx), Request::parse(&event));
        view.handle_key_event(key(KeyCode::Enter));
        assert_eq!(sent(&mut rx), [json!({"request_id": "k", "value": ""})]);
    }

    #[test]
    fn a_long_body_is_cut_and_kept_whole_for_the_pager() {
        let body = (0..40).map(|i| format!("line {i}")).collect::<Vec<_>>().join("\n");
        let request = Request::parse(&json!({"request_id": "r", "kind": "confirm", "title": "t", "body": body}));
        let (_, full) = header(&request);
        assert_eq!(full.map(|(_, lines)| lines.len()), Some(40));
    }

    /// The header as it is drawn at `width`, one string per screen row.
    fn drawn(header: &dyn Renderable, width: u16) -> Vec<String> {
        let area = ratatui::layout::Rect::new(0, 0, width, header.desired_height(width));
        let mut buf = ratatui::buffer::Buffer::empty(area);
        header.render(area, &mut buf);
        (0..area.height)
            .map(|y| (0..width).map(|x| buf[(x, y)].symbol()).collect::<String>().trim_end().to_string())
            .collect()
    }

    #[test]
    fn a_line_longer_than_the_dialog_wraps_instead_of_being_cut() {
        let command = format!("echo {} && touch MARKER_TAIL", "a".repeat(150));
        let reason = format!("{} REASON_TAIL", "why ".repeat(30));
        let request = Request::parse(&json!({"request_id": "c", "kind": "confirm", "title": format!("{} TITLE_TAIL", "t".repeat(90)),
            "subject": {"kind": "command", "command": command, "reason": reason}}));
        let text = drawn(header(&request).0.as_ref(), 60).join("\n");
        for tail in ["MARKER_TAIL", "REASON_TAIL", "TITLE_TAIL"] {
            assert!(text.contains(tail), "{text}");
        }
    }

    #[test]
    fn rows_are_counted_after_wrapping_and_the_rest_is_offered_whole() {
        // Three lines that need far more than BODY_ROWS rows.
        let body = format!("{0}\n{0}\n{0}", "word ".repeat(100));
        let request = Request::parse(&json!({"request_id": "r", "kind": "confirm", "title": "t", "body": body}));
        let (column, full) = header(&request);
        let rows = drawn(column.as_ref(), 60);
        assert!(rows.iter().any(|row| row.contains("ctrl + a")), "{rows:?}");
        assert_eq!(full.map(|(_, lines)| lines.len()), Some(3));
    }

    #[test]
    fn a_long_diff_says_how_much_is_left_out() {
        let added: String = (0..30).map(|i| format!("\n+line {i}")).collect();
        let request = Request::parse(&json!({"request_id": "w", "kind": "confirm", "title": "t",
            "subject": {"kind": "overwrite", "path": "a.py", "diff": format!("--- a/a.py\n+++ b/a.py\n@@ -0,0 +1,30 @@{added}")}}));
        let (column, full) = header(&request);
        assert!(drawn(column.as_ref(), 60).last().unwrap().contains("ctrl + a"));
        assert!(full.is_some());
    }

    #[test]
    fn a_long_rule_is_shown_whole_above_the_answers() {
        let pattern = format!("node {} RULE_TAIL", "x".repeat(100));
        let request = Request::parse(&json!({"request_id": "c", "kind": "confirm", "title": "t",
            "subject": {"kind": "command", "command": "node a.js", "reason": "r"}, "remember_pattern": pattern}));
        assert!(drawn(header(&request).0.as_ref(), 60).join("").contains("RULE_TAIL"));
        let (tx, _rx) = unbounded_channel();
        let view = confirm_view(AppEventSender::new(tx), request);
        let text = drawn(&ViewRows(view), 60).join("\n");
        assert!(text.contains("don't ask again for this command"), "{text}");
        assert!(!text.contains('…'), "{text}");
    }

    #[test]
    fn a_cut_patch_is_shown_as_text_with_its_mark() {
        let request = Request::parse(&json!({"request_id": "w", "kind": "confirm", "title": "t",
            "subject": {"kind": "overwrite", "path": "a.py",
                "diff": "--- a/a.py\n+++ b/a.py\n@@ -1,9 +1,9 @@\n-old\n+\tFIRSTMARK\n\\ patch truncated"}}));
        let (column, full) = header(&request);
        let text = drawn(column.as_ref(), 60).join("\n");
        assert!(text.contains("    FIRSTMARK") && text.contains("patch truncated"), "{text}");
        let full: String = full.unwrap().1.iter().flat_map(|l| l.spans.iter().map(|s| s.content.to_string())).collect();
        assert!(full.contains("patch truncated"), "{full}");
    }

    struct ViewRows(ListSelectionView);

    impl Renderable for ViewRows {
        fn render(&self, area: ratatui::layout::Rect, buf: &mut ratatui::buffer::Buffer) {
            self.0.render(area, buf);
        }

        fn desired_height(&self, width: u16) -> u16 {
            self.0.desired_height(width)
        }
    }
}
