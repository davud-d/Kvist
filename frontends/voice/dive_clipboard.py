# -*- coding: utf-8 -*-
"""Serve Dive's paste only while we own a previously empty X11 clipboard."""

from __future__ import annotations

from Xlib import X, Xatom, display, error, protocol


class Clipboard:
    def __init__(self, loop):
        self.loop = loop
        self.conn = display.Display()
        self.window = self.conn.screen().root.create_window(
            0, 0, 1, 1, 0, X.CopyFromParent, X.InputOnly
        )
        self.selection = self.conn.intern_atom("CLIPBOARD")
        self.targets = self.conn.intern_atom("TARGETS")
        self.utf8 = self.conn.intern_atom("UTF8_STRING")
        self.value = b""
        loop.add_reader(self.conn.fileno(), self.dispatch)

    def owned(self):
        owner = self.conn.get_selection_owner(self.selection)
        self.dispatch()
        return owner == self.window

    def claim(self, text):
        # Serialize check and claim against other X clients.
        self.conn.grab_server()
        try:
            owner = self.conn.get_selection_owner(self.selection)
            if owner and owner != self.window:
                return False
            self.window.set_selection_owner(self.selection, X.CurrentTime)
        finally:
            self.conn.ungrab_server()
            self.conn.flush()
        if not self.owned():
            return False
        self.value = text.encode("utf-8")
        return True

    def dispatch(self):
        while self.conn.pending_events():
            event = self.conn.next_event()
            if event.type == X.SelectionClear:
                self.value = b""
            elif event.type == X.SelectionRequest:
                self.reply(event)
        self.conn.flush()

    def reply(self, event):
        prop = event.property or event.target
        stale = error.CatchError(error.BadWindow)
        if event.target == self.targets:
            event.requestor.change_property(
                prop, Xatom.ATOM, 32, [self.targets, self.utf8], onerror=stale
            )
        elif event.target == self.utf8:
            event.requestor.change_property(
                prop, self.utf8, 8, self.value, onerror=stale
            )
        else:
            prop = X.NONE
        event.requestor.send_event(
            protocol.event.SelectionNotify(
                time=event.time,
                requestor=event.requestor,
                selection=event.selection,
                target=event.target,
                property=prop,
            ),
            onerror=stale,
        )

    def close(self):
        self.loop.remove_reader(self.conn.fileno())
        self.conn.close()
