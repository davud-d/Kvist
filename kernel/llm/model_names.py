# -*- coding: utf-8 -*-
"""Model ids as people read them: ``claude-opus-5-5`` is "Claude Opus 5.5".

The id is what is saved in the config and sent to the provider; the name is only
for reading. A curated label from ``catalog.json`` wins, since a few ids do not
say what they are (``kimi-for-coding`` is Kimi K2.8). Every other name follows
from rules rather than from a table of all models, so one released tomorrow
reads right too. The spellings the rules cannot know are the ``model_names``
table of the catalog. ``kernel/session-rs/src/model_names.rs`` is the twin of
this module; ``test_config_native.py`` holds the two together.
"""
from __future__ import annotations

import re
from collections.abc import Iterable

from kernel.llm.catalog import CATALOG

_WORDS: dict[str, str] = CATALOG["model_names"]["words"]
_DASHED = frozenset(CATALOG["model_names"]["dashed"])
_DATED: tuple[str, ...] = tuple(CATALOG["model_names"]["dated"])

# Release dates, "latest" and a cloud's revision ("-v1:0") do not name a model.
_TAIL = re.compile(
    r"(?:[-_:@](?:latest|v[0-9]+:[0-9]+|[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{2}-[0-9]{4}|[0-9]{4}))+$",
    re.IGNORECASE,
)
# The release of a vendor in ``dated``: "DeepSeek V4.1 Flash 1017" and "... 1214" are different models to people.
_MONTH_DAY = re.compile(r"[-_:@]([0-9]{4})$")
# A region and a vendor before the name, as Bedrock writes them ("us.anthropic.claude-..."); "FLUX.1" has neither.
_VENDOR = re.compile(r"^(?:[A-Za-z]+\.)+([A-Za-z])")
_SEPARATORS = re.compile(r"[-_:@\s\[\]]+")
_SHORT_NUMBER = re.compile(r"^[0-9]{1,2}$")
_VERSION = re.compile(r"^v?[0-9]{1,2}(?:\.[0-9]{1,2})*$")
_GLUED = re.compile(r"^([a-z]{2,})([0-9][0-9.]*)$")
_SIZE = re.compile(r"^[0-9]+(?:\.[0-9]+)?[bkme]$")
_LETTER_VERSION = re.compile(r"^[a-z][0-9]")
# Fireworks writes the point of a version as "p": "v4p1".
_POINT = re.compile(r"^(v[0-9]+)p([0-9]+)$")
_OPENAI_O = re.compile(r"^o[0-9]")


def _curated_names() -> dict[str, str]:
    names: dict[str, str] = dict(CATALOG["model_names"]["served"])
    for options in CATALOG["model_options"].values():
        for option in options:
            # "(legacy)" is advice for the picker, not a part of the name.
            names.setdefault(option["value"], option["label"].split(" (")[0])
    return names


_CURATED = _curated_names()


def _capitalized(text: str) -> str:
    return text[:1].upper() + text[1:]


def _word(token: str) -> str:
    lower = token.lower()
    if lower in _WORDS:
        return _WORDS[lower]
    lower = _POINT.sub(r"\1.\2", lower)
    glued = _GLUED.match(lower)
    if glued:
        # A version stuck to the name stays stuck, as the vendor writes it ("Qwen3.8").
        return _WORDS.get(glued[1], _capitalized(glued[1])) + glued[2]
    if _OPENAI_O.match(lower):
        return lower
    if _SIZE.match(lower) or _LETTER_VERSION.match(lower):
        return lower.upper()
    # A token with capitals of its own is already spelled by its vendor.
    return _capitalized(token)


def _joined_versions(tokens: list[str]) -> list[str]:
    """``opus 5 5`` is version 5.5; longer numbers are dates and counts, not versions."""
    joined: list[str] = []
    for token in tokens:
        if joined and _SHORT_NUMBER.match(token) and _VERSION.match(joined[-1]):
            joined[-1] = f"{joined[-1]}.{token}"
        else:
            joined.append(token)
    return joined


def model_name(model_id: str) -> str:
    """The name of a model to show; an id the rules cannot read is returned as it is."""
    text = str(model_id or "").strip()
    if text in _CURATED:
        return _CURATED[text]
    last = _VENDOR.sub(r"\1", text.rsplit("/", 1)[-1])
    bare = _TAIL.sub("", last)
    tokens = _joined_versions([token for token in _SEPARATORS.split(bare) if token])
    if not tokens:
        return text
    release = _MONTH_DAY.search(last)
    if release and any(vendor in last.lower() for vendor in _DATED):
        tokens.append(release[1])
    name = _word(tokens[0])
    for previous, token in zip(tokens, tokens[1:]):
        dashed = previous.lower() in _DASHED and (token[0] in "0123456789" or token.lower() == "oss")
        name += ("-" if dashed else " ") + _word(token)
    return name


def model_names(model_ids: Iterable[str]) -> dict[str, str]:
    """The name of every id given, by id; empty ids are left out."""
    return {model_id: model_name(model_id) for model_id in model_ids if model_id}


def name_with_id(model_id: str) -> str:
    """The name and, where it says something else, the id: for a place where the person may need to type it."""
    name = model_name(model_id)
    return name if name == model_id else f"{name} ({model_id})"
