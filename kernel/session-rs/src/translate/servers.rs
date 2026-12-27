//! MCP servers as Claude Code, Codex and OpenCode write them, in the form of Kvist's `mcp.json`.
//!
//! The shape of a definition says whose it is, so a snippet from a server's README works as it is.
//! References to the environment stay references (`${NAME}`), listed in `inherit_env`: Kvist fills
//! them in when it starts the server, and no secret moves from the environment into a file.

use std::collections::BTreeSet;
use std::path::Path;
use std::sync::LazyLock;

use regex::Regex;

use super::Agent;
use super::skill::identifier;
use crate::error::{OpError, Result};
use crate::json::{Object, Value};

/// What a server started from another agent finds in its environment besides its own `env`: where
/// programs, the home folder and the desktop are. Nothing that can hold a secret.
const INHERITED: [&str; 23] = [
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "TMPDIR", "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR",
    "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP", "DBUS_SESSION_BUS_ADDRESS", "HYPRLAND_INSTANCE_SIGNATURE", "SWAYSOCK",
    "USERPROFILE", "APPDATA", "LOCALAPPDATA", "SYSTEMROOT", "TEMP", "TMP", "COMSPEC", "PATHEXT",
];
const MAX_NAME: usize = 32;

static THEIR_REFERENCE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\{env:([A-Za-z_][A-Za-z0-9_]*)\}").expect("a valid pattern"));
static REFERENCE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-[^}]*)?\}").expect("a valid pattern"));

pub struct Server {
    pub name: String,
    pub definition: Object,
    pub warnings: Vec<String>,
}

pub enum Outcome {
    Server(Server),
    /// Configured there and switched off.
    Off,
}

pub fn kvist_name(raw: &str) -> String {
    let name = identifier(raw, MAX_NAME);
    if name.len() < 2 { format!("mcp_{name}").trim_end_matches('_').to_string() } else { name }
}

/// Every server of a pasted document: `{"mcpServers": {...}}`, `{"mcp": {...}}`, or one definition under `name`.
pub fn of_document(name: Option<&str>, document: &Object) -> Result<Vec<Server>> {
    let table = ["mcpServers", "mcp_servers", "servers", "mcp"].iter().find_map(|key| document.get(key).and_then(Value::as_object));
    let table = table.map(|table| table.get("servers").and_then(Value::as_object).unwrap_or(table));
    let Some(table) = table else {
        let name = name.ok_or_else(|| OpError::Invalid("the server needs a name (--mcp-name)".to_string()))?;
        return match translate(name, document)? {
            Outcome::Server(server) => Ok(vec![server]),
            Outcome::Off => Err(OpError::Invalid(format!("server {name} is switched off in its definition"))),
        };
    };
    let mut servers = Vec::new();
    for (own_name, raw) in table.iter() {
        let raw = raw.as_object().ok_or_else(|| OpError::Invalid(format!("server {own_name} must be an object")))?;
        if let Outcome::Server(server) = translate(name.filter(|_| table.iter().count() == 1).unwrap_or(own_name), raw)? {
            servers.push(server);
        }
    }
    if servers.is_empty() {
        return Err(OpError::Invalid("the document names no MCP server that is switched on".to_string()));
    }
    Ok(servers)
}

pub fn translate(name: &str, raw: &Object) -> Result<Outcome> {
    if raw.get("enabled") == Some(&Value::Bool(false)) || raw.get("disabled").is_some_and(Value::is_true) {
        return Ok(Outcome::Off);
    }
    let mut draft = Draft { name, wanted: INHERITED.iter().map(|name| name.to_string()).collect(), warnings: Vec::new() };
    let mut definition = if raw.get("url").is_some() { draft.remote(raw)? } else { draft.local(raw)? };
    let description = raw.get("description").and_then(Value::as_str).unwrap_or_default();
    definition.set("description", description.into());
    for (key, what) in [
        ("cwd", "its own working folder"),
        ("enabled_tools", "the list of allowed tools"),
        ("disabled_tools", "the list of forbidden tools"),
        ("headersHelper", "the command that makes its headers"),
        ("http_headers_helper", "the command that makes its headers"),
    ] {
        if raw.get(key).is_some() {
            draft.warnings.push(format!("{key} was not carried over: Kvist has no setting for {what}."));
        }
    }
    let wanted = INHERITED.iter().map(|name| name.to_string()).filter(|_| raw.get("url").is_none());
    let named = draft.wanted.iter().filter(|name| !INHERITED.contains(&name.as_str())).cloned();
    definition.set("inherit_env", Value::Array(wanted.chain(named).map(Value::String).collect()));
    Ok(Outcome::Server(Server { name: kvist_name(name), definition, warnings: draft.warnings }))
}

struct Draft<'a> {
    name: &'a str,
    wanted: BTreeSet<String>,
    warnings: Vec<String>,
}

impl Draft<'_> {
    fn refuse<T>(&self, why: &str) -> Result<T> {
        Err(OpError::Invalid(format!("server {}: {why}", self.name)))
    }

    fn local(&mut self, raw: &Object) -> Result<Object> {
        let mut command = match raw.get("command") {
            Some(Value::String(program)) if !program.trim().is_empty() => vec![self.text(program)?],
            Some(Value::Array(parts)) if !parts.is_empty() => self.texts(parts)?,
            _ => return self.refuse("it has neither a command nor a url"),
        };
        if let Some(arguments) = raw.get("args").and_then(Value::as_array) {
            command.extend(self.texts(arguments)?);
        }
        let mut env = Object::new();
        for key in ["env", "environment"] {
            for (name, value) in raw.get(key).and_then(Value::as_object).into_iter().flat_map(Object::iter) {
                env.set(name, self.scalar(value)?.into());
            }
        }
        for item in raw.get("env_vars").and_then(Value::as_array).unwrap_or_default() {
            let name = item.as_str().or_else(|| item.as_object().and_then(|item| item.get("name")).and_then(Value::as_str));
            self.wanted.extend(name.map(str::to_string));
        }
        Ok(Object::from_pairs(vec![
            ("command".to_string(), Value::Array(command.into_iter().map(Value::String).collect())),
            ("env".to_string(), env.into()),
            // As it ran before: with the person's rights, in the project. The first attach asks and says so.
            ("sandbox".to_string(), "none".into()),
            ("network".to_string(), true.into()),
            ("workspace".to_string(), "write".into()),
        ]))
    }

    fn remote(&mut self, raw: &Object) -> Result<Object> {
        let kind = raw.get("type").and_then(Value::as_str).unwrap_or("http");
        if matches!(kind, "sse" | "ws") {
            return self.refuse(&format!("the {kind} transport is not supported, only streamable HTTP; many servers offer it at an address ending in /mcp"));
        }
        let url = match raw.get("url").and_then(Value::as_str) {
            Some(url) => self.text(url)?,
            None => return self.refuse("url must be a text"),
        };
        let mut headers = Object::new();
        for key in ["headers", "http_headers"] {
            for (name, value) in raw.get(key).and_then(Value::as_object).into_iter().flat_map(Object::iter) {
                headers.set(name, self.scalar(value)?.into());
            }
        }
        for (header, variable) in raw.get("env_http_headers").and_then(Value::as_object).into_iter().flat_map(Object::iter) {
            headers.set(header, self.text(&format!("${{{}}}", variable.as_str().unwrap_or_default()))?.into());
        }
        if let Some(variable) = raw.get("bearer_token_env_var").and_then(Value::as_str) {
            headers.set("Authorization", self.text(&format!("Bearer ${{{variable}}}"))?.into());
        }
        if headers.is_empty() {
            self.warnings.push("If this server asks to sign in through the browser (OAuth), Kvist cannot connect to it: give it a token in headers.".to_string());
        }
        Ok(Object::from_pairs(vec![("url".to_string(), url.into()), ("headers".to_string(), headers.into())]))
    }

    fn texts(&mut self, parts: &[Value]) -> Result<Vec<String>> {
        parts.iter().map(|part| self.scalar(part)).collect()
    }

    fn scalar(&mut self, value: &Value) -> Result<String> {
        match value {
            Value::String(text) => self.text(text),
            Value::Number(text) => Ok(text.clone()),
            Value::Bool(flag) => Ok(flag.to_string()),
            _ => self.refuse("commands, variables and headers must be plain texts"),
        }
    }

    /// `text` with OpenCode's references written as `${NAME}`; every name it refers to is noted.
    fn text(&mut self, text: &str) -> Result<String> {
        if text.contains("{file:") {
            return self.refuse("{file:...} is not supported; put the value into an environment variable");
        }
        let text = THEIR_REFERENCE.replace_all(text, "$${$1}").into_owned();
        self.wanted.extend(REFERENCE.captures_iter(&text).map(|found| found[1].to_string()));
        Ok(text)
    }
}

/// The user-wide servers of one agent, by their own names; a missing file has none.
pub fn configured(agent: Agent, home: &Path) -> Result<Vec<(String, Object)>> {
    let table = match agent {
        Agent::Claude => read(&super::sources::claude_config(home), super::jsonc::parse)?.and_then(|document| child(&document, "mcpServers")),
        Agent::Codex => read(&super::sources::codex_home(home).join("config.toml"), toml_value)?.and_then(|document| child(&document, "mcp_servers")),
        Agent::OpenCode => {
            let mut merged = Object::new();
            for file in super::sources::OPENCODE_CONFIGS {
                let document = read(&super::sources::opencode_home(home).join(file), super::jsonc::parse)?;
                let Some(table) = document.and_then(|document| child(&document, "mcp")) else { continue };
                let table = child(&table, "servers").unwrap_or(table);
                for (name, server) in table.as_object().into_iter().flat_map(Object::iter) {
                    merged.set(name, server.clone());
                }
            }
            Some(Value::Object(merged))
        }
    };
    let table = table.as_ref().and_then(Value::as_object);
    Ok(table.into_iter().flat_map(Object::iter).filter_map(|(name, raw)| Some((name.clone(), raw.as_object()?.clone()))).collect())
}

fn child(document: &Value, key: &str) -> Option<Value> {
    document.as_object()?.get(key).cloned()
}

fn read(path: &Path, parse: fn(&str) -> Option<Value>) -> Result<Option<Value>> {
    match std::fs::read_to_string(path) {
        Ok(text) if text.trim().is_empty() => Ok(None),
        // Not a word of the file in the message: it may hold keys.
        Ok(text) => parse(&text).map(Some).ok_or_else(|| OpError::Invalid(format!("{} cannot be parsed", path.display()))),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(error) => Err(OpError::os(&error, path)),
    }
}

fn toml_value(text: &str) -> Option<Value> {
    fn convert(value: toml::Value) -> Value {
        match value {
            toml::Value::String(text) => Value::String(text),
            toml::Value::Boolean(flag) => Value::Bool(flag),
            toml::Value::Array(items) => Value::Array(items.into_iter().map(convert).collect()),
            toml::Value::Table(table) => Value::Object(Object::from_pairs(table.into_iter().map(|(key, value)| (key, convert(value))).collect())),
            toml::Value::Integer(number) => Value::Number(number.to_string()),
            other => Value::Number(other.to_string()),
        }
    }
    text.parse::<toml::Table>().ok().map(|table| convert(toml::Value::Table(table)))
}
