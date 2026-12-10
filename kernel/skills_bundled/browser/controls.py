# -*- coding: utf-8 -*-
"""The person at the browser's controls: their pointer and keys, played on the virtual screen through XTest.

Events come from the core already checked (kernel/plugins/screen.py ``clean_input``): positions are fractions
of the screen, keys are the names a web page's KeyboardEvent.key gives ("a", "Enter", "ArrowLeft", "Shift").
XTest drives the whole screen, so the address bar, tabs and a sign-in popup window work too, not only the page.
"""
from __future__ import annotations

from typing import Any

# KeyboardEvent.key -> X keysym name, for keys that are not one character.
_NAMED = {
    "Enter": "Return", "Backspace": "BackSpace", "Tab": "Tab", "Escape": "Escape", "Delete": "Delete",
    "Insert": "Insert", "Home": "Home", "End": "End", "PageUp": "Prior", "PageDown": "Next",
    "ArrowLeft": "Left", "ArrowRight": "Right", "ArrowUp": "Up", "ArrowDown": "Down",
    "Shift": "Shift_L", "Control": "Control_L", "Alt": "Alt_L", "AltGraph": "ISO_Level3_Shift", "Meta": "Super_L",
    "CapsLock": "Caps_Lock", "ContextMenu": "Menu", **{f"F{n}": f"F{n}" for n in range(1, 13)},
}


def char_keysym(char: str) -> int:
    """The keysym of one character: Latin-1 as itself, the rest of Unicode in X's 0x01000000 plane."""
    if char == " ":
        return 0x20
    code = ord(char)
    return code if code < 0x100 else 0x01000000 + code


def is_character(key: str) -> bool:
    return len(key) == 1 and key.isprintable()


class Player:
    """Plays input events on ``$DISPLAY``; remembers what is held so ``release_all`` leaves nothing pressed."""

    def __init__(self) -> None:
        from Xlib import display

        self.dpy: Any = display.Display()
        if not self.dpy.has_extension("XTEST"):
            raise RuntimeError("the virtual screen has no XTEST extension")
        geometry = self.dpy.screen().root.get_geometry()
        self.width, self.height = geometry.width, geometry.height
        self._keys: dict[str, int] = {}
        self._buttons: set[int] = set()
        self._borrowed: dict[int, int] = {}
        self._free: list[int] | None = None

    # --- events ----------------------------------------------------------

    def play(self, event: dict[str, Any]) -> None:
        kind = event.get("t")
        if kind in ("move", "down", "up", "wheel"):
            self._pointer(event)
        elif kind == "key":
            self._key(str(event["key"]), bool(event["down"]))
        elif kind == "text":
            for char in str(event["text"]):
                if char == "\n":
                    self._tap_named("Return")
                elif is_character(char):
                    self._tap_char(char)
        self.dpy.sync()

    def release_all(self) -> None:
        """Let go of every key and button the person left down (their tab lost focus mid-press, say)."""
        from Xlib import X

        for keycode in self._keys.values():
            self._fake(X.KeyRelease, keycode)
        for button in self._buttons:
            self._fake(X.ButtonRelease, button)
        self._keys.clear()
        self._buttons.clear()
        self.dpy.sync()

    def close(self) -> None:
        self.dpy.close()

    # --- pointer ---------------------------------------------------------

    def _pointer(self, event: dict[str, Any]) -> None:
        from Xlib import X

        x = min(int(event["x"] * self.width), self.width - 1)
        y = min(int(event["y"] * self.height), self.height - 1)
        self._fake(X.MotionNotify, 0, x, y)
        kind = event["t"]
        if kind == "down":
            self._buttons.add(event["button"])
            self._fake(X.ButtonPress, event["button"])
        elif kind == "up" and event["button"] in self._buttons:
            self._buttons.discard(event["button"])
            self._fake(X.ButtonRelease, event["button"])
        elif kind == "wheel":
            for button, steps in ((4 if event["dy"] < 0 else 5, abs(event["dy"])), (6 if event["dx"] < 0 else 7, abs(event["dx"]))):
                for _ in range(steps):
                    self._fake(X.ButtonPress, button)
                    self._fake(X.ButtonRelease, button)

    # --- keyboard --------------------------------------------------------

    def _key(self, key: str, down: bool) -> None:
        from Xlib import X

        if is_character(key):
            # A character is typed on its press; its release names the same key, already let go.
            if down:
                self._tap_char(key)
            return
        if down:
            keycode = self._named_keycode(key)
            if keycode and key not in self._keys:
                self._keys[key] = keycode
                self._fake(X.KeyPress, keycode)
        else:
            keycode = self._keys.pop(key, 0)
            if keycode:
                self._fake(X.KeyRelease, keycode)

    def _named_keycode(self, key: str) -> int:
        from Xlib import XK

        name = _NAMED.get(key)
        if name is None:
            return 0
        return self.dpy.keysym_to_keycode(XK.string_to_keysym(name))

    def _tap_named(self, name: str) -> None:
        from Xlib import X, XK

        keycode = self.dpy.keysym_to_keycode(XK.string_to_keysym(name))
        self._fake(X.KeyPress, keycode)
        self._fake(X.KeyRelease, keycode)

    def _tap_char(self, char: str) -> None:
        """Press the key that types ``char``: Shift is added only when the layout needs it and it is not held
        already; a character the layout lacks borrows a free key."""
        from Xlib import X, XK

        keysym = char_keysym(char)
        found = list(self.dpy.keysym_to_keycodes(keysym))
        if found:
            keycode, index = found[0]
            needs_shift = bool(index & 1) and "Shift" not in self._keys
        else:
            keycode, needs_shift = self._borrow(keysym), False
        shift = self.dpy.keysym_to_keycode(XK.string_to_keysym("Shift_L"))
        if needs_shift:
            self._fake(X.KeyPress, shift)
        self._fake(X.KeyPress, keycode)
        self._fake(X.KeyRelease, keycode)
        if needs_shift:
            self._fake(X.KeyRelease, shift)

    def _borrow(self, keysym: int) -> int:
        """Put the character on a key the layout leaves empty, and keep it there: a program that reads the press
        a moment late still finds the character."""
        known = self._borrowed.get(keysym)
        if known is not None:
            return known
        if self._free is None:
            low, high = self.dpy.display.info.min_keycode, self.dpy.display.info.max_keycode
            rows = self.dpy.get_keyboard_mapping(low, high - low + 1)
            self._free = [code for code, row in zip(range(low, high + 1), rows) if not any(row)]
        if not self._free:
            raise RuntimeError("the keyboard layout has no free key for this character")
        if len(self._borrowed) >= len(self._free):
            keycode = self._borrowed.pop(next(iter(self._borrowed)))
        else:
            keycode = self._free[len(self._borrowed)]
        width = len(self.dpy.get_keyboard_mapping(keycode, 1)[0])
        self.dpy.change_keyboard_mapping(keycode, [tuple([keysym] * width)])
        self.dpy.sync()
        self._borrowed[keysym] = keycode
        return keycode

    def _fake(self, kind: int, detail: int = 0, x: int = 0, y: int = 0) -> None:
        self.dpy.xtest_fake_input(kind, detail, 0, 0, x, y)
