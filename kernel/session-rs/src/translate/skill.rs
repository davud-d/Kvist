//! One skill or command file of another agent as a Kvist skill package.
//!
//! The package is instructions only: `manifest.json`, `SKILL.md` and, under `files/`, everything that
//! lay beside the original. The words of the author stay as they are. Only what could not work here is
//! rewritten (the skill's own folder, names of MCP tools), and a short note before the text says how to
//! read the rest: which tool of Kvist a named tool is, where the files are, what the placeholders mean.
//! Nothing here runs anything of the skill, and a right it gave itself (`allowed-tools`) does not come along.

use std::collections::BTreeSet;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::LazyLock;

use regex::Regex;
use sha2::{Digest, Sha256};

use super::Agent;
use super::frontmatter::{self, Document};
use crate::error::{OpError, Result};
use crate::json::{Object, Value};

/// Raise it when the same source is to come out differently: it is part of every version number, so
/// followed skills are then translated anew.
const REVISION: &str = "1";

/// Replaced with the real folder when Kvist attaches the skill (`SkillManager.render_instructions`).
pub const SKILL_DIR: &str = "${KVIST_SKILL_DIR}";
const FILES: &str = "files";

// The limits of a Kvist package (kernel/plugins/manifest.py), less the two files written here.
const MAX_FILES: usize = 1998;
const MAX_BYTES: u64 = 100 * 1024 * 1024 - 128 * 1024;
const MAX_INSTRUCTIONS: usize = 64 * 1024;
const MAX_SUMMARY: usize = 300;
const MAX_NAME: usize = 80;
const MAX_ID: usize = 32;
const RESERVED_IDS: [&str; 9] = ["mcp", "kvist", "core", "skill", "skills", "builtin", "system", "memory", "helper"];
/// `.in_use` is Claude Code's own: it notes there which of its sessions have a plugin open.
const SKIPPED: [&str; 8] = [".git", ".github", ".claude-plugin", ".in_use", "node_modules", "__pycache__", ".DS_Store", ".venv"];

const TOOLS_CLAUDE: &[(&str, &str)] = &[
    ("Bash", "run_shell"),
    ("Read", "read_file"),
    ("Write", "write_file"),
    ("Edit", "replace_in_file"),
    ("MultiEdit", "replace_in_file"),
    ("Grep", "search_code"),
    ("Glob", "find_files"),
    ("WebFetch", "fetch_url"),
    ("WebSearch", "web_search"),
    ("Task", "helper"),
    ("Agent", "helper"),
    ("AskUserQuestion", "ask_user"),
    ("Skill", "skills"),
    ("TodoWrite", "tasks"),
];
const TOOLS_CODEX: &[(&str, &str)] = &[
    ("shell", "run_shell"),
    ("shell_command", "run_shell"),
    ("exec_command", "run_shell"),
    ("apply_patch", "replace_in_file"),
    ("update_plan", "tasks"),
    ("request_user_input", "ask_user"),
    ("spawn_agent", "helper"),
];
const TOOLS_OPENCODE: &[(&str, &str)] = &[
    ("bash", "run_shell"),
    ("read", "read_file"),
    ("write", "write_file"),
    ("edit", "replace_in_file"),
    ("apply_patch", "replace_in_file"),
    ("grep", "search_code"),
    ("glob", "find_files"),
    ("webfetch", "fetch_url"),
    ("websearch", "web_search"),
    ("task", "helper"),
    ("question", "ask_user"),
    ("skill", "skills"),
    ("todowrite", "tasks"),
];

static MCP_TOOL: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\bmcp__([A-Za-z0-9._-]+?)__([A-Za-z0-9_-]*)").expect("a valid pattern"));
static ARGUMENTS: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\$ARGUMENTS\b|(?m:(?:^|[\s`(])\$[0-9]\b)").expect("a valid pattern"));
static INJECTED: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?m)(?:^|\s)!`[^`]+`|^```!").expect("a valid pattern"));
static VERSION: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^\d{1,4}\.\d{1,4}\.\d{1,6}$").expect("a valid pattern"));

pub struct Translated {
    pub id: String,
    pub name: String,
    pub summary: String,
    pub version: String,
    /// The same for the same files whichever agent they were found in.
    pub content: String,
    pub warnings: Vec<String>,
    agent: Agent,
    instructions: String,
    files: Vec<(String, PathBuf)>,
}

/// `source` is a folder with a `SKILL.md`, or a single Markdown file (a command).
pub fn translate(source: &Path, agent: Agent) -> Result<Translated> {
    let mut warnings = Vec::new();
    let (main, beside) = if source.is_dir() { folder(source, &mut warnings)? } else { (source.to_path_buf(), Vec::new()) };
    let raw = fs::read(&main).map_err(|error| OpError::os(&error, &main))?;
    if raw.len() as u64 > MAX_BYTES {
        return Err(OpError::Invalid(format!("{} is too large for a skill", main.display())));
    }
    let text = String::from_utf8(raw).map_err(|_| OpError::Invalid(format!("{} is not UTF-8 text", main.display())))?;
    let content = content_hash(&text, &beside)?;
    let read = frontmatter::parse(&text);
    if read.body.trim().is_empty() {
        return Err(OpError::Invalid(format!("{} has no instructions", main.display())));
    }

    let own_name = source.file_stem().filter(|_| !source.is_dir()).or(source.file_name()).unwrap_or_default().to_string_lossy();
    let name = one_line(if read.get("name").is_empty() { &own_name } else { read.get("name") });
    let described = one_line(&[read.get("description"), read.get("when_to_use")].join(" "));
    let (body, unknown) = in_kvists_words(&read.body);
    warnings.extend(unknown);
    let by_name_only = read.is_true("disable-model-invocation")
        || read.is_false("metadata.opencode/autoinvoke")
        || codex_wants_a_name(&beside);
    let summary = summary(&described, &name, agent, by_name_only);
    let note = note(&read, &body, agent, &described, &summary, by_name_only, !beside.is_empty());
    let mut files = beside;
    let mut instructions = format!("{note}\n---\n\n{body}");
    if instructions.len() > MAX_INSTRUCTIONS {
        // Kvist reads at most this much at once, and cutting would lose the end without a word.
        files.push(("SKILL.md".to_string(), main));
        instructions = format!("{note}\n---\n\nThe instructions are long. Read all of `{SKILL_DIR}/SKILL.md` in parts before you start.\n");
        warnings.push("The instructions are over 64 KiB, so the agent reads them from a file.".to_string());
    }
    let declared = [read.get("version"), read.get("metadata.version")].into_iter().find(|version| VERSION.is_match(version));
    let stamp = hex(&Sha256::new().chain_update(REVISION).chain_update(agent.id()).chain_update(&content).finalize());
    Ok(Translated {
        id: skill_id(&name, &own_name),
        version: format!("{}+{}", declared.unwrap_or("1.0.0"), &stamp[..12]),
        name: shortened(&name, MAX_NAME),
        summary,
        content,
        warnings,
        agent,
        instructions,
        files,
    })
}

impl Translated {
    /// Write the package into `out`, a folder that does not exist yet.
    pub fn write(&self, id: &str, out: &Path) -> Result<()> {
        let put = |relative: &str, bytes: &[u8]| -> Result<()> {
            let target = out.join(relative);
            let parent = target.parent().unwrap_or(out);
            fs::create_dir_all(parent).map_err(|error| OpError::os(&error, parent))?;
            fs::write(&target, bytes).map_err(|error| OpError::os(&error, &target))
        };
        fs::create_dir(out).map_err(|error| OpError::os(&error, out))?;
        put("manifest.json", self.manifest(id).to_indented().as_bytes())?;
        put("SKILL.md", self.instructions.as_bytes())?;
        for (relative, path) in &self.files {
            let bytes = fs::read(path).map_err(|error| OpError::os(&error, path))?;
            put(&format!("{FILES}/{relative}"), &bytes)?;
        }
        Ok(())
    }

    fn manifest(&self, id: &str) -> Value {
        let english = |text: &str| Value::Object(Object::from_pairs(vec![("en".to_string(), text.into())]));
        Value::Object(Object::from_pairs(vec![
            ("manifest_version".to_string(), Value::from(1i64)),
            ("id".to_string(), id.into()),
            ("version".to_string(), self.version.as_str().into()),
            ("plugin_api".to_string(), Value::from(1i64)),
            ("kind".to_string(), "instructions".into()),
            ("name".to_string(), english(&self.name)),
            ("summary".to_string(), english(&self.summary)),
            ("instructions".to_string(), "SKILL.md".into()),
            ("source".to_string(), Object::from_pairs(vec![("origin".to_string(), self.agent.label().into())]).into()),
        ]))
    }
}

/// The skill's main file and everything beside it as (path in the skill, path on disk), in order.
fn folder(root: &Path, warnings: &mut Vec<String>) -> Result<(PathBuf, Vec<(String, PathBuf)>)> {
    let root = fs::canonicalize(root).map_err(|error| OpError::os(&error, root))?;
    let mut main = None;
    let mut files = Vec::new();
    let mut total = 0;
    let mut pending = vec![root.clone()];
    while let Some(current) = pending.pop() {
        for entry in fs::read_dir(&current).map_err(|error| OpError::os(&error, &current))? {
            let path = entry.map_err(|error| OpError::os(&error, &current))?.path();
            let name = path.file_name().unwrap_or_default().to_string_lossy().into_owned();
            if SKIPPED.contains(&name.as_str()) {
                continue;
            }
            let relative = path.strip_prefix(&root).unwrap_or(&path).components().map(|part| part.as_os_str().to_string_lossy()).collect::<Vec<_>>().join("/");
            let Some(info) = inside(&root, &path) else {
                warnings.push(format!("{relative} was left out: it is a link that leads out of the skill, or cannot be read."));
                continue;
            };
            if info.is_dir() {
                // A linked folder could lead back up; what it holds is in the skill under its own name.
                if !path.is_symlink() {
                    pending.push(path);
                }
                continue;
            }
            if !info.is_file() {
                continue;
            }
            if current == root && name.eq_ignore_ascii_case("SKILL.md") {
                main = Some(path);
                continue;
            }
            total += info.len();
            files.push((relative, path));
            if files.len() > MAX_FILES || total > MAX_BYTES {
                return Err(OpError::Invalid(format!("the skill is larger than Kvist installs ({MAX_FILES} files, 100 MiB)")));
            }
        }
    }
    files.sort();
    let main = main.ok_or_else(|| OpError::Invalid(format!("{} has no SKILL.md", root.display())))?;
    Ok((main, files))
}

/// What `path` is, unless it leads out of `root`: a link to a private file must not be copied along.
fn inside(root: &Path, path: &Path) -> Option<fs::Metadata> {
    let real = fs::canonicalize(path).ok()?;
    real.starts_with(root).then(|| fs::metadata(real).ok()).flatten()
}

fn content_hash(main: &str, files: &[(String, PathBuf)]) -> Result<String> {
    let mut whole = Sha256::new().chain_update(Sha256::digest(main));
    for (relative, path) in files {
        let bytes = fs::read(path).map_err(|error| OpError::os(&error, path))?;
        whole.update(relative.as_bytes());
        whole.update([0]);
        whole.update(Sha256::digest(&bytes));
    }
    Ok(hex(&whole.finalize()))
}

pub fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}

/// `agents/openai.yaml` may say that Codex uses the skill only when it is named.
fn codex_wants_a_name(files: &[(String, PathBuf)]) -> bool {
    let Some((_, path)) = files.iter().find(|(relative, _)| relative == "agents/openai.yaml") else { return false };
    let text = fs::read_to_string(path).unwrap_or_default();
    frontmatter::parse(&format!("---\n{text}\n---\n")).is_false("policy.allow_implicit_invocation")
}

/// The body with this skill's folder and MCP tools named as Kvist names them, and what stays unresolved.
fn in_kvists_words(body: &str) -> (String, Option<String>) {
    let body = body.replace("${CLAUDE_SKILL_DIR}", SKILL_DIR).replace("$CLAUDE_SKILL_DIR", SKILL_DIR);
    let body = MCP_TOOL.replace_all(&body, |found: &regex::Captures| format!("mcp__{}__{}", super::servers::kvist_name(&found[1]), tool_part(&found[2])));
    let unknown = body.contains("CLAUDE_PLUGIN_ROOT").then(|| "It uses files of the plugin it came with (CLAUDE_PLUGIN_ROOT), which are not in the skill.".to_string());
    (body.into_owned(), unknown)
}

/// `wire_tool_name` of kernel/plugins/mcp.py; a trailing "_" stays, it may stand before a "*".
fn tool_part(tool: &str) -> String {
    tool.to_lowercase().chars().map(|c| if c.is_ascii_alphanumeric() { c } else { '_' }).take(40).collect()
}

fn summary(described: &str, name: &str, agent: Agent, by_name_only: bool) -> String {
    let text = if described.is_empty() { format!("{name}, from {}", agent.label()) } else { described.to_string() };
    let text = if by_name_only { format!("Only when the person names it. {text}") } else { text };
    shortened(&text, MAX_SUMMARY)
}

/// How to read a text written for another agent. The model gets it before the text.
fn note(read: &Document, body: &str, agent: Agent, described: &str, summary: &str, by_name_only: bool, has_files: bool) -> String {
    let mut lines = vec![format!("This skill was written for {}. The text below is its author's; read it this way in Kvist:\n", agent.label())];
    if by_name_only {
        lines.push("- Use it only when the person asked for it by name.".to_string());
    }
    if !summary.ends_with(described) {
        lines.push(format!("- When to use it: {described}"));
    }
    if has_files {
        lines.push(format!("- Its files are in `{SKILL_DIR}`, a copy to read and run. Relative paths in the text start there, not in the project; write the full path in commands."));
    }
    let named = named_tools(&format!("{} {body}", read.get("allowed-tools")), agent.tools());
    if !named.is_empty() {
        lines.push(format!("- Tools have other names here: {}.", named.join(", ")));
    }
    if body.contains("mcp__") {
        lines.push("- The tools named `mcp__<server>__<tool>` appear after you attach `mcp:<server>` with `skills`.".to_string());
    }
    if ARGUMENTS.is_match(body) {
        lines.push("- `$ARGUMENTS` stands for what the person asked this skill to do; `$0`, `$1`, ... for single words of it.".to_string());
    }
    if INJECTED.is_match(body) {
        lines.push("- A command written as `` !`command` `` (or in a block marked ```` ```! ````) has not been run: run it yourself first and read its output in that place.".to_string());
    }
    lines.push(String::new());
    lines.join("\n")
}

/// The agent's tools the text names as tools: many are ordinary words ("Read", "task") otherwise.
fn named_tools(text: &str, tools: &[(&str, &str)]) -> Vec<String> {
    let mut found = BTreeSet::new();
    for (theirs, ours) in tools {
        let forms = [format!("`{theirs}`"), format!("{theirs}("), format!("{theirs} tool")];
        let as_tool = forms.iter().any(|form| {
            text.match_indices(form.as_str()).any(|(at, _)| !text[..at].ends_with(|c: char| c.is_alphanumeric() || c == '_' || c == '.'))
        });
        if as_tool {
            found.insert(format!("`{theirs}` is `{ours}`"));
        }
    }
    found.into_iter().collect()
}

fn one_line(text: &str) -> String {
    text.split_whitespace().collect::<Vec<_>>().join(" ").chars().filter(|c| !c.is_control()).collect()
}

/// `text` within `limit` characters, cut between words.
fn shortened(text: &str, limit: usize) -> String {
    if text.chars().count() <= limit {
        return text.to_string();
    }
    let cut: String = text.chars().take(limit - 1).collect();
    let end = cut.rfind(' ').filter(|end| *end > cut.len() / 2).unwrap_or(cut.len());
    format!("{}…", cut[..end].trim_end_matches([' ', ',', ';', ':']))
}

fn skill_id(name: &str, own_name: &str) -> String {
    let id = [name, own_name].into_iter().map(|text| identifier(text, MAX_ID)).find(|id| id.len() >= 2);
    match id {
        Some(id) if RESERVED_IDS.contains(&id.as_str()) => format!("{id}_skill"),
        Some(id) => id,
        // A name with no Latin letter at all.
        None => format!("skill_{}", &hex(&Sha256::digest(name))[..8]),
    }
}

/// Lowercase Latin letters, digits and single underscores, starting with a letter; may come out empty.
pub fn identifier(text: &str, limit: usize) -> String {
    let words: String = text.to_lowercase().chars().map(|c| if c.is_ascii_alphanumeric() { c } else { ' ' }).collect();
    let joined = words.split_whitespace().collect::<Vec<_>>().join("_");
    let joined = if joined.starts_with(|c: char| c.is_ascii_digit()) { format!("s_{joined}") } else { joined };
    joined.chars().take(limit).collect::<String>().trim_end_matches('_').to_string()
}

impl Agent {
    fn tools(self) -> &'static [(&'static str, &'static str)] {
        match self {
            Agent::Claude => TOOLS_CLAUDE,
            Agent::Codex => TOOLS_CODEX,
            Agent::OpenCode => TOOLS_OPENCODE,
        }
    }
}
