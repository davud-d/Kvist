# How a tool call is shown to the person

Russian version: [TOOL_VIEW.ru.md](TOOL_VIEW.ru.md).

The core works with internal action names (`replace_in_file`, `run_shell`, `skill_call`,
`browser__open_page`). The person in front of a frontend is often not a programmer, and those names say
nothing to them. So no internal name leaves the core: every event that describes a tool call carries a
`tool` object instead. The object holds what the call is, in words a person reads (Edit, Terminal,
Loading skill, Browser · Open page), and the data a frontend draws. A frontend draws only from it.

The model keeps working with the internal names. Its prompt tells it which words the person sees, so it can
talk to them in their words.

## Where the translation happens

One table, [`kernel/protocol/tool_view.json`](../kernel/protocol/tool_view.json), says how each action is
shown. Two implementations read it and must give the same answer for every event:

* `kernel/session-rs/src/tool_view.rs`, used by the native gateway (`kvist-session --gateway`, in front
  of every local `stdio-multi` interface) and by the native `--session-op history`;
* `kernel/protocol/tool_view.py`, used where the gateway is not: a core's own output (`--frontend stdio`
  and `stdio-multi`, through `tool_view.frontend_stream`), the Python `--session-op history` and
  `SessionStore.history` (the web interface), and the frontends that run inside the core's process.

`test_tool_view_native.py` runs both on the same events and compares the results.

The translation is a pure function of one event (`present(event) -> event or nothing`) and it is
idempotent: an event already translated is returned unchanged. A core started behind the gateway gets
`KVIST_TOOL_VIEW=native` and leaves the translation to it (it takes the variable out of its environment at
once, so a core it starts translates for itself); without the gateway the core translates itself.
Either way every event is translated exactly once before it reaches a frontend.

The journal keeps the internal form (`action_type`, `action_args`, `purpose`, `view`); it is read only by
the core and by `--session-op history`, which translates what it returns.

## The `tool` object

```json
{"kind": "edit", "name": {"en": "Edit", "ru": "Изменения"}, "target": "src/app.py",
 "input": {"path": "src/app.py", "old_text": "a", "new_text": "b"}}
```

| Field | Meaning |
| --- | --- |
| `kind` | Which card to draw. One of the `kinds` of the table: `terminal`, `read`, `write`, `edit`, `delete`, `list`, `search`, `web`, `git`, `skill`, `plan`, `question`, `wait`, `helper`, `memory`, `conversations`, `schedule`, `image`, `variants`, `handoff`, `feedback`, `tasks`, `answer`, `other`. A frontend that does not know a kind draws it as `other`: name and target on one line. |
| `name` | The call's name, `{"en", "ru"}`. Show the one of the interface's language. |
| `target` | What the call touches, as plain text in no language: a path, a command, `"query"`, a URL. May be `""`. |
| `skill` | Only for a skill's own tool: the skill's name, `{"en", "ru"}` (Browser / Браузер), shown before the tool's name. A call that is *about* a skill (loading it, reading its guide) names it in `name` instead: Load skill Browser / Подключение навыка Браузер. |
| `purpose` | Only for `kind: "terminal"`: why the command runs, in the conversation's language, as the model gave it. Absent when none was given. |
| `input` | The call's data a card needs, under the keys of the table's `input` maps (below). Absent keys were not given. |

`input` keys by kind: `terminal`: `command` (one string), `background`, `job_id`; `read`: `path`,
`start_line`, `end_line` or `paths`; `write`: `path`, `content`; `edit`: `path`, `old_text` (absent when the
text is appended), `new_text`; `delete`, `list`, `git`: `path`; `search`: `query`, `path`; `web`: `query` or
`url`; `wait`: `seconds`; `tasks`: `items`, the whole task list as it now stands, each
`{"title", "status"}` with the status `pending`, `in_progress` or `done`, and maybe
`doing`, the task in progress said as an action, for a status line. Other kinds carry no `input` keys: `name` and `target` say everything.

A frontend shows a call as `name` followed by `target` (and for a skill, `skill · name target`). It never
builds a name of its own from anything else.

## Events

| Event | Internal fields (removed) | Sent instead |
| --- | --- | --- |
| `step` | `action_type`, `action_args`, `action_description`, `purpose`, `view` | `tool` (full) |
| `action_result` | `action_type` | `tool: {kind, name}` (match the step by `call_id` for the rest) |
| `helper_activity`, `executor_activity` | `action_type`, `action_args`, `label`, `purpose`, `view` | `tool` (full) |
| `call_begin` | `tool` (the name the model called), `path`, `description`, `view` | `tool` (full); `description` is its `purpose` |
| `call_stream` | `tool` (the name the model called), `view` | `tool: {kind, name}`; `field` named by the table's `input` map (`append_file`'s `content` is `new_text`) |
| `manifest` | `action_types` | — |

A name the model called is an action, or a skill's tool: `<skill>__<tool>` (a `skill_call` with that skill
and tool), `mcp__<server>__<tool>` (skill `mcp:<server>`) or `skill_tool` (neither known); `path`, when not
empty, is its only argument.

**Calls the person never sees.** An action marked `hidden` (`final_answer`, `refuse`, `end_session`, and
`report_to_user` of older journals) is the model's own business: what it says reaches the person as the
core's own messages (the answer, the refusal, the warning and the closed-session notice). Its `step` keeps
only the model's words to the person: it loses its internal fields and gets no `tool`, and it is not sent at
all when `user_message` is empty or blank. Every other event about it (`action_result`, `call_begin`,
`call_stream`, `helper_activity`, `executor_activity`) is not sent. So a `step` without `tool` is words
only: show them, draw no card.

## The rules

Given an event's `action_type` *t*, arguments *a* (`action_args`, `{}` when absent) and the optional
`view` *v* and `purpose` *p*:

1. The entry *e* is `actions[t]`, or `fallback` when *t* is unknown.
2. When *e* has `ops`, the argument named by *e*`.by` (default `op`) picks one: a string value is the key
   as it is, a flag is `"true"` or `"false"`. The op entry *o* it finds overrides `name` and, if it has
   one, `target` (`run_shell` with `background: true` is a Background command).
3. `kind` is *e*`.kind`; `name` is (*o* or *e*)`.name`. A `{duration}` in a name is the argument named by
   *e*`.duration`, in seconds: whole seconds in at most the two largest units that are not zero
   (`1 min 30 s` / `1 мин 30 с`, `2 h 2 min` / `2 ч 2 мин`, `0 s` / `0 с`), never rounded. When that
   argument is not a number, is a flag or is negative, `{duration}` is taken out with the space before it.
   A `{skill}` in a name is the skill the call is about: *v*`.skill` in the name's language when given, else
   `a.skill` (its id, as an older journal has it), else taken out with the space before it.
4. `target` is *v*`.target` when it is a non-empty string (stripped): the core knows some targets better
   than the arguments do (a background job's command, a skill tool's target). Otherwise it follows the rule
   named by (*o* or *e*)`.target`:

   | Rule | Target |
   | --- | --- |
   | `none` | `""` |
   | `path` | `a.path` |
   | `folder` | `a.path`, or `"."` when empty |
   | `paths` | `a.paths` joined with `", "` |
   | `command` | `a.command` joined with `" "` (a string is taken as is) |
   | `query` | `a.query` in double quotes, `""` when empty |
   | `pattern` | `a.pattern` |
   | `url`, `job_id`, `question`, `prompt`, `task`, `session`, `agent_id`, `title`, `reference` | the argument of that name |
   | `role` | `a.target_role` |
   | `schedule_id` | `a.id` |
   | `executor` | `a.executor_id` |
   | `active_task` | the `title` of the first of `a.items` whose `status` is `in_progress` |

   A missing or non-string argument counts as `""`. Surrounding whitespace is stripped.
5. For `skill_call`: `name` is *v*`.name`, or `a.tool` made readable (below); `skill` is *v*`.skill`, or
   `a.skill` made readable, and absent when neither is given. No other action has a `skill`. An empty *v*
   entry counts as absent.
6. `purpose` is set only when `kind` is `terminal` and *p* is a non-empty string.
7. `input`: for each `source → key` of *e*`.input`, when `a[source]` exists and is not null,
   `input[key] = a[source]`; a `command` list becomes one string joined with `" "`. In `paths` and
   `command` lists only strings count.

"Made readable": `_` and `-` become spaces, the first letter is upper case (`open_page` → `Open page`), the
same text for both languages.

An event without `action_args` (an `action_result`, a helper's or executor's `result`) uses the same rules
with `a = {}`; an `action_result` keeps only `kind` and `name`.

**Names say what the call really does**, read from the tool's own description, not from its internal
name: `fetch_url` reads a page's text (Read web page / Чтение страницы), `helper update` replaces the
helper's task (New task for helper / Новая задача помощнице), `delegate_task` only records a note
(Handoff note / Заметка о передаче). Russian names are the words a person would use, as noun phrases
(Создание файла, Изменения, Подключение навыка), not word-for-word translations.

## Skill tools

A skill tool has a `view` in its manifest:

```json
{"name": "open_page", "view": {"name": {"en": "Open page", "ru": "Открытие страницы"}, "target": "{url}"}, ...}
```

`view.name` is the tool's name for the person, in both languages; `view.target` is a template over the
tool's arguments (`{url}`, `{path}`), rendered by the core when the call is made (a missing argument is
empty). The core puts the rendered result into the step's internal `view` with the skill's own `name`.
`kvist --skill-op check` refuses a tool without a `view`; a skill installed before views existed still
loads, and its tools are named by their ids made readable. An MCP tool has no manifest: it is shown under
its server's name, its own name made readable.

A target never shows what is typed: text typed into a field or a window can be a password. Name the field,
the key or the window instead (`{label}`, `{keys}`), or leave the target out.
