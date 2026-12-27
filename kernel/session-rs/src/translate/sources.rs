//! Where Claude Code, Codex and OpenCode keep what a person set up for all their projects.
//!
//! Only these user-wide places are looked at. What lies in a project (`.claude/skills`, `.mcp.json`)
//! can come with a cloned repository, so it is translated only when the person names it.

use std::path::{Path, PathBuf};

use super::skill::{self, Translated};
use super::{Agent, servers};
use crate::json::{Object, Value};

pub const OPENCODE_CONFIGS: [&str; 3] = ["config.json", "opencode.json", "opencode.jsonc"];
/// Where Claude Code puts the skills of the person's claude.ai account, one folder an account (`account_skills`).
const ACCOUNT_SKILLS: &str = "synced";
/// Folders that only group skills may stand above them.
const DEPTH: usize = 3;

fn from_env(name: &str) -> Option<PathBuf> {
    std::env::var_os(name).filter(|value| !value.is_empty()).map(PathBuf::from)
}

pub fn claude_home(home: &Path) -> PathBuf {
    from_env("CLAUDE_CONFIG_DIR").unwrap_or_else(|| home.join(".claude"))
}

pub fn claude_config(home: &Path) -> PathBuf {
    from_env("CLAUDE_CONFIG_DIR").unwrap_or_else(|| home.to_path_buf()).join(".claude.json")
}

pub fn codex_home(home: &Path) -> PathBuf {
    from_env("CODEX_HOME").unwrap_or_else(|| home.join(".codex"))
}

pub fn opencode_home(home: &Path) -> PathBuf {
    from_env("XDG_CONFIG_HOME").unwrap_or_else(|| home.join(".config")).join("opencode")
}

pub fn skill_roots(agent: Agent, home: &Path) -> Vec<PathBuf> {
    match agent {
        Agent::Claude => vec![claude_home(home).join("skills")],
        Agent::Codex => vec![home.join(".agents").join("skills"), codex_home(home).join("skills")],
        Agent::OpenCode => vec![opencode_home(home).join("skills"), opencode_home(home).join("skill")],
    }
}

/// Slash commands: one Markdown file each. Every agent now treats them as skills of one file.
pub fn command_roots(agent: Agent, home: &Path) -> Vec<PathBuf> {
    match agent {
        Agent::Claude => vec![claude_home(home).join("commands")],
        Agent::Codex => vec![codex_home(home).join("prompts")],
        Agent::OpenCode => vec![opencode_home(home).join("commands"), opencode_home(home).join("command")],
    }
}

pub fn config_files(agent: Agent, home: &Path) -> Vec<PathBuf> {
    match agent {
        Agent::Claude => vec![claude_config(home)],
        Agent::Codex => vec![codex_home(home).join("config.toml")],
        Agent::OpenCode => OPENCODE_CONFIGS.iter().map(|file| opencode_home(home).join(file)).collect(),
    }
}

/// Every skill folder and command file of `agent`.
pub fn skills(agent: Agent, home: &Path) -> Vec<PathBuf> {
    let mut found = Vec::new();
    for root in skill_roots(agent, home) {
        collect(&root, DEPTH, true, &mut found);
    }
    for root in command_roots(agent, home) {
        collect(&root, DEPTH, false, &mut found);
    }
    if agent == Agent::Claude {
        found.extend(account_skills(home).skills);
    }
    found
}

#[derive(Default)]
struct Account {
    skills: Vec<PathBuf>,
    /// How many of the account's skills are Anthropic's own.
    of_anthropic: usize,
    unreadable: bool,
}

/// The skills of the person's claude.ai account that they or their organization made. Anthropic's own come
/// under a licence that forbids copies outside its services, so what is not plainly somebody else's stays out.
fn account_skills(home: &Path) -> Account {
    let mut account = Account::default();
    // An account may have plugins and no skills of its own.
    let folders = std::fs::read_dir(claude_home(home).join("skills").join(ACCOUNT_SKILLS)).into_iter().flatten();
    for folder in folders.flatten().map(|entry| entry.path()).filter(|path| path.is_dir()) {
        let listed = std::fs::read_to_string(folder.join("manifest.json")).ok().and_then(|text| crate::json::parse(&text));
        let Some(listed) = listed.as_ref().and_then(Value::as_object).and_then(|listed| listed.get("skills")).and_then(Value::as_array) else {
            account.unreadable = true;
            continue;
        };
        for row in listed.iter().filter_map(Value::as_object) {
            let text = |key: &str| row.get(key).and_then(Value::as_str).unwrap_or_default();
            if text("source").is_empty() || text("source").starts_with("anthropic") || text("creatorType") == "anthropic" {
                account.of_anthropic += 1;
                continue;
            }
            let plain = Path::new(text("name")).components().count() == 1 && !text("name").starts_with('.');
            let skill = folder.join(text("name"));
            if plain && is_skill(&skill) {
                account.skills.push(skill);
            }
        }
    }
    account_plugins(home, &mut account);
    account.skills.sort();
    account
}

/// The skills and commands of the plugins turned on for the account, which Claude Code keeps apart from its skills.
fn account_plugins(home: &Path, account: &mut Account) {
    let Ok(folders) = std::fs::read_dir(account_plugins_root(home)) else { return };
    let settings = read_object(&claude_home(home).join("settings.json"));
    let switched_off = |name: &str| {
        let switches = settings.as_ref().and_then(|settings| settings.get("enabledPlugins")).and_then(Value::as_object);
        switches.and_then(|switches| switches.get(&format!("{name}@{ACCOUNT_SKILLS}"))) == Some(&Value::Bool(false))
    };
    for folder in folders.flatten().map(|entry| entry.path()).filter(|path| path.is_dir()) {
        let listed = read_object(&folder.join("manifest.json"));
        let Some(listed) = listed.as_ref().and_then(|listed| listed.get("plugins")).and_then(Value::as_array) else {
            account.unreadable = true;
            continue;
        };
        for row in listed.iter().filter_map(Value::as_object) {
            let name = row.get("name").and_then(Value::as_str).unwrap_or_default();
            if name.is_empty() || name.starts_with('.') || Path::new(name).components().count() != 1 {
                continue;
            }
            // A new upload goes beside the old one, which sessions may still have open: "name", "name~g2", ...
            let generation = row.get("generation").and_then(Value::as_int).unwrap_or(1);
            let plugin = folder.join(if generation > 1 { format!("{name}~g{generation}") } else { name.to_string() });
            let own = read_object(&plugin.join(".claude-plugin").join("plugin.json"));
            let own_name = own.as_ref().and_then(|own| own.get("name")).and_then(Value::as_str).unwrap_or(name);
            if !switched_off(own_name) {
                take_plugin(&plugin, account);
            }
        }
    }
}

fn take_plugin(plugin: &Path, account: &mut Account) {
    let mut found = Vec::new();
    if is_skill(plugin) {
        found.push(plugin.to_path_buf());
    } else {
        collect(&plugin.join("skills"), DEPTH, true, &mut found);
    }
    collect(&plugin.join("commands"), DEPTH, false, &mut found);
    for skill in found {
        if stays_in_the_services(plugin) || stays_in_the_services(&skill) {
            account.of_anthropic += 1;
        } else {
            account.skills.push(skill);
        }
    }
}

/// Whether the licence in `folder` is the one Anthropic gives its own skills, which allows no copy elsewhere.
fn stays_in_the_services(folder: &Path) -> bool {
    ["LICENSE", "LICENSE.txt", "LICENSE.md"].iter().any(|file| {
        std::fs::read_to_string(folder.join(file)).is_ok_and(|text| text.split_whitespace().collect::<Vec<_>>().join(" ").contains("materials outside the Services"))
    })
}

fn read_object(path: &Path) -> Option<Object> {
    let text = std::fs::read_to_string(path).ok()?;
    crate::json::parse(&text)?.as_object().cloned()
}

fn account_plugins_root(home: &Path) -> PathBuf {
    claude_home(home).join("plugins").join(ACCOUNT_SKILLS)
}

/// What changes when Claude Code has synced the account's plugins: the list in each account's folder.
pub fn account_lists(home: &Path) -> Vec<PathBuf> {
    let root = account_plugins_root(home);
    let folders = std::fs::read_dir(&root).into_iter().flatten().flatten().map(|entry| entry.path()).filter(|path| path.is_dir());
    folders.map(|folder| folder.join("manifest.json")).chain([root.clone()]).collect()
}

fn collect(folder: &Path, depth: usize, of_folders: bool, found: &mut Vec<PathBuf>) {
    let Ok(entries) = std::fs::read_dir(folder) else { return };
    let mut paths: Vec<PathBuf> = entries.flatten().map(|entry| entry.path()).collect();
    paths.sort();
    for path in paths {
        let name = path.file_name().unwrap_or_default().to_string_lossy().into_owned();
        if name.starts_with('.') || name == "node_modules" || (of_folders && name.eq_ignore_ascii_case(ACCOUNT_SKILLS)) {
            continue;
        }
        if path.is_dir() {
            if of_folders && is_skill(&path) {
                found.push(path);
            } else if depth > 1 {
                collect(&path, depth - 1, of_folders, found);
            }
        } else if !of_folders && path.extension().is_some_and(|extension| extension == "md") {
            found.push(path);
        }
    }
}

pub fn is_skill(folder: &Path) -> bool {
    std::fs::read_dir(folder).is_ok_and(|entries| {
        entries.flatten().any(|entry| entry.file_name().to_string_lossy().eq_ignore_ascii_case("SKILL.md") && entry.path().is_file())
    })
}

/// What the agents have now, as Kvist would hold it: `{"skills": [...], "servers": [...], "problems": [...], "present": [...]}`.
pub fn scan(agents: &[Agent], home: &Path) -> Object {
    let mut skills = Vec::new();
    let mut found_servers = Vec::new();
    let mut problems = Vec::new();
    let mut present = Vec::new();
    let account = if agents.contains(&Agent::Claude) { account_skills(home) } else { Account::default() };
    for agent in agents {
        let problem = |what: String, error: &str| Value::Object(texts(&[("agent", agent.id()), ("source", &what), ("error", error)]));
        // A folder that is gone as a whole (an unmounted home) is not a person who deleted every skill.
        if skill_roots(*agent, home).iter().chain(&command_roots(*agent, home)).any(|root| root.is_dir()) && !(*agent == Agent::Claude && account.unreadable) {
            present.push(Value::from(agent.id()));
        }
        for source in self::skills(*agent, home) {
            match skill::translate(&source, *agent) {
                Ok(translated) => skills.push(described(&translated, *agent, &source)),
                Err(error) => problems.push(problem(source.display().to_string(), error.message())),
            }
        }
        match servers::configured(*agent, home) {
            Ok(configured) => {
                for (name, raw) in configured {
                    match servers::translate(&name, &raw) {
                        Ok(servers::Outcome::Server(server)) => {
                            let mut row = server_row(&server);
                            row.set("agent", agent.id().into());
                            found_servers.push(Value::Object(row));
                        }
                        Ok(servers::Outcome::Off) => {}
                        Err(error) => problems.push(problem(format!("mcp:{}", servers::kvist_name(&name)), error.message())),
                    }
                }
            }
            Err(error) => {
                let mut unread = texts(&[("agent", agent.id()), ("source", "mcp"), ("error", error.message())]);
                unread.set("servers_unknown", true.into());
                problems.push(Value::Object(unread));
            }
        }
    }
    Object::from_pairs(vec![
        ("ok".to_string(), true.into()),
        ("skills".to_string(), Value::Array(skills)),
        ("servers".to_string(), Value::Array(found_servers)),
        ("problems".to_string(), Value::Array(problems)),
        ("present".to_string(), Value::Array(present)),
        ("account_skipped".to_string(), account.of_anthropic.into()),
    ])
}

fn texts(pairs: &[(&str, &str)]) -> Object {
    Object::from_pairs(pairs.iter().map(|(key, text)| (key.to_string(), Value::from(*text))).collect())
}

pub fn described(translated: &Translated, agent: Agent, source: &Path) -> Value {
    let mut row = texts(&[
        ("agent", agent.id()),
        ("id", &translated.id),
        ("name", &translated.name),
        ("summary", &translated.summary),
        ("version", &translated.version),
        ("content", &translated.content),
        ("source", &source.to_string_lossy()),
    ]);
    row.set("warnings", warnings(&translated.warnings));
    Value::Object(row)
}

pub fn server_row(server: &servers::Server) -> Object {
    let mut row = texts(&[("name", &server.name)]);
    row.set("definition", server.definition.clone().into());
    row.set("warnings", warnings(&server.warnings));
    row
}

fn warnings(lines: &[String]) -> Value {
    Value::Array(lines.iter().map(|line| Value::from(line.as_str())).collect())
}
