# Commands and keys

[Русская версия](commands.ru.md) · [All documentation](README.md)

Type `/` to see the list your interface has. Some interfaces offer the same through menus.

## Work

| Command | What it does |
| --- | --- |
| `/new`, `/session`, `/rename` | Start a session, switch or delete one, give it a title |
| `/agents` | Every session, live: what each one does and who waits for you (Codex CLI and Space interfaces; also ← in an empty input) |
| `/worktree` | Give this session its own copy of the project; then take its changes into your branch as one commit, see them or drop them |
| `/resume` | Continue an interrupted task from its last checkpoint |
| `/diff`, `/changes` | Changes of this session; changes of all sessions |
| `/changes ownership` | Whose uncommitted changes these are: Kvist's, another session's or yours |
| `/revert` | Undo the agent's file changes: the last request's or all |
| `/btw <question>` | Ask how the work goes, during a turn or after it; the answer stays out of the conversation |
| `/context`, `/compact` | How full the context is; cut a long conversation down |
| `/status` | Session, role, provider and models |
| `/best-of [N] <task>` | 2–6 attempts at one task, each in its own Git worktree; you take one result |
| `/council <question>` | Four read-only members answer an architecture question |
| `/gmail`, `/telegram` | Sign in once, so that Kvist can read and, with your yes, send |
| `/website` | Kvist interviews you, builds a site and checks it |
| `/food` | Sign in to Yandex Eda once; then just tell Kvist what to order, in Russia, Kazakhstan, Belarus, Uzbekistan, Kyrgyzstan or Armenia ([more](food.md)) |
| `/export` | Import sessions from Claude Code, Codex, OpenCode, Cursor and others |

`/best-of` and `/council` are missing in the Classic Legacy terminal.

## Model

| Command | What it does |
| --- | --- |
| `/provider`, `/change-api`, `/models` | The provider, its key, the fast and the smart model |
| `/effort` | Reasoning effort, from `false` to `max`; `persistent` works unattended for up to 24 hours and is expensive |
| `/role` | `auto`, `coder`, `reader`, `devops`, `chat` or `universal` |
| `/style` | How Kvist writes its answers |
| `/image-model`, `/web-search-provider` | What draws pictures; what searches the web |
| `/settings-api`, `/headers`, `/strime`, `/del-provider` | Timeouts and retries; extra headers, streaming and removal of your own endpoint |

## Permissions and memory

| Command | What it does |
| --- | --- |
| `/mode` | Ask about each file change, or accept edits |
| `/permissions` | The project's rules |
| `/permissions allow`, `ask`, `deny` or `host <command>` | Let a command run, always ask, forbid it, or run it outside the sandbox |
| `/permissions check <command>` | Explain what would happen, without running it |
| `/permissions auto on` | A second model answers the questions instead of you. **Not safe** |
| `/memory` | What Kvist remembers between sessions; look, forget, pause |
| `/memory page` | How you like to work and what you already know of it, in your own words: she adds a line when you say it |
| `/memory undo` | Take back the last change of that page; a line it had replaced comes back |
| `/memory meet` | Get acquainted: she reads what you typed to other agents and shows what she understood. Esc stops the reading |
| `/name` | What to call you |

## Kvist itself

| Command | What it does |
| --- | --- |
| `/tui` | Choose the terminal interface |
| `/snow` | Snow on or off, for all interfaces that have it (Ink, Claude-style, Classic, Space). From December to February it falls by itself |
| `/machines`, `/remote` | Work on another machine over ssh |
| `/neighbors` | Other Kvist sessions working in this folder now |
| `/skills` | Take over skills and MCP servers from Claude Code, Codex and OpenCode, and [follow their changes](TRANSLATE.md) |
| `/doctor` | Check the installation, provider, keys and settings |
| `/update`, `/restart` | Install the newest build; start it in the same session |
| `/bug`, `/feedback` | Save a report on this machine; send feedback you have read as a GitHub issue |
| `/full-reset` | Delete all saved providers and keys |
| `/verbose true` or `false` | More detail about what the core is doing |
| `/rate` | Mark the session as a good or bad [training example](trajectories.md); needs `KVIST_TRAJECTORY_DIR` |
| `/help`, `/commands` | Help and the full list |
| `/bye` | Save and exit |

## Keys

| Key | What it does |
| --- | --- |
| `Alt+Enter`, or `Esc` then `Enter` | New line |
| `Ctrl+V`, `/image PATH` | Attach a picture |
| `@` | Mention a file, a skill or an MCP server |
| `!command` | Run a command yourself and show Kvist the output |
| `Esc` twice | Pause the task; the next message continues it |
| `Ctrl+C` | Stop the task and clean up. At an empty prompt: exit |

## From the shell

| Command | What it does |
| --- | --- |
| `kvist --workspace DIR` | Work in this folder |
| `kvist --frontend NAME` | Open this interface |
| `kvist --remote user@host --remote-workspace DIR` | Work on a server |
| `kvist --setup` | The setup screen again |
| `kvist --doctor` | The checks, without a session |

Headless use, permission patterns and environment variables: [configuration](configuration.md).
