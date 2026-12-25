// Derived from OpenAI Codex, codex-rs/tui/src/slash_command.rs (rust-v0.57.0),
// Apache-2.0. Modified for Kvist: Codex's commands are a fixed enum; Kvist's
// come from the core's `manifest` at run time (docs/UI_API.md §7, §8c), plus
// the few this interface answers itself.

use crate::strings::strings;

/// Who carries a command out.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SlashKind {
    /// Sent to the core as a `command` message; the core opens its own dialogs.
    Core,
    /// A plain plugin: the typed line goes to the core as an ordinary goal.
    Plugin,
    /// Answered by this interface.
    Local(LocalCommand),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum LocalCommand {
    Quit,
    /// Pick another of Kvist's interfaces (the launcher starts it).
    Tui,
    /// The list of every session.
    Agents,
}

/// A command that can be invoked by starting a message with a leading slash.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SlashCommand {
    pub name: String,
    pub description: String,
    pub aliases: Vec<String>,
    pub kind: SlashKind,
}

impl SlashCommand {
    /// Command string without the leading '/'.
    pub fn command(&self) -> &str {
        &self.name
    }

    pub fn description(&self) -> &str {
        &self.description
    }

    pub fn answers_to(&self, name: &str) -> bool {
        self.name.eq_ignore_ascii_case(name) || self.aliases.iter().any(|a| a.eq_ignore_ascii_case(name))
    }
}

fn local(name: &str, aliases: &[&str], description: &str, command: LocalCommand) -> SlashCommand {
    SlashCommand {
        name: name.to_string(),
        description: description.to_string(),
        aliases: aliases.iter().map(|a| a.to_string()).collect(),
        kind: SlashKind::Local(command),
    }
}

/// The commands this interface answers itself, whatever the core lists.
pub fn local_commands() -> Vec<SlashCommand> {
    let s = strings();
    vec![
        local("agents", &[], s.cmd_agents, LocalCommand::Agents),
        local("tui", &[], s.cmd_tui, LocalCommand::Tui),
        local("quit", &["exit", "bye"], s.cmd_quit, LocalCommand::Quit),
    ]
}

/// The manifest's `slash_commands` the core serves (`via: "core"`), then this
/// interface's own, then the `plugin_commands`; a core command with a local
/// name is left out, since the local one answers it. Descriptions start in
/// lower case, as Codex writes them.
pub fn from_manifest(manifest: &serde_json::Value) -> Vec<SlashCommand> {
    let local = local_commands();
    let mut commands = Vec::new();
    let text = |entry: &serde_json::Value, key: &str| entry.get(key).and_then(|v| v.as_str()).unwrap_or("").to_string();
    let entries = |key: &str| manifest.get(key).and_then(|v| v.as_array()).cloned().unwrap_or_default();
    let taken = |commands: &[SlashCommand], name: &str| {
        local.iter().chain(commands).any(|c| c.answers_to(name))
    };
    for entry in entries("slash_commands") {
        let name = text(&entry, "name");
        // "goal": the core expands the line itself, so it goes as a request, the way a plugin's does.
        let kind = match entry.get("via").and_then(|v| v.as_str()) {
            Some("core") => SlashKind::Core,
            Some("goal") => SlashKind::Plugin,
            _ => continue,
        };
        if name.is_empty() || taken(&commands, &name) {
            continue;
        }
        let aliases = entry
            .get("aliases")
            .and_then(|v| v.as_array())
            .map(|list| list.iter().filter_map(|a| a.as_str().map(str::to_string)).collect())
            .unwrap_or_default();
        let description = lower_first(&text(&entry, "description"));
        commands.push(SlashCommand { name, description, aliases, kind });
    }
    commands.extend(local.iter().cloned());
    for entry in entries("plugin_commands") {
        let name = text(&entry, "name");
        if name.is_empty() || taken(&commands, &name) {
            continue;
        }
        let description = lower_first(&text(&entry, "description"));
        commands.push(SlashCommand { name, description, aliases: Vec::new(), kind: SlashKind::Plugin });
    }
    for item in entries("mentions") {
        if let Some(name) = item.as_str().filter(|s| s.starts_with('@')) {
            commands.push(SlashCommand { name: name.into(), description: String::new(), aliases: vec![], kind: SlashKind::Plugin });
        }
    }
    commands
}

/// "Start a new session" → "start a new session"; "API key…" stays.
fn lower_first(text: &str) -> String {
    let mut chars = text.chars();
    let (Some(first), second) = (chars.next(), chars.next()) else {
        return text.to_string();
    };
    if second.is_some_and(char::is_uppercase) {
        return text.to_string();
    }
    first.to_lowercase().chain(text.chars().skip(1)).collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn only_commands_the_core_serves_are_offered_and_local_names_win() {
        let manifest = json!({
            "slash_commands": [
                {"name": "role", "description": "Choose a role", "via": "core"},
                {"name": "food", "description": "Order food", "via": "goal"},
                {"name": "theme", "description": "Classic Legacy only"},
                {"name": "quit", "description": "core quit", "via": "core"},
                {"name": "session", "description": "Sessions", "aliases": ["sessions"], "via": "core"}
            ],
            "plugin_commands": [{"name": "deploy", "description": "Ship it", "path": "/p/deploy.md"}]
        });
        let commands = from_manifest(&manifest);
        let names: Vec<&str> = commands.iter().map(|c| c.name.as_str()).collect();
        assert_eq!(names, ["role", "food", "session", "agents", "tui", "quit", "deploy"]);
        assert_eq!(commands[1].kind, SlashKind::Plugin, "the core expands it, so it goes as a request");
        assert_eq!(commands[5].kind, SlashKind::Local(LocalCommand::Quit));
        assert!(commands[2].answers_to("sessions"));
        assert_eq!(commands[6].kind, SlashKind::Plugin);
        assert_eq!(commands[0].description, "choose a role");
    }

    #[test]
    fn only_a_capital_that_starts_a_word_is_lowered() {
        assert_eq!(lower_first("Start a new session"), "start a new session");
        assert_eq!(lower_first("API pacing"), "API pacing");
        assert_eq!(lower_first("Выбрать модель"), "выбрать модель");
        assert_eq!(lower_first(""), "");
    }
}
