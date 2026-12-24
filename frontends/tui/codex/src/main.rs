// Kvist's Codex-style terminal interface. The drawing (inline viewport over
// the terminal's own scrollback, history cells, markdown, the composer and
// its popups, the status shimmer) is OpenAI Codex's TUI (rust-v0.57.0,
// Apache-2.0); the app around it speaks the Kvist core's stdio-multi protocol
// (docs/UI_API.md §7, §8c). See NOTICE and THIRD_PARTY.md.

mod ansi_escape;
mod agents;
mod agents_list;
mod app;
mod app_event;
mod app_event_sender;
mod bottom_pane;
// Glass's `/btw`: what its panel shows and which events are its own.
#[path = "../../glass/src/btw.rs"]
mod btw;
mod calls;
mod chat;
// Space's clipboard, used as it is.
#[path = "../../space/src/clipboard.rs"]
mod clipboard;
mod color;
mod core;
mod custom_terminal;
mod dialogs;
mod diff_render;
mod elapsed;
mod exec_cell;
mod exec_command;
mod fuzzy_match;
mod history_cell;
mod insert_history;
mod key_hint;
mod markdown;
mod markdown_render;
mod markdown_stream;
mod pager_overlay;
mod parse_command;
mod mascot;
mod probe;
mod render;
mod shimmer;
mod slash_command;
mod status_indicator_widget;
mod streaming;
mod strings;
mod style;
mod term;
mod terminal_palette;
mod text_formatting;
mod tui;
mod ui_consts;
mod welcome;
mod wrapping;

use std::path::PathBuf;
use std::process::ExitCode;

use crate::app::Mode;

const USAGE: &str = "usage: kvist-codex [--inline | --full] [--workspace DIR] [--session NAME]\n\
    --inline  the conversation goes to the terminal's own scrollback (any terminal; the default)\n\
    --full    full-screen transcript with its own scrolling (best in kitty and Ghostty)\n\
    --session open this session (after a restart) instead of a new one";

struct Args {
    mode: Mode,
    workspace: PathBuf,
    session: Option<String>,
}

fn parse_args() -> Result<Args, String> {
    let mut mode = Mode::Inline;
    let mut workspace = None;
    let mut session = None;
    let mut args = std::env::args().skip(1);
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--inline" => mode = Mode::Inline,
            "--full" => mode = Mode::Full,
            "--workspace" => workspace = Some(PathBuf::from(args.next().ok_or("--workspace needs a folder")?)),
            "--session" => session = Some(args.next().ok_or("--session needs a name")?),
            "-h" | "--help" => return Err(USAGE.to_string()),
            other => return Err(format!("unknown argument {other}\n{USAGE}")),
        }
    }
    let workspace = match workspace {
        Some(path) => path,
        None => std::env::current_dir().map_err(|error| error.to_string())?,
    };
    Ok(Args { mode, workspace, session })
}

fn main() -> ExitCode {
    let args = match parse_args() {
        Ok(args) => args,
        Err(message) => {
            eprintln!("{message}");
            return ExitCode::from(2);
        }
    };
    let runtime = match tokio::runtime::Runtime::new() {
        Ok(runtime) => runtime,
        Err(error) => {
            eprintln!("kvist-codex: {error}");
            return ExitCode::from(1);
        }
    };
    match runtime.block_on(app::run(args.mode, &args.workspace, args.session.as_deref())) {
        Ok(code) => ExitCode::from(code),
        Err(error) => {
            eprintln!("kvist-codex: {error}");
            ExitCode::from(1)
        }
    }
}
