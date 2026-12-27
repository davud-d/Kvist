//! Skills and MCP servers of Claude Code, Codex and OpenCode in Kvist's own format (docs/TRANSLATE.md).
//!
//! `--translate scan --from claude,codex` prints what those agents have, translated;
//! `--translate skill --source <path> --out <folder> [--agent <id>] [--id <id>]` writes one package;
//! `--translate server [--name <name>]` turns a definition on stdin into Kvist's;
//! `--translate watch --from ...` prints the scan again whenever it changes (`watch.rs`);
//! `--mcp-bridge` carries a remote server's HTTP to the stdio Kvist speaks (`bridge.rs`).
//!
//! It only reads, and writes only the folder it is given. The core (`kernel/plugins/translated.py`)
//! installs the result through the same registry as any other package. There is no Python twin.

pub mod bridge;
mod frontmatter;
mod jsonc;
mod servers;
mod skill;
mod sources;
mod watch;

use std::path::{Path, PathBuf};
use std::process::ExitCode;

use crate::error::{OpError, Result};
use crate::json::{Object, Value};
use crate::sys;

#[derive(Clone, Copy, PartialEq)]
pub enum Agent {
    Claude,
    Codex,
    OpenCode,
}

impl Agent {
    const ALL: [Agent; 3] = [Agent::Claude, Agent::Codex, Agent::OpenCode];

    pub fn id(self) -> &'static str {
        match self {
            Agent::Claude => "claude",
            Agent::Codex => "codex",
            Agent::OpenCode => "opencode",
        }
    }

    pub fn label(self) -> &'static str {
        match self {
            Agent::Claude => "Claude Code",
            Agent::Codex => "Codex",
            Agent::OpenCode => "OpenCode",
        }
    }

    fn named(id: &str) -> Result<Agent> {
        Agent::ALL.into_iter().find(|agent| agent.id() == id).ok_or_else(|| OpError::Invalid(format!("unknown agent {id}: claude, codex or opencode")))
    }

    /// Whose skill a path holds. The format is one for all three, so this only decides whose tool names it uses.
    fn of_path(source: &Path) -> Agent {
        let within = |name: &str| source.components().any(|part| part.as_os_str() == name);
        if within(".opencode") || within("opencode") {
            Agent::OpenCode
        } else if within(".codex") || within(".agents") || source.join("agents/openai.yaml").is_file() {
            Agent::Codex
        } else {
            Agent::Claude
        }
    }
}

#[derive(Default)]
struct Options {
    from: Vec<Agent>,
    agent: Option<Agent>,
    source: Option<PathBuf>,
    out: Option<PathBuf>,
    id: Option<String>,
    name: Option<String>,
}

impl Options {
    fn parse(arguments: &[String]) -> Result<Options> {
        let mut options = Options::default();
        let mut rest = arguments.iter();
        while let Some(flag) = rest.next() {
            let value = rest.next().ok_or_else(|| OpError::Invalid(format!("argument {flag}: expected one argument")))?;
            match flag.as_str() {
                "--from" => options.from = value.split(',').map(Agent::named).collect::<Result<_>>()?,
                "--agent" => options.agent = Some(Agent::named(value)?),
                "--source" => options.source = Some(value.into()),
                "--out" => options.out = Some(value.into()),
                "--id" => options.id = Some(value.clone()),
                "--name" => options.name = Some(value.clone()),
                _ => return Err(OpError::Invalid(format!("unrecognized arguments: {flag}"))),
            }
        }
        Ok(options)
    }
}

pub fn run(arguments: &[String], standard_input: fn() -> String) -> ExitCode {
    let (answer, code) = match serve(arguments, standard_input) {
        Ok(Some(answer)) => (answer, ExitCode::SUCCESS),
        Ok(None) => return ExitCode::SUCCESS,
        Err(error) => {
            let failure = vec![("ok".to_string(), Value::Bool(false)), ("error".to_string(), error.message().into())];
            (Object::from_pairs(failure), ExitCode::FAILURE)
        }
    };
    println!("{}", Value::Object(answer).to_compact());
    code
}

fn serve(arguments: &[String], standard_input: fn() -> String) -> Result<Option<Object>> {
    let missing = |what: &str| OpError::Invalid(format!("--translate needs {what}"));
    let (op, rest) = arguments.split_first().ok_or_else(|| missing("scan, skill, server or watch"))?;
    let options = Options::parse(rest)?;
    let home = || sys::home_directory().ok_or_else(|| missing("a home folder"));
    match op.as_str() {
        "scan" => Ok(Some(sources::scan(&options.from, &home()?))),
        "watch" => watch::run(&options.from, &home()?).map(|()| None),
        "skill" => {
            let source = options.source.ok_or_else(|| missing("--source"))?;
            let agent = options.agent.unwrap_or_else(|| Agent::of_path(&source));
            let translated = skill::translate(&source, agent)?;
            let id = options.id.as_deref().unwrap_or(&translated.id);
            translated.write(id, &options.out.ok_or_else(|| missing("--out"))?)?;
            let mut answer = Object::from_pairs(vec![("ok".to_string(), true.into())]);
            answer.set("skill", sources::described(&translated, agent, &source));
            Ok(Some(answer))
        }
        "server" => {
            let document = jsonc::parse(&standard_input());
            let document = document.as_ref().and_then(Value::as_object).ok_or_else(|| OpError::Invalid("the payload must be a JSON object".to_string()))?;
            let servers = servers::of_document(options.name.as_deref(), document)?;
            let rows = servers.iter().map(|server| Value::Object(sources::server_row(server))).collect();
            Ok(Some(Object::from_pairs(vec![("ok".to_string(), true.into()), ("servers".to_string(), Value::Array(rows))])))
        }
        _ => Err(missing("scan, skill, server or watch")),
    }
}
