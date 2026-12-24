// The Kvist core as a child process speaking `--frontend stdio-multi`
// (docs/UI_API.md §8, §8c): one JSON object per line each way. Events are read
// on a thread; the interface polls them between frames.

use std::fs::File;
use std::io::{self, BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::mpsc::{self, Receiver};
use std::thread;

use serde_json::Value;

/// One log per core: a window that moves to another session starts the next core after leaving the last.
static NEXT_LOG: AtomicU32 = AtomicU32::new(0);

/// A checkout's interpreter and entry point, for running from the source tree.
const CHECKOUT: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/../../..");

pub enum Message {
    Event(Value),
    /// The core's stdout closed; the text says how it ended.
    Gone(String),
}

/// A session's journal as `--session-op history` returns it (docs/UI_API.md §8).
pub struct History {
    /// The §7 event objects, oldest first.
    pub events: Vec<Value>,
    /// Older events exist than the page holds.
    pub has_more: bool,
}

/// Newest journal events asked for when a session is redrawn.
const HISTORY_LIMIT: &str = "500";

pub struct Core {
    child: Child,
    /// What runs the one-shot session operations (`session_command`).
    session_argv: Vec<String>,
    workspace: PathBuf,
    /// `None` once closed, which tells the core to finish.
    stdin: Option<ChildStdin>,
    pub messages: Receiver<Message>,
    pub log: PathBuf,
    /// The session `--session` asked for, once it is switched to; `None` for an ordinary fresh launch.
    pub resumed: Option<String>,
}

/// The command that starts the core: `KVIST_CORE_CMD` (a JSON array of
/// strings, as the launcher passes it to the Ink app) or the checkout's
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
/// The program answers `--session-op` exactly as the core does, without starting Python.
pub fn session_command(env_value: Option<&str>, core: &[String]) -> Vec<String> {
    match env_value.map(serde_json::from_str::<Vec<String>>) {
        Some(Ok(argv)) if !argv.is_empty() && argv.iter().all(|a| !a.is_empty()) => argv,
        // Nothing usable was named: the core serves these operations as it always has.
        _ => core.to_vec(),
    }
}

/// `session_command` for this process's environment.
pub fn session_command_for(core: &[String]) -> Vec<String> {
    session_command(std::env::var("KVIST_SESSION_CMD").ok().as_deref(), core)
}

/// Whether this window joins the hub (docs/UI_API.md §8j), which only Space does: the launcher has put the native
/// gateway in front of a core of this computer, and only it can keep a session in more than one window.
pub fn has_hub(argv: &[String]) -> bool {
    cfg!(unix)
        && env!("CARGO_PKG_NAME") == "kvist-space"
        && argv.get(1).is_some_and(|argument| argument == "--gateway")
        && !argv.iter().any(|argument| argument == "--remote" || argument == "--machine")
        && std::env::var_os("KVIST_HUB").is_none_or(|on| on != "0")
}

/// What every start of the core in these interfaces is told. `--wake`: they show turns the core starts by itself,
/// so helpers and background jobs may outlive an answer.
pub fn core_arguments(workspace: &Path) -> [String; 5] {
    ["--workspace".into(), workspace.display().to_string(), "--frontend".into(), "stdio-multi".into(), "--wake".into()]
}

/// Each app launch owns a fresh session; earlier conversations remain in the store. A restart (`--session NAME`)
/// keeps the person's session instead, and falls back to a fresh one when it is gone.
fn prepare_session(argv: &[String], workspace: &Path, resume: Option<&str>) -> io::Result<Option<String>> {
    if let Some(name) = resume
        && session_op(argv, workspace, &["switch", "--session-name", name]).is_ok()
    {
        return Ok(Some(name.to_string()));
    }
    session_op(argv, workspace, &["launch"]).map(|()| None)
}

fn session_op(argv: &[String], workspace: &Path, op: &[&str]) -> io::Result<()> {
    let output = Command::new(&argv[0])
        .args(&argv[1..])
        .args(["--workspace", &workspace.display().to_string(), "--session-op"])
        .args(op)
        .stdin(Stdio::null())
        .output()?;
    check_launch(output.status.success(), &String::from_utf8_lossy(&output.stdout))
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
    pub fn spawn(argv: &[String], workspace: &Path, resume: Option<&str>) -> io::Result<Core> {
        let session_argv = session_command_for(argv);
        let hub = has_hub(argv);
        // The hub makes or opens the session itself and sends its conversation, so two windows that start at once
        // never share one by accident.
        let resumed = if hub { None } else { prepare_session(&session_argv, workspace, resume)? };
        let suffix = match NEXT_LOG.fetch_add(1, Ordering::Relaxed) {
            0 => String::new(),
            count => format!("-{count}"),
        };
        let log = std::env::temp_dir().join(format!("kvist-glass-core-{}{suffix}.log", std::process::id()));
        let mut command = Command::new(&argv[0]);
        if env!("CARGO_PKG_NAME") == "kvist-space" {
            command.env("KVIST_SPACE_CLIENT", "1");
        }
        command.args(&argv[1..]).args(core_arguments(workspace));
        if hub {
            command.arg("--agents").args(resume.map(|name| ["--open-session", name]).into_iter().flatten());
        }
        let mut child = command
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(File::create(&log)?)
            .spawn()?;
        let stdin = child.stdin.take().ok_or_else(|| io::Error::other("the core has no stdin"))?;
        let stdout = child.stdout.take().ok_or_else(|| io::Error::other("the core has no stdout"))?;
        let (sender, messages) = mpsc::channel();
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
                if sender.send(message).is_err() || gone {
                    return;
                }
            }
            // The receiver may already be gone when the interface quits first.
            let _ = sender.send(Message::Gone("the core exited".to_string()));
        });
        Ok(Core { child, session_argv, workspace: workspace.to_path_buf(), stdin: Some(stdin), messages, log, resumed })
    }

    /// Runs a one-shot core process (`--session-op …`) on a thread and sends
    /// what `parse` makes of its stdout. The running core is busy with its
    /// own stream, and these operations are not part of it.
    fn operation<T: Send + 'static>(
        &self,
        extra: Vec<String>,
        input: Option<String>,
        parse: fn(&str) -> Result<T, String>,
    ) -> Receiver<Result<T, String>> {
        let argv = self.session_argv.clone();
        let workspace = self.workspace.clone();
        let (sender, results) = mpsc::channel();
        thread::spawn(move || {
            let mut command = Command::new(&argv[0]);
            command
                .args(&argv[1..])
                .args(["--workspace", &workspace.display().to_string()])
                .args(&extra)
                .stdin(if input.is_some() { Stdio::piped() } else { Stdio::null() })
                .stdout(Stdio::piped())
                .stderr(Stdio::null());
            let parsed = command.spawn().map_err(|error| error.to_string()).and_then(|mut child| {
                if let (Some(text), Some(mut stdin)) = (input, child.stdin.take()) {
                    stdin.write_all(text.as_bytes()).map_err(|error| error.to_string())?;
                }
                let output = child.wait_with_output().map_err(|error| error.to_string())?;
                parse(&String::from_utf8_lossy(&output.stdout))
            });
            // The receiver is gone when the person moved on.
            let _ = sender.send(parsed);
        });
        results
    }

    /// A session's journal (`--session-op history`, the newest events).
    pub fn history(&self, session: &str) -> Receiver<Result<History, String>> {
        let extra = ["--session-op", "history", "--session-name", session, "--history-limit", HISTORY_LIMIT];
        self.operation(extra.map(String::from).to_vec(), None, parse_history)
    }

    /// What a session's journal gained after event `seq`, oldest first, and the new cursor.
    #[allow(dead_code)] // Space follows a working helper's journal; Classic reads whole pages.
    pub fn history_after(&self, session: &str, seq: u64) -> Receiver<Result<(History, u64), String>> {
        let seq = seq.to_string();
        let extra = ["--session-op", "history", "--session-name", session, "--history-limit", HISTORY_LIMIT, "--history-after", &seq];
        self.operation(extra.map(String::from).to_vec(), None, parse_tail)
    }

    /// The workspace's earlier inputs, oldest first (`--session-op input-history`).
    pub fn input_history(&self) -> Receiver<Result<Vec<String>, String>> {
        self.operation(vec!["--session-op".into(), "input-history".into()], None, parse_entries)
    }

    /// Records an input in the workspace's history; nothing waits for it.
    pub fn remember_input(&self, text: &str) {
        drop(self.operation(vec!["--session-op".into(), "input-history-add".into()], Some(text.to_string()), |_| Ok(())));
    }

    pub fn send(&mut self, message: &Value) -> io::Result<()> {
        let stdin = self.stdin.as_mut().ok_or_else(|| io::Error::other("the core's input is closed"))?;
        let mut line = ascii_json(&serde_json::to_string(message)?);
        line.push('\n');
        stdin.write_all(line.as_bytes())?;
        stdin.flush()
    }
}

/// JSON with every character outside ASCII written as `\uXXXX`. A core before the Windows fix decodes
/// its input pipe in the locale's code page (cp1251 and the like), so UTF-8 Russian reached it as
/// "РєСѓ"; ASCII reads the same in every code page. Outside strings JSON has only ASCII.
fn ascii_json(json: &str) -> String {
    let mut out = String::with_capacity(json.len());
    for c in json.chars() {
        if c.is_ascii() {
            out.push(c);
            continue;
        }
        let mut units = [0u16; 2];
        for unit in c.encode_utf16(&mut units) {
            out.push_str(&format!("\\u{unit:04x}"));
        }
    }
    out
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
                        eprintln!("kvist-glass: could not remove {}: {error}", self.log.display());
                    }
                    return;
                }
                Ok(None) => thread::sleep(std::time::Duration::from_millis(30)),
                Err(error) => {
                    eprintln!("kvist-glass: could not wait for the core: {error}");
                    break;
                }
            }
        }
        if let Err(error) = self.child.kill() {
            eprintln!("kvist-glass: could not stop the core: {error}");
        }
    }
}

/// The reply of `--session-op history`: JSON on the last line of stdout.
fn history_reply(stdout: &str) -> Result<Value, String> {
    let line = stdout.trim().lines().next_back().unwrap_or("");
    let reply: Value = serde_json::from_str(line).map_err(|error| format!("unreadable session history ({error})"))?;
    if reply.get("ok").and_then(Value::as_bool) != Some(true) {
        return Err(reply.get("error").and_then(Value::as_str).unwrap_or("no session history").to_string());
    }
    Ok(reply)
}

fn history_of(reply: &Value) -> History {
    let events = reply
        .get("events")
        .and_then(Value::as_array)
        .map(|entries| entries.iter().filter_map(|entry| entry.get("event").cloned()).collect())
        .unwrap_or_default();
    History { events, has_more: reply.get("has_more").and_then(Value::as_bool) == Some(true) }
}

fn parse_history(stdout: &str) -> Result<History, String> {
    history_reply(stdout).map(|reply| history_of(&reply))
}

/// A page read forwards, with the sequence number of its last event (0 for an empty page).
fn parse_tail(stdout: &str) -> Result<(History, u64), String> {
    let reply = history_reply(stdout)?;
    let last = reply.get("events").and_then(Value::as_array).and_then(|all| all.last());
    let seq = last.and_then(|entry| entry.get("seq")).and_then(Value::as_u64).unwrap_or(0);
    Ok((history_of(&reply), seq))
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
    fn what_goes_to_the_core_is_ascii_and_means_the_same() {
        let message = serde_json::json!({"type": "user", "text": "ку 🐿 \"q\""});
        let line = ascii_json(&serde_json::to_string(&message).unwrap());
        assert!(line.is_ascii(), "{line}");
        assert!(line.contains("\\u043a\\u0443 \\ud83d\\udc3f"), "{line}");
        assert_eq!(serde_json::from_str::<Value>(&line).unwrap(), message);
    }

    #[test]
    fn the_core_command_comes_from_the_launcher_or_the_checkout() {
        assert_eq!(command(Some(r#"["kvist-core"]"#)), Ok(vec!["kvist-core".to_string()]));
        assert!(command(Some("[]")).is_err());
        assert!(command(Some("kvist-core")).is_err());
        let default = command(None).unwrap();
        assert!(default[0].ends_with(".venv/bin/python") && default[1].ends_with("kernel/__main__.py"));
    }

    #[test]
    fn only_space_behind_the_native_gateway_joins_the_hub() {
        let argv = |items: &[&str]| items.iter().map(|item| item.to_string()).collect::<Vec<_>>();
        assert!(!has_hub(&argv(&["python", "kernel/__main__.py"])));
        assert!(!has_hub(&argv(&["kvist-session", "--gateway", "--core-cmd", "[]", "--remote", "host"])));
        if std::env::var_os("KVIST_HUB").is_none() {
            let expected = cfg!(unix) && env!("CARGO_PKG_NAME") == "kvist-space";
            assert_eq!(has_hub(&argv(&["kvist-session", "--gateway", "--core-cmd", "[]"])), expected);
        }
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
    fn launch_requires_a_successful_session_operation() {
        assert!(check_launch(true, "noise\n{\"ok\":true}").is_ok());
        assert!(check_launch(false, r#"{"ok":true}"#).is_err());
        assert!(check_launch(true, "").is_err());
        assert!(check_launch(true, r#"{"ok":false,"error":"storage unavailable"}"#).unwrap_err().to_string().contains("storage unavailable"));
    }

    /// A stand-in for the session program: logs each call's arguments, and answers `switch` as `switch_reply` says.
    #[cfg(unix)]
    fn fake_session_program(tag: &str, switch_reply: &str) -> (Vec<String>, PathBuf) {
        let log = std::env::temp_dir().join(format!("kvist-session-ops-{tag}-{}", std::process::id()));
        std::fs::remove_file(&log).ok();
        let script = format!(
            "echo \"$@\" >> '{}'; case \"$*\" in *switch*) echo '{switch_reply}';; *) echo '{{\"ok\":true}}';; esac",
            log.display()
        );
        (vec!["sh".into(), "-c".into(), script, "sh".into()], log)
    }

    #[cfg(unix)]
    #[test]
    fn a_restart_switches_to_its_session_and_does_not_launch_a_new_one() {
        let (argv, log) = fake_session_program("switch", r#"{"ok":true}"#);
        let resumed = prepare_session(&argv, Path::new("/w"), Some("work-1")).unwrap();
        let calls = std::fs::read_to_string(&log).unwrap();
        std::fs::remove_file(&log).ok();
        assert_eq!(resumed.as_deref(), Some("work-1"));
        assert_eq!(calls.trim(), "--workspace /w --session-op switch --session-name work-1");
    }

    #[cfg(unix)]
    #[test]
    fn a_restart_whose_session_is_gone_launches_a_fresh_one() {
        let (argv, log) = fake_session_program("gone", r#"{"ok":false,"error":"no such session"}"#);
        let resumed = prepare_session(&argv, Path::new("/w"), Some("work-1")).unwrap();
        let calls = std::fs::read_to_string(&log).unwrap();
        std::fs::remove_file(&log).ok();
        assert_eq!(resumed, None);
        assert!(calls.lines().last().unwrap().ends_with("--session-op launch"), "{calls}");
    }

    #[cfg(unix)]
    #[test]
    fn an_ordinary_start_only_launches() {
        let (argv, log) = fake_session_program("plain", r#"{"ok":true}"#);
        assert_eq!(prepare_session(&argv, Path::new("/w"), None).unwrap(), None);
        let calls = std::fs::read_to_string(&log).unwrap();
        std::fs::remove_file(&log).ok();
        assert_eq!(calls.trim(), "--workspace /w --session-op launch");
    }

    #[test]
    fn a_history_reply_gives_its_events_oldest_first() {
        let reply = r#"{"ok": true, "has_more": true, "events": [
            {"seq": 1, "turn": 1, "event": {"type": "user", "text": "hi"}},
            {"seq": 2, "turn": 1, "event": {"type": "turn_end"}}]}"#;
        let history = parse_history(&format!("noise\n{}", reply.replace('\n', " "))).unwrap();
        assert!(history.has_more);
        let kinds: Vec<&str> = history.events.iter().filter_map(|e| e["type"].as_str()).collect();
        assert_eq!(kinds, ["user", "turn_end"]);
        let (page, cursor) = parse_tail(&reply.replace('\n', " ")).unwrap();
        assert_eq!((page.events.len(), cursor), (2, 2));
        assert_eq!(parse_tail(r#"{"ok": true, "events": []}"#).unwrap().1, 0);
    }

    #[test]
    fn the_input_history_reply_lists_entries_oldest_first() {
        assert_eq!(parse_entries(r#"{"ok": true, "entries": ["a", "b"]}"#).unwrap(), ["a", "b"]);
        assert!(parse_entries(r#"{"ok": false, "error": "x"}"#).is_err());
    }

    #[test]
    fn a_failed_history_reply_says_why() {
        assert_eq!(parse_history(r#"{"ok": false, "error": "unknown session"}"#).err().as_deref(), Some("unknown session"));
        assert!(parse_history("").is_err());
    }

    #[test]
    fn a_bilingual_message_shows_one_language() {
        assert_eq!(localized("Role set to: coder / Роль: coder", true), "Роль: coder");
        assert_eq!(localized("Role set to: coder / Роль: coder", false), "Role set to: coder");
        assert_eq!(localized("Cancelled.", true), "Cancelled.");
    }

    #[test]
    fn a_slash_inside_a_line_is_not_a_second_language() {
        let report = "Context: 107,864 / 850,000 tokens\n  free / used";
        assert_eq!(localized(report, false), report);
        assert_eq!(localized(report, true), report);
        assert_eq!(localized("Renamed to Тест / Переименована в Тест", true), "Переименована в Тест");
        assert_eq!(localized("a / b / в", true), "в");
        assert_eq!(localized("Done / Готово\nKept / Сохранено", false), "Done\nKept");
    }
}
