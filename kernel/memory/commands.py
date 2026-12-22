# -*- coding: utf-8 -*-
"""Memory as the person manages it: ``--memory-op`` (JSON for frontends) and ``/memory`` (text).

The person is the one actor every rule lets through: they confirm records,
rewrite and forget what they confirmed, and pause what agents and skills
write. Forgetting still asks first, because it cannot be undone. A line of the
page of how the person works is removed without a question: saying it again
puts it back.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

from kernel.memory.errors import MemoryPrivacyError, MemoryStoreError, MemoryValidationError
from kernel.memory.extractor import ModelAccess, process_session
from kernel.memory.page import MAX_TEXT, Line, Page
from kernel.memory.schema import RECORD_KINDS, STATUSES
from kernel.memory.service import MemoryService
from kernel.memory.store import PERSON, MemoryStore
from kernel.config.user_config import (
    get_memory_paused,
    get_memory_processing_allowed,
    save_memory_paused,
    save_memory_processing_allowed,
)

# Entered for the time of a long reading; what it gives says whether the person has stopped it.
Stoppable = Callable[[], AbstractContextManager[Callable[[], bool]]]

OPS = ("status", "list", "search", "get", "explain", "remember", "update", "forget", "link", "pause", "resume")
SLASH_USAGE = (
    "/memory [status] · page · undo [id] · meet · inspect [words] · why <id> · forget <id> · remember <text> "
    "· remember-global <text> · process [session] · processing on|off · pause · resume"
)


def run_op(op: str, workspace: Path, payload: dict[str, Any]) -> dict[str, Any]:
    memory = MemoryService(workspace, with_user_scope=True)
    if op == "status":
        return {"ok": True, **memory.status()}
    if op in ("pause", "resume"):
        save_memory_paused(op == "pause")
        return {"ok": True, "paused": op == "pause"}
    if op == "list":
        return {"ok": True, "records": memory.search("", kinds=RECORD_KINDS, include_inactive=True,
                                                     limit=int(payload.get("limit") or 200))}
    if op == "search":
        return {"ok": True, "records": memory.search(str(payload.get("query") or ""), kinds=RECORD_KINDS,
                                                     include_inactive=bool(payload.get("include_inactive")))}
    if op == "get":
        return {"ok": True, "record": memory.get(str(payload.get("id") or ""))}
    if op == "explain":
        return {"ok": True, **memory.explain(str(payload.get("id") or ""))}
    if op == "remember":
        return {"ok": True, **memory.remember(
            str(payload.get("content") or ""), kind=str(payload.get("kind") or "preference"), trust=PERSON,
            actor=PERSON, scope=str(payload.get("scope") or "workspace"), topic=str(payload.get("topic") or ""),
            files=payload.get("files"))}
    if op == "update":
        return {"ok": True, "record": memory.update(
            str(payload.get("id") or ""), actor=PERSON, expected_version=int(payload.get("expected_version") or 0),
            reason=str(payload.get("reason") or ""), content=payload.get("content"), topic=payload.get("topic"),
            files=payload.get("files"), kind=payload.get("kind"), status=payload.get("status"))}
    if op == "forget":
        return {"ok": True, **memory.forget(str(payload.get("id") or ""), actor=PERSON)}
    if op == "link":
        return {"ok": True, **memory.link(str(payload.get("source_id") or ""), str(payload.get("target_id") or ""),
                                          str(payload.get("relation") or ""), actor=PERSON,
                                          reason=str(payload.get("reason") or ""))}
    raise MemoryValidationError(f"unknown memory op {op!r}; one of {', '.join(OPS)}")


def run_slash(workspace: Path, args: list[str], confirm: Callable[[str, str], bool], ru: bool, *,
              model: ModelAccess | None = None, session: str = "") -> tuple[bool, str]:
    """``/memory …`` as text; ``confirm(title, details)`` asks the person before anything is forgotten or sent.

    ``model`` and ``session`` come from a running agent; without them ``process`` is unavailable.
    """
    command, rest = (args[0].lower(), " ".join(args[1:]).strip()) if args else ("status", "")
    if command == "process":
        return _process(workspace, rest or session, model, confirm, ru)
    if command == "processing" and rest in ("on", "off"):
        return _set_processing(rest == "on", model, confirm, ru)
    if command == "page":
        return True, _page_text(Page(workspace).lines(), ru)
    if command in ("undo", "meet"):
        # The first changes the line on the screen that told of it, the second asks line by line: both need a conversation.
        return False, ("Это работает в разговоре: открой Kvist и повтори команду." if ru else
                       "This works in a conversation: open Kvist and repeat the command.")
    memory = MemoryService(workspace, with_user_scope=True)
    if command == "status":
        status = memory.status()
        return True, f"{_status_text(status, ru)}\n{_page_status(len(Page(workspace).lines()), status['listening'], ru)}"
    if command in ("pause", "resume"):
        save_memory_paused(command == "pause")
        return True, _PAUSE_TEXT[(command, ru)]
    if command == "inspect":
        return True, _records_text(memory.search(rest, kinds=RECORD_KINDS, include_inactive=True, limit=30), ru)
    if command == "why" and rest:
        return True, explain_text(memory.explain(rest), ru)
    if command in ("remember", "remember-global") and rest:
        result = memory.remember(rest, kind="preference", trust=PERSON, actor=PERSON,
                                 scope="user" if command == "remember-global" else "workspace")
        verb = ("Сохранено" if ru else "Remembered") if result["result"] == "accepted" else (
            "Уже было сохранено" if ru else "Already remembered")
        return True, f"{verb}: {result['record']['id']} — {result['record']['content']}"
    if command == "forget" and rest:
        record = memory.get(rest)
        title = "Забыть эту запись навсегда?" if ru else "Forget this record for good?"
        if not confirm(title, record["content"]):
            return True, "Ничего не изменилось." if ru else "Nothing changed."
        result = memory.forget(rest, actor=PERSON)
        return True, _forgotten_text(result, ru)
    return False, ("Использование: " if ru else "Usage: ") + SLASH_USAGE


def _page_status(count: int, listening: bool, ru: bool) -> str:
    if ru:
        heard = ("новое замечаю в твоих сообщениях" if listening else
                 "новое не записываю: память на паузе или разбор выключен")
        return f"Как с тобой работать, строк на странице: {count} (/memory page); {heard}"
    heard = "new ones are picked up from your messages" if listening else "nothing new is noted: memory is paused or reading is off"
    return f"How you like to work, lines on the page: {count} (/memory page); {heard}"


def refused_text(error: MemoryStoreError, ru: bool) -> str:
    """Why a wording cannot stand on the page, in the person's language."""
    if not ru:
        return str(error)
    if isinstance(error, MemoryPrivacyError):
        return ("Похоже, в строке ключ, пароль или личные данные, такое я не храню. "
                "Напиши, откуда это берётся, без самого значения.")
    if isinstance(error, MemoryValidationError):
        return f"Так записать не получится: нужны слова, и не длиннее {MAX_TEXT} символов."
    return str(error)


def nothing_to_undo_text(ru: bool) -> str:
    return ("Отменять нечего. Посмотреть и убрать строки можно в /memory." if ru else
            "There is nothing to take back. Look through the lines and remove one in /memory.")


def empty_page_text(ru: bool) -> str:
    return ("Здесь пока пусто: просто скажи в разговоре, как тебе нужно, и я это запомню." if ru else
            "Nothing here yet: just say how you want it done, and I will note it.")


def conversations_text(line: Line, ru: bool) -> str:
    """In how many conversations a line was said; nothing for the only one."""
    count = len(line.sessions)
    if count < 2:
        return ""
    if not ru:
        return f"in {count} conversations"
    return f"в {count} {'разговоре' if count % 10 == 1 and count % 100 != 11 else 'разговорах'}"


def said_on_text(line: Line, ru: bool) -> str:
    day = time.strftime("%Y-%m-%d", time.localtime(line.said_at))
    return f"сказано {day}" if ru else f"said {day}"


def _page_text(lines: list[Line], ru: bool) -> str:
    if not lines:
        return empty_page_text(ru)
    return "\n\n".join(_line_text(line, ru) for line in lines)


def _line_text(line: Line, ru: bool) -> str:
    everywhere = ("для всех проектов" if ru else "for every project") if line.everywhere else ""
    facts = (line.when, said_on_text(line, ru), conversations_text(line, ru), everywhere, line.id)
    return f"{line.text}\n    «{line.quote}»\n    {' · '.join(fact for fact in facts if fact)}"


def _process(workspace: Path, session: str, model: ModelAccess | None, confirm: Callable[[str, str], bool],
             ru: bool) -> tuple[bool, str]:
    if model is None or not session:
        return False, ("Разбор доступен только в открытом Kvist." if ru else "Processing needs a running Kvist.")
    if get_memory_paused():
        return False, ("Память на паузе: /memory resume, и потом снова /memory process." if ru else
                       "Memory is paused: /memory resume, then /memory process again.")
    if not get_memory_processing_allowed():
        allowed, text = _set_processing(True, model, confirm, ru)
        if not allowed or not get_memory_processing_allowed():
            return allowed, text
    summary = process_session(MemoryStore.for_workspace(workspace), session, model)
    return not summary["problem"], _process_text(summary, ru)


def _set_processing(allowed: bool, model: ModelAccess | None, confirm: Callable[[str, str], bool],
                    ru: bool) -> tuple[bool, str]:
    if not allowed:
        save_memory_processing_allowed(False)
        return True, ("Разбор разговоров выключен: для памяти больше ничего не отправляется, и новых строк о том, как с "
                      "тобой работать, не появится." if ru else
                      "Conversation processing is off: nothing is sent for memory any more, and no new lines about how you "
                      "like to work appear.")
    label = model.label if model else ("провайдер этого Kvist" if ru else "this Kvist's provider")
    title = ("Разрешить разбор разговоров для памяти?" if ru else "Allow conversations to be processed for memory?")
    details = (
        f"Kvist отправит {label} ваши сообщения, ответы и краткие итоги шагов из выбранной сессии, чтобы выбрать то, "
        "что стоит помнить. Строки, похожие на ключи или личные данные, вырезаются до отправки; мысли модели и "
        "вывод команд не отправляются. Отключить: /memory processing off." if ru else
        f"Kvist will send {label} your messages, its answers and one-line step summaries from the chosen session, "
        "to pick out what is worth remembering. Lines that look like keys or personal data are cut before sending; "
        "the model's thoughts and command output are not sent. Turn off with /memory processing off."
    )
    if not confirm(title, details):
        return True, "Ничего не изменилось." if ru else "Nothing changed."
    save_memory_processing_allowed(True)
    return True, ("Разбор разговоров разрешён." if ru else "Conversation processing is allowed.")


def _process_text(summary: dict[str, Any], ru: bool) -> str:
    if not summary["events"] and not summary["problem"]:
        return (f"В сессии {summary['session']} нет новых законченных ходов." if ru else
                f"No new finished turns in {summary['session']}.")
    lines = [(f"{summary['session']}: прочитано событий {summary['events'] - summary['left']}, "
              f"новых записей {len(summary['accepted'])}, совпало с уже известным {len(summary['merged'])}, "
              f"отклонено {len(summary['rejected'])}.") if ru else
             (f"{summary['session']}: {summary['events'] - summary['left']} events read, "
              f"{len(summary['accepted'])} new records, {len(summary['merged'])} matched known ones, "
              f"{len(summary['rejected'])} rejected.")]
    if summary["accepted"]:
        lines.append(("Новые: " if ru else "New: ") + ", ".join(summary["accepted"])
                     + (" (/memory why <id>)"))
    for link in summary.get("links", []):
        if link["result"] == "refused":
            continue
        verb = {"supersedes": ("заменила", "replaces"), "contradicts": ("противоречит", "contradicts")}.get(
            link["relation"], (link["relation"], link["relation"]))
        check = (" — нужна проверка" if ru else " — needs a check") if link["relation"] == "contradicts" else ""
        lines.append(f"- {link['source']} {verb[0 if ru else 1]} {link['target']}{check}")
    for item in summary["rejected"][:5]:
        lines.append(f"- {'отклонено' if ru else 'rejected'}: {item['content'][:100]} — {item['reason']}")
    if summary["problem"]:
        lines.append(("Остановлено: " if ru else "Stopped: ") + summary["problem"])
    if summary["left"]:
        lines.append((f"Осталось событий: {summary['left']} — запустите /memory process ещё раз." if ru else
                      f"{summary['left']} events left — run /memory process again."))
    return "\n".join(lines)


_PAUSE_TEXT = {
    ("pause", True): "Память на паузе: агенты и скиллы ничего не записывают, пока вы не скажете /memory resume. "
                     "Уже сохранённое по-прежнему подсказывается задачам.",
    ("pause", False): "Memory is paused: agents and skills write nothing until /memory resume. "
                      "What is already kept is still offered to tasks.",
    ("resume", True): "Память снова записывается.",
    ("resume", False): "Memory is written again.",
}


def _status_text(status: dict[str, Any], ru: bool) -> str:
    lines = [("Память: на паузе" if status["paused"] else "Память: включена") if ru else
             ("Memory: paused" if status["paused"] else "Memory: on")]
    allowed = status["processing_allowed"]
    lines.append(("Разбор разговоров: " + ("разрешён, идёт сам в фоне" if allowed else
                                           "не разрешён (/memory process или /memory processing on)"))
                 if ru else
                 ("Conversation processing: " + ("allowed, runs by itself in the background" if allowed else
                                                 "not allowed (/memory process or /memory processing on)")))
    last = status.get("last_processed")
    if last:
        lines.append((f"Последний разбор: {last['session']}, {_date(last['updated_at'])}" if ru else
                      f"Last read: {last['session']}, {_date(last['updated_at'])}"))
    names = {"workspace": ("этот проект", "this project"), "user": ("все проекты", "every project")}
    for scope, counts in status["stores"].items():
        parts = [f"{counts['by_status'].get(state, 0)} {state}" for state in STATUSES if counts["by_status"].get(state)]
        lines.append(f"- {names[scope][0 if ru else 1]}: {counts['total']}" + (f" ({', '.join(parts)})" if parts else ""))
    return "\n".join(lines)


def _records_text(records: list[dict[str, Any]], ru: bool) -> str:
    if not records:
        return "Записей нет." if ru else "No records."
    return "\n".join(
        f"{record['id']}  {_kind_text(record, ru)} · {record['trust']} · {record['status']} · v{record['version']}"
        f" · {_date(record['updated_at'])}\n    {record['content']}"
        for record in records
    )


def _kind_text(record: dict[str, Any], ru: bool) -> str:
    if record["kind"] == "session_recap":
        return f"{'итог сессии' if ru else 'recap of'} {record['session']}"
    return record["kind"]


def explain_text(explanation: dict[str, Any], ru: bool) -> str:
    record = explanation["record"]
    lines = [f"{record['id']}: {record['content']}",
             f"{record['kind']} · {record['trust']} · {record['status']}"
             + (f" ({record['status_reason']})" if record["status_reason"] else "") + f" · v{record['version']}"]
    lines.append("Источники:" if ru else "Sources:")
    for source in explanation["sources"]:
        lines.append("  - " + _source_text(source, ru))
    if explanation["relations"]:
        lines.append("Связи:" if ru else "Links:")
        for relation in explanation["relations"]:
            other = relation["other"] or {}
            lines.append(f"  - {relation['source_id']} {relation['relation']} {relation['target_id']}"
                         + (f" ({relation['reason']})" if relation["reason"] else "")
                         + (f" — {other.get('content', '')[:120]}" if other else ""))
    lines.append("История:" if ru else "History:")
    for entry in explanation["history"]:
        lines.append(f"  - {_date(entry['at'])} {entry['actor']}: {entry['action']} {entry['detail']}".rstrip())
    return "\n".join(lines)


def _source_text(source: dict[str, Any], ru: bool) -> str:
    where = source["origin"]
    if source["session"]:
        where += f", {'сессия' if ru else 'session'} {source['session']}"
    if source["event_seq"] is not None:
        where += f", {'событие' if ru else 'event'} {source['event_seq']}"
    if source["available"] is False:
        where += " — " + ("событие больше недоступно" if ru else "that event is no longer available")
    return f"{_date(source['added_at'])} {where}"


def _forgotten_text(result: dict[str, Any], ru: bool) -> str:
    text = (f"Запись {result['forgotten']} забыта" if ru else f"Forgot {result['forgotten']}")
    if result["now_stale"]:
        text += (". Требуют перепроверки: " if ru else ". To check again: ") + ", ".join(result["now_stale"])
    if not result["log_cleared"]:
        text += (". Журнал базы ещё держит другой процесс Kvist; текст исчезнет из него при следующей записи."
                 if ru else ". Another Kvist process still holds the database log; the text leaves it on the next write.")
    return text + "."


def _date(timestamp: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(timestamp))
