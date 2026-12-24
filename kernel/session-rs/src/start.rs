//! Starting a `stdio-multi` core: from the fork server when it has a warm one (`zygote.rs`), else as a process.
//!
//! The gateway starts the core of its own window with its own environment. The hub (`hub/mod.rs`) starts cores for
//! windows that are other processes, so there the environment and the folder are the window's, carried in `Start`.

use std::io::{self, Read, Write};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};

#[cfg(target_os = "linux")]
use crate::zygote;

pub struct Start {
    pub core: Vec<String>,
    pub rest: Vec<String>,
    /// `None`: this process's own environment.
    pub env: Option<Vec<(String, String)>>,
    /// `None`: this process's own folder.
    pub cwd: Option<PathBuf>,
}

impl Start {
    #[cfg(target_os = "linux")]
    pub fn var(&self, name: &str) -> Option<String> {
        match &self.env {
            Some(env) => env.iter().find(|(key, _)| key == name).map(|(_, value)| value.clone()),
            None => std::env::var(name).ok(),
        }
    }
}

/// How the core runs: a process of this program, or a copy the fork server made.
pub enum Waiter {
    Process(Child),
    #[cfg(target_os = "linux")]
    Forked(zygote::Ended),
}

impl Waiter {
    /// The core's exit code; 1 when it cannot be told.
    pub fn wait(self) -> u8 {
        let code = match self {
            Waiter::Process(mut child) => child.wait().ok().and_then(|status| status.code()).unwrap_or(1),
            #[cfg(target_os = "linux")]
            Waiter::Forked(ended) => ended.wait(),
        };
        code.clamp(0, 255) as u8
    }
}

pub struct Core {
    pub stdin: Box<dyn Write + Send>,
    pub stdout: Box<dyn Read + Send>,
    /// Only when it was asked for; else the core writes to this process's stderr.
    pub stderr: Option<Box<dyn Read + Send>>,
    pub waiter: Waiter,
}

pub fn start(request: &Start, capture_errors: bool) -> io::Result<Core> {
    #[cfg(target_os = "linux")]
    if let Some(remote) = zygote::start(request, capture_errors) {
        return Ok(Core {
            stdin: Box::new(remote.stdin),
            stdout: Box::new(remote.stdout),
            stderr: remote.stderr.map(|stderr| Box::new(stderr) as Box<dyn Read + Send>),
            waiter: Waiter::Forked(remote.ended),
        });
    }
    let mut command = Command::new(&request.core[0]);
    command.args(&request.core[1..]).args(&request.rest);
    if let Some(env) = &request.env {
        command.env_clear().envs(env.iter().map(|(name, value)| (name, value)));
    }
    if let Some(cwd) = &request.cwd {
        command.current_dir(cwd);
    }
    let mut child = command
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(if capture_errors { Stdio::piped() } else { Stdio::inherit() })
        // This program shows tool calls in the person's words (tool_view.rs); the core leaves that to it.
        .env("KVIST_TOOL_VIEW", "native")
        .spawn()?;
    let (Some(stdin), Some(stdout)) = (child.stdin.take(), child.stdout.take()) else {
        return Err(io::Error::other("the core has no pipes"));
    };
    let stderr = child.stderr.take().map(|stderr| Box::new(stderr) as Box<dyn Read + Send>);
    Ok(Core { stdin: Box::new(stdin), stdout: Box::new(stdout), stderr, waiter: Waiter::Process(child) })
}
