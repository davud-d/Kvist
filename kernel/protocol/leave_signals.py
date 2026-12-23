# -*- coding: utf-8 -*-
"""SIGTERM, and the SIGHUP of a closed terminal window, as a way to leave and not a way to die.

Killed in the middle of a command, Kvist cannot know later what the command did, and the task ends there. Told
instead, it stops the turn as the person's own stop does, and the task can be continued at the next start.
"""
from __future__ import annotations

import signal
import threading
from collections.abc import Callable


# Set once the terminal of an in-process interface is gone or Kvist was told to end.
leaving = threading.Event()


def raise_if_leaving() -> None:
    """For the dialogs: a cancelled field is an answer, and nobody is there to give one."""
    if leaving.is_set():
        raise KeyboardInterrupt


def take(handle: Callable[[int, object], None]) -> Callable[[], None]:
    """Both signals go to ``handle`` until the returned function is called.

    One that somebody handles already stays theirs (the remote daemon has a way of its own to stop), and only the
    main thread can take any.
    """
    taken: list[int] = []
    if threading.current_thread() is threading.main_thread():
        numbers = [getattr(signal, name, None) for name in ("SIGTERM", "SIGHUP")]
        taken = [number for number in numbers if number is not None and signal.getsignal(number) is signal.SIG_DFL]
    for number in taken:
        signal.signal(number, handle)

    def give_back() -> None:
        for number in taken:
            signal.signal(number, signal.SIG_DFL)

    return give_back
