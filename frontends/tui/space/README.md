# Kvist Space

A full-screen terminal interface for Kvist: the conversation as a chat over
drifting stars or a winter landscape, with a side panel of what the
session cost, used and changed. It is ordinary text cells, so it runs in any
terminal emulator, over ssh, in tmux, and on the Linux console (TTY). Written
in Rust (ratatui + crossterm); it runs the Kvist core as a child process
speaking `--frontend stdio-multi` (`docs/UI_API.md` §8c).

## Run

```bash
cd frontends/tui/space && cargo build --release   # the launcher finds target/release/kvist-space
kvist --frontend space                              # or /tui space, saved for the next launches
```

The launcher looks for `KVIST_SPACE`, then `kvist-space` on PATH, then this
checkout's build, and passes its own core in `KVIST_CORE_CMD`. Run directly,
`kvist-space --workspace /path/to/project` starts the checkout's core. The
core's stderr goes to `kvist-glass-core-<pid>.log` in the temporary folder
(the core connection is Classic's `core.rs`, shared).

The screen and the input are there before the core is. A plain `kvist` in a
terminal opens Space without importing the core first (`kernel/launcher.py`),
and the message can be written while the core starts, which the line under the
input says. Enter pressed meanwhile sends it as soon as the core is ready;
editing the text or pressing Esc takes that Enter back.

## What is on the screen

- **The first screen**: until the first message there is no side panel; the
  Kvist wordmark (the one Kvist prints when it exits, as the OpenCode interface
  shows it: full blocks only, so the console draws it too) sits in the middle with
  the input under it. A new session comes back to it.
- **Backdrop**: the winter pixel landscape replaces the stars from December to
  February (`KVIST_WINTER=1/0` overrides the season, `/snow` switches it and remembers). Only the snow and chimney
  smoke move. Space fits the scene to the window and pauses it when the terminal
  reports focus loss or the window is smaller than 20×8 cells. See [settings](#backdrop-settings).
- **Effects**: the spinner changes its step every five seconds (braille dots, a block
  pulse, an orbit, arrows, moon phases; `|/-\` on the console), a band of light runs
  across the "Working…" line, the input's frame breathes while a turn runs, the
  wordmark catches a glint on the first screen, and a turn's end throws a fountain of
  sparks. All of it is plain characters and colour escapes — no graphics, no terminal
  queries — so it works on Windows, Linux and macOS, over ssh too.
- **Pictures**: Ctrl+V pastes a picture from the clipboard, or picture files copied in
  the file manager (Linux and the BSDs: wl-paste, xclip or xsel; macOS: osascript
  and pbpaste; Windows:
  PowerShell), and dropping PNG or JPEG files on the terminal attaches them (quoted,
  escaped, several at once, Windows paths too); each is an `[Image #N]` marker in the
  input (one Backspace removes it) and goes to the core with the request. Over the
  input they show as tiles of the pictures themselves in kitty and Ghostty, else as
  small labelled squares.
- **The live thought**: the model's latest `**heading**` stands in place of
  "Thinking…", bright and without the asterisks. It is typed in as by quick fingers,
  and rubbed out as by a held Backspace when the next one comes.
- **The scanner**: while a turn runs, OpenCode's running squares go back and
  forth under the input, near its right end, in white and grey.
- **"Working…"** shows only while the agent works silently (thinks, calls tools, waits
  for a command); while its words or a summary stream in, they are the sign of life.
- **The conversation**, in the middle as in OpenCode: your messages are blue
  bubbles on the right; the agent's words, thinking and calls run down the
  left. Removed lines of a diff are red, added ones green. A call is one row (`→` read, `←` write with `+N −M`, `$` command, `◈`
  search, `%` page, `◉` browser); a click opens its command output or diff.
  Replies and progress summaries (`aside`) both render Markdown: white tables,
  orange code (bright yellow on 16-colour terminals), bold headings, and grey
  quotes and footnotes. Tables wrap inside each column and become labelled
  records if the columns cannot fit. A grey `· summary` marks the summary.
- **Reasoning statuses** (experimental, off by default; enable with
  `KVIST_EXPERIMENTAL_REASONING_STATUS=1`) appear for long, unstructured reasoning
  streams. Space asks the configured fast model to label up to 512 recent tokens of
  redacted reasoning after 192 tokens, then at least 256 new tokens and six seconds
  apart. These calls can cost extra. Native headings and ChatGPT/OpenAI streams keep
  their usual display. Each stage fades into a past-tense line for two seconds before
  the next one types in. Expand the block for completed stages. The journal retains
  the original reasoning.
- **Writes on the fly**: while the model writes a `write_file` call, a black
  block grows under the call's row, spanning the main area on wide terminals
  and narrowing with the terminal; it shows the last ten lines of the file.
  `append_file` shows the last three lines of the existing file grey on both
  sides above and below the appended lines green and bold on the right, with
  a shaded grey seam on the left of the added rows, as if the context were
  pushed apart for them. An edit with
  `replace_in_file` grows as a side-by-side diff as in OpenCode: what goes out
  on the left, what comes in on the right, three grey lines of the file above
  and below the change, and the right column filling in green and bold as the
  new side streams; the left side of lines only the new file has is the same
  grey seam. Two seconds after the call's result the block folds away from the
  bottom up; the wheel over the block scrolls it. It is ordinary text cells
  and the same colours as the rest of Space, with console fallbacks for every
  mark.
- **Helpers**, as OpenCode shows its subagents:
  - each is a Task in the conversation, `Reader Task — what it does`, with `↳`
    the call it makes now under it, then `↳ 3 toolcalls · 12s`; when it ends, a
    line `↳ Reader finished · …` (or `! Reader failed` / `stopped`) says so
    where the conversation stands by then;
  - while any works the footer starts with `↓ 2 helpers`;
  - ↓ (from the end of the message) or a click on that count opens the list in
    the input's place: ↑↓ choose, Enter opens, Ctrl+D stops the chosen one,
    Ctrl+A switches between the working and the finished ones, Esc closes;
  - a click on a Task or its line, or Enter in the list, shows that helper's own
    session: its assignment, calls, thoughts and report, read from its journal
    once a second while it works. The list stays under it; Esc goes back to the
    conversation where you left it.

  A session opened again whose journal names no end for a helper (Kvist was
  killed while it worked, or the journal is from an older Kvist) says `outcome
  not recorded` for it; its own session still shows everything it did.
- **Compaction** (`/compact`, or on its own when a request reaches 90% of the context
  limit): one block in the conversation for the whole compaction, updated in place. While
  it runs it says what is going on, the part and the size so far, and a clock that ticks
  (the core knows no percentage, so none is shown; it takes 10-40 seconds, up to minutes).
  When it is over it is one quiet line, `✓ Context compacted 78k → 40k · 9 cut · $0.02 ·
  36s ▸` (an unknown price is left out; nothing to cut, a failure and a stop are one
  honest line each). A click unfolds it: every item of the conversation in order, a run of
  kept ones as `= 12 kept · 3k`, a cut one as `~ trimmed` or `− dropped` with its size
  before and after and the cheap model's note under it (the marks and words say it as
  well as the colour, so a console or a monochrome terminal reads it too). `› Read what
  the context holds now` opens the text the model holds now in the scrollable viewer,
  loaded page by page as you scroll (only when the core offers it). Esc stops a
  compaction between turns, and a message written meanwhile waits, as during a turn. The
  side panel's context figure follows the cut, and a reopened session shows the same
  block, folded.
- **The side panel** (from 110 columns): the session's title and model; the
  money spent by the whole session so far, every call summed with the cache
  priced at its own rate (`≈` when a call was estimated or had no price), and
  the tokens in, from the cache and out (on a ChatGPT subscription, which has no
  bill and whose allowance no API reports, the plan's name, the tokens Kvist spent
  from it and in grey what they would cost at OpenAI's API prices); how full the context is; the task
  list (below) while there is one; the sources
  (web searches, pages, the browser); the files made (`new`) or changed with
  their net line changes since the start of the request (a click shows the edits).
  Sources and files each show up to three rows. Scroll the wheel over a list to
  see the rest; the range in its heading tells you where you are.
- **The task list**: when a request falls into several stages, Kvist lists them in the
  side panel (its `tasks` tool): `✓` struck through is done, the orange arc running round a circle (it
  speeds up, rests and turns back as chance has it) is the one under way, `○` waits, and the heading counts them. A click on the heading or
  Ctrl+T folds the list to that one row; the wheel scrolls one that does not fit. A finished
  list goes with the next request. The line above the input says what is being done now
  in place of `Working`; without the side panel it has the arc and the count too. The Linux console draws the same with `√`, `┌ ┐ ┘ └` turning, and `·`.
- **The squirrel** in the panel's lower right corner, the Claude-style skin's,
  with all its habits: the greeting, the winter blanket (December to the end of
  February; `KVIST_WINTER=1/0`), the heist day (19 November; `KVIST_HEIST=1/0`), and
  after two idle minutes it sits and thinks, silently (the skin's joke bubble
  is left out).

**The window title** is `Kvist | <session title>`, and `Kvist` until the session has one.

Grey is the hover colour: whatever can be clicked turns grey under the pointer.
If the emulator only reports clicks and drags, Space cannot see the pointer move
between them. For Cool Retro Term, see the [hover patches](compat/README.md).

**The input's menu**: a right click on the field opens a small box in white,
black and grey — `Copy text`, `Paste text`, `Select all`, `Delete selected text`. Grey is the
pointer over an item that can be clicked; an item the message offers nothing for
(no selection to delete) stays faint and takes no click. A left click anywhere
else, or any key, closes it. Selected text keeps its colour on the selection's
ground, and typing replaces it. In a text or password dialog, right-click the
answer field and choose `Paste text`, or press Ctrl+V. Only text is inserted.
Three dashes typed in a row (`---`) become a long dash `—`; pasted text stays as
it is, and a password dialog does not make the substitution.

**Notices of the core** (a command's short result, `notice`, background jobs, "copied")
appear at the top right, left of the side panel, newest on top, and go after five
seconds; the conversation keeps only what the agent said and did. A command's
report (`/changes`, `/doctor`, `/context`: more than one line) opens in the
scrollable viewer instead and stays until it is closed.

**Selecting text** works as in Claude Code's fullscreen mode: drag to select (the
text keeps its colour on a `#264F78` ground, from where the drag began to the
right edge, whole rows between), double-click a word, triple-click a row. The
selection is copied when the button is released, into the system clipboard —
`wl-copy` on Wayland, `xclip` or `xsel` on X11 (Linux and the BSDs), `pbcopy` on
macOS, `clip.exe` or PowerShell on Windows — and through the terminal (OSC 52)
when none of those is there; the Linux console has no clipboard. It stays until a
key other than Esc, paging or a modified arrow; the footer then says `ctrl+c to
copy`. Ctrl+Shift+C copies the selection, and Shift+Insert pastes.

## Every session (`/agents`)

← in an empty input, or `/agents`, shows the sessions of all windows and folders, live.
← also works while a choice is being asked, and while the core is still starting.

The list stands where ← leads, on the left, in the manner of the side panel. It is
ordered by what you want to know first:

- **Pinned**, when you pinned any;
- **Waiting for you**: `?`, the title and the question under it;
- **At work**: the turning arc, and under the title what it is doing (why a command
  runs, when Kvist said why);
- then the rest by folder, this window's folder first: ready ones before those not
  running; `✓` marks a result you have not seen.

At the right of a title: `this window`, the folder of one that waits or works elsewhere,
or how long it has rested. A session nothing was said in is not listed.

Beside the list is the selected session's conversation, the same as in its own window:
you read it, write to it and answer its question from there. → or Tab turns to it (so
does simply typing), and Esc, or ← and Tab in an empty input, turn back to the list.
Esc never stops another session's work from here; Ctrl+X does. A waiting question is
never answered by the key that turns to it. From 96 columns the two stand side by side;
narrower, one is on screen at a time.

| Key | In the list |
|---|---|
| ↑ ↓, Home, End, wheel | choose |
| PgUp / PgDn | scroll the conversation beside the list |
| → / Tab / typing | write to the chosen session |
| Enter, a second click | open it in this window; the one you leave works on |
| Ctrl+N | a new session |
| Ctrl+W | a new session in a git worktree of its own; `/worktree` takes its changes later |
| Ctrl+X | stop the chosen session's work |
| Ctrl+P | pin it on top of every list, or unpin |
| Esc | back to this window's session |

This needs the hub (`docs/UI_API.md` §8j): Linux or macOS, with the native
`kvist-session` in front of the core, as the launcher sets it up. Then `/new` and
Ctrl+N work during a turn too, two windows can be in one session, and closing a window
does not stop its work (Space says so as it leaves). Without it, and with
`KVIST_HUB=0`, Space works with a core of its own as before and `/agents` says why
there is no list. A helper's session, `/btw` and `/tui` are for the session's own
window: open it first.

## How sharp the squirrel is

It is drawn as sharp as the terminal allows (`KVIST_MASCOT` picks by hand:
`pictures`, `sixel`, `octants`, `quadrants`, `halves` or `off`):

| Terminal | Squirrel |
|---|---|
| kitty, Ghostty (not inside tmux) | the real picture, through Unicode placeholders |
| Windows Terminal 1.22+ (asked at start: DA1 attribute 4) | the real picture, as sixel |
| older Windows Terminal, or `KVIST_GLYPHS=octants` | octants, 2×4 pixels a cell |
| any other emulator | quadrants, 2×2 pixels a cell |
| Linux console (`TERM=linux`) | half blocks `▀▄█` in the console's 16 colours |
| the classic Windows console (PowerShell or cmd without Windows Terminal) | half blocks `▀▄█` in 24-bit colour; the rest of the interface uses the same symbols as on the Linux console |

The text cells come from `assets/squirrel.json`, made from the skin's PNGs by
`mascot/make_squirrel.py` (it reuses Ink's `make_mascot_frames.py`; needs a
Python with Unicode 16, 3.14+). The pictures are read
from the Ink skin at build time (`build.rs`).

## Backdrop settings

Set `KVIST_SPACE_BACKGROUND` when launching Space:

- `winter`: animate the winter scene regardless of season.
- `static`: show the first winter frame with no animation.
- `off`: use a plain background. Other Space effects are unchanged.
- `stars`: keep the original stars. Unset: pick by season.

For example: `KVIST_SPACE_BACKGROUND=static kvist --frontend space`.

The scene uses half blocks with RGB or 256 colours in modern emulators and
VGA colours on the Linux console. Set `KVIST_SPACE_WINTER_GLYPHS=cell` if the
font lacks half blocks (also the default with `LC_ALL=C`): this uses only
spaces and the eight basic background colours. `KVIST_SPACE_WINTER_GLYPHS=ascii`
or a nonempty `NO_COLOR` uses uncoloured ASCII art for the scene. `TERM=dumb`
gets no scene.

In kitty and Ghostty (outside tmux and screen) the terminal draws the scene
itself through the kitty graphics protocol, at the picture's own resolution.
`KVIST_SPACE_WINTER_NATIVE=0` keeps the cells; `1` forces the protocol in
another terminal that has it.

Over the scene the input, the side panel and the popups have no black ground of
their own: only their text and outlines are drawn. The scene behind the
conversation is darkened strongly, fading back to the picture at the edges; the
shade comes in smoothly when the conversation opens and then stays put.

`assets/winter.kvw` holds the pixels and frame deltas of the animation supplied
in `kvist-space-winter.zip`. Space samples them at the window's cell size,
keeping the image's proportions and cropping where the window has a different
aspect ratio. If the terminal does not report pixel dimensions, cells are
assumed to be twice as tall as they are wide. The asset is embedded; ratatui
sends the changed cells of the composed screen. `winter/export.py` regenerates
the asset from the supplied GIF using Pillow and NumPy.

## The Linux console

With `TERM=linux` every symbol has a stand-in from the CP437 set the console
fonts carry (`|/-\` spinner, `√`, `└`, square corners), colours are the 16
VGA ones, and a half block whose lower colour is bright is turned over,
because the console's backgrounds are the 8 dark colours only.

## Keys

| Key | Does |
|---|---|
| Enter | send (a `/command` the core serves runs as a command) |
| Alt+Enter, Ctrl+J (Shift+Enter where the terminal reports it) | new line |
| ↑ ↓ | rows of the message; on the first / last row to its start / end; pressed again there, earlier / later messages |
| `/` | the command list (Classic's `slash.rs`, used as it is): ↑↓ walk it round, Tab completes, Enter runs the chosen one |
| Shift+↑ / Shift+↓ | reasoning effort one level up / down; during a turn it applies from the next model request, as `/effort` and `/models` do |
| Shift+Tab | cross-fades to the stars instead of the winter scene over 600 ms; pressed again, back as it was |
| Esc | stop at once: the answer and the running command end, the words already written, the task and background work stay, and your next message goes on from there. Pressed before Kvist has said or done anything, it takes the message back: the text returns to the input as if never sent |
| Enter while Kvist works | the message reaches her at the next step of the same turn; after Esc it goes right away. One with pictures, `!` or `/command` waits for the turn's end |
| ↑ in the empty input | takes the waiting messages back to edit |
| ↓ at the end of the message | the helpers: ↑↓, Enter, Ctrl+D stop, Ctrl+A working / finished, Esc back |
| ← in the empty input | every session (above) |
| `/btw <question>` | ask how the work goes, during a turn or after it (below) |
| Ctrl+C | copy the selection; else close what is open or empty the input; on an empty input a notice asks for a second press within five seconds, which quits |
| PgUp / PgDn, wheel | scroll the conversation; Ctrl+End back to the newest |
| Ctrl+N | new session |
| Ctrl+T | fold or unfold the task list |
| `/tui` | another interface |

`/btw <question>` asks beside the work: the turn goes on, nothing is queued and
nothing is added to the conversation. The answer streams into a panel in the
input's place, at most about three fifths of the screen; ↑↓, PgUp / PgDn and the
wheel over it scroll a longer one, `c` copies all of it, Esc closes it (an
unfinished answer is stopped, the turn is not). An approval or a question of the
running turn opens over it, and the panel is back once it is answered.

Dialogs: ↑↓ or ←→ and Enter, `y` / `a` (always) / `n` for approvals, digits for
choices, Esc to cancel. The footer names no keys: Enter, new lines and quitting
need no words.

A closed session (`end_session`) has no input field: its place says the
conversation is over, typing is ignored and Enter opens a new session.
