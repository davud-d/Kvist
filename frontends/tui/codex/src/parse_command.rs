// Derived from OpenAI Codex, codex-rs/protocol/src/parse_command.rs
// (rust-v0.57.0), Apache-2.0. Modified for Kvist: a plain enum (no serde,
// schema or TypeScript derives); Kvist fills it from the action of a call
// rather than by parsing a shell command.

use std::path::PathBuf;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ParsedCommand {
    Read {
        cmd: String,
        name: String,
        /// (Best effort) Path to the file being read by the command. When
        /// possible, this is an absolute path, though when relative, it should
        /// be resolved against the `cwd`` that will be used to run the command
        /// to derive the absolute path.
        path: PathBuf,
    },
    ListFiles {
        cmd: String,
        path: Option<String>,
    },
    Search {
        cmd: String,
        query: Option<String>,
        path: Option<String>,
    },
    Unknown {
        cmd: String,
    },
}
