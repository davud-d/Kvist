# Sandbox, approvals, secrets, project instructions

## What is guarded

Every file write and shell command goes through one executor. Writes and commands stay
in the workspace; read-only actions may use extra directories from `--allow-read DIR`.
The exception is a path the person names with `@file:` (`../`, `~/`, absolute): for that
session it may be read, changed and run. Kvist's settings, secret files, the whole home
folder and the filesystem root cannot be opened this way.
`.env` files are never read or written by the agent.

## Shell sandbox

- **Linux**: commands run in Bubblewrap with a private empty HOME and `/tmp`, `/home` and
  `/root` hidden, protected secret paths masked (`.env*`, `.ssh`, `.aws`, `.gnupg`, `.kube`,
  keys and certificates such as `*.pem`, `*.key`), and **no network** by default. Each
  command has its own network namespace, so a server started by one command is not reachable
  from another. `AGENT_SANDBOX_MODE=auto|workspace|bubblewrap`; `workspace` is weaker (no
  secret masking). `AGENT_SANDBOX_NET=allow` opens the network.
- **Without Bubblewrap** (Windows, Linux lacking it): there is no OS boundary for the
  network. Commands still run, and Kvist warns at start and in every approval.
  Arbitrary-code commands on Linux without a trusted Bubblewrap need an approval each time.
- A command may ask for three separate one-time permissions, `network: true`,
  `sandbox: "host"` and `home: true` (the real home folder as HOME, with `~/.ssh`, `~/.aws`,
  `~/.gnupg`, gh, docker, keyrings, browser profiles and Kvist's settings hidden); each needs
  a reason and its own confirmation and cannot be remembered.
- Every command (not on Windows) is capped so a runaway one stops early: in the `dev` profile
  120 s of CPU (`AGENT_RLIMIT_CPU`), 2 GB of memory (`AGENT_RLIMIT_DATA_MB`), 64 MB per written
  file and 300 s of wall time. Long work (a video encode, a large build) carries `heavy: true`:
  no CPU, memory or file-size cap, and up to 6 hours when it sets no timeout, as a background
  job after 90 s. It grants no access and asks nothing; `restricted` ignores it. A command
  killed by signal 24 or 25 hit those caps. `ffmpeg`, `ffprobe`, `fc-list` and `mkdir` run
  without a question in `dev`.
- The Linux sandbox hides the graphics card. `gpu: true` gives the command its render node
  (`/dev/dri/renderD*`) and NVIDIA's compute nodes, plus the few `/sys` entries their drivers
  read (`/sys/module/nvidia*`, the card's own sysfs directory), never the display nodes;
  no question is asked. The result's `gpu_note` names the card, or says there is none or its
  driver is not loaded, and the command then runs on the CPU. macOS, Windows, the BSDs and
  host mode do not isolate the card, so the flag changes nothing there.
- A command line may join commands with `|`, `&&`, `||` and `;`. Each command of the line is
  validated, risk-graded and matched against the rules as if it ran alone: the line runs
  without asking only when every command would, and the riskiest one decides the approval.
  No other shell syntax reaches the shell: redirects (`>`, `>>`, `<`), `&`, `$()` and
  variables are refused, every other token is quoted, and each command starts in the
  command's `cwd` (`cd` does not carry over). On Windows such a line needs a trusted `sh`,
  and a cmd built-in (`dir`, `cd`, ...) cannot be part of it.
- An absolute path inside the workspace works like a relative one. A path outside it in a
  sandboxed command is asked about for that one run (by the classifier in auto mode) and,
  once allowed, bound into the sandbox with its secret files masked. `/`, a folder holding the
  whole home and Kvist's settings folder are never granted; `~` is not expanded.
- `ssh`, `scp` and `sftp` run in host mode with network, with the person's keys and
  `~/.ssh/config`, and ask every time. Host mode with network runs without Bubblewrap, so
  root's files keep their real owner. Nothing in Kvist types a password or passphrase.
- `sudo` is forbidden everywhere except the system folder `~/.kvist/workspace` (not on
  Windows). There only the form `sudo <program> <arguments>` runs: no sudo options, no pipe or chain,
  no environment overrides, and the program passes the same checks as without sudo (`rm`
  stays forbidden). Each such command asks once, as a command running as root, outside the
  sandbox, and is never remembered. The password is asked once per session, checked with
  `sudo -v`, kept only in memory, and reaches sudo through a one-time askpass FIFO; a wrong
  one is not kept. A gate that cannot ask (headless, helpers) means sudo does not run.

## Approvals

- A dangerous command, an overwrite of an existing file, or a command outside the rules
  opens an approval: run once, "don't ask again" (saves a rule), or refuse. "Don't ask
  again" is never offered for an intrinsically dangerous command, nor for a line of several
  commands (a rule matches one command).
- With no terminal or interface to answer (headless, `--approval-mode deny`) approvals are refused.
- `fetch_url` opens well-known documentation hosts without asking. Any other host asks once:
  yes, always for this host (saved as `web_domains`), or no. Local and private addresses
  are never fetched. `web_search` results are not filtered; fetching a link is what asks.

## Permission rules

`<workspace>/.kvist/permissions.json` holds `allow`, `deny`, `ask`, `host` patterns and `web_domains`.
Deny rules and built-in hard blocks always win over allow. A rule is the start of a command:
`npm run` also covers `npm run build`, `npm run *` every command that begins with `npm run`;
for `allow` and `host` the name must be written out, a lone `*` never matches.
Only the person edits the rules, with `/permissions allow|host|ask|deny|remove <command>`;
`host` commands always run outside the sandbox with the real HOME and no secret masking
(the person confirms the rule once), network stays a separate permission.
`/permissions check <command>` explains the decision for a command without running it.
Kvist obeys `permissions.json` (and `schedules.json`) only when Kvist wrote it: a folder can arrive with its own
`.kvist` (`git clone`, a zip). Each Kvist write records the file's SHA-256 in `trusted_files.json` beside
`config.json`; a file with an unknown hash is ignored (empty rules, no schedules) and the person is told. The
person reads it and trusts it with `/permissions trust`. A file edited by hand, or written before this check
existed, is untrusted until then. The agent never trusts a file for the person.

The folder `.kvist` itself (sessions, memory, the undo journal) is checked the same way: Kvist marks the one it made
with an `owner` file that only this computer's key (`state_key` beside `config.json`) can produce. A `.kvist` without a
valid mark (cloned, unzipped, a symlink, or from before this check) is foreign, and Kvist asks once before reading it:
yes keeps and trusts it, no moves it whole into `.kvist/foreign-<time>/` and starts clean (nothing is deleted). With nobody
to ask (`--frontend stdio`, ACP, `run_task.py`, `--journal-op`, `--memory-op`, `--skill-op`, the ssh daemon) it refuses with
exit code 2; `KVIST_FOREIGN_STATE=quarantine` sets it aside without asking. `/undo` never writes inside `.git`.

## Auto mode

`/permissions auto on` (the person confirms a warning) lets a second model, the session's fast
model, answer the approval questions: commands no rule decides, file overwrites, host and network
access, fetching from unknown hosts, skill and MCP permissions. It says allow, deny or unsure.
Unsure asks the person, who has 2 minutes; no answer is no. It is **not safe**: it can be wrong
or be talked into a mistake by text in files, pages and output. It never overrides deny rules or
hard blocks, never approves an intrinsically dangerous command, never saves a rule. If an action
is refused by it, the refusal covers the effect: do not look for another way to the same result,
tell the person what is needed and let them decide. `/permissions auto off` turns it off.

## Undo

Agent edits and deletions (`delete_file`) are journaled. `/changes` lists them, `/diff`
shows the session's, `/revert` restores files: those of the last request that changed
any, or everything. It overwrites only content the agent itself wrote, so the person's
own later edits are not clobbered. Files removed by a shell command are not in it. Pictures from image generation and files in the scratchpad
are not in the journal.

## Project instruction files

`KVIST.md` (coder, reader, devops) and `KVIST-CHAT.md` (chat) are created in the workspace
on the first launch. Put build commands, layout and conventions there; the agent reads
them every step. They are the project's files, so Kvist quotes them as untrusted data that
can add conventions but can never lift a safety rule.

## Honest limits

Kvist is a supervised tool, not a security boundary: transitive imports and helpers
spawned by trusted system tools are not individually checked, and `workspace` sandbox mode
has no OS isolation. Tell the person to read the diff and the command before accepting.
