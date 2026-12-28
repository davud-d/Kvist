# Configuration and behavior

Reference for settings, providers, the sandbox and headless use. For what Kvist
is and how to install it, see the [README](../README.md).

Global settings live in `~/.kvist/config.json`. Set `KVIST_CONFIG_DIR` to keep the
file in another folder. Per-project state is under `<workspace>/.kvist/`
(sessions, change journal, logs, `permissions.json`). Do not commit either one.

`KVIST_STYLE=<style>` picks the working style for the run (`Default`, `Senior-dev`,
`Done-for-you`, ... as `/style` names them) and wins over the one saved by `/style`;
an unknown name is ignored. Kvist Cloud starts every task with `KVIST_STYLE=Done-for-you`,
a style for work that is handed over whole, often to run unattended.

## Providers

`/provider` selects and configures a provider. Available:

- OpenAI, Anthropic, DeepSeek,
  OpenRouter, OmniRoute (a local OpenAI-compatible gateway on
  `http://localhost:20128/v1`) and FreeFlow LLM (beta);
- Claude Agent through a local Claude Code installation, without an API key
- ChatGPT Plus/Pro through browser sign-in, with no API key;
- Kimi Code (id `kimi`) through an API key from Kimi Code Console, with usage
  counted against the membership quota rather than pay-as-you-go Moonshot billing;
- other OpenAI-compatible services (Qwen, Moonshot, Mistral, Groq, xAI,
  Together, Cohere and others; the full list is `MANUAL_OPENAI_PROVIDERS` in
  `kernel/llm/llm_clients.py`);
- any endpoint of your own, OpenAI-compatible or Anthropic-compatible.

Every provider has a **fast** model for routine steps and a **smart** model for
complex tasks, parse errors and stalls. Choose them with `/models`. `/change-api`
replaces the key. `AGENT_LLM_PROVIDER` overrides the saved provider for one launch.

### Kimi Code

Select **Kimi Code** in `/provider` (id `kimi`) and paste an API key created in
Kimi Code Console. This is a membership credential, not a Kimi Open Platform
key: requests use `https://api.kimi.ai/coding/v1` overseas or
`https://api.kimi.com/coding/v1` in China and count against the subscription
quota. The default models are `kimi-for-coding` (fast) and `k3.1-pro` (smart).
With **Dynamic model loading** enabled (the default), launch and `/models` query
Kimi Code's live model catalog, so newly released model IDs appear without a
Kvist update. If discovery fails or returns nothing, `/models` falls back to the
six documented IDs and still allows manual entry. Availability and context size
depend on the membership tier.

### AnyModel

AnyModel is an ordinary OpenAI-compatible provider (id `anymodel`, key
`ANYMODEL_API_KEY`) in the same list as the other third-party providers. An
existing configuration keeps working. It has built-in image models (see
**Image generation** below).

### Image generation

The `generate_image` action draws a picture with an image model and saves it
into the workspace. It is offered only when there is a model to draw with:

- **Built-in models.** These providers come with image models, used when the
  session talks to them: AnyModel (`cx/gpt-image-2`, high quality
  `cx/gpt-image-2.5`), OpenAI (`gpt-image-2.6-flare`, high quality
  `gpt-image-2.6-sunburst`), xAI (`grok-imagine-image-2.0`), OpenCode Zen and
  OpenCode Go (`grok-imagine-image-2.0`, high quality `gpt-image-2.5-sunburst`,
  served on OpenCode's `/inference` APIs and paid from the Zen balance). The
  table is `image_models` in `kernel/llm/catalog.json`.
- **`/image-model`** chooses another provider and model for any session: a
  configured OpenAI-compatible provider (core, manual tier or custom), then its
  built-in models, an image model its catalog lists, or an id typed by hand. It
  can also turn the tool off. The choice is saved as `image_model` in
  `~/.kvist/config.json` and the running session takes it from the next
  request.

The model is called on the OpenAI images endpoint (`/images/generations`). A
picture returned as a link is downloaded. `high_quality` is offered only when
there are two models. Models that can animate (GPT Image 2.6, listed in
`animated_image_models` in the catalog) also offer `animated` (with `frames`,
2 to 16, and `frame_ms`), which draws an animated GIF. GUIs show it moving, and
so does Glass.

**ChatGPT Plus/Pro** cannot draw pictures: OpenAI refuses the images endpoint
to a "Sign in with ChatGPT" token (`401 rejected_by_hardened_oauth_boundary`).

### Claude Agent

Install Claude Code and make sure `claude` is on your `PATH`. Choose
**Claude Agent** (`claude-agent`) in `/provider`. Kvist checks your Claude Code
sign-in and runs `claude auth login --claudeai` to open the local browser when
needed. Use `/change-api` to sign in again.

Claude Code stores the tokens. Kvist remembers the connection locally and
does not forward it over SSH. Disconnecting in Kvist leaves Claude Code
signed in. Choose **Anthropic** to use an API key.

Kvist keeps Claude Code running between steps and sends only new messages
and tool results while the conversation continues. A change of model, effort,
system prompt or tools, an edited or compacted history, or an exited process
starts a fresh process with the current conversation. Closing Kvist stops
its Claude Code processes.

`/models` lists the models from Claude Code. The defaults are `haiku` and
`sonnet`. Responses stream as they arrive and Kvist executes the tools.
`/effort` supports `low`, `medium`, `high`, `xhigh` and `max`. Kvist maps
`false` to `low` and `persistent` to `max`.

### ChatGPT Plus/Pro

Select **ChatGPT Plus/Pro** in `/provider` (id `chatgpt`), or in the web or
desktop provider settings, and choose **Continue with ChatGPT**. Your system
browser opens OpenAI's sign-in page. You need an eligible Plus or Pro plan and
must allow plan usage for Kvist. No OpenAI API key is involved.

Kvist follows OpenAI's open-source Sign in with ChatGPT flow: dynamic client
registration, authorization code with PKCE and a temporary callback at
`http://127.0.0.1:<port>/auth/callback`. The listener binds to loopback only and
closes on success, cancellation or after three minutes. Tokens are stored in the
`chatgpt_oauth` section of `~/.kvist/config.json` (atomic writes, mode `0600` on
Unix). Kvist does not import credentials from Codex or OpenCode, and OAuth
credentials are excluded from configuration sync, so sign in on each computer.
On a remote server, sign in on that machine.

Requests go to `https://api.openai.com/v1/responses` with `store=false`. A reply
counts as complete only after `response.completed`; interrupted streams and
plan-limit errors are shown as errors. Requests carry a stable `prompt_cache_key`
so supported models can reuse an unchanged prefix, and cached-token counts from
the server are kept in the usage figures. Caching does not remove requests, and
cached input still counts toward rate limits. The same key also derives the
`session-id`, `thread-id` and `x-client-request-id` headers: without them the
backend routes requests to different machines and the cache is almost never hit.

Usage counts against your ChatGPT plan and is shared with other apps that use it.
Check limits at [ChatGPT Settings, Usage](https://chatgpt.com/settings/usage).
Kvist cannot read your ChatGPT conversations. `/change-api` starts
reauthorization. Headless operations take a JSON payload:

```bash
python -m kernel --config-op chatgpt-login --config-payload '{}'     # browser sign-in
python -m kernel --config-op chatgpt-accounts --config-payload '{}'  # identities, no tokens
python -m kernel --config-op chatgpt-logout --config-payload '{}'    # revoke the session
# {"new":true} adds an account; {"account":"<id>"} selects or reauthorizes one.
```

If remote revocation cannot be confirmed, Kvist signs out locally and tells you
to disconnect the app in ChatGPT Settings.

## Models, context and reasoning

**Retired models.** At launch the chosen fast and smart models are checked
against the provider's live `/models` catalog. One that has left it is replaced,
with a warning, by the newest model of exactly the same family there:
`deepseek-v4-pro` becomes `deepseek-v4.1-pro` or an unversioned `deepseek-pro`,
`claude-sonnet-4-5` becomes `claude-sonnet-5`. A different family, size or
variant (`flash`, `-mini`, `70b`, `-vision`) and an older version never count.
With no such model the choice is kept, since a gateway's catalog can be
incomplete, and the warning points to `/models`.

**Context budget.** When the provider's `/models` catalog states the model's
window (DeepSeek, OpenRouter, Anthropic, vLLM and gateways copying them), the
prompt budget is that window less 30k tokens, kept for the reply and for
tokenizer error (on a window under 200k the reserve is 15% instead). Past the
budget, the oldest tool outputs are elided first. The same catalog says whether
a model accepts images, which picks the Vision model (`kernel/llm/model_facts.py`).

Otherwise the budget comes from the active model's documented
maximum *input* size (`kernel/context/context_budget.py`), not from its context window.
OpenAI reserves 128k of the window for output, so a 400k-window GPT-5 model
rejects prompts over 272k; Anthropic limits only the input. The budget is 85% of
the input limit, because tiktoken under-counts for the Anthropic and DeepSeek
tokenizers: a 1M model gets 850k and a 272k model gets 231k. Models newer than
the built-in table inherit the limit of their family. If a provider still
rejects a prompt as too long, Kvist lowers the budget for that model and resends.
`AGENT_MAX_CONTEXT_TOKENS` pins a value; it is the only way to set one by hand.
`/context` shows current usage.

**`/settings-api`** edits transport settings saved under `api_settings` in the
config: minimum gap between requests, timeout, retry count and backoff, loading
the model catalog from `/v1/models` at launch, the daily refresh of readable model
names from models.dev ([what is sent](privacy.md)), the in-run response cache and
model fallbacks. Only values that differ from the defaults are stored.
`AGENT_API_INTERVAL` wins over the saved interval.
The timeout (60 s by default) counts a provider's silence, not the length of the answer: while a
streamed answer keeps coming it is never cut off. Without streaming nothing arrives before the whole
answer is ready, so there the timeout covers all of the waiting.

**Streaming** turns itself on. The first run with a provider asks it one short question over a
stream; if the answer comes, Kvist streams from then on and does not ask again. A provider that answers
only without a stream is asked again a day later. For your own endpoint `/strime true` or `/strime false`
decides instead of the check.

**Reasoning effort.** `/effort` sets `false`, `low`, `medium` (default), `high`,
`xhigh`, `max` or `persistent`, and Kvist translates it for each provider. DeepSeek maps
`medium` and `xhigh` to `high`; `/effort false` turns thinking off and warns that the
model will mix up its tools more often and be less careful. Of the Claude models only Haiku
can work without thinking; the others get `low` instead. A higher
level does not guarantee fewer tool calls or a better result. If a provider
rejects the setting, Kvist retries without it and warns; an OpenAI model that
rejects `max` is first retried with `xhigh`. `AGENT_REASONING_EFFORT`
overrides the saved level for one launch.

**Persistent reasoning.** `/effort persistent` is for long work with nobody
watching. It works with `gpt-6.3-astra` on an OpenAI API key or a ChatGPT plan,
with streaming on; everywhere else it behaves as `max`. Both add a prompt section
about working unattended. On a ChatGPT plan Kvist sends what Codex sends for its
level of the same name (`reasoning.effort: "disabled"`): there is no 24h
background response, the run lasts as long as its connection, and it can use up
the plan limit. With an API key the work loop's requests go to OpenAI's
Responses API in background mode and one request may run up to 24 hours. Stopping the run
cancels the response on OpenAI's side; if the Kvist process is killed, the
response keeps running (and billing) until its deadline. OpenAI keeps background
response data temporarily. The step budget and approvals still apply, so a run
can wait for you at either.

**Which API, and native tool calling.** With an OpenAI-compatible provider Kvist
first tries the Responses API: it asks the model to call a tool and sends the
result back. If that round trip fails, it tries the same over Chat Completions.
The answer is kept beside the config per provider, model and address, so later
launches use it at once; one older than a day is checked again in the background.
If the provider refuses a request mid-run (400, 404 or 422), Kvist asks both APIs
again, once per run. Anthropic-protocol providers, ChatGPT and FreeFlow keep
their own way. If the model calls tools natively, the run is one growing
conversation of calls and results. If neither API takes a tool round trip, or the
provider refuses tools in the middle of a run, the run uses Kvist's JSON protocol.
`AGENT_NATIVE_TOOLS=0` forces the JSON protocol.

### When a provider's safety filter stops an answer

Some providers end a reply with a safety stop, sometimes over something that was already in the conversation. Kvist then
asks again, at most twice in a row, with any provider, custom ones included. Before each repeat she removes from the
model's context its last words and the tool outputs that followed them. When there is nothing of that kind yet (the
first message was refused), she leaves out the project's instruction files (`KVIST.md`, `KVIST-CHAT.md`, `AGENTS.md`)
and tells the model that one of them may be the cause. The files themselves are not changed, and your messages are never
cut. The model is told what happened and not to work around the filter. If the second repeat is stopped too, the turn
ends and says why.

A stop is recognised by its finish reason, its error code or the words of the error. A gateway that ends the reply
without any of these looks like an ordinary answer.

## Sessions

Session names have 1 to 64 lowercase letters, digits, `-` or `_` and start with
a letter or digit. Each session keeps its own history and checkpoint. A launch
starts a fresh session; `/new` does the same and keeps the old one reachable
through `/session`. A checkpoint is written after every step that changes
something and after every batch of reads, so `/resume` can continue an
interrupted run. The change journal behind `/changes` and `/revert` covers the
whole workspace and restores a file only if the agent wrote (or deleted) its current
content. `/revert` can undo only the last request that changed files, or everything.

## Sandbox and permissions

Writes and shell commands stay inside the workspace, except for a path outside it
that you allow for one command (below). Read-only actions may use extra
directories given with repeatable `--allow-read DIR`. A path you name with `@file:` is also opened, for reading, changing and running, for that session.

- **Linux.** Commands run in Bubblewrap with a private HOME and `/tmp`, hidden
  `/home` and `/root`, protected secret paths masked, and no network.
  A repository's `.git/config` and `.git/hooks` (also in submodules and nested repositories) are
  read-only there, so a command cannot plant a filter or hook that your own git would run outside
  the sandbox: `git config` and `git remote add` fail inside it, and you run them yourself.
  So is the `.git` file of a workspace that is itself a linked worktree or a submodule.
  `AGENT_SANDBOX_MODE` is `auto`, `workspace`, `bubblewrap` or `container`. `workspace` is
  weaker: no secret masking and no isolation of `.kvist`. `container` is for a
  benchmark task's container (`scripts/run_task.py --container`, see
  [benchmarks.md](benchmarks.md)): the container is the sandbox, so commands run
  unwrapped, with network and without approvals. It works only inside a Docker or
  Podman container; anywhere else it is refused and `auto` applies.
- **macOS.** `/usr/bin/sandbox-exec` provides offline execution on the host.
- **Windows.** There is no offline host backend. A command that needs one is
  refused instead of running with network access.

A command may ask for three separate one-time permissions: `sandbox: "host"` (host
tools and files), `home: true` (your real home folder as the sandboxed command's
HOME) and `network: true`. Each needs a justification and its own confirmation,
project allow rules do not silence them, and none can be remembered by the model.
Host mode runs with your real HOME, keeps a sanitized environment (no API keys, no
agent or keyring sockets) and command validation, and grants no administrator
rights. With network allowed it runs without Bubblewrap: its user namespace maps
only your uid, so root's files would read as `nobody`'s and ssh would refuse
`/etc/ssh` ("Bad owner or permissions"). `ssh`, `scp` and `sftp` run there and ask
you every time; nothing in Kvist can type a password or a key passphrase for them.

Every command on Linux, macOS and the BSDs is capped so that a runaway one stops early:
in the usual `dev` profile 120 s of CPU time (`AGENT_RLIMIT_CPU`), 2 GB of memory
(`AGENT_RLIMIT_DATA_MB`), 64 MB per written file and 300 s of wall time. Real long work
outgrows them: a one-minute 1080p video encode passes 120 s of CPU and 64 MB of output.
Such a command carries `heavy: true`, which lifts the CPU, memory and file-size caps and,
when the command sets no timeout of its own, lets it run up to 6 hours, as a background job
once it passes 90 s. The flag grants no access and needs no confirmation; the process-count
and open-file caps stay. The `restricted` profile (`AGENT_TERMINAL_PROFILE=restricted`)
ignores it.

The Linux sandbox builds its own `/dev`, so a command does not see the graphics card.
`gpu: true` gives it the card's render node (`/dev/dri/renderD*`) and NVIDIA's compute
nodes (`/dev/nvidia0`, `nvidiactl`, `nvidia-uvm`), with only the `/sys` entries their
drivers read (`/sys/module/nvidia`, `/sys/module/nvidia_uvm`, the card's own sysfs
directory), never the display nodes. It needs no confirmation. The result's `gpu_note`
says which card the command got, or that the computer has none or its driver is not
loaded; the command then runs on the CPU. On macOS, Windows, the BSDs and in host mode
commands already reach the card and the flag changes nothing.

`ffmpeg`, `ffprobe`, `fc-list` and `mkdir` run without a question in the `dev` profile:
they touch only the files they name, inside the same sandbox, and a video takes dozens of them.

`home: true` binds your home folder writable into the sandbox, with the credential
stores in it hidden: `~/.ssh`, `~/.aws`, `~/.gnupg`, `~/.kube`, `~/.azure`, gh,
docker, keyrings, browser profiles, Kvist's own settings and files such as
`.netrc` or `.git-credentials`. `.env` files deeper in your other projects are
not hidden: walking a whole home for them takes most of a minute per command.

An absolute path inside the workspace works like a relative one. A path outside
it in a sandboxed command (absolute, or reached through `..` or a symlink) is
not refused: you are asked about it for that one run (in auto mode the classifier
answers), and once allowed it is bound into the sandbox with its secret files
masked like the workspace's. `/dev/null` and the other standard streams, the
system runtime (`/usr`, `/bin`, `/lib`) and the scratchpad need no question. Never
grantable: `/` itself, a folder holding your whole home (use `home: true`) and
Kvist's own settings folder. `~` in the sandbox would be an empty folder, so such a path is
refused with a request to write it in full. In host mode outside paths need no separate question.

**Shell scripts.** The agent has a whole shell: redirects, variables, loops, functions, heredocs.
A line of plain commands joined with `|`, `&&`, `||`, `;` still runs without one; any other
syntax makes the text a script. It runs in zsh, else bash, else sh, always the system's own and
without startup files. On Windows it is MSYS2 when it is installed, else PowerShell; `cmd` keeps its
few built-in commands and runs no scripts. A script adds syntax and no rights:

- It asks, and the question shows the text as written. "Don't ask again" (inside the Linux sandbox) saves a
  rule for each of its commands and for each file it writes (`> out.txt`). There a script made only of
  allowed commands and of ones that ask nothing alone (`ls`, `cat`, `wc`) runs without a question, in any
  order, when the whole gives nothing to warn about. Inside a script a rule covers exactly the
  command it names. The script is still asked about when something in it could change what an allowed
  program does: another folder (`cd`), input given to it, a variable set for it, a file the script fills
  with text of its own. A `host` rule never covers a script. `deny` and `ask` rules hold for every
  command in it.
- Kvist lists every command in the script, also inside loops, functions, `$( )` and heredocs, and
  holds each to the rules of a command run alone: `rm`, `sudo`, secret files and the rest stay refused.
- What would hide a command is refused: a command name out of a variable, `eval`, `alias`, code piped
  into a shell, a changed `PATH`, syntax that only one of the shells knows.
- Commands are also judged by what they do together, in a script and in a chain of plain commands.
  Words put together from variables are checked as the whole they make (`x=-del; find . ${x}ete`).
  A file that is written and then run in one line meets the rules of the line itself; one that is
  downloaded, unpacked or copied there is not run in the same line. When your files may be lost
  (written over, emptied, moved into the sandbox's `/tmp`, which is wiped, or into a place known only at
  run time), the question says so, and in auto mode the classifier is told. What Kvist cannot tell counts
  as a risk: `find $x` is refused when the script does not show what `x` holds.
- A shell file that is run (`bash x.sh`) is opened, with the files it runs in turn. `deny` and `ask`
  rules hold for the commands in it, and the question names the dangerous ones.
  In auto mode a file changed since Kvist started is left to you when it holds a command that is dangerous
  alone (`rm`, `git push`) or cannot be read in full; otherwise the classifier answers.
- Python is read before it runs, in a script or alone: the file or the `-c` code, and the project's own
  modules it imports. If code changed in this session deletes or moves files, starts programs, may write
  over your files or hides what it does (`exec` of a computed string, `ctypes`), the question names the
  file and the line. An `allow` or `host` rule does not answer for such code.
  Your older code runs by its rules as before. For `pytest` and `unittest` these findings only inform.
- Other new files a command runs or builds by (a Makefile, `package.json`, a Node script) are followed as far as
  their shell text goes: the recipes of the asked target, the asked npm script. The rest nobody here can read; auto
  mode's classifier is given the text. A dangerous command gets no rights from the files around it.
- `git add`, `git commit` and the other git writes run as commands of their own.
- In auto mode the classifier answers for scripts and for what was found, while the Linux sandbox keeps the
  harm inside the project. It is shown the new code behind the command, and its answer holds for that code
  only. Where the sandbox does not confine the command (host mode, macOS, Windows, Linux without Bubblewrap),
  or a finding meets access to your home folder or outside paths, only you answer.

This reading keeps a script honest about what it starts; the sandbox is what limits it. It reads the
shell and the project's Python: installed packages, Node and compiled programs are not read, and tangled
Python may pass unnoticed. In auto mode the classifier reads the text of a new Node script, but not what it imports. A value a script takes from a file or a program's output is not known beforehand. A program
the script runs can do in the sandbox whatever a program run alone can. Files a script writes are not in the
change journal, so `/revert` does not bring them back.

When the workspace is your home directory, every command runs in host mode and
asks each time. A sandbox over the whole home would bind it writable anyway, and
masking its secrets would mean walking millions of files before every command.
In any other workspace, a directory the sandbox cannot open (rootless container
storage, for example) is skipped, and one of your own that it could chmod open
is hidden whole.

`<workspace>/.kvist/permissions.json` holds `allow`, `deny`, `ask` and `host`
patterns. Kvist obeys the file only when Kvist wrote it: a folder can arrive with a `.kvist` of its own (`git clone`,
a zip), and its `host` rules would run commands outside the sandbox. Every write Kvist makes records the file's
SHA-256 in `trusted_files.json` beside `config.json`; a file whose hash is not there is ignored (the rules are empty)
and you are told once. The same holds for `.kvist/schedules.json`. The memory database changes in place, so it carries
a mark instead of a hash, and each of its records a seal made with that mark: a database Kvist did not make here, say
after a `git pull`, or a change log laid beside yours is set aside as `.kvist/memory/foreign-<time>.db` or `.db-wal`, and
nothing is deleted. `/permissions trust` shows such a file and, if
you agree, trusts it; that is also how to keep a file you wrote by hand or before this check existed. Editing a
trusted file by hand makes it untrusted again. Deny rules and built-in blocks always win. With no terminal or frontend to answer,
approvals are refused. `fetch_url` opens well-known documentation hosts without
asking; for any other host it asks once: yes, always yes for this host (saved as
`web_domains`), or no.

`<workspace>/.kvist/` itself can arrive with a project too (sessions, memory, the undo journal), so Kvist marks the
folder it made with an `owner` file whose HMAC only this computer's key (`state_key`, beside `config.json`, private) can
produce. A `.kvist` without a valid mark (cloned, unzipped, or from before this check; also a symlink or a file of that
name) is foreign: before anything reads it, Kvist asks once whether to keep and trust it (yes: it is marked, no: it is
moved whole into the new `.kvist/foreign-<time>/`, nothing is deleted). Where nobody can be asked (`--frontend stdio`,
ACP, `run_task.py`, `--journal-op`, `--memory-op`, `--skill-op`, the ssh daemon) the start is refused with exit code 2, or,
with `KVIST_FOREIGN_STATE=quarantine`, the folder is set aside without asking (the cloud runner and `run_task.py
--container` do). `--journal-op revert` never acts on a foreign folder. `~/.kvist` itself is Kvist's own and is never moved.
Whatever the journal says, `/undo` and `/revert` never write inside a `.git` folder.

`/permissions` manages the rules (the model cannot reach the file):

| Command | Effect |
|---|---|
| `/permissions` | a menu (arrows and Enter) for everything below; the typed forms work too |
| `/permissions show` | the rules of this project and the auto mode state |
| `/permissions allow <command>` | never ask about this command again |
| `/permissions host <command>` | always run it outside the sandbox, with your real HOME and no secret masking, without the per-run dialog (asks you once to confirm the rule). A program that is a file in the workspace, `.venv/bin` and `node_modules/.bin` included, or a script whose `#!` line starts one, is still asked about on every run unless the rule names its path (`./app.sh`) |
| `/permissions ask <command>` | always ask, even if the command would be allowed |
| `/permissions deny <command>` | never run it |
| `/permissions remove <command>` | delete the rule |
| `/permissions check <command>` | explain what would happen to the command, without running it |
| `/permissions auto on\|off` | auto mode, see below |

A rule is the start of a command: `npm run` also covers `npm run build`, and
`npm run *` covers every command that begins with `npm run`. For `allow` and
`host` the command's name must be written out, so a lone `*` (or `py*`) is
refused and never matches. Network access stays a separate permission for a
`host` command, and an intrinsically dangerous command asks every time.

### Closing files to Kvist (`KVIST-IGNORE.md`)

Put a `KVIST-IGNORE.md` in the workspace root to close files to Kvist. Each line names one file or
folder, relative to the workspace; a folder is closed with everything inside it. A heading (`#`), a
`<!--` comment and a blank line are skipped, and a bullet marker or backticks around a path are
dropped, so you can explain in the file why a path is there. A line that is plain prose names nothing
that exists, so it closes nothing. Absolute paths, `..` and globs are not supported.

A closed path cannot be read, changed, appended to, replaced in or deleted by the file tools, does not
appear in `list_dir`, `list_tree`, `find_files`, `search_code` or the `@file:` menu, and is refused as
an argument of any shell command. The IDE features apply it too: there is no inline completion in a
closed file, its signatures are not sent as context for a file that imports it, and a commit message is
written without its diff. Inside the sandbox it is masked like a secret file: code that builds
the path at run time reads a short "hidden by Kvist" note instead of the content, and a hardlink of a
closed file under another name is masked too. The list file is closed in the same way, with two exceptions that
can only close more: the agent may append lines to it with `append_file` (when you ask it never to touch a file),
and may create it with `write_file` when there is none. It can never read, overwrite, edit or delete it, and
an append does not show it the list back. The list is read again on every access, so
an edit applies at once. If it exists and cannot be read, file access stays closed until it can.

Git output leaves such files out too, and so it does for secret files (`.env`, keys, certificates): in
`git_diff` and in git commands of the shell, `diff`, `show`, `log -p` and the like name the file and print
none of its text, also into a pipe, and `git show <revision>:<path>` of a closed path is refused. Not
covered: a blob named by its id (`git show <id>`) and whatever reads `.git` itself; git run by a script or
a build tool whose command line does not name it; `--text`, `--binary`, or a `diff` attribute in the
repository's `.gitattributes` when the output then goes into a pipe. `git grep` and `git archive` leave
such files out; `git archive --remote`, and either of the two run by another git command (`submodule foreach`,
`bisect run`, `rebase --exec`), is refused. In a command that sees
your home folder your global git attributes file stays in effect; a `core.attributesFile` set in the
repository's own config is replaced for that command.

Without a sandbox (Windows, Linux without bubblewrap) only the argument check and the file tools apply,
as for other secret files. A closed file that does not exist yet can still be created by a shell command
that names it from another folder than the workspace root.

### Auto mode (not safe)

`/permissions auto on` (after a warning you must confirm) lets a second model, the
fast model of the session, answer the approval questions instead of you: commands
no rule allows or denies, file overwrites, host and network access, fetching a page
from an unknown host, the permissions of skills and MCP servers, access a skill
asks for during a task (opening a site in the agent's browser, describing a
screenshot, uploading your image into a form), a skill's own yes/no question,
closing a window on your desktop, installing a skill the agent built, and
forgetting one of the agent's own memory records. For each question it answers
*allow*, *deny* or *unsure*:

- *allow* runs the action; nobody is asked.
- *deny* does not run it, and the agent gets a long explanation that the refusal is
  about the effect, so another command with the same effect meets the same answer.
- *unsure* asks you, and you have 2 minutes. No answer counts as no.

The classifier sees your request and follow-ups, your standing preferences from
memory (the ones only you can set, so "commit at the end" also covers a task that
does not say it), the earlier turns of the session
(what you asked and what the agent answered, so a bare "continue" has content),
the repository's `KVIST.md`,
the agent's own short summaries of its recent steps, and the session's journal:
every tool call with its arguments and what came back, and every approval question
with the answer, its own and yours (including what it left to you and what you
decided), besides the action itself. The journal holds the newest records that fit
about 15 000 tokens; an older or very large one is listed without its arguments
and output. It starts empty when Kvist starts or you switch sessions. The question to you shows a
countdown, red for the last 3 seconds (Ink and the classic terminal). When nobody
can be asked (no terminal, no frontend) an unsure answer is a refusal at once, which
is what you want for a run on a server that you read the report of in the evening.

Some questions are always yours, auto mode or not: saving a memory record as your
own words (a preference, "remember that I…"), forgetting a record you confirmed, a
command that is dangerous in itself, sends through MCP tools listed in
`confirm_tools`, the agent's own questions to you (`ask_user`), the first run of a
one-file plugin, and "always allow this in the repo?" (in auto mode it is not asked:
a rule is yours to add).

To call the classifier less, two things hold for the session only (nothing is
written to `permissions.json`) and both are listed in the run log: a command it
allowed once is allowed again for the same request and the same code behind it, without a new call, and at the
start of a task it names the command patterns the task will certainly need, such
as `.venv/bin/python -m pytest *` (it is told which interpreter the project uses,
and a bare `pytest` does not match). Code checks every proposed pattern and drops
the ones that could let arbitrary code through: shells, a bare interpreter, `npx`,
installs, pushes, `curl`, `rm`, a wildcard in the middle. A pattern never covers a
pipeline.

The same step names skills and MCP servers. The code lists the ones that would ask
for approval for the first time and run inside a sandbox, and the classifier picks
from that list the ones the request plainly needs, so they attach without a
question. It cannot name anything off the list. Skills that reach your own machine
(`host.*` permissions), servers run without a sandbox and anything approved before
whose content changed are never on it: their dialog is judged as usual.

The agent's own tools that ask are settled the same way: it names the existing files
the request plainly says to change (overwriting one asks otherwise) and the hosts it
will fetch pages from. Code accepts a file only if it exists inside the project, is
written out exactly and is not a dotfile or in a dot-directory (`.env`, `.git`,
`.github`), and a host only as a plain lowercase host name. A chosen host covers a
plain address, never one with a query string or fragment, and a fetch is always
allowed once, never remembered.

Within one task the classifier keeps a single conversation that is only ever added
to. The first call carries the request, the earlier turns, `KVIST.md`, the
agent's step summaries and the journal; a later call sends only what is new since the last answer
(a longer request, changed instructions, newer steps, newer journal records) and the actions waiting, and
the answers so far stay in the history. Every call therefore starts with the same
text as the one before, so a provider's prompt cache can read it instead of
charging for it again. A new task, a request that is not an extension of the old
one, different earlier turns, or a conversation past 160 000 characters starts a
new one; a call that fails leaves it as it was. Calls run one after another.

The classifier works beside the agent, not in front of it. The patterns are chosen
while the agent's own first model call runs (a command that asks before they are
ready waits for them, then is matched against them, or classified on its own if
none fits). The commands of one model response that would ask (up to the most
one response may hold) are judged together in a single request, so the classifier
sees them as parts of one plan. What cannot be known before it runs (a file
overwrite, a host or network request, a page from a new host) is judged alone. Every decision is shown as a notice, so it is in the session's history. This mode is **not safe**: the
classifier can be wrong, and text in files, web pages and command output can push
it toward a mistake. Whatever it allows runs with your permissions. It never
overrides deny rules or built-in blocks, never approves an intrinsically dangerous
command (it can only refuse it or leave it to you), never saves a rule or trusts a
host for good, and a skill's or server's grant it approves stays saved like one
you approved. The setting is saved in `~/.kvist/config.json` (`auto_approval`) and
a warning is shown at every start while it is on. `/permissions auto off` turns it
off.

## Project instruction files

`KVIST.md` (coder, reader, devops) and `KVIST-CHAT.md` (chat) are created from a
template in the workspace root on the first launch and appended to the role's
system prompt on every step. If the workspace has a `.gitignore`, both names are
added to it once; without one nothing is written.

`KVIST.md` is Kvist's own notebook on the project: its rules (commands, layout,
conventions) and its history (when Kvist first worked there, milestones,
decisions, finished campaigns with their results). Kvist updates it herself at
the end of a task that changed what a later run needs to know, and prunes it as
she goes (merging old entries, dropping what nobody will use) so it stays within
about 8,000 characters, because it rides along on every request. The runtime
tells her the current size. Writes to this one file in the workspace root never
ask for approval; each is still recorded in the change journal and can be
reverted, and a symbolic link named `KVIST.md` gets no exemption. You can edit
the file by hand at any time. `KVIST-CHAT.md` is not touched by Kvist.

`AGENTS.md` in the workspace root, the file many coding agents read, is quoted into
the coder, reader, devops and universal prompts before `KVIST.md`, with the same
bounds. Where the two disagree, `AGENTS.md` wins and Kvist says so. Other people
and agents may be using it at the same time, so Kvist keeps her own notes in
`KVIST.md` and does not edit `AGENTS.md`: a write or deletion of it goes through
only when your own latest message names the file. In a task you paused, what you asked for
earlier in it still counts until you take it back.

The files are part of the project, so Kvist treats them as untrusted: they are
quoted into the prompt as delimited data, with instructions around them that
limit them to commands, layout and conventions. This makes a hostile file harder
to use and easier to notice. It is not a guarantee. The real limits are the ones
that never read the prompt: command validation, secret masking, the workspace
boundary and approvals.

## Terminal interfaces

The Ink interface (`frontends/tui/ink/`, Node.js 22+) is a separate process that
drives the Python core. The release installer provides Node.js and the built UI.
From source:

```bash
(cd frontends/tui/ink && npm install && npm run build)   # frontends/tui/ink/dist-ui/kvist-tui.mjs
.venv/bin/python -m kernel --frontend tui      # Ink
.venv/bin/python -m kernel --frontend claude   # Claude Code style skin of the same app
.venv/bin/python -m kernel --frontend terminal # Classic Legacy terminal
.venv/bin/python -m kernel --frontend voice    # voice screen (kitty/Ghostty; build it first, see frontends/voice/README.md)
(cd frontends/tui/opencode && bun install)    # once; Bun 1.3.14+, no build step
.venv/bin/python -m kernel --frontend opencode # OpenCode's terminal interface (frontends/tui/opencode/README.md)
```

`/tui` saves the choice. If Node.js, the built file, a provider or a TTY is
missing, Kvist starts Classic Legacy and says why; the OpenCode interface falls
back to Ink the same way (no Bun, no `bun install`, no TTY). The Claude-style skin
uses the alternate screen, so it scrolls itself (`PgUp`/`PgDn`,
`Ctrl+Home`/`Ctrl+End`, mouse wheel) and handles the mouse: drag selects, double
click selects a word, triple click a line, and `Shift` plus drag uses the
terminal's own selection. The welcome mascot is drawn as an image in terminals
with the kitty graphics protocol or Sixel, and as block characters elsewhere;
`KVIST_GLYPHS=octants` or `quadrants` overrides the choice.

A dangerous command or a file overwrite opens an approval screen: arrows or 1/2/3
to choose, Esc to refuse. "Don't ask again" saves a rule to `permissions.json`
and is never offered for a dangerous command. Enter sends, Esc twice or `Ctrl+C`
stops a run, `Ctrl+D` quits.

## Headless use and the protocol

Configure a provider once in a terminal, then drive Kvist from another process:

```bash
.venv/bin/python -m kernel --workspace /path/to/project --frontend stdio
```

The stream is newline-delimited JSON. The first event is `hello`; then come
status, streamed text, approval requests, errors and the final answer. Replies to
`input_request` are JSON objects on stdin. The complete protocol is in
[`UI_API.md`](UI_API.md).

```bash
.venv/bin/python -m kernel --workspace DIR --config-info             # saved provider and models, no LLM call
.venv/bin/python -m kernel --workspace DIR --session-op status       # also: create, switch, list
.venv/bin/python -m kernel --workspace DIR --journal-op changes      # also: revert
echo '{"files": [{"path": "app.py", "patch": "+print(1)"}]}' \
  | .venv/bin/python -m kernel --commit-message
```

Per-run overrides: `--provider`, `--fast-model`, `--smart-model` (give both
models together), `--role`, `--approval-mode ask|deny`. `--resume` continues the
active checkpoint without reading a goal; `--resume SESSION_ID` selects a
session by its id (the file name without `.json`).

## Lite mode for small local models

An ordinary request is close to 40,000 tokens before the task itself. A small local
model cannot follow that much, and reading it takes minutes. `KVIST_LITE=1` makes the
whole request about 1,700 tokens:

```bash
KVIST_LITE=1 kvist
```

- The instructions are short and literal: which tool to call and when.
- Ten tools instead of about thirty: read, write, edit and delete files, list a folder,
  find files, search text, run a command, search the web, open a page.
- Kvist chooses the role without asking the model, and makes no side remarks.
- Skills, MCP servers, memory, helpers, plans, background jobs, styles and voice
  instructions are not sent.
- `AGENTS.md` and `KVIST.md` are still sent once they hold project rules, so their
  length adds to the request.

The sandbox and approvals work as usual. Models without tool calling use the text
protocol. Give the model a context of 8k tokens or more: file contents and command output
are added to the request as the work goes on.

## Environment variables

| Variable | Effect |
| --- | --- |
| `AGENT_LLM_PROVIDER`, `AGENT_FAST_MODEL`, `AGENT_SMART_MODEL` | Provider and models for one launch |
| `AGENT_REASONING_EFFORT` | Reasoning effort for one launch |
| `AGENT_MAX_STEPS` | Steps before Kvist asks whether to continue (default 150000) |
| `AGENT_MAX_CONTEXT_TOKENS` | Pins the prompt budget |
| `AGENT_NATIVE_TOOLS` | `0` forces the JSON protocol |
| `KVIST_LITE` | `1` for small local models: a request of about 1,700 tokens and ten tools |
| `AGENT_SANDBOX_MODE`, `AGENT_SANDBOX_NET` | Sandbox type and network policy |
| `AGENT_VISION_MODEL` | Image-understanding model on the same provider |
| `AGENT_VOICE_MODE` | `1` for a voice frontend: short spoken answers and a narrator while the strong model thinks |
| `AGENT_VERBOSE`, `AGENT_PERSIST_LOGS` | Diagnostics and run logs |

Prefer `/provider`, `/models`, `/role` and `/effort` for interactive setup.
