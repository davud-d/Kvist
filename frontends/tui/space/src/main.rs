// Kvist Space: a full-screen terminal interface with a seasonal backdrop,
// the conversation as a chat in the middle and a
// side panel of what the session cost, used and changed. It is ordinary text
// cells, so it runs in any terminal and on the Linux console. It runs the Kvist
// core as a child process (`--frontend stdio-multi`).
//
//   kvist-space [--workspace DIR]

#[path = "../../glass/src/core.rs"]
mod core;
// Glass's `/btw`: what its panel shows and which events are its own.
#[path = "../../glass/src/btw.rs"]
mod btw;
// The farewell every Kvist interface prints on exit, Classic's file used as it is.
#[path = "../../glass/src/farewell.rs"]
mod farewell;
// Glass's slash-command list, used as it is: what the core serves, the plugins, the arrows and Enter.
#[path = "../../glass/src/season.rs"]
mod season;
#[path = "../../glass/src/slash.rs"]
mod slash;
#[path = "../../glass/src/mentions.rs"]
mod mentions;

mod app;
mod attach;
mod chat;
mod clipboard;
mod code;
mod compaction;
mod diff;
mod fx;
mod glyphs;
mod helpers;
mod hub;
mod input;
mod logo;
mod markdown;
mod mascot;
mod model_icon;
mod palette;
mod ring;
mod scanner;
mod sessions;
mod sessions_view;
mod sidebar;
mod sixel;
mod stars;
mod state;
mod strings;
mod term;
mod typing;
mod view;
mod winter;

use std::path::PathBuf;
use std::process::ExitCode;

/// Exit status for an argument with an invalid value.
const BAD_SETTING: u8 = 2;

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let workspace = match workspace(&args) {
        Ok(path) => path,
        Err(message) => {
            eprintln!("{message}");
            return ExitCode::from(BAD_SETTING);
        }
    };
    match app::run(&workspace, session_arg(&args)) {
        Ok(code) => ExitCode::from(code),
        Err(error) => {
            eprintln!("kvist-space: {error}");
            ExitCode::FAILURE
        }
    }
}

/// `--session NAME`: the session a restart opens again instead of a fresh one.
fn session_arg(args: &[String]) -> Option<String> {
    let at = args.iter().position(|arg| arg == "--session")?;
    args.get(at + 1).cloned().filter(|name| !name.is_empty())
}

/// `--workspace DIR` (an existing folder), else the current folder.
fn workspace(args: &[String]) -> Result<PathBuf, String> {
    let given = args.iter().position(|arg| arg == "--workspace").map(|i| args.get(i + 1).cloned().unwrap_or_default());
    let Some(raw) = given else {
        return std::env::current_dir().map_err(|error| error.to_string());
    };
    let path = PathBuf::from(&raw);
    if !path.is_dir() {
        let message = if strings::strings().russian { "Такой папки нет" } else { "No such folder" };
        return Err(format!("{message}: {raw}"));
    }
    std::fs::canonicalize(&path).map_err(|error| error.to_string())
}
