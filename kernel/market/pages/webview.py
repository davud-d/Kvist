# -*- coding: utf-8 -*-
"""A shop's pages in a view of the system's WebKit: ``webview.py hidden|window <profile folder>``.

Run by the system's Python, which has GTK and WebKit; Kvist's own has neither. ``window`` is for the one sign-in, ``hidden``
for everything after it: the profile folder keeps the sign-in between them. It is an ordinary WebKit view and says so to
the site. Requests come as lines of JSON on stdin and are answered on stdout; when stdin ends, so does this.
"""
from __future__ import annotations

import fcntl
import json
import os
import sys
from pathlib import Path
from typing import Any

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import GLib, Gtk, WebKit2  # noqa: E402

WORLD = "kvist"
HIDDEN_SIZE = (1400, 1000)
WINDOW_SIZE = (1000, 800)


def say(message: dict[str, Any]) -> None:
    print(json.dumps(message), flush=True)


class View:
    def __init__(self, folder: Path, hidden: bool) -> None:
        store = WebKit2.WebsiteDataManager(base_data_directory=str(folder / "data"), base_cache_directory=str(folder / "cache"))
        store.get_cookie_manager().set_persistent_storage(str(folder / "cookies.sqlite"), WebKit2.CookiePersistentStorage.SQLITE)
        settings = WebKit2.Settings()
        if hidden:
            # The graphics card draws nothing for a window that is not on the screen, and pages wait for their own drawing.
            # Not in the visible one: the sign-in page of Wildberries hangs without the card.
            settings.set_hardware_acceleration_policy(WebKit2.HardwareAccelerationPolicy.NEVER)
        self.page = WebKit2.WebView(web_context=WebKit2.WebContext(website_data_manager=store), settings=settings)
        window = Gtk.OffscreenWindow() if hidden else Gtk.Window(title="Kvist")
        window.set_default_size(*(HIDDEN_SIZE if hidden else WINDOW_SIZE))
        window.connect("destroy", lambda _window: Gtk.main_quit())
        window.add(self.page)
        window.show_all()

    def answer(self, request: dict[str, Any]) -> None:
        if "url" in request:
            self.page.load_uri(request["url"])
            say({"id": request["id"], "result": ""})
            return
        self.page.call_async_javascript_function(f"return await ({request['expression']});", -1, None, WORLD, None, None,
                                                 self._evaluated, request["id"])

    def _evaluated(self, page: Any, outcome: Any, number: int) -> None:
        try:
            say({"id": number, "result": page.call_async_javascript_function_finish(outcome).to_string()})
        except GLib.Error as error:
            say({"id": number, "error": error.message})


def main() -> None:
    mode, folder = sys.argv[1], Path(sys.argv[2])
    os.umask(0o077)
    lock = (folder / "lock").open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        say({"ready": False, "error": "busy"})
        return
    if not Gtk.init_check()[0]:
        say({"ready": False, "error": "there is no graphical desktop"})
        return
    view = View(folder, hidden=mode == "hidden")

    def read(_source: Any, _condition: Any) -> bool:
        line = sys.stdin.buffer.readline()
        if not line:
            Gtk.main_quit()
            return False
        view.answer(json.loads(line))
        return True

    # One line at a time: Kvist waits for each answer before it asks again.
    GLib.io_add_watch(sys.stdin.fileno(), GLib.PRIORITY_DEFAULT, GLib.IOCondition.IN | GLib.IOCondition.HUP, read)
    say({"ready": True})
    Gtk.main()


if __name__ == "__main__":
    main()
