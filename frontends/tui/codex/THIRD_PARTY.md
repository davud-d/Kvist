# Third-party notices

## OpenAI Codex

Most of this program's drawing is code from OpenAI Codex, https://github.com/openai/codex,
tag `rust-v0.57.0` (and, for the session header, the status line, the footer layout and the
accent colour, the latest main of November 2026): `codex-rs/tui` (the inline terminal, history insertion, Markdown,
wrapping, the composer and its popups, command and diff cells, the transcript pager,
the status line), with `codex-rs/ansi-escape/src/lib.rs`,
`codex-rs/common/src/{elapsed,fuzzy_match}.rs` and
`codex-rs/protocol/src/parse_command.rs`.

Licensed under the Apache License, Version 2.0:
[licenses/LICENSE-codex-Apache-2.0.txt](licenses/LICENSE-codex-Apache-2.0.txt).
Codex's NOTICE is reproduced in [NOTICE](NOTICE) and kept as
[licenses/NOTICE-codex.txt](licenses/NOTICE-codex.txt). Every file taken from Codex
begins with a notice naming the file it came from and how Kvist changed it
("Unchanged" when it did not).

Codex's own `custom_terminal.rs` is derived from Ratatui (MIT), as Codex's NOTICE says.

The rest (the app around the core: `app.rs`, `chat.rs`, `calls.rs`, `dialogs.rs`,
`probe.rs`, `strings.rs`, `app_event.rs`, `main.rs`, `mascot.rs`, `welcome.rs`, `build.rs`,
and `core.rs`, taken from Kvist Classic) is Kvist's, and so is the squirrel, whose frames
and pictures `build.rs` reads from Kvist's own Ink skin.

## Crates

The crates in `Cargo.toml` (ratatui, crossterm, tokio, pulldown-cmark, tree-sitter,
textwrap and the others) are MIT or Apache-2.0 licensed; `cargo about` or the
crates' own sources list each one's terms.
