//! What the Rattle tests call: the modules of `kvist-session` that answer `/btw`, the same files, behind one C
//! function that takes the name of an operation and JSON, and gives JSON or text back.
#![no_main]
#![allow(dead_code)]

#[path = "../../../src/attachments.rs"]
mod attachments;
#[path = "../../../src/btw/mod.rs"]
mod btw;
#[path = "../../../src/catalog.rs"]
mod catalog;
#[path = "../../../src/config.rs"]
mod config;
#[path = "../../../src/durable.rs"]
mod durable;
#[path = "../../../src/error.rs"]
mod error;
#[path = "../../../src/http.rs"]
mod http;
#[path = "../../../src/journal.rs"]
mod journal;
#[path = "../../../src/json.rs"]
mod json;
#[path = "../../../src/owner.rs"]
mod owner;
#[path = "../../../src/providers.rs"]
mod providers;
#[path = "../../../src/pytext.rs"]
mod pytext;
#[path = "../../../src/redaction.rs"]
mod redaction;
#[path = "../../../src/sessions.rs"]
mod sessions;
#[path = "../../../src/sys.rs"]
mod sys;
#[path = "../../../src/usage.rs"]
mod usage;
#[path = "../../../src/user_config.rs"]
mod user_config;

use btw::context::{self, Exchange, Moment, text_of};
use btw::endpoint;
use btw::wire::{self, Answer, Protocol, Shape};
use json::{Object, Value};

// `rattle imports` writes this object: it has `main` and the names the tests import.
#[link(name = "imports.o", kind = "static", modifiers = "+verbatim")]
unsafe extern "C" {}

fn objects(value: Option<&Value>) -> Vec<Object> {
    value.and_then(Value::as_array).unwrap_or_default().iter().filter_map(Value::as_object).cloned().collect()
}

fn list(items: Vec<Object>) -> String {
    Value::Array(items.into_iter().map(Value::Object).collect()).to_compact()
}

fn moment(input: &Object) -> Moment {
    Moment { running: input.get("running").is_some_and(Value::is_true), thinking: text_of(input, "thinking").to_string() }
}

fn body(input: &Object) -> String {
    let none = Object::new();
    let shape = Shape {
        protocol: Protocol::named(text_of(input, "protocol")).expect("a protocol"),
        model: "m",
        tools: input.get("tools").and_then(Value::as_array).unwrap_or_default(),
        params: input.get("params").and_then(Value::as_object).unwrap_or(&none),
        late_tools: text_of(input, "late_tools"),
        cache_key: "key",
        stream: true,
        cache_marks: input.get("cache_marks").is_some_and(Value::is_true),
    };
    Value::Object(wire::body(&shape, &objects(input.get("messages")))).to_compact()
}

fn answer(input: &Object) -> String {
    let protocol = Protocol::named(text_of(input, "protocol")).expect("a protocol");
    let mut answer = Answer::default();
    match input.get("whole") {
        Some(whole) => answer.take_whole(protocol, &whole.to_compact()),
        None => text_of(input, "stream").lines().for_each(|line| answer.take_line(protocol, line)),
    }
    let count = |number: Option<i64>| number.map_or("?".to_string(), |number| number.to_string());
    let usage = answer.usage;
    format!(
        "{}|{}|{}|{} {} {} {}",
        answer.text,
        if answer.ended { "ended" } else { "open" },
        answer.failure.unwrap_or_default(),
        count(usage.input), count(usage.output), count(usage.cache_read), count(usage.cache_write),
    )
}

fn target(input: &Object) -> String {
    let none = Object::new();
    let part = |key: &str| input.get(key).and_then(Value::as_object).unwrap_or(&none);
    let protocol = Protocol::named(text_of(input, "protocol")).expect("a protocol");
    match endpoint::target(part("config"), part("card"), protocol, 1000.0) {
        Ok(target) => {
            let headers: Vec<String> = target.headers.iter().map(|(name, value)| format!("{name}: {value}")).collect();
            format!("{}\n{}\n{}", target.url, headers.join("\n"), if target.anthropic_direct { "direct" } else { "gateway" })
        }
        Err(refusal) => format!("{refusal:?}"),
    }
}

fn perform(operation: &str, input: &Object) -> String {
    match operation {
        "run_messages" => list(context::run_messages(text_of(input, "raw"), text_of(input, "tools"))),
        "close_open_calls" => {
            let mut messages = objects(input.get("messages"));
            context::close_open_calls(&mut messages, moment(input).running);
            list(messages)
        }
        "as_text_protocol" => list(context::as_text_protocol(&objects(input.get("messages")))),
        "as_transcript" => list(context::as_transcript(&objects(input.get("messages")), text_of(input, "question"))),
        "question" => {
            let earlier: Vec<Exchange> = objects(input.get("earlier"))
                .iter()
                .map(|one| Exchange { question: text_of(one, "question").to_string(), answer: text_of(one, "answer").to_string() })
                .collect();
            context::question_message(text_of(input, "question"), &moment(input), &earlier)
        }
        "digest" => context::digest_of(input.get("value").unwrap_or(&Value::Null)),
        "body" => body(input),
        "answer" => answer(input),
        "shown" => wire::shown(text_of(input, "text"), input.get("whole").is_some_and(Value::is_true)).to_string(),
        "target" => target(input),
        other => panic!("no operation {other}"),
    }
}

/// Writes at most `room` bytes of the answer to `out` and gives its whole length.
///
/// # Safety
/// Both inputs are UTF-8 of the lengths given, and `out` has `room` bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn btw_call(
    operation: *const u8, operation_length: usize, input: *const u8, input_length: usize, out: *mut u8, room: usize,
) -> usize {
    let text = |start, length| unsafe { std::str::from_utf8(std::slice::from_raw_parts(start, length)).expect("UTF-8") };
    let Some(Value::Object(input)) = json::parse(text(input, input_length)) else { panic!("the input is not a JSON object") };
    let answer = perform(text(operation, operation_length), &input);
    unsafe { std::ptr::copy_nonoverlapping(answer.as_ptr(), out, answer.len().min(room)) };
    answer.len()
}
