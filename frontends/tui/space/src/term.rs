// Takes the terminal over (alternate screen, raw input, mouse, paste) and
// gives it back as it was, also when the program panics.

use std::io;

use crossterm::cursor::{SetCursorStyle, Show};
use crossterm::event::{
    DisableBracketedPaste, DisableFocusChange, DisableMouseCapture, EnableBracketedPaste, EnableFocusChange,
    EnableMouseCapture, KeyboardEnhancementFlags, PopKeyboardEnhancementFlags, PushKeyboardEnhancementFlags,
};
use crossterm::execute;
use crossterm::terminal::{self, EnterAlternateScreen, LeaveAlternateScreen, SetTitle};

/// The window title while the session has none.
pub const PRODUCT: &str = "Kvist";

/// Whether the keyboard protocol was turned on, so it is turned off again.
static ENHANCED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

pub fn enter() -> io::Result<()> {
    terminal::enable_raw_mode()?;
    let mut out = io::stdout();
    execute!(out, EnterAlternateScreen, EnableMouseCapture, EnableBracketedPaste, EnableFocusChange, SetCursorStyle::BlinkingBar, SetTitle(PRODUCT))?;
    // Shift+Enter is a key of its own only with the keyboard protocol; elsewhere Alt+Enter makes a new line.
    if terminal::supports_keyboard_enhancement().unwrap_or(false) {
        execute!(out, PushKeyboardEnhancementFlags(KeyboardEnhancementFlags::DISAMBIGUATE_ESCAPE_CODES))?;
        ENHANCED.store(true, std::sync::atomic::Ordering::Relaxed);
    }
    install_panic_restore();
    Ok(())
}

pub fn leave() -> io::Result<()> {
    let mut out = io::stdout();
    if ENHANCED.swap(false, std::sync::atomic::Ordering::Relaxed) {
        execute!(out, PopKeyboardEnhancementFlags)?;
    }
    execute!(out, SetCursorStyle::DefaultUserShape, DisableFocusChange, DisableBracketedPaste, DisableMouseCapture, LeaveAlternateScreen, Show)?;
    terminal::disable_raw_mode()
}

pub fn set_title(title: &str) -> io::Result<()> {
    execute!(io::stdout(), SetTitle(title))
}

/// Puts `text` on the clipboard through the terminal (OSC 52), as Claude Code does.
pub fn copy(text: &str) -> io::Result<()> {
    use std::io::Write;
    let mut out = io::stdout();
    write!(out, "\x1b]52;c;{}\x07", base64(text.as_bytes()))?;
    out.flush()
}

pub fn base64(bytes: &[u8]) -> String {
    const ALPHABET: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity(bytes.len().div_ceil(3) * 4);
    for chunk in bytes.chunks(3) {
        let n = chunk.iter().enumerate().fold(0u32, |n, (i, b)| n | u32::from(*b) << (16 - 8 * i));
        for i in 0..4 {
            out.push(if i <= chunk.len() { ALPHABET[(n >> (18 - 6 * i) & 63) as usize] as char } else { '=' });
        }
    }
    out
}

/// Standard base64 back to bytes; `None` for anything that is not (whitespace is skipped).
pub fn base64_decode(text: &str) -> Option<Vec<u8>> {
    let value = |c: u8| match c {
        b'A'..=b'Z' => Some(c - b'A'),
        b'a'..=b'z' => Some(c - b'a' + 26),
        b'0'..=b'9' => Some(c - b'0' + 52),
        b'+' => Some(62),
        b'/' => Some(63),
        _ => None,
    };
    let clean: Vec<u8> = text.bytes().filter(|b| !b.is_ascii_whitespace()).collect();
    if !clean.len().is_multiple_of(4) {
        return None;
    }
    let mut out = Vec::with_capacity(clean.len() / 4 * 3);
    for chunk in clean.chunks(4) {
        let pad = chunk.iter().rev().take_while(|b| **b == b'=').count();
        let mut n = 0u32;
        for (i, b) in chunk.iter().enumerate() {
            let bits = if i >= 4 - pad { 0 } else { value(*b)? };
            n |= u32::from(bits) << (18 - 6 * i);
        }
        out.extend(n.to_be_bytes()[1..4 - pad].iter());
    }
    Some(out)
}

fn install_panic_restore() {
    let previous = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        if let Err(error) = leave() {
            eprintln!("kvist-space: could not restore the terminal: {error}");
        }
        previous(info);
    }));
}

#[cfg(test)]
mod tests {
    #[test]
    fn base64_pads_like_the_standard() {
        assert_eq!(super::base64(b"hi"), "aGk=");
        assert_eq!(super::base64(b"abc"), "YWJj");
        assert_eq!(super::base64(b"a"), "YQ==");
        assert_eq!(super::base64("ё".as_bytes()), "0ZE=");
    }

    #[test]
    fn base64_goes_back_to_the_bytes() {
        for bytes in [&b""[..], b"a", b"hi", b"abc", "ёжик".as_bytes()] {
            assert_eq!(super::base64_decode(&super::base64(bytes)).as_deref(), Some(bytes));
        }
        assert_eq!(super::base64_decode("aGk=\r\n").as_deref(), Some(&b"hi"[..]), "PowerShell's line end");
        assert_eq!(super::base64_decode("a*=="), None);
    }
}
