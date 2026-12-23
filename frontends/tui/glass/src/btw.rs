// `/btw <question>`: asked beside the work (docs/UI_API.md §7, "Asking on the side"). This is what its
// panel shows and which events and results are its own; drawing and keys are each interface's. Glass's
// file; Space and the Codex interface compile it too (`#[path]`), so it changes with them.

use std::collections::HashSet;

use serde_json::{Value, json};

use crate::core::localized;

#[derive(Clone, Debug, PartialEq)]
pub enum Phase {
    /// The answer has not ended: nothing of it yet, or it is arriving.
    Answering,
    Done,
    Failed(String),
    Stopped,
}

pub struct Panel {
    /// Empty until the answer's `started` names it.
    id: String,
    pub question: String,
    /// Markdown; grows while it streams.
    pub answer: String,
    pub phase: Phase,
    /// The first shown line of the answer; the drawing keeps it in range.
    pub scroll: usize,
}

/// What an event of a side question asks of the interface.
#[derive(Debug, Default, PartialEq)]
pub struct Taken {
    /// To send to the core: a `btw_stop` for an answer nobody will see.
    pub send: Option<Value>,
    /// The question failed before there was anything to draw: say this as an ordinary notice.
    pub notice: Option<String>,
}

#[derive(Default)]
pub struct Btw {
    panel: Option<Panel>,
    /// Questions sent that no `started` has named yet: all but the newest are replaced already.
    unnamed: usize,
    /// Questions that have sent events, so the result that ends one says nothing new.
    seen: HashSet<String>,
}

impl Btw {
    pub fn panel(&self) -> Option<&Panel> {
        self.panel.as_ref()
    }

    pub fn panel_mut(&mut self) -> Option<&mut Panel> {
        self.panel.as_mut()
    }

    /// Opens the panel for `question`, in place of an earlier one; the messages to send, in order.
    pub fn ask(&mut self, question: &str) -> Vec<Value> {
        let stop = self.close();
        self.unnamed += 1;
        self.panel = Some(Panel { id: String::new(), question: question.to_string(), answer: String::new(), phase: Phase::Answering, scroll: 0 });
        stop.into_iter().chain([json!({"type": "command", "name": "btw", "args": [question]})]).collect()
    }

    /// Closes the panel; the `btw_stop` to send when its answer has not ended. One not yet named is
    /// stopped when its `started` comes.
    pub fn close(&mut self) -> Option<Value> {
        let panel = self.panel.take()?;
        (panel.phase == Phase::Answering && !panel.id.is_empty()).then(|| stop(&panel.id))
    }

    /// The core is gone: an answer still arriving will never end.
    pub fn abandon(&mut self, why: &str) {
        self.unnamed = 0;
        if let Some(panel) = self.panel.as_mut().filter(|panel| panel.phase == Phase::Answering) {
            panel.phase = Phase::Failed(why.to_string());
        }
    }

    /// A `btw` event, or the `command_result` that ends a question; `None`: the event is not about one.
    pub fn take(&mut self, event: &Value, russian: bool) -> Option<Taken> {
        match text(event, "type") {
            "btw" => Some(self.event(event, russian)),
            "command_result" if text(event, "name") == "btw" => Some(self.result(event, russian)),
            _ => None,
        }
    }

    fn event(&mut self, event: &Value, russian: bool) -> Taken {
        let (id, state, words) = (text(event, "btw_id"), text(event, "state"), text(event, "text"));
        self.seen.insert(id.to_string());
        if state == "started" {
            return self.started(id);
        }
        let Some(panel) = self.panel.as_mut().filter(|panel| panel.id == id && panel.phase == Phase::Answering) else {
            return Taken::default();
        };
        match state {
            "delta" => panel.answer.push_str(words),
            "done" => {
                panel.answer = words.to_string();
                panel.phase = Phase::Done;
            }
            "failed" => panel.phase = Phase::Failed(localized(words, russian)),
            "stopped" => panel.phase = Phase::Stopped,
            _ => {}
        }
        Taken::default()
    }

    /// Names the newest question; an older one, or one whose panel is closed, is stopped.
    fn started(&mut self, id: &str) -> Taken {
        // Nothing was asked here: another window's question, which is not this one's to stop.
        if self.unnamed == 0 {
            return Taken::default();
        }
        self.unnamed -= 1;
        match self.panel.as_mut() {
            Some(panel) if self.unnamed == 0 && panel.id.is_empty() => {
                panel.id = id.to_string();
                Taken::default()
            }
            _ => Taken { send: Some(stop(id)), notice: None },
        }
    }

    fn result(&mut self, event: &Value, russian: bool) -> Taken {
        let id = event.pointer("/effects/btw_id").and_then(Value::as_str).unwrap_or("");
        if self.seen.remove(id) {
            return Taken::default();
        }
        let message = localized(text(event, "message"), russian).trim().to_string();
        // A result with no id can end an answer that had begun: the core's relay says so when the
        // program ended without a word about it.
        if id.is_empty()
            && self.unnamed == 0
            && let Some(panel) = self.panel.as_mut().filter(|panel| !panel.id.is_empty() && panel.phase == Phase::Answering)
        {
            panel.phase = Phase::Failed(message);
            return Taken::default();
        }
        // It failed before any event: there is nothing to draw, only the reason to say.
        self.unnamed = self.unnamed.saturating_sub(1);
        if self.unnamed == 0 && self.panel.as_ref().is_some_and(|panel| panel.id.is_empty()) {
            self.panel = None;
        }
        Taken { send: None, notice: (!message.is_empty()).then_some(message) }
    }
}

fn stop(id: &str) -> Value {
    json!({"type": "btw_stop", "btw_id": id})
}

fn text<'a>(event: &'a Value, key: &str) -> &'a str {
    event.get(key).and_then(Value::as_str).unwrap_or("")
}

#[cfg(test)]
mod tests {
    use super::*;

    fn event(id: &str, state: &str, words: &str) -> Value {
        json!({"type": "btw", "btw_id": id, "question": "q", "state": state, "text": words})
    }

    fn result(id: &str, message: &str) -> Value {
        json!({"type": "command_result", "name": "btw", "ok": true, "message": message, "effects": {"btw_id": id}})
    }

    fn take(btw: &mut Btw, event: Value) -> Taken {
        btw.take(&event, false).expect("an event of a side question")
    }

    fn answer(btw: &Btw) -> (&str, &Phase) {
        let panel = btw.panel().expect("the panel is open");
        (&panel.answer, &panel.phase)
    }

    #[test]
    fn an_answer_streams_and_done_replaces_what_was_shown() {
        let mut btw = Btw::default();
        assert_eq!(btw.ask("how is it going"), [json!({"type": "command", "name": "btw", "args": ["how is it going"]})]);
        take(&mut btw, event("a", "started", ""));
        take(&mut btw, event("a", "delta", "I am "));
        take(&mut btw, event("a", "delta", "reading"));
        assert_eq!(answer(&btw), ("I am reading", &Phase::Answering));
        take(&mut btw, event("a", "done", "I am reading."));
        assert_eq!(take(&mut btw, result("a", "I am reading.")), Taken::default(), "the result repeats the answer");
        assert_eq!(answer(&btw), ("I am reading.", &Phase::Done));
        assert_eq!(btw.close(), None, "nothing is left to stop");
    }

    #[test]
    fn closing_stops_an_answer_that_has_not_ended_even_before_it_is_named() {
        let mut btw = Btw::default();
        btw.ask("one");
        take(&mut btw, event("a", "started", ""));
        assert_eq!(btw.close(), Some(json!({"type": "btw_stop", "btw_id": "a"})));
        btw.ask("two");
        assert_eq!(btw.close(), None, "it has no name yet");
        assert_eq!(take(&mut btw, event("b", "started", "")).send, Some(json!({"type": "btw_stop", "btw_id": "b"})));
        assert!(btw.panel().is_none());
    }

    #[test]
    fn a_second_question_replaces_the_first_and_the_old_events_are_ignored() {
        let mut btw = Btw::default();
        btw.ask("one");
        take(&mut btw, event("a", "started", ""));
        assert_eq!(btw.ask("two")[0], json!({"type": "btw_stop", "btw_id": "a"}));
        take(&mut btw, event("a", "delta", "old"));
        take(&mut btw, event("b", "started", ""));
        take(&mut btw, event("a", "stopped", ""));
        assert_eq!(take(&mut btw, result("a", "")), Taken::default());
        assert_eq!(answer(&btw), ("", &Phase::Answering));
    }

    #[test]
    fn two_questions_before_either_is_named_leave_the_newer_one() {
        let mut btw = Btw::default();
        btw.ask("one");
        btw.ask("two");
        assert_eq!(take(&mut btw, event("a", "started", "")).send, Some(json!({"type": "btw_stop", "btw_id": "a"})));
        assert_eq!(take(&mut btw, event("b", "started", "")).send, None);
        take(&mut btw, event("b", "delta", "new"));
        assert_eq!(answer(&btw).0, "new");
    }

    #[test]
    fn a_failure_before_any_event_is_a_notice_and_closes_the_panel() {
        let mut btw = Btw::default();
        btw.ask("q");
        let failed = json!({"type": "command_result", "name": "btw", "ok": false, "message": "Not installed. / Не установлена.", "effects": {}});
        assert_eq!(btw.take(&failed, true).and_then(|taken| taken.notice).as_deref(), Some("Не установлена."));
        assert!(btw.panel().is_none());
        // The native program names the usage line's result, with no event before it.
        btw.ask("q");
        assert_eq!(take(&mut btw, result("c", "Usage: /btw <question>")).notice.as_deref(), Some("Usage: /btw <question>"));
        assert!(btw.panel().is_none());
    }

    #[test]
    fn a_failure_after_the_start_is_told_in_the_panel() {
        let mut btw = Btw::default();
        btw.ask("q");
        take(&mut btw, event("a", "started", ""));
        take(&mut btw, event("a", "failed", "No key / Нет ключа"));
        assert_eq!(answer(&btw).1, &Phase::Failed("No key".into()));
        btw.ask("again");
        take(&mut btw, event("b", "started", ""));
        let ended = json!({"type": "command_result", "name": "btw", "ok": false, "message": "Ended without an answer.", "effects": {}});
        assert_eq!(take(&mut btw, ended), Taken::default());
        assert_eq!(answer(&btw).1, &Phase::Failed("Ended without an answer.".into()));
    }

    #[test]
    fn other_events_and_other_windows_questions_are_left_alone() {
        let mut btw = Btw::default();
        assert_eq!(btw.take(&json!({"type": "command_result", "name": "role"}), false), None);
        assert_eq!(btw.take(&json!({"type": "usage", "kind": "btw", "side": true}), false), None);
        assert_eq!(take(&mut btw, event("x", "started", "")), Taken::default());
        assert!(btw.panel().is_none());
    }
}
