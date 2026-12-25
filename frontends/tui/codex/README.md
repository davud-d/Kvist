# Codex CLI

A terminal interface for Kvist in two modes, one program, `kvist-codex`:

| Frontend | Mode | For |
|---|---|---|
| `codex` | `--inline` | any terminal, also over ssh and inside tmux: finished cells go to the terminal's own scrollback above a small live area |
| `codex-full` | `--full` | kitty and Ghostty: the whole conversation on the alternate screen, scrolled with the wheel and PgUp/PgDn/End; Shift+Enter for a new line, synchronized output, a desktop notice when a turn ends unseen |

The full-screen mode also runs in other terminals; kitty and Ghostty are where it was
checked and where the keyboard protocol makes Shift+Enter work. (`codex`, `codex-full`
and the folder name are working names; the interface choosers call it "Codex CLI", and
inside it introduces itself as Kvist.)

## The look

As the latest Codex: `>_ Kvist (vX)` over the folder and the commands to start with, at the
top of the conversation the moment the interface opens (before the core has answered);
the input at the bottom with the status line under it (model and effort · folder · session
title, the model as soon as the core names it, in the colours Codex's default theme gives
them), then `? for shortcuts`. The `/` commands open above the input with the selected one
filled in blue, as do the rows of a dialog; a sent message is a full-width band; a turn ends
with `Worked for 12s • 11:40 PM` under the answer.

## The squirrel

Where Codex keeps its pet, in the lower right corner over the input, sits the Claude-style
skin's squirrel, with the skin's habits:

- it greets with six frames and stays on the last one;
- from December to February it sits in a plaid blanket with a mug and keeps going;
- on 19 November it wears a bandit mask, and the header shows five stars and a line;
- after two minutes without a key it sits and thinks aloud in a bubble above itself.

The pictures and thoughts are read at build time from the files the Ink skin generates
(`frontends/tui/ink/ui/skins/claude-code/mascot-*-images.ts`, `idle-thoughts.ts`), so both
interfaces show the same animal. Like Codex's pet it is a picture, drawn through the kitty
graphics protocol's Unicode placeholders, so it shows in kitty and Ghostty (not through
tmux). `KVIST_MASCOT=pictures` asks for it in another terminal, `off` hides it;
`KVIST_WINTER` and `KVIST_HEIST` work as in Ink.

## What the core's events become

| Kvist | On screen |
|---|---|
| `read_file`, `list_dir`, `find_files`, `search_code` | the "Explored" group (Read / List / Search) |
| `run_shell`, `git_status`, `git_diff` | "Ran …" with the first and last lines of the output |
| `write_file`, `append_file`, `replace_in_file` | "Added" / "Edited" with the diff |
| other tools (web, helpers, skills) | a "Called …" cell |
| `stream_chunk` / `stream_commit` | the answer released line by line |
| the end of a turn | "Worked for 12s • 11:40 PM" under the answer |
| `remembered` | "✓ noted: … · /memory undo"; a line taken back is rewritten in full screen, told anew inline |
| `reasoning_*` | the bold title of the thought as the status; the whole thought in the transcript (Ctrl+T) |
| `input_request` | a list (choice), an approval (confirm: the command or the diff, Yes / Yes always / No, No first) or a prompt (text, secret) |
| `hello`, `session_title` | the status line: model and effort · folder · session title |
| `manifest.slash_commands` (`via: "core"`, or `"goal"` sent as a request), `plugin_commands` | the `/` popup; `/tui` and `/quit` are answered here |

## The list of sessions

`/agents`, or `←` in an empty input, shows every session of every folder, live, laid out as the latest Codex does:
tabs (All, Needs you, Working, Ready, Inactive), groups by project or by state (Ctrl+G), pinned ones on top. Under a
session at work stands what it does, in the words Kvist gives with a command, or the file, or the skill; under one
that waits, its question. The selected session is shown beside the list (from 100 columns), and Tab goes into it: write
to it or answer its question without leaving the list. Enter opens it in this window, `n` starts a new one, `w` a
new one in a git worktree of its own (`/worktree` takes its changes later), `s` stops its work, `p` pins it.

The session one leaves works on, and so does one whose window is closed. Two terminals can show the same session:
both see everything as it happens and either may write. This is the hub's doing ([UI_API.md](../../../docs/UI_API.md),
section 8j); on Windows and with a core on a server there is no list, and a window owns its core as before.

## Build and run

It comes with Kvist: the release binary carries it on every system (Linux, macOS, Windows,
Termux; `scripts/release/binary/smoke.py` refuses a release without it), and
`scripts/installer/install_cli.py` builds it when cargo is there. The first-run setup offers
both modes among the interfaces, and the choice is saved like any other (`/tui` changes it).

By hand:

```bash
cd frontends/tui/codex && cargo build --release
kvist --frontend codex          # or codex-full
target/release/kvist-codex --inline --workspace /path/to/project   # with the checkout's core, or KVIST_CORE_CMD
```

## Keys

Enter sends (a message typed while a turn runs waits for it), Shift+Enter or Ctrl+J
adds a line, ↑/↓ go through earlier messages, `/` lists commands, Esc stops the
turn, Ctrl+T opens the transcript, Ctrl+C twice quits, `?` shows the shortcuts. In a
confirmation `y`, `a` and `n` answer at once. Full screen: the wheel, PgUp/PgDn,
Ctrl+Home/Ctrl+End and End scroll.

`/btw <question>` asks how the work goes, during a turn or after it: nothing is queued
or added to the conversation, and the answer streams into a panel in the input's place,
at most about three fifths of the screen. In it `c` copies the whole answer (with
Space's `clipboard.rs`), ↑/↓, PgUp/PgDn and, in full screen, the wheel over it scroll,
and Esc or Ctrl+C closes it, stopping an unfinished answer and never the turn. An
approval or a question of the running turn opens over it, and the panel is back once
it is answered.

## Tests

```bash
cargo test && cargo clippy --all-targets
```

## Where the code comes from

Most of the drawing is OpenAI Codex's TUI code (Apache-2.0; tag `rust-v0.57.0`, with the
session header, status line and footer layout of its later versions), adapted to Kvist's
protocol. See [NOTICE](NOTICE) and [THIRD_PARTY.md](THIRD_PARTY.md); every file taken from
it says so at its top.
