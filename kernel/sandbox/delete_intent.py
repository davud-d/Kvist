# -*- coding: utf-8 -*-
"""Whether the person's own message asks for a deletion, in Russian, English or Kyrgyz.

A file the change journal cannot keep a copy of (binary, or too large) is gone for good
once deleted, so the agent may delete it only when the person's latest message asks for
a deletion and says nothing against one. Any negated form ("не удаляй", "don't delete",
"өчүрбө") anywhere in the message means no: a message that both asks and forbids is
ambiguous, and an irreversible step waits until the person says it plainly.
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
)


def asks_to_delete(text: str | None) -> bool:
    """True when ``text`` asks for a deletion and nothing in it forbids one."""
    if not text:
        return False
    if any(pattern.search(text) for pattern in _NEGATED):
        return False
    return _ASK.search(text) is not None
