# -*- coding: utf-8 -*-
"""Text forms the store and the search share: the duplicate key and the query terms."""
from __future__ import annotations

import hashlib
import re

_WORD_RE = re.compile(r"\w{3,}", re.UNICODE)
_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "into", "are", "was", "not", "but", "you", "have",
    "что", "это", "как", "для", "все", "или", "его", "она", "они", "при", "без", "уже", "так", "там", "тут",
    "надо", "нужно", "можно", "если", "чтобы",
})
# Words of any conversation about any work. They are rare among records and common in speech, so without this
# list "когда" or "сделай" tied a message to a record that happened to use the word too.
_COMMON_WORDS = frozenset("""
read file files contents included attached image needed when what then also just make like want will some only please
была было были быть есть будет будут может можно нужно надо даже еще если когда тогда потом теперь сейчас всегда никогда
очень просто снова опять также тоже хотя чтобы потому почему поэтому который которая которое которые которую этого этому
этой этим этот эта эти такой такая такое такие какой какая какое какие каком другой другое другие другую другим сам сама
само сами самый свой своя свое свои меня тебя него нее них нами вами мной тобой себя себе между перед после через около
вместо кроме либо типа короче вроде допустим кстати делать делай сделай сделать сделан дальше место места местам слово
слова словом время сразу много мало больше меньше лучше хуже первый второй один одна одно одни одним два три привет
спасибо пожалуйста посмотри посмотреть покажи скажи говорит сказал получилось получается начинай начни работа работать
работает проект проекта
""".split())
_TOPIC_RE = re.compile(r"[\w./-]{3,}", re.UNICODE)
_NAME_RE = re.compile(r"[/_.]|\d|[a-z][A-Z]")
_CYRILLIC_RE = re.compile(r"[а-я]")
# A long task text is still one question; past this many distinct terms the
# extra words only add noise to the match.
MAX_QUERY_TERMS = 64


def normalized(text: str) -> str:
    return " ".join(text.casefold().split())


def content_hash(text: str) -> str:
    return hashlib.sha256(normalized(text).encode("utf-8")).hexdigest()


def query_terms(text: str) -> list[str]:
    """Distinct search terms, each cut to a stem-like prefix.

    The index is trigram (substring) matching, and Russian inflects nearly
    every noun: "тесты" must find "тестов" and "конфигурации" must find
    "конфигурация". Dropping the last one or two letters of a longer word is
    crude, but it is what makes a substring match survive an ending.
    """
    terms: list[str] = []
    for word in _WORD_RE.findall(text.casefold()):
        if word in _STOPWORDS or word.isdigit():
            continue
        term = _stem(word)
        if term not in terms:
            terms.append(term)
        if len(terms) == MAX_QUERY_TERMS:
            break
    return terms


def _stem(word: str) -> str:
    if len(word) >= 6:
        return word[:-2]
    if len(word) == 5:
        return word[:-1]
    return word


def topic_words(text: str) -> dict[str, bool]:
    """The words that can say what a text is about, stemmed, each with whether it is a name.

    A name (a path, an identifier, a version, "camelCase") is compared whole and is worth more than a word.
    Unlike ``query_terms`` these are compared for equality, so "привет" no longer finds "привязка".
    """
    words: dict[str, bool] = {}
    for token in _TOPIC_RE.findall(text):
        for part in {token.strip("./-"), *re.split(r"[./-]+", token)}:
            low = part.casefold().replace("ё", "е")
            is_name = len(low) >= 4 and _NAME_RE.search(part) is not None
            key = low if is_name else _stem(low)
            if len(low) < 3 or low.isdigit() or low in _STOPWORDS or low in _COMMON_WORDS or key in _COMMON_STEMS:
                continue
            if is_name or len(key) >= (5 if _CYRILLIC_RE.search(key) else 4):
                words[key] = words.get(key, False) or is_name
    return words


# "сделан" is on the list, and "сделано" says as little.
_COMMON_STEMS = frozenset(_stem(word) for word in _COMMON_WORDS)


# --- the words of a whole turn (kernel/memory/recall.py) ---------------------

_WRITTEN_RE = re.compile(r"[^\W_]+(?:[-'][^\W_]+)*", re.UNICODE)
_PARTS_RE = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+")
# What is common in one person's speech the index learns by counting; these are the function words of both languages.
_FUNCTION_WORDS = frozenset("""
the and for with that this from into are was not but you have what how why when where which who can will would should
could a an in on at of to is it be as or if so do does did has had i me my we our your he she they them its there here
then than и в во не что он на я с со как а то все она так его но да ты к у же вы за бы по только ее мне было вот от
меня еще нет о из ему теперь когда даже ну вдруг ли если уже или ни быть был него до вас нибудь опять уж вам ведь там
потом себя ничего ей может они тут где есть надо ней для мы тебя их чем была сам чтоб без будто чего раз тоже себе под
будет ж тогда кто этот того потому этого какой совсем ним здесь этом один почти мой тем чтобы нее сейчас были куда
зачем всех никогда можно при наконец два об другой хоть после над больше тот через эти нас про всего них какая много
разве три эту моя впрочем хорошо свою этой перед иногда лучше чуть том нельзя такой им более всегда конечно всю между
это короче типа просто давай сделай сделать нужно можешь допустим вроде вообще
""".split())
_ENDINGS = ("иями", "ями", "ами", "ого", "его", "ому", "ему", "ыми", "ими", "ться", "ется", "ются", "ешь", "ишь", "ете", "ите",
           "ала", "ила", "али", "или", "ать", "ить", "еть", "уть", "ают", "яют", "ует", "уют", "ает", "яет", "ция", "ции", "ций",
           "ов", "ев", "ей", "ой", "ый", "ий", "ая", "яя", "ое", "ее", "ые", "ие", "ых", "их", "ую", "юю", "ом", "ем", "ам", "ям",
           "ах", "ях", "ет", "ит", "ут", "ют", "ат", "ят", "ал", "ил", "ла", "ло", "ли", "ся", "сь", "а", "я", "о", "е", "ы", "и", "у", "ю", "ь", "й")


def telling_words(text: str) -> list[tuple[str, str]]:
    """Every word of ``text`` that may say what it is about, as (stem, how it was written); a name also by its parts."""
    found: list[tuple[str, str]] = []
    for written in _WRITTEN_RE.findall(text):
        low = written.casefold().replace("ё", "е")
        if low in _FUNCTION_WORDS or len(low) < 2 or (low.isdigit() and len(low) < 3):
            continue
        found.append((_without_ending(low), written))
        parts = _PARTS_RE.findall(written)
        if len(parts) > 1:
            found.extend((_without_ending(part.casefold()), written) for part in parts if len(part) > 2)
    return found


def _without_ending(word: str) -> str:
    endings = _ENDINGS if _CYRILLIC_RE.search(word) else ("ings", "ing", "ies", "ed", "es", "s")
    for ending in endings:
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            return word[: -len(ending)]
    return word
