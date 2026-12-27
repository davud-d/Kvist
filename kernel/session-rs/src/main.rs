//! `kvist-session`: Kvist's headless session and config operations as a native program.
//!
//! It answers `--session-op` exactly as `python -m kernel --session-op` does
//! (docs/UI_API.md, "Headless session operations"): the same arguments, one
//! JSON object on stdout, exit code 0 or 1, and the same files under
//! `<workspace>/.kvist/`. The Python core hands these requests over when this
//! program is installed and serves them itself when it is not, so the two must
//! never drift apart; `kernel/tests/test_session_native.py` holds them together.
//!
//! It answers `--config-op` and `--config-info` the same way (`config_ops.rs`), on
//! `~/.kvist/config.json` and the tables of `kernel/llm/catalog.json`; there
//! `kernel/tests/test_config_native.py` holds the two implementations together.
//! A request only the Python core can serve (a ChatGPT sign-in, an operation not
//! listed in `config_ops.rs`) exits with code 3 and prints nothing, and the core
//! serves it.
//!
//! `--find-files <dir> --display-root <dir> --limit <n> --pattern <p> ...` is `find_files`' walk
//! (`find_files.rs`): it skips what `.gitignore` files name, as `search_code`'s ripgrep does. Any
//! failure exits with code 3 and the core walks in Python.
//!
//! It runs on Linux, macOS, the BSDs and Windows. What differs between them (locking
//! details, owners, link counts, permissions, listing a folder) is in `sys.rs`, with the
//! same rules the Python implementation follows on each system.
//!
//! `--gateway --core-cmd <JSON argv> <core arguments>` runs in front of a `stdio-multi` core
//! (`gateway.rs`): it answers a start at once with the `hello` and `manifest` the core sent last
//! time in that folder and passes everything else through.
//!
//! `--hub <socket>` owns the cores of the terminal windows (`hub/mod.rs`, Unix); `--agents` prints its list of sessions, live.
//!
//! `--btw` answers one `/btw` question about a session (`btw/mod.rs`), for a core without the gateway in front of it.
//!
//! `--tool-view` reads the core's events, one per line on stdin, and prints each as a frontend gets it
//! (`tool_view.rs`); `test_tool_view_native.py` compares it with `kernel/protocol/tool_view.py`.
//!
//! `--translate <op>` turns skills and MCP servers of Claude Code, Codex and OpenCode into Kvist's, and
//! `--mcp-bridge` lets the core talk to a remote MCP server (`translate/mod.rs`).

mod attachments;
mod btw;
mod catalog;
mod config;
mod config_info;
mod config_ops;
mod durable;
mod error;
mod find_files;
mod gateway;
mod http;
#[cfg(unix)]
mod hub;
mod input_history;
mod journal;
mod json;
#[cfg(unix)]
mod launch;
mod model_names;
mod owner;
mod providers;
mod pytext;
mod redaction;
#[cfg(unix)]
mod secret_walk;
mod sessions;
mod start;
mod store;
mod sys;
mod tool_view;
mod translate;
mod usage;
#[cfg(target_os = "linux")]
mod zygote;
mod user_config;

use std::io::Read;
use std::process::ExitCode;

use config_ops::Served;
use error::{OpError, Result};
use json::{Object, Value};
use store::Request;

/// The exit code of a config request the Python core serves itself.
const SERVED_BY_PYTHON: u8 = 3;

fn integer(flag: &str, value: &str) -> Result<i64> {
    value.parse().map_err(|_| OpError::Invalid(format!("argument {flag}: invalid int value: {}", pytext::repr(value))))
}

fn parse_arguments(arguments: impl Iterator<Item = String>) -> Result<Request> {
    let mut request = Request::default();
    let mut arguments = arguments.peekable();
    while let Some(argument) = arguments.next() {
        let (flag, inline) = match argument.split_once('=') {
            Some((flag, value)) if flag.starts_with("--") => (flag.to_string(), Some(value.to_string())),
            _ => (argument, None),
        };
        let known = ["--workspace", "--session-op", "--session-name", "--history-limit", "--history-before", "--history-after"];
        if !known.contains(&flag.as_str()) {
            return Err(OpError::Invalid(format!("unrecognized arguments: {flag}")));
        }
        let Some(value) = inline.or_else(|| arguments.next()) else {
            return Err(OpError::Invalid(format!("argument {flag}: expected one argument")));
        };
        match flag.as_str() {
            "--workspace" => request.workspace = Some(value),
            "--session-op" => request.op = Some(value),
            "--session-name" => request.name = Some(value),
            "--history-limit" => request.limit = Some(integer(&flag, &value)?),
            "--history-before" => request.before = Some(integer(&flag, &value)?),
            _ => request.after = Some(integer(&flag, &value)?),
        }
    }
    Ok(request)
}

fn standard_input() -> String {
    let mut raw = Vec::new();
    // An unreadable stdin is an empty input, which `input-history-add` skips.
    let _ = std::io::stdin().lock().read_to_end(&mut raw);
    String::from_utf8_lossy(&raw).into_owned()
}

/// `--config-info`, or `--config-op <op>` with its payload in `--config-payload` or on stdin.
fn run_config_request(arguments: Vec<String>) -> Result<Served> {
    let mut op = None;
    let mut payload = None;
    let mut info = false;
    let mut arguments = arguments.into_iter();
    while let Some(argument) = arguments.next() {
        if argument == "--config-info" {
            info = true;
            continue;
        }
        let (flag, inline) = match argument.split_once('=') {
            Some((flag, value)) if flag.starts_with("--") => (flag.to_string(), Some(value.to_string())),
            _ => (argument, None),
        };
        if !["--config-op", "--config-payload", "--workspace"].contains(&flag.as_str()) {
            return Err(OpError::Invalid(format!("unrecognized arguments: {flag}")));
        }
        let Some(value) = inline.or_else(|| arguments.next()) else {
            return Err(OpError::Invalid(format!("argument {flag}: expected one argument")));
        };
        match flag.as_str() {
            "--config-op" => op = Some(value),
            "--config-payload" => payload = Some(value),
            // `--config-info` is asked with the workspace a frontend has open; the config is global.
            _ => {}
        }
    }
    // As in main.py, `--config-info` is served before any `--config-op`.
    let op = if info { "get-config".to_string() } else { op.ok_or_else(|| OpError::Invalid("A config operation requires --config-op".to_string()))? };
    // Every other operation is the core's (it also words the refusal of an unknown one), so a
    // frontend needs no list of its own: it asks here first and follows exit code 3.
    if !config_ops::CONFIG_OPS.contains(&op.as_str()) {
        return Ok(Served::Python);
    }
    // The payload can carry an API key, so frontends pipe it on stdin rather than argv.
    let payload = match payload {
        Some(payload) => payload,
        None if op == "get-config" => String::new(),
        None => standard_input(),
    };
    config_ops::run(&op, &payload)
}

fn main() -> ExitCode {
    let arguments: Vec<String> = std::env::args_os().skip(1).map(|argument| argument.to_string_lossy().into_owned()).collect();
    #[cfg(unix)]
    if let [flag, workspace] = arguments.as_slice()
        && flag == "--secret-targets"
    {
        return match secret_walk::targets(std::path::Path::new(workspace)) {
            Some(found) => {
                println!("{}", Value::Object(found).to_compact());
                ExitCode::SUCCESS
            }
            None => ExitCode::from(SERVED_BY_PYTHON),
        };
    }
    // `--open-space`: a plain `kvist` runs Space without starting Python (launch.rs).
    if arguments.first().is_some_and(|flag| flag == "--open-space") {
        #[cfg(unix)]
        return launch::run(&arguments[1..]);
        #[cfg(not(unix))]
        return ExitCode::from(SERVED_BY_PYTHON);
    }
    if let Some((flag, rest)) = arguments.split_first()
        && flag == "--find-files"
    {
        let found = find_files::parse(rest).and_then(|request| find_files::run(&request));
        return match found {
            Some(found) => {
                println!("{}", Value::Object(found).to_compact());
                ExitCode::SUCCESS
            }
            None => ExitCode::from(SERVED_BY_PYTHON),
        };
    }
    if let Some((flag, rest)) = arguments.split_first()
        && flag == "--translate"
    {
        return translate::run(rest, standard_input);
    }
    if arguments.len() == 1 && arguments[0] == "--mcp-bridge" {
        return translate::bridge::run();
    }
    if arguments.len() == 1 && arguments[0] == "--btw" {
        return btw::run_once().map_or(ExitCode::from(2), |()| ExitCode::SUCCESS);
    }
    if arguments.len() == 1 && arguments[0] == "--tool-view" {
        let mut out = std::io::stdout().lock();
        for line in std::io::BufRead::lines(std::io::stdin().lock()).map_while(std::result::Result::ok) {
            let Some(shown) = tool_view::present_line(&line) else { continue };
            if std::io::Write::write_all(&mut out, format!("{shown}\n").as_bytes()).is_err() {
                return ExitCode::FAILURE;
            }
        }
        return ExitCode::SUCCESS;
    }
    #[cfg(unix)]
    if let [flag, socket] = arguments.as_slice()
        && flag == "--hub"
    {
        return hub::run(std::path::Path::new(socket));
    }
    #[cfg(unix)]
    if let Some((flag, rest)) = arguments.split_first()
        && flag == "--agents"
    {
        return match gateway::parse(rest) {
            Some(request) => gateway::run_agents(&request),
            None => {
                eprintln!("usage: kvist-session --agents --core-cmd '<JSON argv>' <core arguments>");
                ExitCode::from(2)
            }
        };
    }
    if let Some((flag, rest)) = arguments.split_first()
        && flag == "--gateway"
    {
        return match gateway::parse(rest) {
            Some(request) => gateway::run(&request),
            None => {
                eprintln!("usage: kvist-session --gateway --core-cmd '<JSON argv>' <core arguments>");
                ExitCode::from(2)
            }
        };
    }
    let outcome = if arguments.iter().any(|argument| argument == "--config-info" || argument == "--config-op" || argument.starts_with("--config-op=")) {
        match run_config_request(arguments) {
            Ok(Served::Python) => return ExitCode::from(SERVED_BY_PYTHON),
            Ok(Served::Here(payload)) => Ok(payload),
            Err(error) => Err(error),
        }
    } else {
        parse_arguments(arguments.into_iter()).and_then(|request| store::run(&request, standard_input))
    };
    let (payload, code) = match outcome {
        Ok(payload) => (payload, ExitCode::SUCCESS),
        Err(error) => {
            let message = redaction::sanitize_display_text(pytext::strip(error.message()));
            let failure = Object::from_pairs(vec![
                ("ok".to_string(), Value::Bool(false)),
                ("error".to_string(), Value::String(message)),
            ]);
            (failure, ExitCode::FAILURE)
        }
    };
    println!("{}", Value::Object(payload).to_compact());
    code
}
