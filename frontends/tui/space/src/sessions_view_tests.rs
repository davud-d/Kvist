use ratatui::Terminal;
use ratatui::backend::TestBackend;

use super::*;
use crate::palette::{Depth, Palette};

const HERE: &str = "/work/kvist";

fn app() -> App {
    let mut app = App::new(Palette::new(Depth::True), Instant::now());
    app.session.workspace = Some(PathBuf::from(HERE));
    app.session.apply(&json!({"type": "hello", "session": "mine", "commands": ["new"]}), Instant::now(), false);
    app.hub = true;
    // Nothing runs here: a window that opens a session only fails to start its core.
    app.argv = vec!["/nonexistent/kvist-session".to_string()];
    app
}

fn row(workspace: &str, session: &str, title: &str, state: &str) -> Value {
    json!({"workspace": workspace, "session": session, "title": title, "state": state, "updated_at": 1.0, "used": true,
        "question": if state == "needs_you" { "Run this command?" } else { "" }})
}

fn listed(app: &mut App, rows: Vec<Value>) {
    app.enter_list(None);
    update(app, rows);
}

fn update(app: &mut App, rows: Vec<Value>) {
    hear(app, json!({"type": "agents", "agents": rows, "more": []}));
}

fn hear(app: &mut App, event: Value) {
    let now = Instant::now();
    let mut screen = app.screen.take().unwrap();
    app.on_list_event(&mut screen, &event, now);
    app.screen = Some(screen);
    // The selection has rested by now.
    app.poll_list(now);
    app.poll_list(now + REST);
}

/// What the watched session says.
fn watched(app: &mut App, session: &str, event: Value) {
    hear(app, json!({"type": "watching", "workspace": HERE, "session": session}));
    hear(app, json!({"type": "watched", "workspace": HERE, "session": session, "event": event}));
}

fn press(app: &mut App, code: KeyCode, modifiers: KeyModifiers) {
    let now = Instant::now();
    app.on_event(Event::Key(KeyEvent::new(code, modifiers)), now);
    app.poll_list(now);
    app.poll_list(now + REST);
}

fn key(app: &mut App, code: KeyCode) {
    press(app, code, KeyModifiers::NONE);
}

fn screen(app: &App) -> &Screen {
    app.screen.as_deref().unwrap()
}

fn previewed(app: &App) -> &str {
    &screen(app).preview.as_ref().unwrap().key.session
}

fn sent(app: &App, op: &str) -> Vec<Value> {
    screen(app).sent.iter().filter(|message| message["op"] == op).cloned().collect()
}

fn frame(app: &mut App, width: u16, height: u16) -> Vec<String> {
    let mut terminal = Terminal::new(TestBackend::new(width, height)).unwrap();
    terminal.draw(|frame| app.draw(frame)).unwrap();
    let buffer = terminal.backend().buffer();
    (0..height).map(|y| (0..width).map(|x| buffer[(x, y)].symbol()).collect()).collect()
}

fn two() -> Vec<Value> {
    vec![row(HERE, "asks", "Fix the payments", "needs_you"), row(HERE, "mine", "Tidy the readme", "ready")]
}

#[test]
fn the_conversation_beside_the_list_follows_the_selection_and_keeps_what_was_written() {
    let mut app = app();
    listed(&mut app, two());
    assert_eq!(previewed(&app), "asks", "who waits is looked at first");
    key(&mut app, KeyCode::Down);
    assert_eq!(previewed(&app), "mine");
    assert_eq!(sent(&app, "watch").len(), 2);
    for c in "later".chars() {
        key(&mut app, KeyCode::Char(c));
    }
    assert!(screen(&app).writing, "the first letter turns to the conversation");
    key(&mut app, KeyCode::Esc);
    assert!(!screen(&app).writing);
    key(&mut app, KeyCode::Up);
    key(&mut app, KeyCode::Down);
    assert_eq!(screen(&app).preview.as_ref().unwrap().app.input.text, "later");
    key(&mut app, KeyCode::Esc);
    assert!(app.screen.is_none());
    assert_eq!(app.input.text, "later", "it was written to this window's own session");
}

#[test]
fn a_message_from_the_list_goes_to_the_selected_session_through_the_hub() {
    let mut app = app();
    listed(&mut app, two());
    key(&mut app, KeyCode::Down);
    for c in "go on".chars() {
        key(&mut app, KeyCode::Char(c));
    }
    key(&mut app, KeyCode::Enter);
    let out = sent(&app, "send");
    assert_eq!((out.len(), out[0]["session"].as_str(), &out[0]["message"]["type"]), (1, Some("mine"), &json!("goal")));
    assert!(app.sent.is_empty(), "nothing went to this window's core");
}

#[test]
fn a_question_is_answered_only_after_turning_to_it() {
    let mut app = app();
    listed(&mut app, two());
    let question = json!({"type": "input_request", "kind": "confirm", "request_id": "q1", "title": "Run this command?"});
    watched(&mut app, "asks", question);
    key(&mut app, KeyCode::Char('y'));
    assert!(screen(&app).writing && sent(&app, "send").is_empty(), "the first key only turns to the question");
    key(&mut app, KeyCode::Char('y'));
    let out = sent(&app, "send");
    assert_eq!((out[0]["session"].as_str(), &out[0]["message"]["approved"]), (Some("asks"), &json!(true)));
}

#[test]
fn esc_and_left_lead_back_without_stopping_anyones_work() {
    let mut app = app();
    listed(&mut app, vec![row(HERE, "busy", "Refactor", "working"), row(HERE, "mine", "Tidy", "ready")]);
    assert_eq!(previewed(&app), "mine", "with nobody waiting, this window's own");
    key(&mut app, KeyCode::Up);
    assert_eq!(previewed(&app), "busy", "the working one stands above");
    watched(&mut app, "busy", json!({"type": "user", "text": "", "live": true}));
    key(&mut app, KeyCode::Right);
    assert!(screen(&app).preview.as_ref().unwrap().app.session.busy);
    key(&mut app, KeyCode::Esc);
    key(&mut app, KeyCode::Right);
    key(&mut app, KeyCode::Left);
    assert!(!screen(&app).writing && sent(&app, "send").is_empty());
    press(&mut app, KeyCode::Char('x'), KeyModifiers::CONTROL);
    assert_eq!(sent(&app, "send")[0]["message"], json!({"type": "cancel"}));
}

#[test]
fn events_of_another_session_or_before_the_hub_confirms_are_not_believed() {
    let mut app = app();
    listed(&mut app, two());
    let said = json!({"type": "user", "text": "hello"});
    hear(&mut app, json!({"type": "watched", "workspace": HERE, "session": "asks", "event": said}));
    watched(&mut app, "mine", said.clone());
    assert!(screen(&app).preview.as_ref().unwrap().app.session.items.is_empty());
    watched(&mut app, "asks", said);
    assert_eq!(screen(&app).preview.as_ref().unwrap().app.session.items.len(), 1);
}

#[test]
fn a_session_that_gets_a_core_is_watched_again() {
    let mut app = app();
    listed(&mut app, vec![row(HERE, "old", "Old", "inactive")]);
    assert_eq!(sent(&app, "watch").len(), 1);
    update(&mut app, vec![row(HERE, "old", "Old", "working")]);
    assert_eq!(sent(&app, "watch").len(), 2);
}

#[test]
fn enter_opens_the_session_in_this_window_and_its_own_just_closes_the_list() {
    let mut app = app();
    listed(&mut app, two());
    key(&mut app, KeyCode::Down);
    key(&mut app, KeyCode::Enter);
    assert!(app.screen.is_none() && app.session.name == "mine", "its own session is on screen already");
    app.enter_list(None);
    update(&mut app, two());
    key(&mut app, KeyCode::Enter);
    assert!(app.screen.is_none() && app.session.name.is_empty(), "another one starts afresh");
}

#[test]
fn left_in_an_empty_field_or_beside_a_choice_leads_to_the_list() {
    let mut app = app();
    assert!(app.left_is_free());
    app.input.set("a");
    assert!(!app.left_is_free());
    app.input.set("");
    app.on_core(&json!({"type": "input_request", "kind": "choice", "request_id": "c", "title": "?", "options": []}), Instant::now());
    assert!(app.left_is_free());
    app.session.asks.clear();
    app.on_core(&json!({"type": "input_request", "kind": "confirm", "request_id": "y", "title": "?"}), Instant::now());
    app.prepare_dialog();
    assert!(app.left_is_free(), "on the first button");
    app.dialog_selected = 1;
    assert!(!app.left_is_free(), "← goes back to Yes first");
}

#[test]
fn the_hubs_answer_to_new_and_to_session_is_followed() {
    let mut app = app();
    let now = Instant::now();
    app.on_core(&json!({"type": "command_result", "name": "new", "ok": true, "message": "", "effects": {"open": {"session": null}}}), now);
    assert_eq!(app.wish, Some(Wish::Move(None)));
    app.on_core(&json!({"type": "command_result", "name": "session", "ok": true, "message": "", "effects": {"agents": true}}), now);
    assert_eq!(app.wish, Some(Wish::List));
}

#[test]
fn a_turn_begun_elsewhere_shows_and_history_stands_before_what_was_written_since() {
    let mut app = app();
    let now = Instant::now();
    app.send_goal("mine".to_string(), now);
    let history = json!({"type": "history", "events": [{"type": "user", "text": "earlier"}, {"type": "turn_end"}], "has_more": false});
    app.on_core(&history, now);
    let users: Vec<&str> = app.session.items.iter().filter_map(|item| match item {
        crate::state::Item::User(text) => Some(text.as_str()),
        _ => None,
    }).collect();
    assert_eq!(users, ["earlier", "mine"]);
    assert!(app.session.busy, "the message just sent is still being answered");
    app.on_core(&json!({"type": "turn_end"}), now);
    app.on_core(&json!({"type": "user", "text": "from the other window", "live": true}), now);
    assert!(app.session.busy && matches!(app.session.items.last(), Some(crate::state::Item::User(_))));
}

#[test]
fn every_row_keeps_to_its_width_with_cyrillic_and_wide_characters() {
    let titles = ["", "short", "Очень длинное название сессии, которому не хватит места в строке", "日本語のとても長いタイトルがここに入りますよ 🙂"];
    let mut app = app();
    let rows: Vec<Value> = titles.iter().enumerate().map(|(n, title)| row("/elsewhere/проект-с-длинным-именем", &format!("s{n}"), title, "working")).collect();
    listed(&mut app, rows);
    let screen = app.screen.take().unwrap();
    for width in [12, 20, 34, 40, 72] {
        for drawn in app.list_rows(&screen, width) {
            assert!(drawn.line.width() <= width, "{width}: {:?}", drawn.line);
        }
    }
}

#[test]
fn wide_screens_show_both_and_narrow_ones_one_at_a_time() {
    let mut app = app();
    listed(&mut app, two());
    watched(&mut app, "asks", json!({"type": "user", "text": "pay the bill"}));
    let s = strings();
    for width in [150, 100] {
        let drawn = frame(&mut app, width, 24).join("\n");
        assert!(drawn.contains(s.list_waiting) && drawn.contains("pay the bill"), "{drawn}");
    }
    let list = frame(&mut app, 80, 24).join("\n");
    assert!(list.contains(s.list_waiting) && list.contains("Run this command?") && !list.contains("pay the bill"), "{list}");
    key(&mut app, KeyCode::Right);
    let talk = frame(&mut app, 80, 24).join("\n");
    assert!(talk.contains("pay the bill") && !talk.contains(s.list_waiting) && talk.contains("← Fix the payments"), "{talk}");
}

#[test]
fn a_long_list_keeps_the_selected_session_in_sight_and_counts_what_is_not() {
    let mut app = app();
    let rows = (0..30).map(|n| row(HERE, &format!("s{n:02}"), &format!("Session {n:02}"), "ready")).collect();
    listed(&mut app, rows);
    key(&mut app, KeyCode::End);
    let drawn = frame(&mut app, 100, 20).join("\n");
    assert!(drawn.contains("Session 29") && drawn.contains("↑"), "{drawn}");
    key(&mut app, KeyCode::Home);
    let drawn = frame(&mut app, 100, 20).join("\n");
    assert!(drawn.contains("Session 00") && drawn.contains("↓"), "{drawn}");
}

#[test]
fn leaving_a_working_session_hands_it_what_still_waited_here() {
    let mut app = app();
    let now = Instant::now();
    // Not through `on_core`: a manifest fills the command list every test shares.
    app.session.steers = true;
    app.send_goal("build it".to_string(), now);
    app.input.set("and test it");
    app.on_key(KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE), now);
    app.input.set("half a thought");
    app.sent.clear();
    app.move_to(PathBuf::from(HERE), None, now);
    // The message was offered to the turn and nobody here will hear whether it was taken.
    assert!(app.queued.is_empty() && app.input.is_empty());
    let kinds: Vec<&str> = app.sent.iter().filter_map(|message| message["type"].as_str()).collect();
    assert_eq!(kinds, ["unsteer", "goal"]);
    app.move_to(PathBuf::from(HERE), Some("mine".to_string()), now);
    assert_eq!(app.input.text, "half a thought", "the draft waits in its session");
}

#[test]
fn a_second_line_keeps_its_own_colour_over_a_backdrop() {
    let mut app = app();
    listed(&mut app, vec![row(HERE, "busy", "Refactor", "working"), row(HERE, "asks", "Pay", "needs_you")]);
    let screen = app.screen.take().unwrap();
    let rows = app.list_rows(&screen, 40);
    for line in rows.iter().map(|row| &row.line) {
        for span in line.spans.iter().filter(|span| !span.content.trim().is_empty()) {
            assert!(span.style.fg.is_some() || line.style.fg.is_some(), "{:?}", span.content);
        }
    }
}
