# Installing Kvist — instructions for an AI coding agent

You are an AI agent (Claude Code, Codex or similar) and the person you work for
asked you to install Kvist. This page tells you what Kvist is, how to install it
without an interactive screen, and what to leave to the person.

## What Kvist is

Kvist is an open-source (MIT) coding agent that runs in the terminal and works
inside one project directory. The person describes a task; Kvist reads the code,
edits files, runs commands and checks the result.

- It works with a model the person chooses: OpenAI, Anthropic, DeepSeek,
  OpenRouter, a local gateway, about 40 other OpenAI-compatible services, or a
  ChatGPT Plus/Pro sign-in.
- File writes and risky commands go through an approval step. On Linux commands
  run in a Bubblewrap sandbox with no network by default.
- Every edit is journaled: `/changes` lists them, `/revert` restores the files.
- Platforms: Linux and Windows; macOS works but is not guaranteed.
- Website: https://kvist.site — source: https://github.com/davud-d/Kvist

Kvist is in beta. It is a separate agent from you; installing it does not change
how you work.

## Why a second agent, if the person already has you

The person may ask you exactly this. Answer honestly; Kvist does not replace
you, it is useful next to you when they want:

- **Their own choice of model.** Claude Code is built around Anthropic's models,
  Codex around OpenAI's. Kvist runs on whichever provider the person picks,
  including cheap, free or local models; it falls back to a plain JSON protocol
  when a model has no tool calling.
- **Work to continue when a subscription limit runs out**, on another provider.
- **Undo and a sandbox by default**: every edit is journaled for `/revert`, and
  on Linux commands run in a Bubblewrap sandbox with no network by default.
- **The same agent in several places**: terminal, VS Code, JetBrains, Zed, a
  desktop app and a browser.

If none of this matters to the person, say so: they may not need Kvist.

## Rules for you

1. **Never ask for an API key in the chat and never write one into a file.**
   The person enters the key themselves on Kvist's first-run screen.
2. **Ask before touching anything outside Kvist's own folders**: adding a line
   to the shell startup file (the `path` component), or installing the VS Code /
   JetBrains extensions or the desktop app.
3. **Do not run the installer without arguments.** With a terminal attached it
   opens an interactive full-screen installer that you cannot drive. Always pass
   `--only` (Linux/macOS) or `-Only` (Windows) as shown below.
4. Tell the person plainly what you installed and where, and what is left for
   them to do.

## Install

Components you can pass to `--only` (comma-separated):

| id          | what it installs                                              |
|-------------|---------------------------------------------------------------|
| `cli`       | the agent and the `kvist` command (required)                  |
| `node`      | Node.js 22, which the terminal interface runs on (recommended)|
| `path`      | adds the launcher folder to PATH (edits shell startup / user PATH) |
| `vscode`    | the VS Code extension (VS Code, Insiders, VSCodium)           |
| `jetbrains` | the plugin for every JetBrains IDE found                      |
| `app`       | the desktop app                                               |

The minimal install is `cli,node`. Add others only after the person agrees.
No administrator rights and no Python are needed.

### Linux and macOS

```bash
curl -fsSL https://github.com/davud-d/Kvist/releases/download/latest-plugin-build/install.sh | bash -s -- --only cli,node
```

Files go to `~/.local/share/kvist`, the `kvist` launcher to `~/.local/bin`.
Add `--events` after the component list if you prefer progress as JSON lines.

If `~/.local/bin` is not on PATH, the script says so at the end. Then either ask
the person and rerun with `--only path`, or call the launcher by its full path
`~/.local/bin/kvist`.

### Windows (PowerShell)

```powershell
& ([scriptblock]::Create((irm https://github.com/davud-d/Kvist/releases/download/latest-plugin-build/install.ps1))) -Only cli,node
```

Files go to `%LOCALAPPDATA%\Kvist`, the launcher to `%LOCALAPPDATA%\Kvist\bin`.
Windows has no OS-level network boundary for Kvist's commands; Kvist warns about
it itself, but mention it to the person.

## Check it

```bash
kvist --version
```

(`~/.local/bin/kvist --version` or `%LOCALAPPDATA%\Kvist\bin\kvist.cmd --version`
if the folder is not on PATH yet.) A version line means the install worked.

## Hand over to the person

The first run is interactive and needs the person, not you. Tell them:

1. Open a terminal in the project folder and run `kvist`.
2. The setup screen asks for a provider, models and a key (or a ChatGPT
   sign-in). It saves them to `~/.kvist/config.json`.
3. Type a task, or `/` for the list of commands. `/changes` shows what Kvist
   wrote, `/revert` undoes it.

A step-by-step guide with screenshots: https://kvist.site/install/

## If something fails

- `the downloaded kvist-core cannot run on this system`: the system C library is
  too old for the release binary. Install from source instead: Python 3.11+,
  clone the repository, `pip install -r requirements.txt` in a venv, run
  `python -m kernel --workspace <path>` from the repository root. See the repository README.
- A download error: retry once; if it repeats, show the person the exact error.
- Anything else: show the person the installer's last lines rather than guessing.
