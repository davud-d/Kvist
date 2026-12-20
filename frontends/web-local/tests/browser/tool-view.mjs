// What the core's tool view (docs/TOOL_VIEW.md) sends for the few actions these tests draw: the `tool` object of
// a step, and the `{kind, name}` of its action_result. A fake core must emit what the real one does.
const VIEWS = {
    read_file: ['read', 'Read file', 'Чтение файла'], read_multiple_files: ['read', 'Read files', 'Чтение файлов'],
    run_shell: ['terminal', 'Terminal', 'Терминал'], replace_in_file: ['edit', 'Edit', 'Изменения'],
    write_file: ['write', 'Write file', 'Создание файла'], search_code: ['search', 'Search in files', 'Поиск по файлам'],
    find_files: ['search', 'Find files', 'Поиск файлов'], list_dir: ['list', 'Folder contents', 'Содержимое папки'],
    web_search: ['web', 'Web search', 'Поиск в интернете'], fetch_url: ['web', 'Read web page', 'Чтение страницы'],
    delegate_task: ['handoff', 'Handoff note', 'Заметка о передаче'], git_status: ['git', 'Git status', 'Состояние Git'],
};

export const toolRef = type => {
    const [kind, en, ru] = VIEWS[type];
    return { kind, name: { en, ru } };
};

export function toolOf(type, args = {}) {
    const input = { ...args };
    if (Array.isArray(input.command)) input.command = input.command.join(' ');
    if (input.pattern) { input.query = input.pattern; delete input.pattern; }
    if (type === 'delegate_task') delete input.task;
    const target = args.path || input.command || (args.paths || []).join(', ') || (input.query && (type === 'find_files' ? input.query : `"${input.query}"`)) || args.url || args.task || '';
    return { ...toolRef(type), target, input };
}
