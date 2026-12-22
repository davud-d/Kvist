# Getting started

[Русская версия](getting-started.ru.md) · [All documentation](README.md)

From nothing to a finished task that you know how to undo.

## 1. Install

To try it without installing, with Node.js present, run this in your project folder:

```sh
npx --yes @davud-d/kvist
```

To keep it, use the release script. It needs no Python and no administrator rights:

```bash
# Linux; macOS works too, without a guarantee for every feature
curl -fsSL https://github.com/davud-d/Kvist/releases/download/latest-plugin-build/install.sh | bash
```

```powershell
# Windows
irm https://github.com/davud-d/Kvist/releases/download/latest-plugin-build/install.ps1 | iex
```

A screen opens where you tick what you want: the `kvist` command, the VS Code extension, the JetBrains plugin. Nothing
is written until you press Install.

<details>
<summary>Other ways: one file, Android, packages, source</summary>

**One file** (about 180 MB, only the terminal interface). `install.sh` also picks the right build in Termux on an
aarch64 Android phone.

```bash
curl -fsSL https://github.com/davud-d/Kvist/releases/download/latest-binary-build/install.sh | bash
```

On Windows: `irm https://github.com/davud-d/Kvist/releases/download/latest-binary-build/install.ps1 | iex`

**Packages** for npm, APT, DNF, Pacman and AUR: [packages.md](packages.md).

**Without a terminal** (CI): `KVIST_INSTALL_PLAIN=1 bash install.sh` installs the defaults.
From files already on disk: `bash install.sh --from <dir>`.

**From source**, with Python 3.11 or newer:

```bash
git clone https://github.com/davud-d/Kvist
cd Kvist
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python scripts/installer/install.py   # optional: puts `kvist` on your PATH
```

On Windows use `py -m venv .venv`, `.venv\Scripts\python.exe` and `scripts\installer\install.py`. A source install does
not update itself: run the installer again after `git pull`. Details: [installer README](../scripts/installer/README.md).

</details>

On Linux also install Bubblewrap (`bwrap`) from your distribution. Without it commands run without a sandbox, and Kvist
asks about more of them.

## 2. Connect a model

```bash
cd /path/to/project
kvist
```

The first start asks for a provider and its key. A key from any provider in the list will do; you can also sign in with
a ChatGPT Plus or Pro plan, or give the address of a local server. The choice is saved in `~/.kvist/config.json`.
`/provider`, `/change-api` and `/models` change it later.

Each provider has two models: a fast one for simple work and a smart one for hard tasks.

## 3. Give it a task

Write what you want in plain words:

> Find out why the tests in tests/test_parser.py fail and fix it.

Kvist reads the code, changes files, runs the tests and tells you the result. Along the way it may ask you:

- **about a command** that is risky or leaves the sandbox: you see the whole command and the reason;
- **about overwriting a file**: you see the diff. `/mode` switches between being asked and accepting edits;
- **about a plan**, when the direction of the task is the risky part.

Press `Esc` twice to pause, `Ctrl+C` to stop. A stopped task stays in the session; `/resume` or a new message continues it.

## 4. Look and undo

`/diff` shows what changed in this session. `/revert` takes back the last request, or everything. It restores files, not
the effects of commands: a deleted database or a pushed commit stays as it is.

Read the diff before you accept it. Kvist is in beta, and models make mistakes.

## 5. Tell it about the project

On the first launch Kvist creates `KVIST.md` in the project. Write there how to build and test, and what matters in the
code; it is read on every step. Kvist also keeps its own notes in it. To close files to it, list them in
`KVIST-IGNORE.md`.

## If something is wrong

`/doctor` checks the installation, the provider and the keys. If that does not help,
[open an issue](https://github.com/davud-d/Kvist/issues) with its output.

Next: [commands](commands.md), [configuration](configuration.md), [how it works](architecture.md).
