# -*- coding: utf-8 -*-
"""The one sign-in: in the person's own browser when Kvist's bridge is in it, else in a window opened for it once.

Only a browser Kvist can talk to can hand the sign-in over. The bridge gives the cookies of the delivery sites alone
(browser_mcp/firefox/bridge.js); the window has a profile of its own and is closed as soon as the person is in.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable

from kernel.browser_mcp.drivers import DriverError
from kernel.browser_mcp.endpoint import open_bridge
from kernel.food.eda import Eda, EdaError
from kernel.food.link_dialog import LinkDialog
from kernel.food.window import WindowError, open_window

GUEST = "guest"
WAIT_SECONDS = 15 * 60.0
POLL_SECONDS = 1.5


@dataclass(slots=True)
class Tab:
    """One tab Kvist opened, in the person's browser or in the window of its own."""

    driver: Any
    id: str
    own_window: bool

    def cookies(self, host: str) -> list[dict[str, Any]]:
        return self.driver.cookies(host)

    def is_open(self) -> bool:
        try:
            return any(tab.id == self.id for tab in self.driver.tabs())
        except DriverError:
            return False

    def close(self) -> None:
        try:
            if self.own_window:
                self.driver.quit()
            else:
                self.driver.close_tab(self.id)
        except DriverError:
            pass  # the person was quicker
        self.driver.close()


def open_in_person_browser(url: str) -> Tab | None:
    """A new front tab in the browser that has the bridge; None when no running browser has it."""
    driver = open_bridge()
    if driver is None:
        return None
    try:
        tab = driver.new_tab()
        driver.navigate(tab, url)
        driver.activate(tab)
    except DriverError:
        driver.close()
        raise
    return Tab(driver, tab, own_window=False)


def open_tab(url: str) -> Tab:
    tab = open_in_person_browser(url)
    if tab is not None:
        return tab
    driver, identity = open_window(url)
    return Tab(driver, identity, own_window=True)


def sign_in(eda: Eda, ui: Any, language: str, stopped: Callable[[], bool], pause: Callable[[float], Any],
            may_skip: bool = True) -> bool:
    """Wait until the person is signed in; False when they go on without it for now."""
    url = eda.sign_in_url()
    ru = language != "en"
    try:
        tab = open_tab(url)
    except (DriverError, WindowError) as error:
        raise EdaError(f"The sign-in page could not be opened: {error}") from None
    options = [(GUEST, "Пока без входа" if ru else "Go on without signing in")] if may_skip else []
    dialog = LinkDialog(ui, language, "Жду, пока вы войдёте в Яндекс." if ru else "Waiting for you to sign in to Yandex.",
                        url, options)
    tried = ""
    deadline = time.monotonic() + WAIT_SECONDS
    try:
        while time.monotonic() < deadline:
            if stopped():
                raise EdaError("The person stopped the task before signing in.")
            if dialog.answer == GUEST:
                return False
            if dialog.answer is not None:
                raise EdaError("The person cancelled the sign-in. Ask whether to go on.")
            cookies = _cookies(tab, eda.country.host)
            session = _session(cookies)
            # The site's own cookie comes last, when the sign-in page has led back to it.
            if session and session != tried and any(cookie.get("name") == "eda_web" for cookie in cookies):
                tried = session
                if eda.take_sign_in(cookies):
                    return True
            pause(POLL_SECONDS)
        raise EdaError("The person did not sign in within 15 minutes.")
    finally:
        dialog.close()
        tab.close()


def _cookies(tab: Tab, host: str) -> list[dict[str, Any]]:
    try:
        return tab.cookies(host)
    except DriverError as error:
        if "no method" in str(error):
            raise EdaError("The browser runs an older Kvist bridge that cannot hand the sign-in over. Ask the person to run "
                           "`kvist --browser-bridge install`, close the browser fully and open it again.") from None
        raise EdaError("The browser was closed before the sign-in. Ask whether to try again.") from None


def _session(cookies: list[dict[str, Any]]) -> str:
    return next((str(cookie.get("value")) for cookie in cookies if str(cookie.get("name")).lower() == "session_id"), "")
