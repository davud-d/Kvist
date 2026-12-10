// The person at the controls of the agent's browser. When Kvist hands its browser over (to sign in to the person's
// own account) the core announces the screen with `control: "person"` and two loopback addresses: the enlarged
// browser then sends the person's clicks, wheel and keys there, and Ctrl+D says "done". The core refuses both at
// any other time, so nothing typed into Glass reaches the browser once the agent has it back.

use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream, ToSocketAddrs};
use std::sync::mpsc::{self, Receiver, Sender};
use std::thread;
use std::time::Duration;

use crossterm::event::{KeyCode, KeyEvent, KeyModifiers};
use serde_json::{Value, json};

use crate::screen::loopback;

const TIMEOUT: Duration = Duration::from_secs(3);

/// Where this screen takes input while it is the person's.
pub struct Remote {
    pub input_url: String,
    pub done_url: String,
    posts: Sender<(String, String)>,
    /// Why a post was not taken, for the interface to show.
    pub errors: Receiver<String>,
}

impl Remote {
    /// One thread posts in order, so a key never overtakes the click before it and the interface never waits.
    pub fn start(input_url: &str, done_url: &str) -> Result<Remote, String> {
        loopback(input_url)?;
        loopback(done_url)?;
        let (posts, queue) = mpsc::channel::<(String, String)>();
        let (report, errors) = mpsc::channel::<String>();
        thread::spawn(move || {
            while let Ok((url, body)) = queue.recv() {
                if let Err(error) = post(&url, &body)
                    && report.send(error).is_err()
                {
                    return;
                }
            }
        });
        Ok(Remote { input_url: input_url.to_string(), done_url: done_url.to_string(), posts, errors })
    }

    pub fn send(&self, events: Vec<Value>) {
        if !events.is_empty() {
            self.posts.send((self.input_url.clone(), json!({ "events": events }).to_string())).ok();
        }
    }

    pub fn done(&self) {
        self.posts.send((self.done_url.clone(), "{}".to_string())).ok();
    }
}

fn post(url: &str, body: &str) -> Result<(), String> {
    let (host, path) = loopback(url)?;
    let address: SocketAddr = host
        .to_socket_addrs()
        .map_err(|error| error.to_string())?
        .next()
        .ok_or_else(|| format!("no address for {host}"))?;
    let mut stream = TcpStream::connect_timeout(&address, TIMEOUT).map_err(|error| error.to_string())?;
    stream.set_read_timeout(Some(TIMEOUT)).map_err(|error| error.to_string())?;
    let request = format!(
        "POST {path} HTTP/1.0\r\nHost: {host}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
        body.len()
    );
    stream.write_all(request.as_bytes()).map_err(|error| error.to_string())?;
    let mut head = [0u8; 16];
    let read = stream.read(&mut head).map_err(|error| error.to_string())?;
    let status = String::from_utf8_lossy(&head[..read]);
    match status.split_whitespace().nth(1) {
        Some(code) if code.starts_with('2') => Ok(()),
        other => Err(format!("the screen answered {}", other.unwrap_or("nothing"))),
    }
}

/// A terminal key as the presses a web page would see: modifiers down, the key down and up, modifiers up.
pub fn key_events(key: &KeyEvent) -> Vec<Value> {
    let name = match key.code {
        KeyCode::Char(c) => c.to_string(),
        KeyCode::Enter => "Enter".into(),
        KeyCode::Backspace => "Backspace".into(),
        KeyCode::Tab => "Tab".into(),
        KeyCode::BackTab => "Tab".into(),
        KeyCode::Esc => "Escape".into(),
        KeyCode::Delete => "Delete".into(),
        KeyCode::Insert => "Insert".into(),
        KeyCode::Home => "Home".into(),
        KeyCode::End => "End".into(),
        KeyCode::PageUp => "PageUp".into(),
        KeyCode::PageDown => "PageDown".into(),
        KeyCode::Left => "ArrowLeft".into(),
        KeyCode::Right => "ArrowRight".into(),
        KeyCode::Up => "ArrowUp".into(),
        KeyCode::Down => "ArrowDown".into(),
        KeyCode::F(n) if (1..=12).contains(&n) => format!("F{n}"),
        _ => return Vec::new(),
    };
    let mut modifiers: Vec<&str> = Vec::new();
    if key.modifiers.contains(KeyModifiers::CONTROL) {
        modifiers.push("Control");
    }
    if key.modifiers.contains(KeyModifiers::ALT) {
        modifiers.push("Alt");
    }
    // A typed capital already says Shift; it is sent for the keys it changes otherwise (Shift+Tab, Shift+arrows).
    let character = matches!(key.code, KeyCode::Char(_));
    if (key.modifiers.contains(KeyModifiers::SHIFT) && !character) || key.code == KeyCode::BackTab {
        modifiers.push("Shift");
    }
    let mut events: Vec<Value> = modifiers.iter().map(|m| json!({"t": "key", "key": m, "down": true})).collect();
    events.push(json!({"t": "key", "key": name, "down": true}));
    events.push(json!({"t": "key", "key": name, "down": false}));
    events.extend(modifiers.iter().rev().map(|m| json!({"t": "key", "key": m, "down": false})));
    events
}

/// A point of the picture as fractions of the screen, from a cell's middle; None outside the picture.
pub fn fraction(cell: (f32, f32, f32, f32), picture: (f32, f32, f32, f32)) -> Option<(f64, f64)> {
    let (x, y) = (cell.0 + cell.2 / 2.0, cell.1 + cell.3 / 2.0);
    let fx = (x - picture.0) / picture.2;
    let fy = (y - picture.1) / picture.3;
    ((0.0..=1.0).contains(&fx) && (0.0..=1.0).contains(&fy)).then_some((fx as f64, fy as f64))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_chord_is_pressed_and_released_around_its_key() {
        let events = key_events(&KeyEvent::new(KeyCode::Char('a'), KeyModifiers::CONTROL));
        let keys: Vec<(String, bool)> =
            events.iter().map(|e| (e["key"].as_str().unwrap().to_string(), e["down"].as_bool().unwrap())).collect();
        assert_eq!(
            keys,
            vec![("Control".into(), true), ("a".into(), true), ("a".into(), false), ("Control".into(), false)]
        );
    }

    #[test]
    fn a_capital_letter_needs_no_extra_shift_but_shift_tab_does() {
        assert_eq!(key_events(&KeyEvent::new(KeyCode::Char('Ж'), KeyModifiers::SHIFT)).len(), 2);
        let back = key_events(&KeyEvent::new(KeyCode::BackTab, KeyModifiers::SHIFT));
        assert_eq!(back[0]["key"], "Shift");
        assert_eq!(back[1]["key"], "Tab");
    }

    #[test]
    fn a_cell_outside_the_picture_is_no_point() {
        let picture = (100.0, 50.0, 400.0, 200.0);
        assert_eq!(fraction((290.0, 140.0, 20.0, 20.0), picture), Some((0.5, 0.5)));
        assert_eq!(fraction((10.0, 10.0, 10.0, 20.0), picture), None);
    }

    #[test]
    fn only_loopback_addresses_take_input() {
        assert!(Remote::start("http://example.com/input", "http://127.0.0.1:1/done").is_err());
    }
}
