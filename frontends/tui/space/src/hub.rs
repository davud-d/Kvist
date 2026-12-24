// The live list of every session (`kvist-session --agents`, docs/UI_API.md §8j): a
// program beside the core that says what there is and takes requests about any of it,
// one JSON object per line each way.

use std::io::{self, BufRead, BufReader, Write};
use std::path::Path;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::mpsc::{self, Receiver};
use std::thread;

use serde_json::Value;

use crate::core;

pub struct Link {
    child: Child,
    stdin: Option<ChildStdin>,
}

impl Link {
    /// The list for a window whose core is `argv`; its lines arrive on the receiver, which
    /// disconnects when the list ends. Only where `core::has_hub` holds.
    pub fn open(argv: &[String], workspace: &Path) -> io::Result<(Link, Receiver<Value>)> {
        let mut command = Command::new(&argv[0]);
        // The cores the list starts (a message to an inactive session) are Space's too.
        command.env("KVIST_SPACE_CLIENT", "1");
        let mut child = command
            .arg("--agents")
            .args(&argv[2..])
            .args(core::core_arguments(workspace))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()?;
        let stdout = child.stdout.take().ok_or_else(|| io::Error::other("the list has no stdout"))?;
        let (sender, events) = mpsc::channel();
        thread::spawn(move || {
            for line in BufReader::new(stdout).lines().map_while(Result::ok) {
                let Ok(event) = serde_json::from_str(&line) else { continue };
                if sender.send(event).is_err() {
                    return;
                }
            }
        });
        let stdin = child.stdin.take();
        Ok((Link { child, stdin }, events))
    }

    pub fn send(&mut self, message: &Value) {
        // A list that ended says so by the end of its lines.
        if let Some(stdin) = &mut self.stdin
            && writeln!(stdin, "{message}").and_then(|()| stdin.flush()).is_err()
        {
            self.stdin = None;
        }
    }
}

impl Drop for Link {
    fn drop(&mut self) {
        // The end of its input ends it at once.
        self.stdin = None;
        if let Err(error) = self.child.wait() {
            eprintln!("kvist-space: the list of sessions: {error}");
        }
    }
}
