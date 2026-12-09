// Text on the system clipboard, on every desktop Space runs on: `wl-copy` under Wayland, `xclip`
// and `xsel` under X11 (Linux and the BSDs), `pbcopy` on macOS, and `clip.exe` with PowerShell
// behind it on Windows. The terminal's own OSC 52 is the last resort — an ssh session with no X
// forwarding has nothing else — but not on the Linux console, which would only print the escape.

use std::io::Write;
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

/// How long a helper may take the text before it is left to itself.
const WRITE_WAIT: Duration = Duration::from_secs(2);

/// Puts `text` on the system clipboard; `Err` only when neither a helper nor the terminal took it.
pub fn copy(text: &str) -> Result<(), String> {
    if write_natively(text) {
        return Ok(());
    }
    if linux_console() {
        return Err(no_clipboard());
    }
    crate::term::copy(text).map_err(|_| no_clipboard())
}

fn no_clipboard() -> String {
    if crate::strings::russian() {
        "Скопировать некуда: нет ни буфера обмена, ни терминала, который его держит"
    } else {
        "Nowhere to copy: no clipboard program and no terminal that keeps one"
    }
    .to_string()
}

fn write_natively(text: &str) -> bool {
    if cfg!(windows) {
        return write_windows(text);
    }
    if cfg!(target_os = "macos") {
        return feed("pbcopy", &[], text.as_bytes());
    }
    let wayland = std::env::var_os("WAYLAND_DISPLAY").is_some();
    let x11 = std::env::var_os("DISPLAY").is_some();
    targets(wayland, x11).into_iter().any(|(program, args)| feed(program, &args, text.as_bytes()))
}

/// The helpers a copy tries, in order: the Wayland compositor first (it is what the session draws
/// on), then X11's two — for XWayland, for an X11 session, and for a Wayland one whose wl-clipboard
/// is missing. With neither variable set, X11's are still worth trying, and all of them refuse at
/// once on a console.
fn targets(wayland: bool, x11: bool) -> Vec<(&'static str, Vec<&'static str>)> {
    let mut targets = Vec::new();
    if wayland {
        targets.push(("wl-copy", Vec::new()));
    }
    if x11 || !wayland {
        targets.push(("xclip", vec!["-selection", "clipboard", "-i"]));
        targets.push(("xsel", vec!["--clipboard", "--input"]));
    }
    targets
}

/// PowerShell reads a file it is given as UTF-8, which leaves no doubt about the encoding; when it
/// is not there (or is an old 5.0 without `Set-Clipboard`), `clip.exe` reads UTF-16LE that starts
/// with a byte order mark, which is how Cyrillic and the rest survive the console's code page.
fn write_windows(text: &str) -> bool {
    if let Some(path) = temp_text(text) {
        let quoted = path.replace('\'', "''");
        let script = format!("Set-Clipboard -Value ([IO.File]::ReadAllText('{quoted}', [Text.Encoding]::UTF8))");
        let done = feed("powershell", &["-NoProfile", "-STA", "-Command", &script], b"");
        let _ = std::fs::remove_file(&path);
        if done {
            return true;
        }
    }
    feed("clip", &[], &utf16le(text))
}

fn temp_text(text: &str) -> Option<String> {
    let path = std::env::temp_dir().join(format!("kvist-space-clip-{}.txt", std::process::id()));
    std::fs::write(&path, text).ok()?;
    Some(path.display().to_string())
}

/// `text` as UTF-16LE behind a byte order mark, as `clip.exe` reads it.
fn utf16le(text: &str) -> Vec<u8> {
    let mut out = vec![0xFF, 0xFE];
    out.extend(text.encode_utf16().flat_map(u16::to_le_bytes));
    out
}

/// Feeds `bytes` to `program`'s standard input and says whether it took them.
fn feed(program: &str, args: &[&str], bytes: &[u8]) -> bool {
    let mut command = Command::new(program);
    command.args(args).stdin(Stdio::piped()).stdout(Stdio::null()).stderr(Stdio::null());
    no_console_window(&mut command);
    let Ok(mut child) = command.spawn() else { return false };
    // A helper that forks to keep the selection may close its input before the text is all in, and
    // a long selection fills the pipe: the writing must not hold the frame up.
    let mut pipe = child.stdin.take();
    let data = bytes.to_vec();
    let writer = std::thread::spawn(move || {
        let _ = pipe.as_mut().map(|pipe| pipe.write_all(&data));
    });
    let done = wait_within(&mut child);
    let _ = writer.join();
    done
}

/// Whether the helper ended in `WRITE_WAIT`, and well; one that hangs is killed.
fn wait_within(child: &mut Child) -> bool {
    let deadline = Instant::now() + WRITE_WAIT;
    loop {
        match child.try_wait() {
            Ok(Some(status)) => return status.success(),
            Ok(None) if Instant::now() < deadline => std::thread::sleep(Duration::from_millis(5)),
            _ => {
                let _ = child.kill();
                let _ = child.wait();
                return false;
            }
        }
    }
}

/// The Linux virtual console has no clipboard and would print OSC 52 as text.
fn linux_console() -> bool {
    std::env::var("TERM").is_ok_and(|term| term == "linux")
}

/// PowerShell or another console program started from a terminal on Windows would flash a window
/// of its own.
#[cfg(windows)]
pub(crate) fn no_console_window(command: &mut Command) {
    use std::os::windows::process::CommandExt;
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    command.creation_flags(CREATE_NO_WINDOW);
}

#[cfg(not(windows))]
pub(crate) fn no_console_window(_command: &mut Command) {}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_desktop_takes_wayland_first_then_x11() {
        let names = |wayland, x11| targets(wayland, x11).into_iter().map(|(program, _)| program).collect::<Vec<_>>();
        assert_eq!(names(true, true), ["wl-copy", "xclip", "xsel"], "XWayland answers both");
        assert_eq!(names(false, true), ["xclip", "xsel"]);
        assert_eq!(names(true, false), ["wl-copy"], "no X server to fall back to");
        assert_eq!(names(false, false), ["xclip", "xsel"], "a console refuses them all at once");
    }

    #[test]
    fn windows_text_goes_out_as_utf16_behind_a_mark() {
        assert_eq!(utf16le("a"), [0xFF, 0xFE, b'a', 0x00]);
        assert_eq!(utf16le("ё"), [0xFF, 0xFE, 0x51, 0x04]);
        assert_eq!(utf16le(""), [0xFF, 0xFE]);
    }
}
