//! `--gateway --core-cmd <JSON argv> <core arguments>`: the native front of a `stdio-multi` core.
//!
//! A frontend waits for the core's `hello` and `manifest` before it shows the provider, the model,
//! the session and the `@` menu; the Python core needs about half a second to import before it can
//! send them. Both depend on almost nothing that changes between two launches in one folder, so this
//! program starts the core at once and, while it imports, answers with what the core said last time
//! in this folder: the `hello` with the active session and its checkpoint read now, the `manifest`
//! as it was. When the core's own `hello` and `manifest` arrive they are compared with what was sent:
//! the same ones are dropped, a different one is passed on (the frontend applies it again) and kept
//! for the next launch. Everything else goes through byte for byte, both ways, except that a tool call
//! on its way to the frontend is shown in the person's words (`tool_view.rs`, docs/TOOL_VIEW.md): the
//! core is told so and leaves that to this program, and that `/btw` is answered here (`btw/mod.rs`), beside the
//! core and whatever it is busy with.
//!
//! On Linux the core is forked from the fork server when it has a warm one for this build (`zygote.rs`,
//! `kernel/zygote.py`), which saves the interpreter and the imports; otherwise it is started as a process.
//!
//! Only a plain local start is answered early: no `--resume`, no remote core, and a `.kvist` this
//! computer made (otherwise the core first asks about the folder). Anything else is a plain pipe.
//! Only the local `stdio-multi` interfaces the launcher starts are put behind it (`launcher.gateway_core_command`):
//! each of them applies a corrected `hello` or `manifest` again (docs/UI_API.md, "The native gateway").

use std::fs;
use std::io::{self, BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode, Stdio};
use std::sync::{Arc, Mutex, PoisonError};
use std::thread;

use sha2::{Digest, Sha256};

use crate::btw::{Btw, Outlet};
use crate::config;
use crate::json::{self, Object, Value};
use crate::owner;
use crate::sessions;
use crate::tool_view;
#[cfg(target_os = "linux")]
use crate::zygote;

/// Bump when the cached form or what the key covers changes.
const CACHE_VERSION: &str = "gateway-v3";
/// Environment the core's `hello` and `manifest` can depend on; a changed value is a new key.
const ENV_PREFIXES: [&str; 2] = ["AGENT_", "KVIST_"];
const ENV_NAMES: [&str; 3] = ["LANG", "LC_ALL", "LC_MESSAGES"];
/// Set anew on every launch without changing what the core answers.
const ENV_VOLATILE: [&str; 1] = ["KVIST_SWITCH_FILE"];
/// Files whose change can change the answer: the person's config and the folder's own settings. Not the trust store:
/// the answer does not use it, and the first message in a new folder writes to it.
const CONFIG_FILES: [&str; 2] = ["config.json", "machines.json"];
const WORKSPACE_FILES: [&str; 4] = ["KVIST.md", "KVIST-CHAT.md", ".kvist/permissions.json", ".kvist/owner"];

pub struct Request {
    core: Vec<String>,
    rest: Vec<String>,
}

/// Reads the arguments after `--gateway`; `None` for anything this program does not know.
pub fn parse(arguments: &[String]) -> Option<Request> {
    let [flag, core, rest @ ..] = arguments else { return None };
    if flag != "--core-cmd" {
        return None;
    }
    let core: Vec<String> = json::parse(core)?
        .as_array()?
        .iter()
        .map(|item| item.as_str().map(str::to_string))
        .collect::<Option<_>>()?;
    (!core.is_empty()).then_some(Request { core, rest: rest.to_vec() })
}

fn option<'a>(rest: &'a [String], flag: &str) -> Option<&'a str> {
    // argparse keeps the last occurrence.
    rest.windows(2).rev().find(|pair| pair[0] == flag).map(|pair| pair[1].as_str())
}

/// The folder a plain local `stdio-multi` start works in, or None when it must not be answered early.
fn early_workspace(rest: &[String]) -> Option<PathBuf> {
    let refused = ["--resume", "--remote", "--machine", "--open-session", "--session-op", "--config-op", "--config-info"];
    if rest.iter().any(|argument| refused.contains(&argument.as_str()) || argument.starts_with("--resume=")) {
        return None;
    }
    if option(rest, "--frontend") != Some("stdio-multi") {
        return None;
    }
    let workspace = fs::canonicalize(option(rest, "--workspace")?).ok()?;
    owner::is_owned(&workspace).then_some(workspace)
}

fn stat_line(path: &Path) -> String {
    match fs::metadata(path) {
        Ok(meta) => {
            let modified = meta.modified().ok().and_then(|time| time.duration_since(std::time::UNIX_EPOCH).ok());
            format!("{}:{}:{:?}", path.display(), meta.len(), modified.map(|d| d.as_nanos()))
        }
        Err(_) => format!("{}:absent", path.display()),
    }
}

/// What the core's answer depends on, as one digest.
fn cache_key(request: &Request, workspace: &Path, config_dir: &Path) -> String {
    let mut digest = Sha256::new();
    let mut line = |text: String| {
        digest.update(text.as_bytes());
        digest.update(b"\n");
    };
    line(CACHE_VERSION.to_string());
    line(request.core.join("\0"));
    line(request.rest.join("\0"));
    // A new build answers differently: its program is part of the key.
    line(stat_line(Path::new(&request.core[0])));
    let mut environment: Vec<(String, String)> = std::env::vars()
        .filter(|(name, _)| {
            (ENV_PREFIXES.iter().any(|prefix| name.starts_with(prefix)) || ENV_NAMES.contains(&name.as_str()))
                && !ENV_VOLATILE.contains(&name.as_str())
        })
        .collect();
    environment.sort();
    for (name, value) in environment {
        line(format!("{name}={value}"));
    }
    for name in CONFIG_FILES {
        line(stat_line(&config_dir.join(name)));
    }
    for name in WORKSPACE_FILES {
        line(stat_line(&workspace.join(name)));
    }
    // Installed skills and plain plugins feed the manifest's menus.
    let plugins = config_dir.join("plugins");
    line(stat_line(&plugins));
    if let Ok(entries) = fs::read_dir(plugins.join("skill")) {
        let mut skills: Vec<PathBuf> = entries.flatten().map(|entry| entry.path().join("active.json")).collect();
        skills.sort();
        for path in skills {
            line(stat_line(&path));
        }
    }
    line(stat_line(&workspace.join(".kvist").join("plugins")));
    hex(&digest.finalize())
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}

fn cache_path(config_dir: &Path, workspace: &Path) -> PathBuf {
    let name = hex(&Sha256::digest(workspace.display().to_string().as_bytes()));
    config_dir.join("cache").join("gateway").join(format!("{}.json", &name[..16]))
}

struct Cached {
    hello: Object,
    manifest: Value,
}

fn read_cache(path: &Path, key: &str) -> Option<Cached> {
    let document = json::parse(&fs::read_to_string(path).ok()?)?;
    let document = document.as_object()?;
    if document.get("key")?.as_str()? != key {
        return None;
    }
    let hello = document.get("hello")?.as_object()?.clone();
    let manifest = document.get("manifest")?.clone();
    (hello.get("type").and_then(Value::as_str) == Some("hello")
        && manifest.as_object()?.get("type").and_then(Value::as_str) == Some("manifest"))
    .then_some(Cached { hello, manifest })
}

/// Writes the cache through a private temporary file and a rename; a failure only costs the next early answer.
fn write_cache(path: &Path, key: &str, hello: &Value, manifest: &Value) {
    let Some(folder) = path.parent() else { return };
    if fs::create_dir_all(folder).is_err() {
        return;
    }
    let document = Value::Object(Object::from_pairs(vec![
        ("key".to_string(), Value::from(key)),
        ("hello".to_string(), hello.clone()),
        ("manifest".to_string(), manifest.clone()),
    ]));
    let temporary = folder.join(format!(".{}.{}.tmp", path.file_name().and_then(|n| n.to_str()).unwrap_or("cache"), std::process::id()));
    let written = crate::sys::private_options()
        .write(true)
        .create(true)
        .truncate(true)
        .open(&temporary)
        .and_then(|mut file| file.write_all(document.to_compact().as_bytes()));
    if written.is_err() || fs::rename(&temporary, path).is_err() {
        let _ = fs::remove_file(&temporary);
    }
}

/// The cached `hello` with what changes between launches read now: the active session and its checkpoint.
fn early_hello(mut hello: Object, workspace: &Path) -> Option<Value> {
    let mut warnings = Vec::new();
    let session = sessions::load_active(workspace, &mut warnings).ok()?;
    if !warnings.is_empty() {
        return None;
    }
    let checkpoint = sessions::peek_checkpoint(workspace, &session).ok()?;
    hello.set("session", Value::from(session));
    hello.set("has_checkpoint", Value::from(checkpoint != Value::Null));
    Some(Value::Object(hello))
}

fn event_type(line: &str) -> Option<(String, Value)> {
    let value = json::parse(line)?;
    let kind = value.as_object()?.get("type")?.as_str()?.to_string();
    Some((kind, value))
}

/// What happens to the core's own `hello` and `manifest`.
struct Opening {
    sent_hello: Option<Value>,
    sent_manifest: Option<Value>,
    hello: Option<Value>,
    manifest: Option<Value>,
}

impl Opening {
    /// Whether `line` reaches the frontend; it does not when it repeats what was already sent.
    fn passes(&mut self, line: &str) -> bool {
        if self.hello.is_some() && self.manifest.is_some() {
            return true;
        }
        let Some((kind, value)) = event_type(line) else { return true };
        match kind.as_str() {
            "hello" if self.hello.is_none() => {
                let same = self.sent_hello.as_ref() == Some(&value);
                self.hello = Some(value);
                !same
            }
            "manifest" if self.manifest.is_none() => {
                let same = self.sent_manifest.as_ref() == Some(&value);
                self.manifest = Some(value);
                !same
            }
            _ => true,
        }
    }
}

/// How the core runs: a process of this program, or a copy the fork server made.
enum Waiter {
    Process(std::process::Child),
    #[cfg(target_os = "linux")]
    Forked(zygote::Ended),
}

impl Waiter {
    fn wait(self) -> ExitCode {
        match self {
            Waiter::Process(mut child) => match child.wait() {
                Ok(status) => ExitCode::from(status.code().map_or(1, |code| code.clamp(0, 255) as u8)),
                Err(_) => ExitCode::from(1),
            },
            #[cfg(target_os = "linux")]
            Waiter::Forked(ended) => ExitCode::from(ended.wait().clamp(0, 255) as u8),
        }
    }
}

type CoreIo = (Box<dyn Write + Send>, Box<dyn Read>, Waiter);

/// The core's pipes and what waits for it: from the fork server when it has a warm one, else a new process.
fn start_core(request: &Request) -> Result<CoreIo, ExitCode> {
    #[cfg(target_os = "linux")]
    if let Some(remote) = zygote::start(&request.core, &request.rest) {
        return Ok((Box::new(remote.stdin), Box::new(remote.stdout), Waiter::Forked(remote.ended)));
    }
    let mut child = match Command::new(&request.core[0])
        .args(&request.core[1..])
        .args(&request.rest)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::inherit())
        // This program shows tool calls in the person's words (tool_view.rs); the core leaves that to it.
        .env("KVIST_TOOL_VIEW", "native")
        .spawn()
    {
        Ok(child) => child,
        Err(error) => {
            eprintln!("kvist gateway: cannot start the core: {error}");
            return Err(ExitCode::from(1));
        }
    };
    let (Some(core_in), Some(core_out)) = (child.stdin.take(), child.stdout.take()) else {
        return Err(ExitCode::from(1));
    };
    Ok((Box::new(core_in), Box::new(core_out), Waiter::Process(child)))
}

/// The two ends that more than one thread writes to, a whole line at a time.
#[derive(Clone)]
struct Ends {
    core: Arc<Mutex<Option<Box<dyn Write + Send>>>>,
}

impl Ends {
    fn to_core(&self, line: &[u8]) -> bool {
        let mut core = self.core.lock().unwrap_or_else(PoisonError::into_inner);
        core.as_mut().is_some_and(|core| core.write_all(line).and_then(|()| core.flush()).is_ok())
    }

    fn close_core(&self) {
        *self.core.lock().unwrap_or_else(PoisonError::into_inner) = None;
    }

    fn to_frontend(&self, line: &str) -> io::Result<()> {
        let mut out = io::stdout().lock();
        writeln!(out, "{line}").and_then(|()| out.flush())
    }
}

impl Outlet for Ends {
    fn show(&self, event: &Object) {
        let _ = self.to_frontend(&Value::Object(event.clone()).to_compact());
    }

    fn tell_core(&self, message: &Object) {
        self.to_core(format!("{}\n", Value::Object(message.clone()).to_compact()).as_bytes());
    }
}

/// Who answers `/btw`; `None` leaves it to the core: no folder of its own, or a host that turned the command off.
fn side_answers(rest: &[String], ends: &Ends) -> Option<Arc<Btw>> {
    let off = option(rest, "--commands-off").unwrap_or_default();
    if option(rest, "--frontend") != Some("stdio-multi") || off.split(',').any(|name| name.trim() == "btw") {
        return None;
    }
    let workspace = fs::canonicalize(option(rest, "--workspace")?).ok()?;
    Some(Btw::new(workspace, Box::new(ends.clone())))
}

/// The frontend's lines go to the core as they come; before the core reads, the pipe holds them.
fn pass_input(ends: &Ends, btw: Option<Arc<Btw>>) {
    let mut input = BufReader::new(io::stdin());
    let mut line = Vec::new();
    loop {
        line.clear();
        match input.read_until(b'\n', &mut line) {
            Ok(0) | Err(_) => break,
            Ok(_) => {}
        }
        if btw.as_ref().is_some_and(|btw| std::str::from_utf8(&line).is_ok_and(|text| btw.take(text))) {
            continue;
        }
        if !ends.to_core(&line) {
            break;
        }
    }
    ends.close_core();
}

pub fn run(request: &Request) -> ExitCode {
    let (core_in, core_out, waiter) = match start_core(request) {
        Ok(started) => started,
        Err(code) => return code,
    };
    let ends = Ends { core: Arc::new(Mutex::new(Some(core_in))) };
    let btw = side_answers(&request.rest, &ends);
    {
        let (ends, btw) = (ends.clone(), btw.clone());
        thread::spawn(move || pass_input(&ends, btw));
    }

    let early = early_workspace(&request.rest).and_then(|workspace| {
        let (config_file, _) = config::config_path_and_boundary().ok()?;
        let config_dir = config_file.parent()?.to_path_buf();
        let key = cache_key(request, &workspace, &config_dir);
        Some((workspace, config_dir, key))
    });
    let mut opening = Opening { sent_hello: None, sent_manifest: None, hello: None, manifest: None };
    if let Some((workspace, config_dir, key)) = &early
        && let Some(cached) = read_cache(&cache_path(config_dir, workspace), key)
        && let Some(hello) = early_hello(cached.hello, workspace)
    {
        let hello_line = hello.to_compact();
        if let Some(btw) = &btw {
            btw.watch(&hello_line);
        }
        let sent = ends.to_frontend(&format!("{hello_line}\n{}", cached.manifest.to_compact()));
        if sent.is_ok() {
            opening.sent_hello = Some(hello);
            opening.sent_manifest = Some(cached.manifest);
        }
    }

    let mut cached_now = false;
    let mut reader = BufReader::new(core_out);
    let mut line = String::new();
    loop {
        line.clear();
        match reader.read_line(&mut line) {
            Ok(0) | Err(_) => break,
            Ok(_) => {}
        }
        let Some(shown) = tool_view::present_line(&line) else { continue };
        if let Some(btw) = &btw {
            btw.watch(&shown);
        }
        if opening.passes(&shown) && ends.to_frontend(&shown).is_err() {
            break;
        }
        if !cached_now
            && let (Some((workspace, config_dir, key)), Some(hello), Some(manifest)) = (&early, &opening.hello, &opening.manifest)
        {
            cached_now = true;
            // A hello waiting on a decision about the folder is not one to repeat.
            let pending = hello.as_object().and_then(|h| h.get("state_pending")).is_some_and(Value::is_true);
            if !pending && (opening.sent_hello.as_ref() != Some(hello) || opening.sent_manifest.as_ref() != Some(manifest)) {
                write_cache(&cache_path(config_dir, workspace), key, hello, manifest);
            }
        }
    }
    // The rest of the core's output, if the frontend went away first, is not waited for.
    let mut rest = Vec::new();
    let _ = reader.read_to_end(&mut rest);
    waiter.wait()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn opening(hello: Option<&str>, manifest: Option<&str>) -> Opening {
        Opening {
            sent_hello: hello.and_then(json::parse),
            sent_manifest: manifest.and_then(json::parse),
            hello: None,
            manifest: None,
        }
    }

    #[test]
    fn the_same_opening_is_dropped_and_everything_after_passes() {
        let mut state = opening(Some(r#"{"type":"hello","session":"a"}"#), Some(r#"{"type":"manifest","x":1}"#));
        assert!(!state.passes(r#"{"type": "hello", "session": "a"}"#));
        assert!(!state.passes(r#"{"type": "manifest", "x": 1}"#));
        assert!(state.passes(r#"{"type": "manifest", "x": 1}"#));
        assert!(state.passes(r#"{"type": "turn_end"}"#));
    }

    #[test]
    fn a_different_opening_is_passed_on() {
        let mut state = opening(Some(r#"{"type":"hello","session":"a"}"#), Some(r#"{"type":"manifest","x":1}"#));
        assert!(state.passes(r#"{"type": "hello", "session": "b"}"#));
        assert!(!state.passes(r#"{"type": "manifest", "x": 1}"#));
    }

    #[test]
    fn without_an_early_answer_everything_passes() {
        let mut state = opening(None, None);
        assert!(state.passes(r#"{"type": "hello"}"#));
        assert!(state.passes(r#"{"type": "manifest"}"#));
        assert!(state.passes("not json"));
    }

    #[test]
    fn arguments_need_a_core_command() {
        let args = |items: &[&str]| items.iter().map(|s| s.to_string()).collect::<Vec<_>>();
        let parsed = parse(&args(&["--core-cmd", r#"["/bin/core","-x"]"#, "--workspace", "w"])).unwrap();
        assert_eq!(parsed.core, ["/bin/core", "-x"]);
        assert_eq!(parsed.rest, ["--workspace", "w"]);
        assert!(parse(&args(&["--core-cmd", "[]"])).is_none());
        assert!(parse(&args(&["--core", "[\"x\"]"])).is_none());
    }

    #[test]
    fn only_a_plain_local_multi_start_is_answered_early() {
        let args = |items: &[&str]| items.iter().map(|s| s.to_string()).collect::<Vec<_>>();
        let missing = "/nonexistent-kvist-gateway-test";
        assert!(early_workspace(&args(&["--workspace", missing, "--frontend", "stdio-multi", "--resume"])).is_none());
        assert!(early_workspace(&args(&["--workspace", missing, "--frontend", "stdio"])).is_none());
        assert!(early_workspace(&args(&["--workspace", missing, "--frontend", "stdio-multi"])).is_none());
    }
}
