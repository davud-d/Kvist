# -*- coding: utf-8 -*-
"""Whether the person's own message asks for a deletion, in Russian, English or Kyrgyz.

A file the change journal cannot keep a copy of (binary, or too large) is gone for good
once deleted, so the agent may delete it only when the person's latest message asks for
a deletion and says nothing against one. Any negated form ("не удаляй", "don't delete",
"өчүрбө") anywhere in the message means no: a message that both asks and forbids is
ambiguous, and an irreversible step waits until the person says it plainly.

A paused and resumed task holds several messages. The newest one that asks for a deletion or
forbids one decides; the rest ("yes, go on") say nothing of it, so the earlier request stands.
"""
from __future__ import annotations

import re

# Russian verbs: удали/удалить/удаляй, сотри/стереть/стирай, снеси/снести/сноси. "удалённый"
# (remote) shares the stem and is not a request.
_RU_DELETE = r"(?:удал(?!ённ|енн)\w*|сотри\w*|стереть|стира\w*|стирай\w*|снеси\w*|снести|сноси\w*)"
# English: delete, remove, erase, wipe, nuke, rm, trash, "get rid of", "clear out" ("wip" is not "wipe").
_EN_DELETE = r"(?:delet\w*|remov\w*|eras\w*|wipe\w*|wiping|nuk\w*|rm|trash\w*|get\s+rid\s+of|clear\s+(?:\w+\s+)?out)"
# Kyrgyz: өчүр- (delete / erase) and жок кыл- (do away with); negation is the -ба/-бо/-бө suffix.
_KY_DELETE = r"(?:өчүр\w*|жок\s+кыл\w*)"

_ASK = re.compile(rf"(?<!\w)(?:{_RU_DELETE}|{_EN_DELETE}|{_KY_DELETE})(?!\w)", re.IGNORECASE)

_NEGATED = (
    # "не удаляй", "не надо удалять", "нельзя стирать", "ни в коем случае не сноси".
    re.compile(rf"(?<!\w)(?:не|нельзя|никогда)(?:\s+\w+){{0,2}}\s+{_RU_DELETE}(?!\w)", re.IGNORECASE),
    # "don't delete", "do not remove", "never wipe", "no need to delete", "shouldn't delete it".
    re.compile(
        rf"(?<!\w)(?:don'?t|do\s+not|never|not|no\s+need\s+to|shouldn'?t|mustn'?t|stop)(?:\s+\w+){{0,2}}\s+{_EN_DELETE}(?!\w)",
        re.IGNORECASE,
    ),
    # Kyrgyz negative imperative and "not allowed": өчүрбө, өчүрбөгүлө, жок кылба, өчүрүүгө болбойт.
    re.compile(r"(?<!\w)(?:өчүрб\w*|жок\s+кылб\w*)", re.IGNORECASE),
    re.compile(rf"(?<!\w){_KY_DELETE}\s+(?:болбойт|керек\s+эмес)(?!\w)", re.IGNORECASE),
    # "удалять не надо", "удалять пока нельзя"; not "удали что не нужно".
    re.compile(
        r"(?<!\w)(?:удалять|удаление|стирать|сносить)(?:\s+\w+)?\s+(?:не\s+(?:надо|нужно|стоит|следует|будем)|нельзя)(?!\w)",
        re.IGNORECASE,
    ),
    # "archive them instead of deleting", "без удаления", "no more deletions", "delete nothing".
    re.compile(
        rf"(?<!\w)(?:(?:instead\s+of|without|вместо|без)\s+(?:{_EN_DELETE}|{_RU_DELETE})|no\s+(?:more\s+)?delet(?:ing|ions?)"
        r"|delete\s+nothing)(?!\w)",
        re.IGNORECASE,
    ),
)

# Between the messages of one task, and before an answer to the agent's question (``shell_mode.task_words``).
MESSAGE_BREAK = "\n\n[Later the person wrote:]\n"
ANSWER_MARK = "The person answered a question the agent asked: "


def asks_to_delete(text: str | None) -> bool:
    """True when the newest message of ``text`` that speaks of a deletion asks for it and forbids none."""
    # A phone types "don’t" with a typographic apostrophe.
    for message in reversed((text or "").replace("’", "'").split(MESSAGE_BREAK)):
        if any(pattern.search(message) for pattern in _NEGATED):
            return False
        # An answer can only forbid: what it agreed to is the agent's text.
        if _ASK.search(message) and not message.startswith(ANSWER_MARK):
            return True
    return False


def names_file(text: str | None, name: str) -> bool:
    """True when a message of ``text`` that is not an answer to the agent's question names the file ``name``."""
    return any(name.casefold() in message.casefold() for message in (text or "").split(MESSAGE_BREAK)
               if not message.startswith(ANSWER_MARK))
