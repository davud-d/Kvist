//! What a side question is asked about: the stored conversation, brought to a state a request can carry, with the
//! question at its end. Pure functions over JSON, without files or the network.

use sha2::{Digest, Sha256};

use crate::json::{self, Object, Value};

/// The text around the question; the same file the prompts of the Python core live in.
const PROMPT: &str = include_str!("../../../prompts/system/btw_prompt.txt");
/// Keys of a stored message that never go out (`native_tools._PRIVATE_KEYS`, `ADDED_TOOLS`).
pub const THINKING_KEY: &str = "anthropic_thinking";
pub const ADDED_TOOLS: &str = "added_tools";
const PRIVATE_KEYS: [&str; 2] = ["kvist_runtime", "kvist_heard"];
const TRIMMED: &str = r#"{"trimmed":true}"#;
const TEXT_RESULTS_HEADER: &str =
    "(Runtime: the results of your last response's calls, in call order. This is not the person speaking.)";

/// What the agent is doing at the moment of the question, as far as its events told.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Moment {
    pub running: bool,
    /// The thought of the response that is being written, which no file holds yet.
    pub thinking: String,
}

/// An earlier `/btw` of the same session, so that a follow-up question makes sense.
#[derive(Clone, Debug, PartialEq)]
pub struct Exchange {
    pub question: String,
    pub answer: String,
}

pub fn text_of<'a>(object: &'a Object, key: &str) -> &'a str {
    object.get(key).and_then(Value::as_str).unwrap_or_default()
}

fn without(object: &Object, dropped: &[&str]) -> Object {
    Object::from_pairs(object.iter().filter(|(key, _)| !dropped.contains(&key.as_str())).cloned().collect())
}

/// The messages of the run the file ends with, up to its first damaged line (the core may be appending one now).
///
/// Thinking blocks are signed over what came before them, so they stay only while every one of them is still the
/// provider's own text and nothing was cut from the middle.
pub fn run_messages(raw: &str, tools: &str) -> Vec<Object> {
    let mut run = String::new();
    let mut messages: Vec<Object> = Vec::new();
    let mut intact = true;
    for line in raw.lines() {
        if line == TRIMMED {
            intact = false;
            continue;
        }
        let Some(Value::Object(record)) = json::parse(line) else { break };
        let Some(Value::Object(message)) = record.get("message") else { break };
        if text_of(&record, "run_id") != run {
            run = text_of(&record, "run_id").to_string();
            messages.clear();
        }
        intact &= blocks_hold(&record, message, tools);
        messages.push(without(message, &PRIVATE_KEYS));
    }
    if !intact {
        messages = messages.iter().map(|message| without(message, &[THINKING_KEY])).collect();
    }
    messages
}

fn blocks_hold(record: &Object, message: &Object, tools: &str) -> bool {
    let Some(held) = message.get(THINKING_KEY).and_then(Value::as_object) else { return true };
    let blocks = held.get("blocks").and_then(Value::as_array).unwrap_or_default();
    let digests = held.get("digests").and_then(Value::as_array).unwrap_or_default();
    text_of(record, "tools") == tools
        && blocks.len() == digests.len()
        && blocks.iter().zip(digests).all(|(block, digest)| Some(digest_of(block).as_str()) == digest.as_str())
}

/// `session_events.digest_of`: SHA-256 of the JSON with sorted keys and no spaces.
pub fn digest_of(value: &Value) -> String {
    let mut text = String::new();
    canonical(value, &mut text);
    Sha256::digest(text.as_bytes()).iter().map(|byte| format!("{byte:02x}")).collect()
}

fn canonical(value: &Value, text: &mut String) {
    match value {
        Value::Array(items) => {
            text.push('[');
            for (index, item) in items.iter().enumerate() {
                if index > 0 {
                    text.push(',');
                }
                canonical(item, text);
            }
            text.push(']');
        }
        Value::Object(object) => {
            let mut entries: Vec<&(String, Value)> = object.iter().collect();
            entries.sort_by(|left, right| left.0.cmp(&right.0));
            text.push('{');
            for (index, (key, item)) in entries.into_iter().enumerate() {
                if index > 0 {
                    text.push(',');
                }
                text.push_str(&Value::from(key.as_str()).to_compact());
                text.push(':');
                canonical(item, text);
            }
            text.push('}');
        }
        plain => text.push_str(&plain.to_compact()),
    }
}

/// Answers the calls of the last response that have no result yet: a provider refuses a history with an open call.
pub fn close_open_calls(messages: &mut Vec<Object>, running: bool) {
    let Some(last) = messages.iter().rposition(|message| text_of(message, "role") == "assistant") else { return };
    let calls = messages[last].get("tool_calls").and_then(Value::as_array).unwrap_or_default();
    let ids: Vec<String> = calls.iter().filter_map(Value::as_object).map(|call| text_of(call, "id").to_string()).collect();
    let note = if running {
        "No result yet: this call is running now or waits for its turn."
    } else {
        "No result was recorded: the work stopped while this response's calls ran."
    };
    for id in ids {
        if messages[last + 1..].iter().any(|message| text_of(message, "tool_call_id") == id) {
            continue;
        }
        messages.push(object([("role", "tool".into()), ("tool_call_id", id.into()), ("content", note.into())]));
    }
}

/// A run without tool calls keeps its results as `tool` messages too; its requests carry them in the person's place.
pub fn as_text_protocol(messages: &[Object]) -> Vec<Object> {
    let mut wire: Vec<Object> = Vec::new();
    let mut results: Vec<String> = Vec::new();
    for message in messages {
        if text_of(message, "role") == "tool" {
            let content = text_of(message, "content");
            let named = content.starts_with("<UNTRUSTED");
            results.push(if named { content.to_string() } else { format!("{}: {content}", text_of(message, "name")) });
            continue;
        }
        flush_results(&mut results, &mut wire);
        wire.push(said(text_of(message, "role"), text_of(message, "content")));
    }
    flush_results(&mut results, &mut wire);
    wire
}

fn flush_results(results: &mut Vec<String>, wire: &mut Vec<Object>) {
    if !results.is_empty() {
        wire.push(said("user", &format!("{TEXT_RESULTS_HEADER}\n\n{}", results.join("\n\n"))));
        results.clear();
    }
}

pub fn said(role: &str, content: &str) -> Object {
    object([("role", role.into()), ("content", content.into())])
}

pub fn object<const N: usize>(pairs: [(&str, Value); N]) -> Object {
    Object::from_pairs(pairs.into_iter().map(|(key, value)| (key.to_string(), value)).collect())
}

/// The last message of the request: who asks, what is going on, and the question.
pub fn question_message(question: &str, moment: &Moment, earlier: &[Exchange]) -> String {
    let now = if moment.running {
        "Right now you are in the middle of the task, and the work goes on while you answer. Calls without a result are still running."
    } else {
        "Right now you are not working: your last turn has ended."
    };
    let mut live = String::new();
    if moment.running && !moment.thinking.trim().is_empty() {
        live = format!("\nWhat you are thinking in the response you are writing now, a plan and not yet a result:\n{}\n", quoted(&moment.thinking));
    }
    let mut asked = String::new();
    if !earlier.is_empty() {
        asked.push_str("\nWhat they asked on the side before, and what you answered:\n");
        for exchange in earlier {
            asked.push_str(&format!("{}\n\n{}\n\n", quoted(&exchange.question), exchange.answer.trim()));
        }
    }
    // The question goes in last: braces in it or in the thought are the person's text, not places to fill.
    let (before, after) = PROMPT.split_once("{question}").unwrap_or((PROMPT, ""));
    let (before, tail) = before.split_once("{live}{earlier}").unwrap_or((before, ""));
    format!("{}{live}{asked}{tail}{}{after}", before.replace("{moment}", now), question.trim()).trim_end().to_string()
}

fn quoted(text: &str) -> String {
    text.trim().lines().map(|line| format!("> {line}")).collect::<Vec<_>>().join("\n")
}

/// The whole conversation as one message, for a provider that refused it in its own shape.
///
/// Calls and results become text, so nothing in it can be malformed for anybody; the price is the prompt cache.
pub fn as_transcript(messages: &[Object], question: &str) -> Vec<Object> {
    let mut system = String::new();
    let mut parts: Vec<String> = Vec::new();
    for message in messages {
        let content = plain_text(message.get("content"));
        match text_of(message, "role") {
            _ if message.get(ADDED_TOOLS).is_some() => {}
            "system" => system = content,
            "assistant" => {
                parts.push(format!("== you ==\n{content}{}", calls_as_text(message)));
            }
            "tool" => parts.push(format!("== result ==\n{content}")),
            _ => parts.push(format!("== to you ==\n{content}")),
        }
    }
    let told = format!("Your conversation so far, as a record:\n\n{}\n\n== end of the record ==\n\n{question}", parts.join("\n\n"));
    let mut wire = Vec::new();
    if !system.is_empty() {
        wire.push(said("system", &system));
    }
    wire.push(said("user", &told));
    wire
}

fn calls_as_text(message: &Object) -> String {
    let calls = message.get("tool_calls").and_then(Value::as_array).unwrap_or_default();
    calls
        .iter()
        .filter_map(|call| call.as_object()?.get("function")?.as_object())
        .map(|function| format!("\ncalled {} {}", text_of(function, "name"), text_of(function, "arguments")))
        .collect()
}

pub fn plain_text(content: Option<&Value>) -> String {
    match content {
        Some(Value::String(text)) => text.clone(),
        Some(Value::Array(parts)) => {
            let texts = parts.iter().filter_map(Value::as_object).filter(|part| text_of(part, "type") == "text");
            texts.map(|part| text_of(part, "text")).collect::<Vec<_>>().join("\n")
        }
        _ => String::new(),
    }
}
