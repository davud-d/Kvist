# -*- coding: utf-8 -*-
"""The dialog shown while something waits in the browser: "Waiting… Did not open? Press C to copy the link".

It is a ``choice`` request with the purpose ``open_link`` (docs/UI_API.md): the core closes it when the wait is over. An
interface without such dialogs (the Classic Legacy terminal) gets a line with the link instead.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import threading
from typing import Any

from kernel.sandbox.host_programs import host_program

COPY = "copy"
_CLIPBOARDS = {"darwin": (["pbcopy"],), "win32": (["clip"],)}
_UNIX_CLIPBOARDS = (["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"])


class LinkDialog:
    """``url`` may be empty: then something else is waited for, and there is nothing to copy."""

    def __init__(self, ui: Any, language: str, title: str, url: str, options: list[tuple[str, str]]) -> None:
        self.answer: str | None = None  # the option taken; "" when the person closed the dialog
        self._ui, self._url, self._title, self._ru = ui, url, title, language != "en"
        self._options = [{"value": value, "label": label} for value, label in options]
        self._closed = False
        if getattr(ui, "ask_with_link", None) is None:
            ui.print_narration(f"{title}\n{url}".strip())
            return
        threading.Thread(target=self._ask, name="kvist-link", daemon=True).start()

    def close(self) -> None:
        self._closed = True
        close = getattr(self._ui, "close_link", None)
        if close is not None:
            close()

    def _ask(self) -> None:
        copy = {"value": COPY, "label": "Скопировать ссылку (C)" if self._ru else "Copy the link (C)", "key": "c"}
        hint = ("Не открылось? Нажмите C, чтобы скопировать ссылку" if self._ru else "Did not open? Press C to copy the link")
        options = [copy, *self._options] if self._url else self._options
        while not self._closed:
            answer = self._ui.ask_with_link(f"{self._title} {hint}" if self._url else self._title, self._url, options)
            if self._closed:
                return
            if answer != COPY:
                self.answer = answer or ""
                return
            copied = copy_text(self._url)
            hint = (("Ссылка скопирована" if copied else "Скопировать не получилось, ссылка ниже") if self._ru
                    else ("The link is copied" if copied else "It could not be copied, the link is below"))


def copy_text(text: str) -> bool:
    """Put ``text`` on the desktop's clipboard; False when there is no program for it."""
    for command in _CLIPBOARDS.get(sys.platform, _UNIX_CLIPBOARDS):
        program = shutil.which(command[0]) if sys.platform == "win32" else host_program(command[0])
        if program is None:
            continue
        try:
            # wl-copy and xclip stay behind to serve the clipboard: their output must not hold the pipe.
            done = subprocess.run([program, *command[1:]], input=text.encode("utf-8"), stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=5)
        except (OSError, subprocess.SubprocessError):
            continue
        if done.returncode == 0:
            return True
    return False
