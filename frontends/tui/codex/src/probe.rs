// Asks the terminal, once and before the event reader starts, for its default
// foreground and background colours (OSC 10/11). Codex reads them through a
// fork of crossterm; Kvist asks itself so the stock crate is enough. A Device
// Attributes request goes last: every terminal answers it, so its reply ends
// the wait whether or not the colour queries were understood.

#[cfg(unix)]
use std::io::{self, Read, Write};
#[cfg(unix)]
use std::time::{Duration, Instant};

#[cfg(unix)]
const TIMEOUT: Duration = Duration::from_millis(400);

/// Fills `terminal_palette` with what the terminal says; leaves it empty when
/// the terminal does not answer. Raw mode must already be on.
#[cfg(unix)]
pub fn query_default_colors() {
    let reply = ask(b"\x1b]10;?\x1b\\\x1b]11;?\x1b\\\x1b[c").unwrap_or_default();
    let text = String::from_utf8_lossy(&reply);
    crate::terminal_palette::set_default_colors(osc_color(&text, "10"), osc_color(&text, "11"));
}

/// Without poll the reply could not be waited for, and an unread reply would
/// reach the event reader as keys: Windows is not asked, and the palette
/// stays unknown there (Codex's colours then fall back to its defaults).
#[cfg(not(unix))]
pub fn query_default_colors() {}

#[cfg(unix)]
fn ask(query: &[u8]) -> io::Result<Vec<u8>> {
    let mut stdout = io::stdout();
    stdout.write_all(query)?;
    stdout.flush()?;
    let deadline = Instant::now() + TIMEOUT;
    let mut reply = Vec::new();
    while Instant::now() < deadline && !ends_with_device_attributes(&reply) {
        if !readable(deadline)? {
            break;
        }
        let mut chunk = [0u8; 256];
        let n = io::stdin().read(&mut chunk)?;
        if n == 0 {
            break;
        }
        reply.extend_from_slice(&chunk[..n]);
    }
    Ok(reply)
}

#[cfg(unix)]
fn readable(deadline: Instant) -> io::Result<bool> {
    let left = deadline.saturating_duration_since(Instant::now());
    let mut fd = libc::pollfd { fd: 0, events: libc::POLLIN, revents: 0 };
    // SAFETY: one valid pollfd for the duration of the call.
    let ready = unsafe { libc::poll(&mut fd, 1, left.as_millis() as libc::c_int) };
    if ready < 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(ready > 0)
}

/// `ESC [ ? … c`, the reply to the Device Attributes request.
#[cfg(any(unix, test))]
fn ends_with_device_attributes(reply: &[u8]) -> bool {
    let Some(start) = reply.windows(3).rposition(|w| w == b"\x1b[?") else { return false };
    reply[start..].contains(&b'c')
}

/// `ESC ] 1x ; rgb:RRRR/GGGG/BBBB` → the colour's 8-bit channels.
#[cfg(any(unix, test))]
fn osc_color(reply: &str, code: &str) -> Option<(u8, u8, u8)> {
    let marker = format!("\x1b]{code};rgb:");
    let rest = &reply[reply.find(&marker)? + marker.len()..];
    let end = rest.find(['\x07', '\x1b']).unwrap_or(rest.len());
    let mut channels = rest[..end].split('/').map(channel);
    Some((channels.next()??, channels.next()??, channels.next()??))
}

/// One channel of 1 to 4 hex digits, scaled to 8 bits.
#[cfg(any(unix, test))]
fn channel(hex: &str) -> Option<u8> {
    if hex.is_empty() || hex.len() > 4 {
        return None;
    }
    let value = u32::from_str_radix(hex, 16).ok()?;
    let max = (1u32 << (4 * hex.len())) - 1;
    Some((value * 255 / max) as u8)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_both_colours_whatever_the_digit_count() {
        let reply = "\x1b]10;rgb:ffff/8080/0000\x1b\\\x1b]11;rgb:1e/1e/2e\x07\x1b[?62;22c";
        assert_eq!(osc_color(reply, "10"), Some((255, 128, 0)));
        assert_eq!(osc_color(reply, "11"), Some((30, 30, 46)));
        assert!(ends_with_device_attributes(reply.as_bytes()));
    }

    #[test]
    fn a_terminal_that_did_not_answer_has_no_colours() {
        assert_eq!(osc_color("\x1b[?1;2c", "10"), None);
        assert_eq!(osc_color("\x1b]10;rgb:zz/00/00\x07", "10"), None);
    }
}
