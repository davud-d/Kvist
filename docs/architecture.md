# How Kvist works

[Русская версия](architecture.ru.md) · [All documentation](README.md)

For the curious, and for anyone about to change something. You need no knowledge of the code to read it.

## The main idea

The model only proposes. It answers with a batch of actions such as "read this file" or "run this command", and an
ordinary Python program decides whether each may happen, does it, writes down what changed and shows the model the
result. Everything that matters for safety is therefore in code, not in a prompt.

```text
 interface            core (kernel/)                                       outside
┌──────────┐ request ┌────────────────────────────────────────┐
│ terminal │────────>│ role router ─> prompt ─> model ────────┼────> provider
│ VS Code  │         │                 ^          │ actions   │
│ browser  │ events  │                 │          v           │
│ your own │<────────│ result <─ executor: rules, approval ───┼────> files, sandboxed commands, web
└──────────┘         │              └─> change journal        │
                     └────────────────────────────────────────┘
```

## The path of a request

1. **Interface.** You type a task. The interface knows nothing about models or files: it sends text and draws events.
2. **Role.** Fixed rules, and where they do not decide, the fast model, choose a role: `coder`, `reader`, `devops`,
   `chat` or `universal`. The role sets the instructions and what is allowed: a `reader` cannot write.
3. **Prompt.** The core puts together the system instructions, the project's `KVIST.md`, facts about the system and Git,
   and the conversation. What came from files, commands or pages is marked as data, not as instructions.
4. **Model.** The answer is a batch of actions. A model with tool calling gets them as native tools. For one without,
   Kvist describes the same actions as JSON in text, which is why inexpensive models work too.
5. **Executor.** Each action is checked: does the path stay in the project, is the file closed, how risky is the command,
   what do the project's rules say. If needed, you are asked.
6. **Result.** The outcome goes back to the model and steps 4–6 repeat until it answers without actions.

## What protects your project

- **The sandbox.** On Linux commands run in Bubblewrap: the project is visible, your home folder is not, secret files are
  replaced by a note, and there is no network unless you allow it.
- **Approval.** Risky commands and leaving the sandbox stop and wait for you. No answer means no.
- **The change journal.** The old text of a file is on disk before the first change to it. If it cannot be saved, the
  file is not changed. This is what `/revert` uses.
- **File versions.** If a file changed since the agent read it, the agent has to read it again.
- **Git.** Before a commit Kvist checks whose edits it would take, so that it does not sweep in yours or those of another
  session.

The limits are in the [security policy](../SECURITY.md).

## Long work

- **Checkpoints.** The state is saved after every step, so a task survives a crash and `/resume` goes on.
- **Compaction.** When a conversation grows too long, a cheap model marks which pieces to cut. It does not retell them:
  what stays is word for word, and the originals stay on disk.
- **Helpers.** The agent can hand parts of the work to helpers with contexts of their own. A helper gets no more rights
  than the agent that started it.
- **Best-of.** Several attempts at one task run in separate Git worktrees, and you choose the result.
- **Memory.** Short records with their source and a mark of trust. What the agent concluded by itself never passes for
  something you said.

## Where to look

| Question | Place |
| --- | --- |
| The main loop and the call to the model | `kernel/agent/agent_runtime.py`, `agent_model.py` |
| The choice of a role | `kernel/agent/role_router.py` |
| The list of actions and how an answer is read | `kernel/protocol/protocol.py`, `parser.py` |
| Checking and running actions | `kernel/sandbox/executor.py`, `terminal.py` |
| How risky a command is | `kernel/sandbox/command_policy.py` |
| The Bubblewrap sandbox, secret files | `kernel/sandbox/sandbox.py`, `secret_paths.py` |
| `/revert` and the journal | `kernel/session/change_journal.py` |
| Providers and models, as data | `kernel/llm/catalog.json` |
| Instructions to the model | `kernel/prompts/` |
| Skills and MCP | `kernel/plugins/` |
| Events between core and interface | `kernel/protocol/frontend_protocol.py`, [UI_API.md](UI_API.md) |
| The interfaces | `frontends/`, each with its own README |

Three small Rust parts help the Python core: `kernel/session-rs` answers session and settings requests without starting
Python and opens the Space interface at once; `kernel/recorder-rs` records the agent's virtual screen; and some terminal
interfaces are written in Rust. Where the same logic exists in Python and Rust, tests compare the two.

## Why it is built this way

**Why so many interfaces?** They share one core and one protocol, so a new one draws events and does not repeat the logic.
You can [write your own](UI_API.md).

**Why JSON when there is tool calling?** Not every model has it, and choosing any model is the point of the project.

**Why ask, if there is a sandbox?** The sandbox limits what a command can reach. It does not know whether you wanted the
files in the project deleted.

Next: [contributing](../CONTRIBUTING.md).
