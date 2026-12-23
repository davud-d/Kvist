// Every word of the interface in English and Russian. The language follows
// KVIST_LANG, then LC_ALL / LANG.

use std::sync::OnceLock;

pub struct Strings {
    pub russian: bool,
    pub placeholder: &'static str,
    /// On the input's frame in shell mode.
    pub shell_mode: &'static str,
    /// The empty field in shell mode.
    pub shell_placeholder: &'static str,
    /// Under a typed command: the lines above the ones shown while it runs, the ones below once it ended.
    pub earlier_lines: &'static str,
    pub more_lines: &'static str,
    pub no_output: &'static str,
    pub command_failed: &'static str,
    pub placeholder_busy: &'static str,
    /// Before a message held until the turn ends.
    pub queued: &'static str,
    pub queued_count: &'static str,
    pub steering: &'static str,
    pub placeholder_steer: &'static str,
    pub recall_hint: &'static str,
    pub stopped_returned: &'static str,
    pub snow_on: &'static str,
    pub snow_off: &'static str,
    pub snow_not_saved: &'static str,
    /// The word at the end of a remembered line that takes it back.
    pub undo: &'static str,
    pub working: &'static str,
    pub stop_hint: &'static str,
    pub quit_again: &'static str,
    pub copy_hint: &'static str,
    pub copied: &'static str,
    pub no_clipboard_text: &'static str,
    pub no_clipboard: &'static str,
    pub too_many_images: &'static str,
    pub effort_busy: &'static str,
    pub help_title: &'static str,
    pub core_gone: &'static str,
    pub thinking: &'static str,
    pub thought_for: &'static str,
    pub delegating: &'static str,
    pub task: &'static str,
    pub toolcall: &'static str,
    pub toolcalls: &'static str,
    pub failed: &'static str,
    /// The helpers: the picker's title, a helper's states and the picker's keys.
    pub helpers: &'static str,
    pub helper: &'static str,
    pub running: &'static str,
    pub paused: &'static str,
    pub finished: &'static str,
    pub failed_state: &'static str,
    pub stopped_state: &'static str,
    pub unknown_end: &'static str,
    pub no_active_helpers: &'static str,
    pub no_inactive_helpers: &'static str,
    pub interrupt: &'static str,
    pub show_inactive: &'static str,
    pub show_active: &'static str,
    pub reading_helper: &'static str,
    pub new_session: &'static str,
    pub spent: &'static str,
    pub spent_unknown: &'static str,
    pub plan: &'static str,
    pub at_api_prices: &'static str,
    pub tokens_in: &'static str,
    pub tokens_cached: &'static str,
    pub tokens_out: &'static str,
    pub context: &'static str,
    pub of: &'static str,
    pub tasks: &'static str,
    pub sources: &'static str,
    pub no_sources: &'static str,
    pub files: &'static str,
    pub no_files: &'static str,
    pub created: &'static str,
    pub yes: &'static str,
    pub no: &'static str,
    pub always: &'static str,
    pub dialog_keys: &'static str,
    pub text_keys: &'static str,
    pub viewer_keys: &'static str,
    /// Under the `/btw` panel; the second is put before the first when the answer does not fit.
    pub btw_keys: &'static str,
    pub btw_scroll: &'static str,
    pub interface_title: &'static str,
    pub needs_launcher: &'static str,
    pub session_closed: &'static str,
    pub stopped: &'static str,
    /// The input's right-click menu.
    pub context_copy: &'static str,
    pub context_paste: &'static str,
    pub context_select_all: &'static str,
    pub context_delete: &'static str,
    pub welcome: &'static str,
    pub heist_line: &'static str,
    /// Under the input while the core starts, and once a message is waiting for it.
    pub starting: &'static str,
    pub starting_queued: &'static str,
    pub start_failed: &'static str,
    /// Compaction of the context (the `compaction` event): the running block, the finished line and its list.
    pub compact_running: &'static str,
    pub compact_queued: &'static str,
    /// Before the first progress: "{used}" tokens, and what happens.
    pub compact_first: &'static str,
    /// "{k}" of "{n}" parts, "{tokens}" now, "{cuts}" cut so far.
    pub compact_part: &'static str,
    pub compact_one_part: &'static str,
    /// The folded line once it is over: "{before}", "{after}"; "{cut}" and the rest are joined with " · ".
    pub compact_done: &'static str,
    pub compact_cut: &'static str,
    pub compact_failed: &'static str,
    pub compact_stopped: &'static str,
    pub compact_nothing: &'static str,
    pub compact_kept: &'static str,
    pub compact_word_trimmed: &'static str,
    pub compact_word_dropped: &'static str,
    /// What an item of the conversation is, by the core's `kind`.
    pub kind_person: &'static str,
    pub kind_agent: &'static str,
    pub kind_call: &'static str,
    pub kind_output: &'static str,
    pub kind_runtime: &'static str,
    pub compact_read_context: &'static str,
    /// The viewer's title: "{id}" is the compaction's.
    pub compact_context_title: &'static str,
    pub compact_context_loading: &'static str,
    pub compact_context_failed: &'static str,
    /// The `/compact` line of the command list.
    pub compact_menu: &'static str,
    pub placeholder_compacting: &'static str,
    pub queued_for_compaction: &'static str,
}

const EN: Strings = Strings {
    russian: false,
    placeholder: "Ask anything…  \"/\" for commands",
    shell_mode: "! shell mode · Esc to leave",
    shell_placeholder: "A command for your shell; Kvist reads the output",
    earlier_lines: "earlier lines",
    more_lines: "lines",
    no_output: "(no output)",
    command_failed: "the command failed",
    placeholder_busy: "Write the next message: it waits for this turn",
    queued: "Waiting for this turn",
    queued_count: "queued",
    steering: "Kvist reads it at the next step",
    placeholder_steer: "Add something: Kvist reads it at the next step",
    recall_hint: "↑ edit",
    stopped_returned: "Stopped · your message is back in the input",
    snow_on: "It is snowing",
    snow_off: "Snow is off. /snow brings it back",
    snow_not_saved: "The choice was not saved",
    undo: "undo",
    working: "Working",
    stop_hint: "esc to stop",
    quit_again: "Press Ctrl+C again to quit",
    copy_hint: "ctrl+c to copy",
    copied: "Copied to the clipboard",
    no_clipboard_text: "No text available from the clipboard",
    no_clipboard: "The clipboard has no picture or text (on Linux this needs wl-paste or xclip)",
    too_many_images: "Eight pictures is the most one request takes",
    effort_busy: "The effort changes between turns: wait for this one or stop it",
    help_title: "Commands",
    core_gone: "The core stopped",
    thinking: "Thinking…",
    thought_for: "Thought for",
    delegating: "Delegating…",
    task: "Task",
    toolcall: "toolcall",
    toolcalls: "toolcalls",
    failed: "failed",
    helpers: "Helpers",
    helper: "Helper",
    running: "Running",
    paused: "paused",
    finished: "finished",
    failed_state: "failed",
    stopped_state: "stopped",
    unknown_end: "outcome not recorded",
    no_active_helpers: "No active helpers",
    no_inactive_helpers: "No inactive helpers",
    interrupt: "interrupt",
    show_inactive: "show inactive",
    show_active: "show active",
    reading_helper: "Reading the helper's session",
    new_session: "New session",
    spent: "Spent",
    spent_unknown: "no price for this model",
    plan: "{plan} plan",
    at_api_prices: "{money} at API prices",
    tokens_in: "in",
    tokens_cached: "cached",
    tokens_out: "out",
    context: "Context",
    of: "of",
    tasks: "Tasks",
    sources: "Sources",
    no_sources: "nothing looked up yet",
    files: "Files",
    no_files: "nothing changed yet",
    created: "new",
    yes: "Yes",
    no: "No",
    always: "Always",
    dialog_keys: "←→ ↑↓ choose · enter pick · esc cancel",
    text_keys: "enter answer · ctrl+v paste · esc cancel",
    viewer_keys: "↑↓ pgup pgdn scroll · esc close",
    btw_keys: "c to copy · esc to close",
    btw_scroll: "↑↓ to scroll",
    interface_title: "Terminal interface",
    needs_launcher: "Start it with `kvist` to switch interfaces",
    session_closed: "This session is closed · Enter for a new one",
    stopped: "Stopped",
    context_copy: "Copy text",
    context_paste: "Paste text",
    context_select_all: "Select all",
    context_delete: "Delete selected text",
    welcome: "an agent over your files, the web and your terminal",
    heist_line: "Not my keys. Don't ask where I got them.",
    starting: "Kvist is starting",
    starting_queued: "Kvist is starting · your message goes as soon as it is ready",
    start_failed: "Kvist couldn't start",
    compact_running: "Compacting the context",
    compact_queued: "Compaction queued: it runs before the next step",
    compact_first: "~{used} tokens in the context · a cheap model reads it piece by piece",
    compact_part: "part {k} of {n} · ~{tokens} tokens now · {cuts} cut so far",
    compact_one_part: "~{tokens} tokens now · {cuts} cut so far",
    compact_done: "Context compacted {before} → {after}",
    compact_cut: "{n} cut",
    compact_failed: "The context could not be compacted: {why}. The run goes on as it was.",
    compact_stopped: "Compaction stopped; the conversation is as it was.",
    compact_nothing: "Nothing to compact.",
    compact_kept: "{n} kept",
    compact_word_trimmed: "trimmed",
    compact_word_dropped: "dropped",
    kind_person: "you",
    kind_agent: "Kvist",
    kind_call: "call",
    kind_output: "output",
    kind_runtime: "system",
    compact_read_context: "Read what the context holds now",
    compact_context_title: "Context after {id}",
    compact_context_loading: "Loading…",
    compact_context_failed: "The text cannot be shown: {why}",
    compact_menu: "Trim the conversation cheaply so later steps cost less",
    placeholder_compacting: "Write the next message: it waits for the compaction",
    queued_for_compaction: "Waiting for the compaction",
};

const RU: Strings = Strings {
    russian: true,
    placeholder: "Спроси что угодно…  «/» — команды",
    shell_mode: "! режим shell · Esc — выйти",
    shell_placeholder: "Команда для твоего shell; Kvist прочитает вывод",
    earlier_lines: "строк выше",
    more_lines: "строк",
    no_output: "(вывода нет)",
    command_failed: "команда не удалась",
    placeholder_busy: "Пиши следующее: оно подождёт этот ход",
    queued: "Ждёт этот ход",
    queued_count: "в очереди",
    steering: "Kvist прочтёт на следующем шаге",
    placeholder_steer: "Можно дописать: Kvist прочтёт на следующем шаге",
    recall_hint: "↑ изменить",
    stopped_returned: "Остановлено · сообщение вернулось в поле ввода",
    snow_on: "Пошёл снег",
    snow_off: "Снег выключен. /snow — вернуть",
    snow_not_saved: "Выбор не сохранился",
    undo: "отменить",
    working: "Работаю",
    stop_hint: "esc — стоп",
    quit_again: "Нажми Ctrl+C ещё раз, чтобы выйти",
    copy_hint: "ctrl+c — копировать",
    copied: "Скопировано в буфер обмена",
    no_clipboard_text: "Не удалось вставить текст из буфера обмена",
    no_clipboard: "В буфере нет ни картинки, ни текста (в Linux для этого нужен wl-paste или xclip)",
    too_many_images: "В один запрос помещается не больше восьми картинок",
    effort_busy: "Effort меняется между ходами: дождись конца или останови",
    help_title: "Команды",
    core_gone: "Ядро остановилось",
    thinking: "Думаю…",
    thought_for: "Думала",
    delegating: "Передаю…",
    task: "Task",
    toolcall: "вызов",
    toolcalls: "вызовов",
    failed: "не вышло",
    helpers: "Помощницы",
    helper: "Помощница",
    running: "работает",
    paused: "на паузе",
    finished: "закончила",
    failed_state: "не справилась",
    stopped_state: "остановлена",
    unknown_end: "итог не записан",
    no_active_helpers: "Сейчас никто не работает",
    no_inactive_helpers: "Закончивших пока нет",
    interrupt: "остановить",
    show_inactive: "показать закончивших",
    show_active: "показать работающих",
    reading_helper: "Читаю сессию помощницы",
    new_session: "Новая сессия",
    spent: "Потрачено",
    spent_unknown: "у этой модели нет цены",
    plan: "Подписка {plan}",
    at_api_prices: "{money} по ценам API",
    tokens_in: "вход",
    tokens_cached: "кэш",
    tokens_out: "выход",
    context: "Контекст",
    of: "из",
    tasks: "Задачи",
    sources: "Источники",
    no_sources: "пока ничего не искала",
    files: "Файлы",
    no_files: "пока ничего не меняла",
    created: "новый",
    yes: "Да",
    no: "Нет",
    always: "Всегда",
    dialog_keys: "←→ ↑↓ выбор · enter взять · esc отмена",
    text_keys: "enter ответить · ctrl+v вставить · esc отмена",
    viewer_keys: "↑↓ pgup pgdn прокрутка · esc закрыть",
    btw_keys: "c — скопировать · esc — закрыть",
    btw_scroll: "↑↓ — прокрутка",
    interface_title: "Интерфейс терминала",
    needs_launcher: "Запусти через `kvist`, чтобы сменить интерфейс",
    session_closed: "Эта сессия закрыта · Enter — новая",
    stopped: "Остановлено",
    context_copy: "Копировать текст",
    context_paste: "Вставить текст",
    context_select_all: "Выделить весь текст",
    context_delete: "Удалить выделенный текст",
    welcome: "агент для твоих файлов, интернета и терминала",
    heist_line: "Ключи не мои. Не спрашивай, откуда.",
    starting: "Kvist запускается",
    starting_queued: "Kvist запускается · сообщение уйдёт, как только она будет готова",
    start_failed: "Kvist не смогла запуститься",
    compact_running: "Сжимаю контекст",
    compact_queued: "Сжатие в очереди: оно пройдёт перед следующим шагом",
    compact_first: "~{used} токенов в контексте · дешёвая модель читает его по кускам",
    compact_part: "часть {k} из {n} · сейчас ~{tokens} токенов · вырезано {cuts}",
    compact_one_part: "сейчас ~{tokens} токенов · вырезано {cuts}",
    compact_done: "Контекст сжат {before} → {after}",
    compact_cut: "вырезано {n}",
    compact_failed: "Не удалось сжать контекст: {why}. Работа идёт как шла.",
    compact_stopped: "Сжатие остановлено, разговор остался как был.",
    compact_nothing: "Сжимать нечего.",
    compact_kept: "оставлено {n}",
    compact_word_trimmed: "обрезано",
    compact_word_dropped: "убрано",
    kind_person: "ты",
    kind_agent: "Kvist",
    kind_call: "вызов",
    kind_output: "вывод",
    kind_runtime: "система",
    compact_read_context: "Прочитать, что теперь в контексте",
    compact_context_title: "Контекст после {id}",
    compact_context_loading: "Загружаю…",
    compact_context_failed: "Не получилось показать текст: {why}",
    compact_menu: "Сократить разговор дешёвой моделью: шаги станут дешевле",
    placeholder_compacting: "Пиши следующее: оно подождёт сжатие",
    queued_for_compaction: "Ждёт сжатие",
};

pub fn russian_from(values: &[Option<String>]) -> bool {
    values.iter().flatten().find(|v| !v.is_empty()).is_some_and(|v| v.to_lowercase().starts_with("ru"))
}

/// The interface speaks Russian (Glass's slash.rs asks this).
pub fn russian() -> bool {
    strings().russian
}

pub fn strings() -> &'static Strings {
    static CHOSEN: OnceLock<bool> = OnceLock::new();
    let russian = *CHOSEN.get_or_init(|| {
        russian_from(&["KVIST_LANG", "LC_ALL", "LANG"].map(|name| std::env::var(name).ok()))
    });
    if russian { &RU } else { &EN }
}

/// "1 toolcall", "3 toolcalls"; Russian picks the form by the number.
pub fn toolcalls(count: usize) -> String {
    let s = strings();
    if !s.russian {
        return format!("{count} {}", if count == 1 { s.toolcall } else { s.toolcalls });
    }
    let word = match (count % 10, count % 100) {
        (1, n) if n != 11 => "вызов",
        (2..=4, n) if !(12..=14).contains(&n) => "вызова",
        _ => "вызовов",
    };
    format!("{count} {word}")
}

/// "1 helper", "2 helpers"; Russian picks the form by the number.
/// Other Kvist sessions in this workspace, for the line of a running turn; empty when there are none.
pub fn nearby(count: u64, overlap: u64) -> String {
    if count == 0 {
        return String::new();
    }
    let shared = match (overlap, strings().russian) {
        (0, _) => String::new(),
        (n, true) => format!(", в тех же файлах: {n}"),
        (n, false) => format!(", {n} in the same files"),
    };
    if strings().russian { format!("рядом: {count}{shared}") } else { format!("{count} nearby{shared}") }
}

/// A short note another session's model left for this one.
pub fn neighbor_note(title: &str, text: &str, late: bool) -> String {
    let when = match (late, strings().russian) {
        (false, _) => "",
        (true, true) => " (пришла, когда задача уже закончилась)",
        (true, false) => " (came after the task had ended)",
    };
    if strings().russian {
        format!("Записка от соседней сессии «{title}»{when}: {text}")
    } else {
        format!("Note from the neighboring session \"{title}\"{when}: {text}")
    }
}

pub fn helper_count(count: usize) -> String {
    if !strings().russian {
        return format!("{count} {}", if count == 1 { "helper" } else { "helpers" });
    }
    let word = match (count % 10, count % 100) {
        (1, n) if n != 11 => "помощница",
        (2..=4, n) if !(12..=14).contains(&n) => "помощницы",
        _ => "помощниц",
    };
    format!("{count} {word}")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_first_set_variable_picks_the_language() {
        assert!(russian_from(&[None, Some("ru_RU.UTF-8".into()), Some("en_US".into())]));
        assert!(!russian_from(&[Some("en".into()), Some("ru_RU".into())]));
        assert!(!russian_from(&[None, None]));
    }
}
