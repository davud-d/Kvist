//! How a tool call is shown to the person: an event's internal action becomes a `tool` object.
//!
//! The core speaks of `replace_in_file`, `run_shell` and `skill_call`; the person sees Edit, Terminal and
//! Browser · Open page. `present` turns one event of the core into the event a frontend gets, by the table
//! of `kernel/protocol/tool_view.json` and the rules of docs/TOOL_VIEW.md. `kernel/protocol/tool_view.py`
//! does the same for the paths that do not run through this program; `test_tool_view_native.py` holds
//! the two together. An event that is not about a call, or was already translated, comes back unchanged.

use std::sync::LazyLock;

use crate::json::{self, Object, Value};

static TABLE: LazyLock<Object> = LazyLock::new(|| match json::parse(include_str!("../../protocol/tool_view.json")) {
    Some(Value::Object(object)) => object,
    _ => panic!("kernel/protocol/tool_view.json is not a JSON object"),
});

/// Fields of the core's own form that never reach a frontend, by event type.
fn internal_fields(kind: &str) -> &'static [&'static str] {
    match kind {
        "step" => &["action_type", "action_args", "action_description", "purpose", "view"],
        "action_result" => &["action_type"],
        "helper_activity" | "executor_activity" => &["action_type", "action_args", "label", "purpose", "view"],
        _ => &[],
    }
}

fn entry(action: &str) -> &'static Object {
    TABLE
        .get("actions")
        .and_then(Value::as_object)
        .and_then(|actions| actions.get(action))
        .or_else(|| TABLE.get("fallback"))
        .and_then(Value::as_object)
        .expect("tool_view.json has no fallback")
}

fn hidden(action: &str) -> bool {
    entry(action).get("hidden").is_some_and(Value::is_true)
}

/// The event a frontend gets for one event of the core, or `None` when the person never sees it.
pub fn present(event: &Object) -> Option<Object> {
    let kind = event.get("type").and_then(Value::as_str).unwrap_or("");
    if kind == "manifest" {
        return Some(rebuilt(event, &["action_types"], None, ""));
    }
    if matches!(kind, "call_begin" | "call_stream")
        && let Some(name) = event.get("tool").and_then(Value::as_str)
    {
        return present_call(event, kind, name);
    }
    let removed = internal_fields(kind);
    let Some(action) = event.get("action_type").and_then(Value::as_str) else { return Some(event.clone()) };
    if removed.is_empty() {
        return Some(event.clone());
    }
    if hidden(action) {
        return words_only(event, kind, removed);
    }
    let empty = Object::new();
    let args = event.get("action_args").and_then(Value::as_object).unwrap_or(&empty);
    let view = event.get("view").and_then(Value::as_object);
    let purpose = event.get("purpose").and_then(Value::as_str).unwrap_or("");
    let tool = build(action, args, view, purpose, kind != "action_result");
    Some(rebuilt(event, removed, Some(tool), "action_type"))
}

/// A hidden call's step keeps the model's words to the person, without a card; anything else about it goes.
fn words_only(event: &Object, kind: &str, removed: &[&str]) -> Option<Object> {
    let words = event.get("user_message").and_then(Value::as_str).unwrap_or("");
    (kind == "step" && !words.trim().is_empty()).then(|| rebuilt(event, removed, None, ""))
}

/// The action a call is while the model still writes it, from the name it calls.
fn wire_call(name: &str, path: Option<&Value>) -> (String, Object) {
    if name == "skill_tool" {
        return ("skill_call".to_string(), Object::new());
    }
    let split = match name.strip_prefix("mcp__") {
        Some(rest) => rest.split_once("__").map(|(server, tool)| (format!("mcp:{server}"), tool)).or(Some((format!("mcp:{rest}"), ""))),
        None => name.split_once("__").map(|(skill, tool)| (skill.to_string(), tool)),
    };
    if let Some((skill, tool)) = split {
        let args = vec![("skill".to_string(), Value::from(skill)), ("tool".to_string(), Value::from(tool))];
        return ("skill_call".to_string(), Object::from_pairs(args));
    }
    let args = match path.and_then(Value::as_str) {
        Some(path) if !path.is_empty() => vec![("path".to_string(), Value::from(path))],
        _ => Vec::new(),
    };
    (name.to_string(), Object::from_pairs(args))
}

fn present_call(event: &Object, kind: &str, name: &str) -> Option<Object> {
    let (action, args) = wire_call(name, event.get("path"));
    if hidden(&action) {
        return None;
    }
    let view = event.get("view").and_then(Value::as_object);
    if kind == "call_begin" {
        let purpose = event.get("description").and_then(Value::as_str).unwrap_or("");
        let tool = build(&action, &args, view, purpose, true);
        return Some(rebuilt(event, &["path", "description", "view"], Some(tool), "tool"));
    }
    let mut result = rebuilt(event, &["view"], Some(build(&action, &args, view, "", false)), "tool");
    let field = result.get("field").and_then(Value::as_str).map(str::to_string);
    if let Some(field) = field {
        let mapped = entry(&action).get("input").and_then(Value::as_object).and_then(|map| map.get(&field)).and_then(Value::as_str);
        result.set("field", Value::from(mapped.unwrap_or(&field)));
    }
    Some(result)
}

/// The event without `removed`; `tool` takes the place of the key `at`.
fn rebuilt(event: &Object, removed: &[&str], tool: Option<Object>, at: &str) -> Object {
    let mut tool = tool;
    let mut pairs = Vec::new();
    for (key, value) in event.iter() {
        if key == at
            && let Some(tool) = tool.take()
        {
            pairs.push(("tool".to_string(), Value::Object(tool)));
            continue;
        }
        if !removed.contains(&key.as_str()) {
            pairs.push((key.clone(), value.clone()));
        }
    }
    Object::from_pairs(pairs)
}

fn build(action: &str, args: &Object, view: Option<&Object>, purpose: &str, full: bool) -> Object {
    let entry = entry(action);
    let by = entry.get("by").and_then(Value::as_str).unwrap_or("op");
    let op_entry = choice(args.get(by))
        .and_then(|op| entry.get("ops").and_then(Value::as_object).and_then(|ops| ops.get(&op)))
        .and_then(Value::as_object);
    let pick = |key: &str| op_entry.and_then(|entry| entry.get(key)).or_else(|| entry.get(key));
    let kind = entry.get("kind").and_then(Value::as_str).unwrap_or("other");
    let rule = pick("target").and_then(Value::as_str).unwrap_or("none");
    // An empty `view` entry counts as absent, as it does for the Python twin.
    let view_text = |key: &str| view.and_then(|view| view.get(key)).filter(|value| value.is_truthy());

    let duration = entry.get("duration").and_then(Value::as_str).and_then(|key| args.get(key));
    let mut name = pick("name").map(|name| named(name, duration, args, view)).unwrap_or(Value::Null);
    let mut skill = None;
    if action == "skill_call" {
        name = view_text("name").map(pair).unwrap_or_else(|| both(&readable(args.get("tool"))));
        skill = view_text("skill").map(pair).or_else(|| args.get("skill").filter(|value| value.is_truthy()).map(|value| both(&readable(Some(value)))));
    }

    let mut pairs = vec![("kind".to_string(), Value::from(kind)), ("name".to_string(), name)];
    if !full {
        return Object::from_pairs(pairs);
    }
    // The core may know better than the arguments what the call touches (a job's command, a skill tool's target).
    let given = view.map(|view| text(view, "target").trim().to_string()).unwrap_or_default();
    let target = if given.is_empty() { target(rule, args) } else { given };
    pairs.push(("target".to_string(), Value::from(target)));
    if let Some(skill) = skill {
        pairs.push(("skill".to_string(), skill));
    }
    if kind == "terminal" && !purpose.is_empty() {
        pairs.push(("purpose".to_string(), Value::from(purpose)));
    }
    pairs.push(("input".to_string(), Value::Object(input(entry, args))));
    Object::from_pairs(pairs)
}

fn target(rule: &str, args: &Object) -> String {
    let found = match rule {
        "path" | "url" | "job_id" | "question" | "prompt" | "task" | "session" | "agent_id" | "pattern" | "title" | "reference" => {
            text(args, rule)
        }
        "folder" => Some(text(args, "path")).filter(|path| !path.is_empty()).unwrap_or_else(|| ".".to_string()),
        "paths" => joined(args.get("paths"), ", "),
        "command" => joined(args.get("command"), " "),
        "query" => Some(text(args, "query")).filter(|query| !query.is_empty()).map(|query| format!("\"{query}\"")).unwrap_or_default(),
        "role" => text(args, "target_role"),
        "schedule_id" => text(args, "id"),
        "executor" => text(args, "executor_id"),
        "active_task" => active_task(args),
        _ => String::new(),
    };
    found.trim().to_string()
}

/// The title of the first task in progress.
fn active_task(args: &Object) -> String {
    let items = args.get("items").and_then(Value::as_array);
    items
        .into_iter()
        .flatten()
        .filter_map(Value::as_object)
        .find(|item| item.get("status").and_then(Value::as_str) == Some("in_progress"))
        .map(|item| text(item, "title"))
        .unwrap_or_default()
}

fn input(entry: &Object, args: &Object) -> Object {
    let Some(map) = entry.get("input").and_then(Value::as_object) else { return Object::new() };
    let mut pairs = Vec::new();
    for (source, key) in map.iter() {
        let (Some(value), Some(key)) = (args.get(source), key.as_str()) else { continue };
        if matches!(value, Value::Null) {
            continue;
        }
        let value = if source == "command" && value.as_array().is_some() { Value::from(joined(Some(value), " ")) } else { value.clone() };
        pairs.push((key.to_string(), value));
    }
    Object::from_pairs(pairs)
}

/// A string argument, `""` for anything else.
fn text(object: &Object, key: &str) -> String {
    object.get(key).and_then(Value::as_str).map(str::to_string).unwrap_or_default()
}

/// A string as it is, or the strings of a list joined (anything else in the list is left out).
fn joined(value: Option<&Value>, separator: &str) -> String {
    match value {
        Some(Value::String(text)) => text.trim().to_string(),
        Some(Value::Array(items)) => items.iter().filter_map(Value::as_str).collect::<Vec<_>>().join(separator).trim().to_string(),
        _ => String::new(),
    }
}

/// `open_page` → `Open page`; anything but a string is `""`.
fn readable(name: Option<&Value>) -> String {
    let spaced = name.and_then(Value::as_str).unwrap_or("").replace(['_', '-'], " ");
    let mut characters = spaced.chars();
    match characters.next() {
        Some(first) => first.to_uppercase().chain(characters).collect(),
        None => String::new(),
    }
}

/// The value of a `by` argument as a key of `ops`: a string as it is, a flag as `true`/`false`.
fn choice(value: Option<&Value>) -> Option<String> {
    match value {
        Some(Value::String(text)) => Some(text.clone()),
        Some(Value::Bool(flag)) => Some(flag.to_string()),
        _ => None,
    }
}

const UNITS: [(i64, &str, &str); 3] = [(3600, "h", "ч"), (60, "min", "мин"), (1, "s", "с")];

/// Exact, at most two units ("1 min 30 s"): rounding would differ between the twins.
fn duration(seconds: Option<&Value>, russian: bool) -> String {
    let Some(seconds) = seconds.filter(|value| matches!(value, Value::Number(_))).and_then(Value::as_float) else { return String::new() };
    if seconds < 0.0 || !seconds.is_finite() {
        return String::new();
    }
    let mut left = seconds as i64;
    let mut parts = Vec::new();
    for (size, en, ru) in UNITS {
        let count = left / size;
        left %= size;
        if count > 0 {
            parts.push(format!("{count} {}", if russian { ru } else { en }));
        }
    }
    parts.truncate(2);
    if parts.is_empty() {
        return if russian { "0 с" } else { "0 s" }.to_string();
    }
    parts.join(" ")
}

/// `placeholder` replaced by `value`, or taken out with the space before it when there is none.
fn filled(text: &str, placeholder: &str, value: &str) -> String {
    if !text.contains(placeholder) {
        return text.to_string();
    }
    if value.is_empty() {
        return text.replace(&format!(" {placeholder}"), "").replace(placeholder, "");
    }
    text.replace(placeholder, value)
}

/// The skill a call is about, by its own name in `language`, else by its id.
fn skill_in(language: &str, args: &Object, view: Option<&Object>) -> String {
    let shown = view.and_then(|view| view.get("skill")).and_then(Value::as_object).and_then(|names| names.get(language)).and_then(Value::as_str);
    match shown.map(str::trim) {
        Some(name) if !name.is_empty() => name.to_string(),
        _ => text(args, "skill").trim().to_string(),
    }
}

/// A `{en, ru}` name with its `{duration}` and `{skill}` filled in.
fn named(name: &Value, seconds: Option<&Value>, args: &Object, view: Option<&Object>) -> Value {
    let field = |key: &str, russian: bool| {
        let text = name.as_object().and_then(|object| object.get(key)).and_then(Value::as_str).unwrap_or("");
        let text = if text.contains("{duration}") { filled(text, "{duration}", &duration(seconds, russian)) } else { text.to_string() };
        Value::from(filled(&text, "{skill}", &skill_in(key, args, view)))
    };
    Value::Object(Object::from_pairs(vec![("en".to_string(), field("en", false)), ("ru".to_string(), field("ru", true))]))
}

/// A `{en, ru}` name in that order.
fn pair(value: &Value) -> Value {
    let field = |key: &str| value.as_object().and_then(|object| object.get(key)).cloned().unwrap_or(Value::Null);
    Value::Object(Object::from_pairs(vec![("en".to_string(), field("en")), ("ru".to_string(), field("ru"))]))
}

fn both(text: &str) -> Value {
    Value::Object(Object::from_pairs(vec![("en".to_string(), Value::from(text)), ("ru".to_string(), Value::from(text))]))
}

const MARKS: [&str; 4] = ["\"action_type\"", "\"call_begin\"", "\"call_stream\"", "\"manifest\""];

/// One line of the core as a frontend gets it, `None` when the person never sees it; a line that is not a
/// JSON object passes as it is.
pub fn present_line(line: &str) -> Option<String> {
    let line = line.trim_end_matches(['\r', '\n']);
    // Only a line holding one of these can change; the rest (the model's streamed words above all) pass unparsed.
    if !MARKS.iter().any(|mark| line.contains(mark)) {
        return Some(line.to_string());
    }
    match json::parse(line) {
        Some(Value::Object(event)) => present(&event).map(|event| Value::Object(event).to_compact()),
        _ => Some(line.to_string()),
    }
}

/// A page of a session's journal as a frontend gets it: each record's event translated, hidden ones left out.
///
/// `seq` stays as the journal gave it, so a page may hold fewer records than its limit and the cursors still hold.
pub fn present_history(page: &Object) -> Object {
    let pairs = page
        .iter()
        .map(|(key, value)| match (key.as_str(), value) {
            ("events", Value::Array(records)) => (key.clone(), Value::Array(records.iter().filter_map(present_record).collect())),
            _ => (key.clone(), value.clone()),
        })
        .collect();
    Object::from_pairs(pairs)
}

fn present_record(record: &Value) -> Option<Value> {
    let Some(Value::Object(event)) = record.as_object().and_then(|record| record.get("event")) else { return Some(record.clone()) };
    let shown = present(event)?;
    let mut record = record.as_object()?.clone();
    record.set("event", Value::Object(shown));
    Some(Value::Object(record))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn event(text: &str) -> Object {
        match json::parse(text) {
            Some(Value::Object(object)) => object,
            _ => panic!("bad test event {text}"),
        }
    }

    /// `input` translated equals `expected`, key order included.
    fn check(input: &str, expected: &str) {
        let got = Value::Object(present(&event(input)).expect("shown")).to_compact();
        assert_eq!(got, Value::Object(event(expected)).to_compact());
    }

    #[test]
    fn every_kind_is_listed() {
        let kinds: Vec<&str> = TABLE.get("kinds").and_then(Value::as_array).unwrap().iter().filter_map(Value::as_str).collect();
        let actions = TABLE.get("actions").and_then(Value::as_object).unwrap();
        for (name, entry) in actions.iter() {
            let kind = entry.as_object().and_then(|entry| entry.get("kind")).and_then(Value::as_str).unwrap();
            assert!(kinds.contains(&kind), "{name}: kind {kind} is not listed");
        }
    }

    #[test]
    fn an_edit_is_named_and_loses_its_internal_fields() {
        check(
            r#"{"type":"step","step":1,"action_type":"replace_in_file","action_args":{"path":" a.py ","old_text":"x","new_text":"y","count":2},"action_description":"edits a.py","call_id":"c1"}"#,
            r#"{"type":"step","step":1,"tool":{"kind":"edit","name":{"en":"Edit","ru":"Изменения"},"target":"a.py","input":{"path":" a.py ","old_text":"x","new_text":"y"}},"call_id":"c1"}"#,
        );
    }

    #[test]
    fn a_command_is_one_string_with_its_purpose() {
        check(
            r#"{"type":"step","action_type":"run_shell","action_args":{"command":["npm",1,"test"]},"purpose":"run the tests"}"#,
            r#"{"type":"step","tool":{"kind":"terminal","name":{"en":"Terminal","ru":"Терминал"},"target":"npm test","purpose":"run the tests","input":{"command":"npm test"}}}"#,
        );
    }

    #[test]
    fn a_skill_tool_takes_its_manifest_view_or_a_readable_name() {
        check(
            r#"{"type":"step","action_type":"skill_call","action_args":{"skill":"browser","tool":"open_page"},"view":{"skill":{"ru":"Браузер","en":"Browser"},"name":{"en":"Open page","ru":"Открытие страницы"},"target":" https://x.org "}}"#,
            r#"{"type":"step","tool":{"kind":"skill","name":{"en":"Open page","ru":"Открытие страницы"},"target":"https://x.org","skill":{"en":"Browser","ru":"Браузер"},"input":{}}}"#,
        );
        check(
            r#"{"type":"step","action_type":"skill_call","action_args":{"skill":"mcp:files","tool":"read_text-file"},"view":{}}"#,
            r#"{"type":"step","tool":{"kind":"skill","name":{"en":"Read text file","ru":"Read text file"},"target":"","skill":{"en":"Mcp:files","ru":"Mcp:files"},"input":{}}}"#,
        );
        check(
            r#"{"type":"step","action_type":"skill_call","action_args":{}}"#,
            r#"{"type":"step","tool":{"kind":"skill","name":{"en":"","ru":""},"target":"","input":{}}}"#,
        );
    }

    #[test]
    fn an_op_names_the_call() {
        check(
            r#"{"type":"step","action_type":"skills","action_args":{"op":"attach","skill":"browser"},"view":{"skill":{"en":"Browser","ru":"Браузер"}}}"#,
            r#"{"type":"step","tool":{"kind":"skill","name":{"en":"Load skill Browser","ru":"Подключение навыка Браузер"},"target":"","input":{}}}"#,
        );
        check(
            r#"{"type":"step","action_type":"skills","action_args":{"op":"attach","skill":"browser"}}"#,
            r#"{"type":"step","tool":{"kind":"skill","name":{"en":"Load skill browser","ru":"Подключение навыка browser"},"target":"","input":{}}}"#,
        );
        check(
            r#"{"type":"step","action_type":"memory","action_args":{"op":"dance"}}"#,
            r#"{"type":"step","tool":{"kind":"memory","name":{"en":"Memory","ru":"Память"},"target":"","input":{}}}"#,
        );
    }

    #[test]
    fn a_result_keeps_kind_and_name_and_others_pass() {
        check(
            r#"{"type":"action_result","action_type":"write_file","ok":true,"path":"a"}"#,
            r#"{"type":"action_result","tool":{"kind":"write","name":{"en":"Write file","ru":"Создание файла"}},"ok":true,"path":"a"}"#,
        );
        check(r#"{"type":"message","markdown":"hi"}"#, r#"{"type":"message","markdown":"hi"}"#);
        check(r#"{"type":"manifest","action_types":["x"],"roles":[]}"#, r#"{"type":"manifest","roles":[]}"#);
    }

    #[test]
    fn a_wait_says_how_long_and_a_flag_picks_the_name() {
        check(
            r#"{"type":"step","action_type":"wait","action_args":{"seconds":7322.9}}"#,
            r#"{"type":"step","tool":{"kind":"wait","name":{"en":"Wait 2 h 2 min","ru":"Ожидание 2 ч 2 мин"},"target":"","input":{"seconds":7322.9}}}"#,
        );
        check(
            r#"{"type":"step","action_type":"wait","action_args":{"seconds":"soon"}}"#,
            r#"{"type":"step","tool":{"kind":"wait","name":{"en":"Wait","ru":"Ожидание"},"target":"","input":{"seconds":"soon"}}}"#,
        );
        check(
            r#"{"type":"step","action_type":"job_stop","action_args":{"job_id":"job_2"},"view":{"target":"npm run dev"}}"#,
            r#"{"type":"step","tool":{"kind":"terminal","name":{"en":"Stop background command","ru":"Остановка фоновой команды"},"target":"npm run dev","input":{"job_id":"job_2"}}}"#,
        );
        check(
            r#"{"type":"step","action_type":"run_shell","action_args":{"command":"npm run dev","background":true}}"#,
            r#"{"type":"step","tool":{"kind":"terminal","name":{"en":"Background command","ru":"Фоновая команда"},"target":"npm run dev","input":{"command":"npm run dev","background":true}}}"#,
        );
    }

    #[test]
    fn an_unknown_action_falls_back_and_translating_twice_changes_nothing() {
        let raw = r#"{"type":"helper_activity","action_type":"teleport","label":"x","phase":"step"}"#;
        check(raw, r#"{"type":"helper_activity","tool":{"kind":"other","name":{"en":"Action","ru":"Действие"},"target":"","input":{}},"phase":"step"}"#);
        let once = present_line(raw).unwrap();
        assert_eq!(present_line(&once).unwrap(), once);
        assert_eq!(present_line("not json\n").unwrap(), "not json");
    }

    #[test]
    fn a_hidden_call_never_reaches_the_person_but_its_words_do() {
        assert!(present_line(r#"{"type":"step","action_type":"end_session","action_args":{"message_id":4}}"#).is_none());
        assert!(present_line(r#"{"type":"step","action_type":"refuse","user_message":" "}"#).is_none());
        check(
            r#"{"type":"step","call_id":"c1","action_type":"final_answer","action_args":{},"user_message":"Готово","action_description":"answers"}"#,
            r#"{"type":"step","call_id":"c1","user_message":"Готово"}"#,
        );
        assert!(present_line(r#"{"type":"action_result","action_type":"end_session","ok":true}"#).is_none());
        assert!(present_line(r#"{"type":"call_begin","call_id":"k","tool":"end_session","path":"","description":""}"#).is_none());
    }

    #[test]
    fn a_call_being_written_is_named_like_its_step() {
        check(
            r#"{"type":"call_begin","call_id":"k","tool":"run_shell","path":"","description":"run tests"}"#,
            r#"{"type":"call_begin","call_id":"k","tool":{"kind":"terminal","name":{"en":"Terminal","ru":"Терминал"},"target":"","purpose":"run tests","input":{}}}"#,
        );
        check(
            r#"{"type":"call_stream","call_id":"k","tool":"append_file","path":"a.md","field":"content","line":0,"text":"hi","done":false}"#,
            r#"{"type":"call_stream","call_id":"k","tool":{"kind":"edit","name":{"en":"Edit","ru":"Изменения"}},"path":"a.md","field":"new_text","line":0,"text":"hi","done":false}"#,
        );
    }
}
