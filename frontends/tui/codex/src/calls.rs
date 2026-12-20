// How a Kvist tool call (a `step` event, docs/UI_API.md §7) is drawn with
// Codex's cells: reading and searching join Codex's "Explored" group, a shell
// command is Codex's "Ran" cell, a file change ends as Codex's diff, and
// everything else is drawn as Codex draws an MCP tool call.

use serde_json::Value;

use crate::parse_command::ParsedCommand;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CallKind {
    /// Codex's exec cell: `command` is shown, `parsed` decides "Explored".
    Exec { command: Vec<String>, parsed: Vec<ParsedCommand> },
    /// A file change: the diff arrives with the result.
    Write,
    /// Anything else, under its label.
    Tool,
}

fn arg(args: &Value, key: &str) -> String {
    args.get(key).and_then(Value::as_str).unwrap_or("").to_string()
}

fn optional(args: &Value, key: &str) -> Option<String> {
    args.get(key).and_then(Value::as_str).filter(|s| !s.is_empty()).map(str::to_string)
}

/// A shell line as Codex keeps it: `bash -lc <line>` shows the line itself.
fn shell(line: String) -> Vec<String> {
    vec!["bash".to_string(), "-lc".to_string(), line]
}

fn read(path: String) -> ParsedCommand {
    let name = path.rsplit('/').next().unwrap_or(&path).to_string();
    ParsedCommand::Read { cmd: format!("read {path}"), name, path: path.into() }
}

/// How a step's `tool` object (docs/TOOL_VIEW.md) is drawn: its `kind` picks the cell, `input` has the data.
pub fn classify(tool: &Value) -> CallKind {
    let input = tool.get("input").unwrap_or(&Value::Null);
    match tool.get("kind").and_then(Value::as_str).unwrap_or("") {
        "read" => {
            let paths: Vec<String> = match input.get("paths").and_then(Value::as_array) {
                Some(all) => all.iter().filter_map(|p| p.as_str().map(str::to_string)).collect(),
                None => optional(input, "path").into_iter().collect(),
            };
            if paths.is_empty() {
                return CallKind::Tool;
            }
            let command = shell(format!("cat {}", paths.join(" ")));
            CallKind::Exec { command, parsed: paths.into_iter().map(read).collect() }
        }
        "list" => {
            let path = optional(input, "path");
            let cmd = format!("ls {}", path.clone().unwrap_or_default());
            CallKind::Exec { command: shell(cmd.clone()), parsed: vec![ParsedCommand::ListFiles { cmd, path }] }
        }
        "search" => {
            let query = arg(input, "query");
            let path = optional(input, "path");
            let cmd = format!("rg {query}");
            let parsed = ParsedCommand::Search { cmd: cmd.clone(), query: Some(query), path };
            CallKind::Exec { command: shell(cmd), parsed: vec![parsed] }
        }
        "terminal" => match optional(input, "command") {
            Some(line) => CallKind::Exec { command: shell(line.clone()), parsed: vec![ParsedCommand::Unknown { cmd: line }] },
            None => CallKind::Tool,
        },
        "write" | "edit" | "delete" => CallKind::Write,
        _ => CallKind::Tool,
    }
}

/// One of the `{"en", "ru"}` words of a `tool` object, in the interface's language.
fn worded(value: Option<&Value>, russian: bool) -> String {
    let Some(value) = value else { return String::new() };
    let (first, second) = if russian { ("ru", "en") } else { ("en", "ru") };
    [first, second]
        .iter()
        .filter_map(|key| value.get(*key).and_then(Value::as_str))
        .find(|text| !text.trim().is_empty())
        .unwrap_or("")
        .to_string()
}

/// A call as a line: `name target`, and `skill · name target` for a skill's tool.
pub fn label(tool: &Value, russian: bool) -> String {
    let name = worded(tool.get("name"), russian);
    let skill = worded(tool.get("skill"), russian);
    let head = if skill.is_empty() { name } else { format!("{skill} · {name}") };
    let target = tool.get("target").and_then(Value::as_str).unwrap_or("");
    [head.as_str(), target].into_iter().filter(|part| !part.is_empty()).collect::<Vec<_>>().join(" ")
}

/// A call's id, or its step number for a core that sends none.
pub fn call_id(event: &Value) -> String {
    match event.get("call_id").and_then(Value::as_str).filter(|id| !id.is_empty()) {
        Some(id) => id.to_string(),
        None => format!("step-{}", event.get("step").and_then(Value::as_i64).unwrap_or(0)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn tool(kind: &str, input: Value) -> Value {
        json!({"kind": kind, "name": {"en": "Name", "ru": "Имя"}, "target": "t", "input": input})
    }

    #[test]
    fn reading_and_searching_join_codexs_explored_group() {
        let CallKind::Exec { parsed, .. } = classify(&tool("read", json!({"path": "src/app.rs"}))) else { panic!() };
        assert_eq!(parsed, [ParsedCommand::Read { cmd: "read src/app.rs".into(), name: "app.rs".into(), path: "src/app.rs".into() }]);
        let CallKind::Exec { parsed, .. } = classify(&tool("search", json!({"query": "fn main", "path": "src"}))) else { panic!() };
        assert_eq!(parsed, [ParsedCommand::Search { cmd: "rg fn main".into(), query: Some("fn main".into()), path: Some("src".into()) }]);
        let CallKind::Exec { parsed, .. } = classify(&tool("read", json!({"paths": ["a", "b"]}))) else { panic!() };
        assert_eq!(parsed.len(), 2);
    }

    #[test]
    fn a_shell_command_is_shown_as_it_was_written() {
        let CallKind::Exec { command, parsed } = classify(&tool("terminal", json!({"command": "cargo test -q"}))) else { panic!() };
        assert_eq!(crate::exec_command::strip_bash_lc_and_escape(&command), "cargo test -q");
        assert_eq!(parsed, [ParsedCommand::Unknown { cmd: "cargo test -q".into() }]);
        assert_eq!(classify(&tool("terminal", json!({"job_id": "j7"}))), CallKind::Tool, "no command: drawn under its name");
    }

    #[test]
    fn writes_and_other_tools_have_their_own_cells() {
        for kind in ["write", "edit", "delete"] {
            assert_eq!(classify(&tool(kind, json!({"path": "a"}))), CallKind::Write);
        }
        assert_eq!(classify(&tool("web", json!({"url": "https://x"}))), CallKind::Tool);
        assert_eq!(classify(&tool("read", json!({}))), CallKind::Tool);
        assert_eq!(classify(&tool("never-heard-of", json!({}))), CallKind::Tool);
    }

    #[test]
    fn a_call_is_named_by_its_tool_in_the_interface_language_and_identified_by_its_id_or_step() {
        assert_eq!(label(&tool("read", json!({})), false), "Name t");
        assert_eq!(label(&tool("read", json!({})), true), "Имя t");
        let skill = json!({"kind": "skill", "name": {"en": "Open page", "ru": "Открытие страницы"}, "skill": {"en": "Browser", "ru": "Браузер"}, "target": "https://x.org"});
        assert_eq!(label(&skill, false), "Browser · Open page https://x.org");
        assert_eq!(label(&skill, true), "Браузер · Открытие страницы https://x.org");
        assert_eq!(call_id(&json!({"call_id": "c1"})), "c1");
        assert_eq!(call_id(&json!({"step": 3})), "step-3");
    }
}
