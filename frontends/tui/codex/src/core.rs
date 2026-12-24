// The Kvist core as a child process speaking `--frontend stdio-multi`
// (docs/UI_API.md §8, §8c): one JSON object per line each way. Events are read
// on a thread and handed to the async app. Taken from Kvist Glass
// (frontends/tui/glass/src/core.rs), with a tokio channel for Codex's loop.

use std::fs::File;
use std::io::{self, BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicU32, Ordering};
use std::thread;

use serde_json::Value;
use tokio::sync::mpsc::{UnboundedReceiver, UnboundedSender, unbounded_channel};

/// One log per core: a window that moves to another session starts the next before it leaves the last.
static NEXT_LOG: AtomicU32 = AtomicU32::new(0);

/// A checkout's interpreter and entry point, for running from the source tree.
const CHECKOUT: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/../../..");

pub enum Message {
    Event(Value),
    /// The journal of the session this run opened (`--session-op history`), oldest first.
    History(Vec<Value>),
    /// The workspace's earlier inputs arrived (`--session-op input-history`).
    InputHistory(Vec<String>),
    /// The core's stdout closed; the text says how it ended.
    Gone(String),
}

/// The program between this window and the core that knows every other session (`kvist-session`), when the
/// launcher put it there: `["kvist-session", "--gateway", …]`. Only it can keep a session in more than one window.
pub fn has_hub(argv: &[String]) -> bool {
    cfg!(unix) && argv.get(1).is_some_and(|argument| argument == "--gateway") && std::env::var_os("KVIST_HUB").is_none_or(|on| on != "0")
}

/// What every start of the core in this interface is told. `--wake`: it shows turns the core starts by itself, so
/// helpers and background jobs may outlive an answer.
fn core_arguments(workspace: &Path) -> [String; 5] {
    ["--workspace".into(), workspace.display().to_string(), "--frontend".into(), "stdio-multi".into(), "--wake".into()]
}

/// The list of every session, live (`kvist-session --agents`): one JSON object a line, both ways.
pub struct AgentsLink {
    child: Child,
    stdin: Option<ChildStdin>,
}

impl AgentsLink {
    /// `None` when nothing here knows the other sessions. The receiver ends when the list does.
    pub fn open(argv: &[String], workspace: &Path) -> io::Result<Option<(AgentsLink, UnboundedReceiver<Value>)>> {
        if !has_hub(argv) {
            return Ok(None);
        }
        let mut child = Command::new(&argv[0])
            .arg("--agents")
            .args(&argv[2..])
            .args(core_arguments(workspace))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()?;
        let stdout = child.stdout.take().ok_or_else(|| io::Error::other("the list has no stdout"))?;
        let (sender, events) = unbounded_channel();
        thread::spawn(move || {
            for line in BufReader::new(stdout).lines().map_while(Result::ok) {
                if let Ok(event) = serde_json::from_str(&line)
                    && sender.send(event).is_err()
                {
                    return;
                }
            }
        });
        let stdin = child.stdin.take();
        Ok(Some((AgentsLink { child, stdin }, events)))
    }

    pub fn send(&mut self, message: &Value) {
        // A list that ended says so by the end of its events.
        if let Some(stdin) = &mut self.stdin
            && writeln!(stdin, "{message}").and_then(|()| stdin.flush()).is_err()
        {
            self.stdin = None;
        }
    }
}

impl Drop for AgentsLink {
    fn drop(&mut self) {
        // The end of its input ends it at once.
        self.stdin = None;
        if let Err(error) = self.child.wait() {
            tracing::debug!("the list of sessions: {error}");
        }
    }
}

pub struct Core {
    child: Child,
    /// What runs the one-shot session operations (`session_command`).
    session_argv: Vec<String>,
    workspace: PathBuf,
    /// `None` once closed, which tells the core to finish.
    stdin: Option<ChildStdin>,
    sender: UnboundedSender<Message>,
    pub log: PathBuf,
}

/// The command that starts the core: `KVIST_CORE_CMD` (a JSON array of
/// strings, as the launcher passes it) or the checkout's
/// `.venv/bin/python kernel/__main__.py`.
pub fn command(env_value: Option<&str>) -> Result<Vec<String>, String> {
    let Some(raw) = env_value else {
        let root = Path::new(CHECKOUT);
        return Ok(vec![
            root.join(".venv/bin/python").display().to_string(),
            root.join("kernel/__main__.py").display().to_string(),
        ]);
    };
    match serde_json::from_str::<Vec<String>>(raw) {
        Ok(argv) if !argv.is_empty() && argv.iter().all(|a| !a.is_empty()) => Ok(argv),
        _ => Err(format!("KVIST_CORE_CMD must be a non-empty JSON array of strings, got {raw}")),
    }
}

/// The command for one-shot session operations: `KVIST_SESSION_CMD` (the native session
/// program, which the launcher names only for a core on this machine) or the core itself.
pub fn session_command(env_value: Option<&str>, core: &[String]) -> Vec<String> {
    match env_value.map(serde_json::from_str::<Vec<String>>) {
        Some(Ok(argv)) if !argv.is_empty() && argv.iter().all(|a| !a.is_empty()) => argv,
        // Nothing usable was named: the core serves these operations as it always has.
        _ => core.to_vec(),
    }
}

/// Each app launch owns a fresh session; earlier conversations remain in the store.
fn prepare_session(argv: &[String], workspace: &Path) -> io::Result<()> {
    let output = session_op(argv, workspace, &["--session-op", "launch"])?;
    check_launch(output.status.success(), &String::from_utf8_lossy(&output.stdout))
}

fn session_op(argv: &[String], workspace: &Path, extra: &[&str]) -> io::Result<std::process::Output> {
    Command::new(&argv[0])
        .args(&argv[1..])
        .args(["--workspace", &workspace.display().to_string()])
        .args(extra)
        .stdin(Stdio::null())
        .output()
}

/// After a restart the session goes on instead of a new one. A session that is gone is not an
/// error: the run starts fresh, as an ordinary launch does. Returns the journal to draw, if any.
fn resume_session(argv: &[String], workspace: &Path, name: &str) -> io::Result<Option<Vec<Value>>> {
    let switched = session_op(argv, workspace, &["--session-op", "switch", "--session-name", name])?;
    if !reply_ok(&String::from_utf8_lossy(&switched.stdout), switched.status.success()) {
        prepare_session(argv, workspace)?;
        return Ok(None);
    }
    let history = session_op(argv, workspace, &["--session-op", "history", "--session-name", name, "--history-limit", HISTORY_LIMIT])?;
    Ok(parse_history(&String::from_utf8_lossy(&history.stdout)).ok())
}

const HISTORY_LIMIT: &str = "500";

fn reply_ok(stdout: &str, success: bool) -> bool {
    let reply = stdout.trim().lines().next_back().and_then(|line| serde_json::from_str::<Value>(line).ok());
    success && reply.is_some_and(|reply| reply["ok"].as_bool() == Some(true))
}

/// The reply of `--session-op history`: the `event` of each entry, oldest first.
fn parse_history(stdout: &str) -> Result<Vec<Value>, String> {
    let line = stdout.trim().lines().next_back().unwrap_or("");
    let reply: Value = serde_json::from_str(line).map_err(|error| format!("unreadable session history ({error})"))?;
    if reply.get("ok").and_then(Value::as_bool) != Some(true) {
        return Err(reply.get("error").and_then(Value::as_str).unwrap_or("no session history").to_string());
    }
    let entries = reply.get("events").and_then(Value::as_array);
    Ok(entries.map(|all| all.iter().filter_map(|entry| entry.get("event").cloned()).collect()).unwrap_or_default())
}

fn check_launch(success: bool, stdout: &str) -> io::Result<()> {
    let reply = stdout.trim().lines().next_back().and_then(|line| serde_json::from_str::<Value>(line).ok());
    if success && reply.as_ref().and_then(|reply| reply["ok"].as_bool()) == Some(true) {
        return Ok(());
    }
    let error = reply.as_ref().and_then(|reply| reply["error"].as_str()).unwrap_or("could not create a session for this launch");
    Err(io::Error::other(error))
}

impl Core {
    pub fn spawn(argv: &[String], workspace: &Path, session: Option<&str>) -> io::Result<(Core, UnboundedReceiver<Message>)> {
        let session_argv = session_command(std::env::var("KVIST_SESSION_CMD").ok().as_deref(), argv);
        let hub = has_hub(argv);
        let history = match session {
            // The hub opens the session and sends its conversation (`history`), or a new one.
            _ if hub => None,
            Some(name) => resume_session(&session_argv, workspace, name)?,
            None => {
                prepare_session(&session_argv, workspace)?;
                None
            }
        };
        let log = std::env::temp_dir().join(format!("kvist-codex-core-{}-{}.log", std::process::id(), NEXT_LOG.fetch_add(1, Ordering::Relaxed)));
        let mut command = Command::new(&argv[0]);
        command.args(&argv[1..]).args(core_arguments(workspace));
        if hub {
            command.arg("--agents").args(session.map(|name| ["--open-session", name]).into_iter().flatten());
        }
        let mut child = command
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(File::create(&log)?)
            .spawn()?;
        let stdin = child.stdin.take().ok_or_else(|| io::Error::other("the core has no stdin"))?;
        let stdout = child.stdout.take().ok_or_else(|| io::Error::other("the core has no stdout"))?;
        let (sender, messages) = unbounded_channel();
        if let Some(events) = history.filter(|events| !events.is_empty()) {
            // Queued before the reader starts, so the old conversation comes before anything new.
            let _ = sender.send(Message::History(events));
        }
        let reader = sender.clone();
        thread::spawn(move || {
            for line in BufReader::new(stdout).lines() {
                let message = match line {
                    Ok(line) if line.trim().is_empty() => continue,
                    Ok(line) => match serde_json::from_str::<Value>(&line) {
                        Ok(event) => Message::Event(event),
                        Err(error) => Message::Gone(format!("unreadable line from the core ({error})")),
                    },
                    Err(error) => Message::Gone(format!("reading the core failed ({error})")),
                };
                let gone = matches!(message, Message::Gone(_));
                if reader.send(message).is_err() || gone {
                    return;
                }
            }
            // The receiver may already be gone when the interface quits first.
            let _ = reader.send(Message::Gone("the core exited".to_string()));
        });
        let core = Core { child, session_argv, workspace: workspace.to_path_buf(), stdin: Some(stdin), sender, log };
        Ok((core, messages))
    }

    /// Runs a one-shot core process (`--session-op …`) on a thread; its
    /// stdout goes to `done`. The running core is busy with its own stream,
    /// and these operations are not part of it.
    fn operation(&self, extra: Vec<String>, input: Option<String>, done: impl FnOnce(Result<String, String>) + Send + 'static) {
        let argv = self.session_argv.clone();
        let workspace = self.workspace.clone();
        thread::spawn(move || {
            let mut command = Command::new(&argv[0]);
            command
                .args(&argv[1..])
                .args(["--workspace", &workspace.display().to_string()])
                .args(&extra)
                .stdin(if input.is_some() { Stdio::piped() } else { Stdio::null() })
                .stdout(Stdio::piped())
                .stderr(Stdio::null());
            let stdout = command.spawn().map_err(|error| error.to_string()).and_then(|mut child| {
                if let (Some(text), Some(mut stdin)) = (input, child.stdin.take()) {
                    stdin.write_all(text.as_bytes()).map_err(|error| error.to_string())?;
                }
                let output = child.wait_with_output().map_err(|error| error.to_string())?;
                Ok(String::from_utf8_lossy(&output.stdout).into_owned())
            });
            done(stdout);
        });
    }

    /// Asks for the workspace's earlier inputs; they arrive as `Message::InputHistory`.
    pub fn request_input_history(&self) {
        let sender = self.sender.clone();
        self.operation(vec!["--session-op".into(), "input-history".into()], None, move |stdout| {
            match stdout.and_then(|text| parse_entries(&text)) {
                // The receiver is gone only when the interface already quit.
                Ok(entries) => drop(sender.send(Message::InputHistory(entries))),
                Err(error) => tracing::debug!("no input history: {error}"),
            }
        });
    }

    /// Records an input in the workspace's history; nothing waits for it.
    pub fn remember_input(&self, text: &str) {
        self.operation(vec!["--session-op".into(), "input-history-add".into()], Some(text.to_string()), |result| {
            if let Err(error) = result {
                tracing::debug!("input not recorded: {error}");
            }
        });
    }

    pub fn send(&mut self, message: &Value) -> io::Result<()> {
        let stdin = self.stdin.as_mut().ok_or_else(|| io::Error::other("the core's input is closed"))?;
        let mut line = serde_json::to_vec(message)?;
        line.push(b'\n');
        stdin.write_all(&line)?;
        stdin.flush()
    }
}

impl Drop for Core {
    /// Closing stdin is the core's signal to finish (it cancels an open dialog
    /// and exits); a core that does not is killed. The log is removed after a
    /// clean exit and kept after any other, for whoever looks into it.
    fn drop(&mut self) {
        drop(self.stdin.take());
        let deadline = std::time::Instant::now() + std::time::Duration::from_millis(1500);
        while std::time::Instant::now() < deadline {
            match self.child.try_wait() {
                Ok(Some(status)) => {
                    if status.success()
                        && let Err(error) = std::fs::remove_file(&self.log)
                    {
                        eprintln!("kvist-codex: could not remove {}: {error}", self.log.display());
                    }
                    return;
                }
                Ok(None) => thread::sleep(std::time::Duration::from_millis(30)),
                Err(error) => {
                    eprintln!("kvist-codex: could not wait for the core: {error}");
                    break;
                }
            }
        }
        if let Err(error) = self.child.kill() {
            eprintln!("kvist-codex: could not stop the core: {error}");
        }
    }
}

/// The reply of `--session-op input-history`: `{"ok":true,"entries":[…]}`.
fn parse_entries(stdout: &str) -> Result<Vec<String>, String> {
    let line = stdout.trim().lines().next_back().unwrap_or("");
    let reply: Value = serde_json::from_str(line).map_err(|error| format!("unreadable input history ({error})"))?;
    if reply.get("ok").and_then(Value::as_bool) != Some(true) {
        return Err(reply.get("error").and_then(Value::as_str).unwrap_or("no input history").to_string());
    }
    let entries = reply.get("entries").and_then(Value::as_array);
    Ok(entries.map(|all| all.iter().filter_map(|entry| entry.as_str().map(str::to_string)).collect()).unwrap_or_default())
}

/// `message` of a `command_result` is "English / Русский" line by line; this picks one half of each line.
pub fn localized(message: &str, russian: bool) -> String {
    message.split('\n').map(|line| localized_line(line, russian)).collect::<Vec<_>>().join("\n")
}

/// A " / " parts the languages only where the left side starts in Latin letters and the right in
/// Cyrillic, so a slash inside a line ("107,864 / 850,000 tokens") is not taken for it.
fn localized_line(line: &str, russian: bool) -> &str {
    let starts_cyrillic = |text: &str| text.chars().find(|c| c.is_alphabetic()).is_some_and(|c| ('\u{400}'..='\u{4FF}').contains(&c));
    for (at, separator) in line.match_indices(" / ") {
        let (english, translation) = (&line[..at], &line[at + separator.len()..]);
        if !starts_cyrillic(english) && starts_cyrillic(translation) {
            return if russian { translation } else { english };
        }
    }
    line
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_core_command_comes_from_the_launcher_or_the_checkout() {
        assert_eq!(command(Some(r#"["kvist-core"]"#)), Ok(vec!["kvist-core".to_string()]));
        assert!(command(Some("[]")).is_err());
        assert!(command(Some("kvist-core")).is_err());
        let default = command(None).unwrap();
        assert!(default[0].ends_with(".venv/bin/python") && default[1].ends_with("kernel/__main__.py"));
    }

    #[test]
    fn session_operations_go_to_the_program_the_launcher_names_or_to_the_core() {
        let core = vec!["python".to_string(), "kernel/__main__.py".to_string()];
        assert_eq!(session_command(Some(r#"["/opt/kvist-session"]"#), &core), ["/opt/kvist-session"]);
        for unusable in [None, Some("[]"), Some(r#"[""]"#), Some("/opt/kvist-session")] {
            assert_eq!(session_command(unusable, &core), core);
        }
    }

    #[test]
    fn only_the_native_gateway_knows_the_other_sessions() {
        let argv = |items: &[&str]| items.iter().map(|item| item.to_string()).collect::<Vec<_>>();
        assert!(!has_hub(&argv(&["python", "kernel/__main__.py"])));
        assert!(!has_hub(&argv(&["kvist-core", "--remote", "host"])));
        if std::env::var_os("KVIST_HUB").is_none() {
            assert_eq!(has_hub(&argv(&["kvist-session", "--gateway", "--core-cmd", "[]"])), cfg!(unix));
        }
    }

    #[test]
    fn launch_requires_a_successful_session_operation() {
        assert!(check_launch(true, "noise\n{\"ok\":true}").is_ok());
        assert!(check_launch(false, r#"{"ok":true}"#).is_err());
        assert!(check_launch(true, "").is_err());
        assert!(check_launch(true, r#"{"ok":false,"error":"storage unavailable"}"#).unwrap_err().to_string().contains("storage unavailable"));
    }

    #[test]
    fn the_session_history_reply_gives_the_events_oldest_first() {
        let reply = r#"{"ok": true, "events": [{"seq": 1, "event": {"type": "user", "text": "a"}}, {"seq": 2, "event": {"type": "turn_end"}}]}"#;
        let events = parse_history(reply).unwrap();
        assert_eq!(events.iter().map(|e| e["type"].as_str().unwrap()).collect::<Vec<_>>(), ["user", "turn_end"]);
        assert!(parse_history(r#"{"ok": false, "error": "Unknown session"}"#).is_err());
    }

    #[test]
    fn a_switch_that_did_not_succeed_is_not_ok() {
        assert!(reply_ok("{\"ok\":true}", true));
        assert!(!reply_ok("{\"ok\":false,\"error\":\"Unknown session: 'x'\"}", false));
        assert!(!reply_ok("", true));
    }

    #[test]
    fn the_input_history_reply_lists_entries_oldest_first() {
        assert_eq!(parse_entries(r#"{"ok": true, "entries": ["a", "b"]}"#).unwrap(), ["a", "b"]);
        assert!(parse_entries(r#"{"ok": false, "error": "x"}"#).is_err());
    }

    #[test]
    fn a_bilingual_message_shows_one_language() {
        assert_eq!(localized("Role set to: coder / Роль: coder", true), "Роль: coder");
        assert_eq!(localized("Role set to: coder / Роль: coder", false), "Role set to: coder");
        assert_eq!(localized("Cancelled.", true), "Cancelled.");
        assert_eq!(localized("Context: 1 / 850,000 tokens", false), "Context: 1 / 850,000 tokens");
    }
}
