// What the core's translation (docs/TOOL_VIEW.md) makes of the few internal actions the tests script, so a test
// can still say `run_shell` and the frontend still receives only what the real core sends.
const TABLE = {
  run_shell: ["terminal", "Terminal", "Терминал"],
  read_file: ["read", "Read file", "Чтение файла"],
  read_multiple_files: ["read", "Read files", "Чтение файлов"],
  write_file: ["write", "Write file", "Создание файла"],
  append_file: ["edit", "Edit", "Изменения"],
  replace_in_file: ["edit", "Edit", "Изменения"],
  delete_file: ["delete", "Delete", "Удаление"],
  list_dir: ["list", "Folder contents", "Содержимое папки"],
  list_tree: ["list", "Folder tree", "Структура папки"],
  search_code: ["search", "Search in files", "Поиск по файлам"],
  find_files: ["search", "Find files", "Поиск файлов"],
  git_status: ["git", "Git status", "Состояние Git"],
  git_diff: ["git", "Git changes", "Изменения в Git"],
  web_search: ["web", "Web search", "Поиск в интернете"],
  fetch_url: ["web", "Read web page", "Чтение страницы"],
  delegate_task: ["handoff", "Handoff note", "Заметка о передаче"],
}

const TARGETS = ["path", "command", "query", "pattern", "url"]

export function toolOf(action, args = {}, purpose = "") {
  const background = action === "run_shell" && args.background === true
  const [kind, en, ru] = background ? ["terminal", "Background command", "Фоновая команда"] : (TABLE[action] ?? ["other", "Action", "Действие"])
  const input = { ...args }
  if (Array.isArray(input.command)) input.command = input.command.join(" ")
  // An append has no old text, and its text is the edit's new text.
  if (action === "append_file") input.new_text = input.content
  if (action === "append_file") delete input.content
  let target = ""
  for (const key of TARGETS) if (typeof input[key] === "string" && input[key]) { target = input[key]; break }
  if (!target && Array.isArray(input.paths)) target = input.paths.join(", ")
  return { kind, name: { en, ru }, target, ...(kind === "terminal" && purpose ? { purpose } : {}), input }
}

// An event as the tests write it (internal names) becomes the one the core sends.
export function presented(event) {
  const { action_type: action, action_args: args, action_description: purpose, ...rest } = event
  if (action === undefined) return event
  const tool = toolOf(action, args, purpose)
  if (event.type === "action_result") return { ...rest, tool: { kind: tool.kind, name: tool.name } }
  const { label, ...bare } = rest
  return { ...bare, tool }
}
