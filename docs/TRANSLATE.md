# Skills and MCP servers from Claude Code, Codex and OpenCode

Kvist can use what you set up for another agent: it translates the format into its own, once or live.
Russian version: [TRANSLATE.ru.md](TRANSLATE.ru.md).

## Commands

```bash
kvist --agents-op list                                  # what the agents on this computer have
kvist --agents-op follow --from claude                  # take all of it over and keep up with changes
kvist --agents-op follow --from claude,codex,opencode
kvist --agents-op unfollow --from claude                # stop; what was installed stays

kvist --skill-op install --skill-path claude:pdf        # one skill, once
kvist --skill-op install --skill-path ./some-skill      # a downloaded skill, a folder of skills, a plugin, a command .md
kvist --mcp-op add < mcp.json                           # a definition from a server's README, as it is
```

Inside Kvist, `/skills` opens the same as a dialog; `/skills follow claude`, `/skills unfollow claude` and
`/skills install claude:pdf` do it in one line. A translated skill is also a command: `/fix-issue 42`, by the name it has in
its own agent (a built-in command or a plugin of that name wins). A skill that arrives while Kvist is open works
when typed at once, and joins the `/` menu after `/skills` or the next start. The local web page has a menu of its own without these.

On a terminal the answers are drawn for a person; pipes and `--json` get one JSON object.

## Live

`follow` translates everything now. From then on every Kvist you start with a dialog holds a small native
watcher (`kvist-session --translate watch`). It waits for the system to report a changed file, waits
0.4 s for quiet, and the new skill or server is there from the next message. On Linux, macOS and Windows nothing is polled; on the BSDs Kvist looks every
2 seconds. If your home is on a network drive, whose changes the system does not report, set `KVIST_WATCH=poll`. A Kvist that was
already open when you ran `follow` in a shell keeps up after a restart; `/skills` inside it works at once.

* An edited skill becomes a new version; the last three are kept, so `--skill-op rollback` works.
  A task that already attached it finishes with the version it had.
* A skill or server deleted there is removed here. If the whole folder is gone or a settings file
  cannot be parsed, nothing is removed.
* What you did in Kvist wins: a server of yours with the same name is left alone, a skill you uninstalled
  stays away, and `sandbox`, `workspace`, `readonly_tools` and `confirm_tools` you set survive an update.
* A server whose definition changed asks for your approval again.

Only the user-wide settings are followed. `.claude/skills` or `.mcp.json` inside a project can arrive with a cloned
repository, so they are taken only when you name them.

| Agent | Skills | Commands | MCP servers |
| --- | --- | --- | --- |
| Claude Code | `~/.claude/skills` | `~/.claude/commands` | `~/.claude.json` |
| Codex | `~/.agents/skills`, `~/.codex/skills` | `~/.codex/prompts` | `~/.codex/config.toml` |
| OpenCode | `~/.config/opencode/skills` | `~/.config/opencode/commands` | `opencode.json`, `opencode.jsonc` |

`CLAUDE_CONFIG_DIR`, `CODEX_HOME` and `XDG_CONFIG_HOME` are respected.
**Your claude.ai account.** Claude Code downloads the skills and plugins enabled there into `~/.claude/skills/synced` and
`~/.claude/plugins/synced` when it starts, signed in with that account; Kvist asks claude.ai for nothing itself. Following
Claude Code takes the skills that you or your organization made, and the skills and commands of the plugins you turned on
(not their hooks, agents or MCP servers). Anthropic's own (`pdf`, `docx`, `xlsx`, ...) are left out: their licence forbids copies outside its
services. Connectors of the account cannot be taken either, their sign-in stays with claude.ai.

## What happens to a skill

The author's text stays as it is. Before it Kvist puts a short note for the model: which tool of Kvist a
named one is (`Bash` is `run_shell`), where the files are, what `$ARGUMENTS` means, and that a `` !`command` `` line has
not been run. Names of MCP tools and `${CLAUDE_SKILL_DIR}` are rewritten in place. Scripts and
other files are copied into the agent's scratchpad when the skill is attached, so commands can run them under the
usual sandbox and approvals.

Not carried over: rights a skill gives itself (`allowed-tools`), hooks, its own model or subagent, files of a
plugin outside the skill. A link that leads out of the skill is left out, with a warning.

If Kvist already has a skill of that name, the new one gets the agent's name after it: `video_claude`.

## What happens to a server

A server runs as it ran before: with your rights, in the project, with `PATH`, `HOME` and the desktop's variables. The
dialog of the first attach says so. For a sandbox set `"sandbox": "bwrap"` in `~/.kvist/plugins/mcp.json`.

References to the environment (`${TOKEN}`, `{env:TOKEN}`, `env_vars`, `bearer_token_env_var`) stay references. They are
listed in `inherit_env`, and only variables listed there reach the server. A key written into the other agent's
file as plain text is copied into Kvist's, which only you can read.

**Remote servers** (`"url"`, streamable HTTP) work through a bridge in the same native program. Not supported: the
older SSE and WebSocket transports and the browser sign-in (OAuth); such a server needs a token in `headers`.
Also not carried over: `cwd`, `enabled_tools`, `disabled_tools`; Kvist warns about each.

## Inside

The translator, the watcher and the bridge are Rust: `kernel/session-rs/src/translate/`. There is no Python twin:
without `kvist-session` these commands say what to build. `kernel/plugins/translated.py` hands the results to the
skill registry and `mcp.json`. Raise `REVISION` in `skill.rs` when the same skill is to come out differently.
