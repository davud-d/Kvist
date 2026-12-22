# -*- coding: utf-8 -*-
"""Kvist is feminine in Russian, and a small model slips now and then.

The prompts say so, and a fast model still opens a clipped line with «нашел» or
«проверил» in a few runs of a hundred, so the words are corrected on the way to
the person. Russian past tense also names other people and things («вышел релиз»,
«парсер нашел»), so the correction is deliberately narrow: only a known verb of
the agent's own work, only where a sentence starts with no subject before it, and
only in the first line. A line beside calls is one line; what follows the first
line of a longer answer may be a text written in the person's own voice.
"""
from __future__ import annotations

import re

_VERBS = {
    "воспроизвел": "воспроизвела",
    "воспроизвёл": "воспроизвела",
    "глянул": "глянула",
    "добавил": "добавила",
    "дописал": "дописала",
    "записал": "записала",
    "запустил": "запустила",
    "заменил": "заменила",
    "исправил": "исправила",
    "нашел": "нашла",
    "нашёл": "нашла",
    "обновил": "обновила",
    "переписал": "переписала",
    "перепроверил": "перепроверила",
    "перечитал": "перечитала",
    "поправил": "поправила",
    "посмотрел": "посмотрела",
    "починил": "починила",
    "проверил": "проверила",
    "прогнал": "прогнала",
    "прочитал": "прочитала",
    "написал": "написала",
    "сделал": "сделала",
    "создал": "создала",
    "увидел": "увидела",
    "убрал": "убрала",
    "понял": "поняла",
}
# What may stand before the verb without becoming its subject.
_OPENERS = r"(?:(?:а|ага|и|так|ну|о|вот|всё|все|щас|ща|готово|уже|тоже|ещё|еще|я)(?:\s*[,:—–-]\s*|\s+))*"
_SENTENCE_START = rf"(?P<lead>(?:^|[.!?…]\s+)\s*{_OPENERS})"
# A question («нашел ли ты») or a subject after the verb («добавил он») is about someone else.
_CANDIDATE = re.compile(
    rf"{_SENTENCE_START}(?P<verb>{'|'.join(_VERBS)})(?![а-яё-])(?!\s+(?:ли|ты|вы|он|кто)(?![а-яё]))",
    re.IGNORECASE,
)
_LAST_WORD = re.compile(rf"{_SENTENCE_START}(?P<word>[а-яё]+)$", re.IGNORECASE)


def feminine(text: str) -> str:
    """``text`` with the agent's masculine slips in its first line corrected."""
    first, newline, rest = text.partition("\n")
    # A quoted or fenced line is somebody's words, not the agent's.
    if first.lstrip().startswith((">", "«", '"', "`")):
        return text
    return _CANDIDATE.sub(_corrected, first) + newline + rest


def feminine_so_far(text: str) -> str:
    """``feminine`` for words still arriving.

    A last word that may yet turn into a masculine verb is held back until the
    next piece decides it, so the person never sees it and then sees it change.
    """
    if "\n" not in text:
        last = _LAST_WORD.search(text)
        if last is not None and any(verb.startswith(last["word"].lower()) for verb in _VERBS):
            text = text[: last.start("word")]
    return feminine(text)


def _corrected(match: re.Match[str]) -> str:
    before = match.string[: match.start("verb")]
    quoted = before.count("`") % 2 or before.count('"') % 2 or before.count("«") > before.count("»")
    if quoted:
        return match.group(0)
    verb = match["verb"]
    replacement = _VERBS[verb.lower()]
    if verb[0].isupper():
        replacement = replacement.capitalize()
    return match["lead"] + replacement
