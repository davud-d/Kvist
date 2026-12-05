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

/// Steps that are the turn's ending rather than work; their words arrive with `final`.
pub const ENDINGS: [&str; 4] = ["final_answer", "report_to_user", "refuse", "end_session"];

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

pub fn classify(action: &str, args: &Value, label: &str) -> CallKind {
    match action {
        "read_file" => {
            let path = arg(args, "path");
            CallKind::Exec { command: shell(format!("cat {path}")), parsed: vec![read(path)] }
        }
        "read_multiple_files" => {
            let paths: Vec<String> = args
                .get("paths")
                .and_then(Value::as_array)
                .map(|all| all.iter().filter_map(|p| p.as_str().map(str::to_string)).collect())
                .unwrap_or_default();
            if paths.is_empty() {
                return CallKind::Tool;
            }
            let command = shell(format!("cat {}", paths.join(" ")));
            CallKind::Exec { command, parsed: paths.into_iter().map(read).collect() }
        }
        "list_dir" | "list_tree" => {
            let path = optional(args, "path");
            let cmd = format!("ls {}", path.clone().unwrap_or_default());
            CallKind::Exec { command: shell(cmd.clone()), parsed: vec![ParsedCommand::ListFiles { cmd, path }] }
        }
        "find_files" => {
            let pattern = arg(args, "pattern");
            let path = optional(args, "path");
            let cmd = format!("find {pattern}");
            let parsed = ParsedCommand::Search { cmd: cmd.clone(), query: Some(pattern), path };
            CallKind::Exec { command: shell(cmd), parsed: vec![parsed] }
        }
        "search_code" => {
            let query = arg(args, "query");
            let path = optional(args, "path");
            let cmd = format!("rg {query}");
            let parsed = ParsedCommand::Search { cmd: cmd.clone(), query: Some(query), path };
            CallKind::Exec { command: shell(cmd), parsed: vec![parsed] }
        }
        "run_shell" => {
            let line = command_line(args).unwrap_or_else(|| label.to_string());
            CallKind::Exec { command: shell(line.clone()), parsed: vec![ParsedCommand::Unknown { cmd: line }] }
        }
        "git_status" => exec_line("git status"),
        "git_diff" => exec_line("git diff"),
        "write_file" | "append_file" | "replace_in_file" | "delete_file" => CallKind::Write,
        _ => CallKind::Tool,
    }
}

/// `run_shell`'s command: a line, or an argv the core runs without a shell
/// (shown quoted, as a shell would need it).
fn command_line(args: &Value) -> Option<String> {
    match args.get("command")? {
        Value::String(line) if !line.trim().is_empty() => Some(line.clone()),
        Value::Array(argv) => {
            let words: Vec<&str> = argv.iter().filter_map(Value::as_str).collect();
            (!words.is_empty()).then(|| shlex::try_join(words.iter().copied()).unwrap_or_else(|_| words.join(" ")))
        }
        _ => None,
    }
}

fn exec_line(line: &str) -> CallKind {
    CallKind::Exec { command: shell(line.to_string()), parsed: vec![ParsedCommand::Unknown { cmd: line.to_string() }] }
}

/// What a call says it does, or its action's name when it says nothing.
pub fn label(event: &Value, action: &str) -> String {
    ["action_description", "label"]
        .iter()
        .filter_map(|key| event.get(*key).and_then(Value::as_str))
        .find(|text| !text.trim().is_empty())
        .unwrap_or(action)
        .to_string()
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

    #[test]
    fn reading_and_searching_join_codexs_explored_group() {
        let CallKind::Exec { parsed, .. } = classify("read_file", &json!({"path": "src/app.rs"}), "") else { panic!() };
        assert_eq!(parsed, [ParsedCommand::Read { cmd: "read src/app.rs".into(), name: "app.rs".into(), path: "src/app.rs".into() }]);
        let CallKind::Exec { parsed, .. } = classify("search_code", &json!({"query": "fn main", "path": "src"}), "") else { panic!() };
        assert_eq!(parsed, [ParsedCommand::Search { cmd: "rg fn main".into(), query: Some("fn main".into()), path: Some("src".into()) }]);
        let CallKind::Exec { parsed, .. } = classify("read_multiple_files", &json!({"paths": ["a", "b"]}), "") else { panic!() };
        assert_eq!(parsed.len(), 2);
    }

    #[test]
    fn a_shell_command_is_shown_as_it_was_written() {
        let kind = classify("run_shell", &json!({"command": "cargo test -q"}), "runs the tests");
        let CallKind::Exec { command, parsed } = kind else { panic!() };
        assert_eq!(crate::exec_command::strip_bash_lc_and_escape(&command), "cargo test -q");
        assert_eq!(parsed, [ParsedCommand::Unknown { cmd: "cargo test -q".into() }]);
        let argv = classify("run_shell", &json!({"command": ["git", "commit", "-m", "two words"]}), "");
        let CallKind::Exec { command, .. } = argv else { panic!() };
        assert_eq!(crate::exec_command::strip_bash_lc_and_escape(&command), "git commit -m 'two words'");
    }

    #[test]
    fn writes_and_other_tools_have_their_own_cells() {
        assert_eq!(classify("replace_in_file", &json!({"path": "a"}), ""), CallKind::Write);
        assert_eq!(classify("fetch_url", &json!({"url": "https://x"}), "fetches x"), CallKind::Tool);
        assert_eq!(classify("read_multiple_files", &json!({}), ""), CallKind::Tool);
    }

    #[test]
    fn a_call_is_named_by_its_label_and_identified_by_its_id_or_step() {
        assert_eq!(label(&json!({"action_description": "reads a.py"}), "read_file"), "reads a.py");
        assert_eq!(label(&json!({"action_description": " "}), "read_file"), "read_file");
        assert_eq!(call_id(&json!({"call_id": "c1"})), "c1");
        assert_eq!(call_id(&json!({"step": 3})), "step-3");
    }
}
