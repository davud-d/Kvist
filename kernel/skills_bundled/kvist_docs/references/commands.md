# Commands, keys and flags

Type `/` in the input to see the list; `/commands` prints it. Only the commands below
exist; do not invent subcommands. Some interfaces offer a few more of their own.

## Slash commands

| Command | Effect |
| --- | --- |
| `/help` (`/about`, `/info`) | Information and platform support (keys in Ink interfaces) |
| `/commands` (`/cmds`) | All commands |
| `/new` | Start a new session; the old one stays reachable through `/session` |
| `/session` | Create, switch or delete saved sessions |
| `/resume` | Continue the latest interrupted run from its checkpoint |
| `/export` (`/import`) | Import sessions from Claude Code, Codex, OpenCode, Cursor, Qwen Code, Continue, Aider |
| `/provider` | Switch or configure the provider |
| `/change-api` (`/apikey`) | Replace the key of the current provider (reauthorizes ChatGPT) |
| `/models` | Choose the fast and smart models |
| `/settings-api` | Request pacing, timeouts, retries, fallbacks, catalog loading |
| `/del-provider` | Delete the active custom provider |
| `/full-reset` | Wipe all saved providers and keys |
| `/role` | `auto`, `coder`, `reader`, `devops`, `chat` (and `universal`) |
| `/effort` | Reasoning effort: `false`, `low`, `medium`, `high`, `xhigh`, `max`, `persistent` |
| `/style` | Agent style (the chat style follows it) |
| `/web-search-provider` | Tavily, Brave or SearXNG for `web_search`, and its key |
| `/strime` | Toggle streaming for the active custom provider |
| `/headers` | Extra HTTP headers the provider's gateway requires: `/headers set <Name> <value>` (`{session}` = this conversation's id), `/headers remove <Name>`, `/headers clear`; bare shows names |
| `/verbose true|false` | Verbose runtime output |
| `/tui` | Choose the terminal interface for the next launch |
| `/changes` | What the agent changed, across sessions |
| `/diff` | Changes recorded in this session |
| `/revert` | Undo the agent's file changes: the last request's, or all of them |
| `/context` | Context size of the model and how much is used |
| `/status` | Session, role, provider, models, execution mode |
| `/permissions` | Show project permission rules and the auto mode state |
| `/permissions allow\|host\|ask\|deny\|remove <command start>` | Edit the rules; `host` runs the command outside the sandbox; `npm run *` covers every `npm run …`, a lone `*` is refused for allow and host |
| `/permissions check <command>` | Explain a command's decision (does not run it) |
| `/permissions auto on\|off` | Auto mode: a second model answers approval questions (not safe) |
| `/memory` | `page` (how the person likes to work), `undo [id]`, `meet`, `status`, `pause`, `resume`, `inspect <words>`, `why <id>`, `forget <id>`, `remember <text>`, `remember-global <text>`, `process`, `processing on|off` |
| `/doctor` | Check modules, interfaces, provider, keys, settings; offers a test request |
| `/update` | Install the newest build of an installed `kvist-core` now; an installed Kvist also does it by itself in the background (`auto_update: false` turns that off) and then says to type `/restart` |
| `/restart` | Start Kvist again in the same session, on the version installed by now; wait for the current run to finish first |
| `/bug <text>` | Save a local bug report (never sent anywhere) |
| `/bye` (`/exit`, `/quit`) | Save the session and exit |

Ink interfaces add `/rename <name>`, `/copy`, `/debug`, `/clear`.

## Keys (terminal)

- Enter sends. Multiline: Alt+Enter or Esc then Enter. Images: Ctrl+V or `/image PATH`.
- **Esc twice pauses** a running task and keeps what it owns (servers, helpers); the
  next message continues it. **Ctrl+C stops everything** and cleans up. Both keep the
  checkpoint, so `/resume` works. At an idle prompt Ctrl+C exits.
- Ctrl+D quits. In the Claude-style skin PageUp/PageDown, Ctrl+Home/End and the wheel
  scroll; Ctrl+O expands folded command output.
- An approval screen: arrows or 1/2/3, Esc refuses.

## Command line

- `kvist --workspace DIR` choose the folder. `--frontend tui|claude|terminal|glass|voice|opencode|stdio|stdio-multi`
  choose an interface for one launch.
- Per run: `--provider`, `--fast-model` and `--smart-model` (give both), `--role`,
  `--approval-mode ask|deny`, `--resume [SESSION]`, repeatable `--allow-read DIR`.
- `--doctor` (with `--yes` to answer the model test), `--setup`, `--config-info`,
  `--session-op`, `--journal-op`, `--memory-op`, `--skill-op`, `--mcp-op`, `--connection-op`,
  `--commit-message` (reads a JSON diff on stdin), `--acp` (Zed).
