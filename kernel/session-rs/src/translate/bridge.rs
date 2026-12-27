//! `--mcp-bridge`: a remote MCP server (streamable HTTP) spoken to over stdin and stdout.
//!
//! Kvist's MCP client knows one transport, lines of JSON-RPC over a process's pipes. For a server with a
//! `url` it starts this program, which posts each line to the server and prints each answer, whether
//! it came as JSON or as an event stream. The address and headers come in `KVIST_MCP_URL` and
//! `KVIST_MCP_HEADERS` (a JSON object), never on the command line, where other users could read them.

use std::io::{BufRead, BufReader, Read, Write};
use std::process::ExitCode;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use crate::json::{self, Object, Value};

const MAX_ANSWER: u64 = 64 * 1024 * 1024;
const CONNECT: Duration = Duration::from_secs(15);
const FIRST_BYTE: Duration = Duration::from_secs(300);
const GOODBYE: Duration = Duration::from_secs(1);

struct Remote {
    agent: ureq::Agent,
    url: String,
    headers: Vec<(String, String)>,
    /// What the server gave in its answer to `initialize`: (session id, protocol version).
    session: Mutex<(Option<String>, Option<String>)>,
}

pub fn run() -> ExitCode {
    let remote = match Remote::from_env() {
        Ok(remote) => Arc::new(remote),
        Err(why) => {
            eprintln!("{why}");
            return ExitCode::from(2);
        }
    };
    let mut running = Vec::new();
    for line in std::io::stdin().lock().lines().map_while(std::result::Result::ok) {
        let Some(Value::Object(message)) = json::parse(&line) else { continue };
        let method = message.get("method").and_then(Value::as_str).unwrap_or_default().to_string();
        // Everything after `initialize` needs the session it opens, and a notification is answered at
        // once; other requests may take minutes and must not hold up a cancellation.
        if method == "initialize" || message.get("id").is_none() {
            remote.forward(&line, &message);
            continue;
        }
        let remote = Arc::clone(&remote);
        running.retain(|thread: &std::thread::JoinHandle<()>| !thread.is_finished());
        running.push(std::thread::spawn(move || remote.forward(&line, &message)));
    }
    remote.close();
    ExitCode::SUCCESS
}

impl Remote {
    fn from_env() -> std::result::Result<Remote, String> {
        let url = std::env::var("KVIST_MCP_URL").unwrap_or_default();
        let given = json::parse(&std::env::var("KVIST_MCP_HEADERS").unwrap_or_else(|_| "{}".to_string()));
        let Some(Value::Object(given)) = given else { return Err("KVIST_MCP_HEADERS is not a JSON object".to_string()) };
        let headers: Vec<(String, String)> = given.iter().filter_map(|(name, value)| Some((name.clone(), value.as_str()?.to_string()))).collect();
        if !url.starts_with("https://") && !(url.starts_with("http://") && (headers.is_empty() || is_loopback(&url))) {
            return Err("the address must be https:// (http:// only on this computer, or for a server that is sent no headers)".to_string());
        }
        let agent = ureq::Agent::config_builder()
            .timeout_connect(Some(CONNECT))
            .timeout_recv_response(Some(FIRST_BYTE))
            .http_status_as_error(false)
            // A redirect could carry the headers to another host.
            .max_redirects(0)
            .max_redirects_will_error(false)
            .user_agent("Kvist")
            .build()
            .into();
        Ok(Remote { agent, url, headers, session: Mutex::new((None, None)) })
    }

    fn session(&self) -> (Option<String>, Option<String>) {
        self.session.lock().expect("no thread panics while holding it").clone()
    }

    fn forward(&self, line: &str, message: &Object) {
        if let Err(why) = self.post(line)
            && let Some(id) = message.get("id")
        {
            let error = Object::from_pairs(vec![("code".to_string(), Value::from(-32000i64)), ("message".to_string(), why.into())]);
            print(&Value::Object(Object::from_pairs(vec![
                ("jsonrpc".to_string(), "2.0".into()),
                ("id".to_string(), id.clone()),
                ("error".to_string(), error.into()),
            ])));
        }
    }

    fn post(&self, line: &str) -> std::result::Result<(), String> {
        let mut request = self.agent.post(&self.url).header("Content-Type", "application/json").header("Accept", "application/json, text/event-stream");
        for (name, value) in &self.headers {
            request = request.header(name, value);
        }
        let (session, protocol) = self.session();
        for (name, value) in [("Mcp-Session-Id", session), ("MCP-Protocol-Version", protocol)] {
            if let Some(value) = value {
                request = request.header(name, value);
            }
        }
        let response = request.send(line).map_err(|error| format!("no connection to the server: {error}"))?;
        let status = response.status().as_u16();
        let header = |name: &str| response.headers().get(name).and_then(|value| value.to_str().ok()).map(str::to_string);
        if status >= 300 {
            return Err(refusal(status, header("Location")));
        }
        if let Some(id) = header("Mcp-Session-Id") {
            self.session.lock().expect("no thread panics while holding it").0 = Some(id);
        }
        let streamed = header("Content-Type").is_some_and(|kind| kind.starts_with("text/event-stream"));
        let mut body = BufReader::new(response.into_body().into_reader().take(MAX_ANSWER));
        if streamed {
            return self.events(body);
        }
        let mut text = String::new();
        body.read_to_string(&mut text).map_err(|error| format!("the answer broke off: {error}"))?;
        if text.trim().is_empty() {
            return Ok(());
        }
        self.answer(&text).ok_or_else(|| "the server's answer is not JSON; is the address the MCP one?".to_string())
    }

    /// Server-sent events: the `data:` lines up to an empty line are one message.
    fn events(&self, body: impl BufRead) -> std::result::Result<(), String> {
        let mut data = String::new();
        for line in body.lines() {
            let line = line.map_err(|error| format!("the answer broke off: {error}"))?;
            if let Some(part) = line.strip_prefix("data:") {
                data.push_str(part.strip_prefix(' ').unwrap_or(part));
                data.push('\n');
            } else if line.is_empty() && !data.is_empty() {
                self.answer(&data);
                data.clear();
            }
        }
        if !data.is_empty() {
            self.answer(&data);
        }
        Ok(())
    }

    /// Print what the server sent, one message a line; None when it is not JSON.
    fn answer(&self, text: &str) -> Option<()> {
        let messages = match json::parse(text)? {
            Value::Array(batch) => batch,
            single => vec![single],
        };
        for message in messages {
            let result = message.as_object().and_then(|message| message.get("result")).and_then(Value::as_object);
            if let Some(version) = result.and_then(|result| result.get("protocolVersion")).and_then(Value::as_str) {
                self.session.lock().expect("no thread panics while holding it").1 = Some(version.to_string());
            }
            print(&message);
        }
        Some(())
    }

    fn close(&self) {
        let (Some(session), _) = self.session() else { return };
        let mut request = self.agent.delete(&self.url).config().timeout_global(Some(GOODBYE)).build().header("Mcp-Session-Id", session);
        for (name, value) in &self.headers {
            request = request.header(name, value);
        }
        // A courtesy: a server that does not take it forgets the session by itself.
        let _ = request.call();
    }
}

fn refusal(status: u16, location: Option<String>) -> String {
    match (status, location) {
        (300..=399, Some(to)) => format!("the server moved to {to}; put that address into its definition"),
        (401 | 403, _) => format!("HTTP {status}: the server wants a sign-in; give it a token in headers (Kvist has no browser sign-in for MCP servers)"),
        (404, _) => "HTTP 404: no MCP server at this address, or it forgot the session; attach it again".to_string(),
        _ => format!("HTTP {status} from the server"),
    }
}

fn is_loopback(url: &str) -> bool {
    let host = url.trim_start_matches("http://").split(['/', '?', '#']).next().unwrap_or_default();
    let name = if host.starts_with('[') { host.split(']').next().unwrap_or_default() } else { host.split(':').next().unwrap_or_default() };
    // "http://localhost@example.com" goes to example.com.
    !host.contains('@') && matches!(name, "localhost" | "127.0.0.1" | "[::1")
}

fn print(message: &Value) {
    let mut out = std::io::stdout().lock();
    // The core is gone when this fails, and stdin ends next.
    let _ = writeln!(out, "{}", message.to_compact()).and_then(|()| out.flush());
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_this_computer_is_loopback() {
        for url in ["http://localhost:3000/mcp", "http://127.0.0.1/mcp", "http://[::1]:80/mcp"] {
            assert!(is_loopback(url), "{url}");
        }
        for url in ["http://localhost@example.com/", "http://localhost.example.com/", "http://10.0.0.1/", "http://127.0.0.1:1@example.com/"] {
            assert!(!is_loopback(url), "{url}");
        }
    }
}
