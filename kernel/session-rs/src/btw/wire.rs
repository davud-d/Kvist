//! A side question in the three protocols providers speak: the request body, and the answer read from its stream.
//!
//! The bodies follow what the Python core sends for the same conversation (`llm_clients.py`, `anthropic_wire.py`,
//! `responses_wire.py`, `chatgpt_client.py`), because the provider's prompt cache only knows an equal beginning.

use crate::btw::context::{ADDED_TOOLS, THINKING_KEY, object, plain_text, text_of};
use crate::json::{self, Object, Value};

/// `prompt_prefix.SELECTED_STYLE_MARKER`: splits the system prompt into two cached blocks.
pub const STYLE_MARKER: &str = "<selected_style>";

/// `anthropic_wire.PLACE_KEY`: Kvist's own note on a kept thought, never sent.
const PLACE_KEY: &str = "kvist_place";

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Protocol {
    Chat,
    Responses,
    /// The Responses API of a ChatGPT subscription.
    ChatGpt,
    Anthropic,
}

impl Protocol {
    pub fn named(name: &str) -> Option<Protocol> {
        Some(match name {
            "chat" => Protocol::Chat,
            "responses" => Protocol::Responses,
            "chatgpt" => Protocol::ChatGpt,
            "anthropic" => Protocol::Anthropic,
            _ => return None,
        })
    }

    pub fn path(self) -> &'static str {
        match self {
            Protocol::Chat => "/chat/completions",
            Protocol::Responses | Protocol::ChatGpt => "/responses",
            Protocol::Anthropic => "/v1/messages",
        }
    }
}

/// What the request is made of beside its messages.
pub struct Shape<'a> {
    pub protocol: Protocol,
    pub model: &'a str,
    pub tools: &'a [Value],
    pub params: &'a Object,
    /// How tools attached midway are sent; empty: they are left out.
    pub late_tools: &'a str,
    pub cache_key: &'a str,
    /// Whether the provider is asked to stream; some are known not to (`/strime`).
    pub stream: bool,
    /// Anthropic's own endpoint, the only one that is sent cache breakpoints.
    pub cache_marks: bool,
}

/// The request body for `messages`, whose last one is the question.
pub fn body(shape: &Shape, messages: &[Object]) -> Object {
    let mut body = object([("model", shape.model.into()), ("stream", shape.stream.into())]);
    match shape.protocol {
        Protocol::Chat => chat_body(shape, messages, &mut body),
        Protocol::Anthropic => anthropic_body(shape, messages, &mut body),
        Protocol::Responses | Protocol::ChatGpt => responses_body(shape, messages, &mut body),
    }
    body
}

fn merge(body: &mut Object, params: &Object) {
    for (key, value) in params.iter() {
        body.set(key, value.clone());
    }
}

fn function_of(tool: &Value) -> Object {
    tool.as_object().and_then(|tool| tool.get("function")).and_then(Value::as_object).cloned().unwrap_or_default()
}

// --- Chat Completions ----------------------------------------------------------

fn chat_body(shape: &Shape, messages: &[Object], body: &mut Object) {
    let mut wire = Vec::new();
    for message in messages {
        match message.get(ADDED_TOOLS) {
            Some(tools) if shape.late_tools == "tools_field" => {
                wire.push(object([("role", "system".into()), ("tools", tools.clone())]).into());
            }
            Some(_) => {}
            None => wire.push(Value::Object(Object::from_pairs(
                message.iter().filter(|(key, _)| key != THINKING_KEY).cloned().collect(),
            ))),
        }
    }
    body.set("messages", wire.into());
    if !shape.tools.is_empty() {
        body.set("tools", shape.tools.to_vec().into());
    }
    if shape.stream {
        body.set("stream_options", object([("include_usage", true.into())]).into());
    }
    merge(body, shape.params);
}

// --- Anthropic Messages ---------------------------------------------------------

fn breakpoint() -> Value {
    object([("type", "ephemeral".into())]).into()
}

fn text_block(text: &str) -> Object {
    object([("type", "text".into()), ("text", text.into())])
}

fn anthropic_tool(tool: &Value) -> Object {
    let function = function_of(tool);
    let schema = function.get("parameters").filter(|schema| schema.is_truthy()).cloned();
    let empty = || object([("type", "object".into()), ("properties", Object::new().into())]).into();
    let mut entry = object([("name", text_of(&function, "name").into()), ("input_schema", schema.unwrap_or_else(empty))]);
    if !text_of(&function, "description").is_empty() {
        entry.set("description", text_of(&function, "description").into());
    }
    entry
}

fn system_blocks(system: &str) -> Value {
    let marked = |text: &str| {
        let mut block = text_block(text);
        block.set("cache_control", breakpoint());
        Value::Object(block)
    };
    match style_boundary(system) {
        Some(at) if !system[..at].trim().is_empty() => vec![marked(&system[..at]), marked(&system[at..])].into(),
        _ => vec![marked(system)].into(),
    }
}

/// Where the last line that is the style marker begins (`prompt_prefix.split_style_tail`).
fn style_boundary(system: &str) -> Option<usize> {
    system
        .match_indices(STYLE_MARKER)
        .filter(|(at, _)| *at == 0 || system.as_bytes()[at - 1] == b'\n')
        .filter(|(at, _)| {
            let rest = &system[at + STYLE_MARKER.len()..];
            rest.is_empty() || rest.starts_with('\n') || rest.starts_with('\r')
        })
        .last()
        .map(|(at, _)| at)
}

/// `anthropic_wire.reads_thinking_of`: between Claude models the API itself drops what the reader cannot read.
fn reads_thinking_of(writer: &str, reader: &str) -> bool {
    let is_claude = |model: &str| {
        let name = model.rsplit('/').next().unwrap_or_default().to_lowercase();
        ["claude", "fable", "mythos"].iter().any(|word| name.contains(word))
    };
    writer == reader || (is_claude(writer) && is_claude(reader))
}

/// The signed thoughts of a turn, each with its place in it (`anthropic_wire.PLACE_KEY`).
fn thoughts_of(message: &Object, model: &str) -> Vec<(i64, Value)> {
    let Some(held) = message.get(THINKING_KEY).and_then(Value::as_object) else { return Vec::new() };
    if !reads_thinking_of(text_of(held, "model"), model) {
        return Vec::new();
    }
    let blocks = held.get("blocks").and_then(Value::as_array).unwrap_or_default().iter().filter_map(Value::as_object);
    blocks
        .map(|block| {
            let bare = Object::from_pairs(block.iter().filter(|(key, _)| key != PLACE_KEY).cloned().collect());
            (block.get(PLACE_KEY).and_then(Value::as_int).unwrap_or(0), bare.into())
        })
        .collect()
}

fn anthropic_blocks(message: &Object, model: &str) -> Vec<Value> {
    let thoughts = thoughts_of(message, model);
    let at = |place: i64| thoughts.iter().filter(move |(held, _)| *held == place).map(|(_, block)| block.clone());
    let mut blocks: Vec<Value> = at(0).collect();
    let text = plain_text(message.get("content"));
    if !text.is_empty() {
        blocks.push(text_block(&text).into());
    }
    let mut next = 1;
    for call in message.get("tool_calls").and_then(Value::as_array).unwrap_or_default() {
        blocks.extend(at(next));
        next += 1;
        let Some(call) = call.as_object() else { continue };
        let function = call.get("function").and_then(Value::as_object).cloned().unwrap_or_default();
        // Text that never parsed is replayed as an empty object, which the provider insists on.
        let input = match json::parse(text_of(&function, "arguments")) {
            Some(Value::Object(input)) => input,
            _ => Object::new(),
        };
        blocks.push(
            object([
                ("type", "tool_use".into()),
                ("id", text_of(call, "id").into()),
                ("name", text_of(&function, "name").into()),
                ("input", input.into()),
            ])
            .into(),
        );
    }
    blocks.extend(thoughts.iter().filter(|(place, _)| *place >= next).map(|(_, block)| block.clone()));
    blocks
}

fn anthropic_messages(shape: &Shape, messages: &[Object]) -> Vec<(String, Vec<Value>)> {
    let mut wire: Vec<(String, Vec<Value>)> = Vec::new();
    let mut added: Vec<Value> = Vec::new();
    for message in messages {
        if let Some(tools) = message.get(ADDED_TOOLS).and_then(Value::as_array) {
            if shape.late_tools == "anthropic" {
                added.extend(tools.iter().map(|tool| {
                    let definition = object([("type", "tool_definition".into()), ("definition", anthropic_tool(tool).into())]);
                    object([("type", "tool_addition".into()), ("tool", definition.into())]).into()
                }));
            }
            continue;
        }
        match text_of(message, "role") {
            "system" => {}
            "assistant" => {
                if !added.is_empty() {
                    wire.push(("system".to_string(), std::mem::take(&mut added)));
                }
                wire.push(("assistant".to_string(), anthropic_blocks(message, shape.model)));
            }
            "tool" => {
                let result = object([
                    ("type", "tool_result".into()),
                    ("tool_use_id", text_of(message, "tool_call_id").into()),
                    ("content", plain_text(message.get("content")).into()),
                ]);
                match wire.last_mut() {
                    Some((role, blocks)) if role == "user" && blocks.iter().all(is_result) => blocks.push(result.into()),
                    _ => wire.push(("user".to_string(), vec![result.into()])),
                }
            }
            _ => wire.push(("user".to_string(), vec![text_block(&plain_text(message.get("content"))).into()])),
        }
    }
    if !added.is_empty() {
        wire.push(("system".to_string(), added));
    }
    wire.retain(|(_, blocks)| !blocks.is_empty());
    wire
}

fn kind_of(block: &Value) -> &str {
    block.as_object().map(|block| text_of(block, "type")).unwrap_or_default()
}

fn is_result(block: &Value) -> bool {
    kind_of(block) == "tool_result"
}

fn anthropic_body(shape: &Shape, messages: &[Object], body: &mut Object) {
    let mut wire = anthropic_messages(shape, messages);
    // The mark goes on the message before the question: the run's next request begins the same way up to there.
    // Tools added last stand behind the question, where Anthropic wants them.
    let asked = wire.iter().rposition(|(role, _)| role == "user").unwrap_or(0);
    if shape.cache_marks
        && let Some(index) = asked.checked_sub(1)
        && let Some(Value::Object(block)) = wire[index].1.last_mut()
        && !text_of(block, "type").contains("thinking")
    {
        block.set("cache_control", breakpoint());
    }
    let unthought = wire.iter().any(|(role, blocks)| {
        role == "assistant" && blocks.iter().any(|block| kind_of(block) == "tool_use") && !kind_of(&blocks[0]).contains("thinking")
    });
    let system = messages.iter().find(|message| text_of(message, "role") == "system" && message.get(ADDED_TOOLS).is_none());
    if let Some(system) = system.map(|message| plain_text(message.get("content"))).filter(|text| !text.is_empty()) {
        body.set("system", if shape.cache_marks { system_blocks(&system) } else { system.into() });
    }
    let wire = wire.into_iter().map(|(role, blocks)| object([("role", role.into()), ("content", blocks.into())]).into());
    body.set("messages", wire.collect::<Vec<Value>>().into());
    if !shape.tools.is_empty() {
        let mut tools: Vec<Object> = shape.tools.iter().map(anthropic_tool).collect();
        if shape.cache_marks && let Some(last) = tools.last_mut() {
            last.set("cache_control", breakpoint());
        }
        body.set("tools", tools.into_iter().map(Value::Object).collect::<Vec<_>>().into());
    }
    for (key, value) in shape.params.iter() {
        // A model with a thinking budget refuses a replayed call without its thought; an adaptive one takes it.
        if !(key == "thinking" && unthought && kind_of(value) == "enabled") {
            body.set(key, value.clone());
        }
    }
}

// --- Responses ------------------------------------------------------------------

fn response_tool(tool: &Value) -> Value {
    let mut entry = object([("type", "function".into()), ("strict", false.into())]);
    merge(&mut entry, &function_of(tool));
    entry.into()
}

fn response_items(shape: &Shape, messages: &[Object]) -> Vec<Value> {
    let plan = shape.protocol == Protocol::ChatGpt;
    let mut items: Vec<Value> = Vec::new();
    for message in messages {
        if let Some(tools) = message.get(ADDED_TOOLS).and_then(Value::as_array) {
            if shape.late_tools == "chatgpt" {
                let tools: Vec<Value> = tools.iter().map(response_tool).collect();
                items.push(object([("type", "additional_tools".into()), ("role", "developer".into()), ("tools", tools.into())]).into());
            }
            continue;
        }
        let role = text_of(message, "role");
        let content = plain_text(message.get("content"));
        if role == "system" {
            items.push(object([("role", if plan { "developer" } else { "system" }.into()), ("content", content.into())]).into());
            continue;
        }
        if role == "tool" {
            let id = text_of(message, "tool_call_id");
            items.push(object([("type", "function_call_output".into()), ("call_id", id.into()), ("output", content.into())]).into());
            continue;
        }
        if let Some(held) = message.get(THINKING_KEY).and_then(Value::as_object)
            && text_of(held, "model") == shape.model
        {
            let blocks = held.get("blocks").and_then(Value::as_array).unwrap_or_default();
            items.extend(blocks.iter().filter(|block| kind_of(block) == "reasoning").cloned());
        }
        if !content.is_empty() {
            items.push(object([("role", role.into()), ("content", content.into())]).into());
        }
        for call in message.get("tool_calls").and_then(Value::as_array).unwrap_or_default() {
            let Some(call) = call.as_object() else { continue };
            let function = call.get("function").and_then(Value::as_object).cloned().unwrap_or_default();
            let name = text_of(&function, "name");
            let mut item = object([("type", "function_call".into()), ("call_id", text_of(call, "id").into())]);
            // A skill's own tool ("__") was offered midway, outside our namespace.
            if plan && !name.contains("__") {
                item.set("namespace", "kvist".into());
            }
            item.set("name", name.into());
            item.set("arguments", text_of(&function, "arguments").into());
            items.push(item.into());
        }
    }
    items
}

fn responses_body(shape: &Shape, messages: &[Object], body: &mut Object) {
    body.set("input", response_items(shape, messages).into());
    body.set("store", false.into());
    let tools: Vec<Value> = shape.tools.iter().map(response_tool).collect();
    if shape.protocol == Protocol::ChatGpt {
        body.set("prompt_cache_key", shape.cache_key.into());
        if !tools.is_empty() {
            let space = object([
                ("type", "namespace".into()),
                ("name", "kvist".into()),
                ("description", "Kvist workspace tools".into()),
                ("tools", tools.into()),
            ]);
            body.set("tools", vec![space.into()].into());
        }
    } else {
        body.set("include", vec!["reasoning.encrypted_content".into()].into());
        if !tools.is_empty() {
            body.set("tools", tools.into());
        }
    }
    merge(body, shape.params);
}

// --- The answer -----------------------------------------------------------------

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct Usage {
    pub input: Option<i64>,
    pub output: Option<i64>,
    pub cache_read: Option<i64>,
    pub cache_write: Option<i64>,
}

/// The answer as far as its stream has come.
#[derive(Debug, Default)]
pub struct Answer {
    pub text: String,
    pub usage: Usage,
    /// The provider said that the answer is whole (or that it met the output limit).
    pub ended: bool,
    pub failure: Option<String>,
}

fn number(object: Option<&Object>, key: &str) -> Option<i64> {
    object?.get(key)?.as_int()
}

fn inner<'a>(object: &'a Object, key: &str) -> Option<&'a Object> {
    object.get(key).and_then(Value::as_object)
}

fn chat_usage(usage: &Object) -> Usage {
    Usage {
        input: number(Some(usage), "prompt_tokens"),
        output: number(Some(usage), "completion_tokens"),
        cache_read: number(inner(usage, "prompt_tokens_details"), "cached_tokens").or(number(Some(usage), "prompt_cache_hit_tokens")),
        cache_write: None,
    }
}

/// Anthropic counts the cached parts beside the input; everyone else, and the core's meter, inside it.
fn anthropic_usage(usage: Option<&Object>) -> Usage {
    let (read, write) = (number(usage, "cache_read_input_tokens"), number(usage, "cache_creation_input_tokens"));
    Usage {
        input: number(usage, "input_tokens").map(|input| input + read.unwrap_or(0) + write.unwrap_or(0)),
        output: number(usage, "output_tokens"),
        cache_read: read,
        cache_write: write,
    }
}

fn response_usage(usage: Option<&Object>) -> Usage {
    Usage {
        input: number(usage, "input_tokens"),
        output: number(usage, "output_tokens"),
        cache_read: number(usage.and_then(|usage| inner(usage, "input_tokens_details")), "cached_tokens"),
        cache_write: None,
    }
}

/// The texts of a list of parts, those of one kind only.
fn joined(parts: Option<&Value>, kind: &str) -> String {
    let parts = parts.and_then(Value::as_array).unwrap_or_default().iter().filter_map(Value::as_object);
    parts.filter(|part| text_of(part, "type") == kind).map(|part| text_of(part, "text")).collect()
}

impl Answer {
    /// Takes an answer that came as one JSON object: it was asked for so, or the gateway knows no streams.
    pub fn take_whole(&mut self, protocol: Protocol, body: &str) {
        let Some(Value::Object(reply)) = json::parse(body.trim()) else { return };
        if reply.get("error").is_some_and(Value::is_truthy) {
            return self.fail(reply.get("error"));
        }
        let usage = inner(&reply, "usage");
        match protocol {
            Protocol::Chat => {
                let choice = reply.get("choices").and_then(Value::as_array).and_then(|choices| choices.first());
                let message = choice.and_then(Value::as_object).and_then(|choice| inner(choice, "message"));
                self.text = plain_text(message.and_then(|message| message.get("content")));
                self.usage = usage.map(chat_usage).unwrap_or_default();
            }
            Protocol::Anthropic => {
                self.text = joined(reply.get("content"), "text");
                self.usage = anthropic_usage(usage);
            }
            Protocol::Responses | Protocol::ChatGpt => {
                let items = reply.get("output").and_then(Value::as_array).unwrap_or_default().iter().filter_map(Value::as_object);
                self.text = items.map(|item| joined(item.get("content"), "output_text")).collect();
                self.usage = response_usage(usage);
            }
        }
        self.ended = true;
    }

    /// Takes one line of the event stream; only `data:` lines say anything.
    pub fn take_line(&mut self, protocol: Protocol, line: &str) {
        let Some(data) = line.trim_end_matches(['\r', '\n']).strip_prefix("data:") else { return };
        let data = data.trim();
        if data == "[DONE]" {
            self.ended = true;
            return;
        }
        let Some(Value::Object(event)) = json::parse(data) else { return };
        match protocol {
            Protocol::Chat => self.take_chat(&event),
            Protocol::Anthropic => self.take_anthropic(&event),
            Protocol::Responses | Protocol::ChatGpt => self.take_response(&event),
        }
    }

    fn fail(&mut self, error: Option<&Value>) {
        let told = match error {
            Some(Value::Object(error)) => {
                [text_of(error, "message"), text_of(error, "code"), text_of(error, "type")].into_iter().find(|text| !text.is_empty()).map(str::to_string)
            }
            Some(Value::String(text)) => Some(text.clone()),
            _ => None,
        };
        self.failure = Some(told.unwrap_or_else(|| "the provider ended the answer with an error".to_string()));
    }

    fn take_chat(&mut self, event: &Object) {
        if event.get("error").is_some_and(Value::is_truthy) {
            return self.fail(event.get("error"));
        }
        if let Some(usage) = inner(event, "usage") {
            self.usage = chat_usage(usage);
        }
        let choice = event.get("choices").and_then(Value::as_array).and_then(|choices| choices.first()).and_then(Value::as_object);
        let Some(choice) = choice else { return };
        if let Some(delta) = inner(choice, "delta") {
            self.text.push_str(text_of(delta, "content"));
        }
        self.ended |= !text_of(choice, "finish_reason").is_empty();
    }

    fn take_anthropic(&mut self, event: &Object) {
        match text_of(event, "type") {
            "error" => self.fail(event.get("error")),
            "message_start" => {
                self.usage = anthropic_usage(inner(event, "message").and_then(|message| inner(message, "usage")));
            }
            "content_block_delta" => self.text.push_str(inner(event, "delta").map(|delta| text_of(delta, "text")).unwrap_or_default()),
            "message_delta" => self.usage.output = number(inner(event, "usage"), "output_tokens").or(self.usage.output),
            "message_stop" => self.ended = true,
            _ => {}
        }
    }

    fn take_response(&mut self, event: &Object) {
        match text_of(event, "type") {
            "response.output_text.delta" => self.text.push_str(text_of(event, "delta")),
            "error" => self.fail(event.get("error").or(event.get("code"))),
            "response.failed" => self.fail(inner(event, "response").and_then(|response| response.get("error"))),
            "response.completed" | "response.incomplete" => {
                self.usage = response_usage(inner(event, "response").and_then(|response| inner(response, "usage")));
                self.ended = true;
            }
            _ => {}
        }
    }
}

/// What of the answer may be shown: a model asked for words alone still writes a call in its own syntax at times.
///
/// While more is to come, a "<" that may begin such a call is held back.
pub fn shown(text: &str, whole: bool) -> &str {
    const MARKUP: [&str; 9] = ["<｜", "</｜", "<|DSML", "<|tool_call", "<|im_start", "<|im_end", "<tool_call", "</tool_call", "<end_session"];
    let cut = MARKUP.iter().filter_map(|mark| text.find(mark)).min().unwrap_or(text.len());
    let text = &text[..cut];
    if whole {
        return text.trim();
    }
    let held = text.rfind('<').filter(|at| MARKUP.iter().any(|mark| mark.starts_with(&text[*at..])));
    text[..held.unwrap_or(text.len())].trim()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn turn() -> Object {
        let raw = r#"{"role":"assistant","content":"Looking.","tool_calls":[
            {"id":"c1","function":{"name":"f","arguments":"{}"}},{"id":"c2","function":{"name":"f","arguments":"{}"}}],
            "anthropic_thinking":{"provider":"anthropic","model":"claude-opus-5-6","blocks":[
            {"type":"thinking","thinking":"","signature":"s0"},{"type":"thinking","thinking":"","signature":"s1","kvist_place":1},
            {"type":"thinking","thinking":"","signature":"s2","kvist_place":2}]}}"#;
        let Some(Value::Object(turn)) = json::parse(raw) else { panic!("not an object") };
        turn
    }

    fn names(blocks: &[Value]) -> Vec<&str> {
        blocks.iter().filter_map(Value::as_object).map(|block| {
            ["signature", "id", "text"].iter().map(|key| text_of(block, key)).find(|text| !text.is_empty()).unwrap_or_default()
        }).collect()
    }

    #[test]
    fn a_thought_goes_back_to_its_place_and_without_kvists_note() {
        let blocks = anthropic_blocks(&turn(), "claude-sonnet-5-6");
        assert_eq!(names(&blocks), ["s0", "Looking.", "s1", "c1", "s2", "c2"]);
        assert!(blocks.iter().filter_map(Value::as_object).all(|block| block.get(PLACE_KEY).is_none()));
    }

    #[test]
    fn a_foreign_model_gets_no_claude_thoughts() {
        assert_eq!(names(&anthropic_blocks(&turn(), "glm-4.6")), ["Looking.", "c1", "c2"]);
    }
}
