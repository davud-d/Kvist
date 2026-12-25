# -*- coding: utf-8 -*-
"""The one sign-in: in the person's own browser when Kvist's bridge is in it, else in a window opened for it once.

Only a browser Kvist can talk to can hand the sign-in over. The bridge gives the cookies of the delivery sites alone
(browser_mcp/firefox/bridge.js); the window has a profile of its own and is closed as soon as the person is in. In Kvist
Cloud that window is on the person's machine there and is shown beside the chat (cloud_window.py).
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable

from kernel.browser_mcp.drivers import DriverError
from kernel.browser_mcp.endpoint import open_bridge
from kernel.food.connected import in_cloud
from kernel.food.eda import Eda, EdaError
from kernel.food.link_dialog import LinkDialog
from kernel.food.window import WindowError, open_window

GUEST = "guest"
WAIT_SECONDS = 15 * 60.0
# The bridge answers a moment before the browser that starts has its first window.
START_SECONDS = 25.0
POLL_SECONDS = 1.5


class NotSignedIn(EdaError):
    """The sign-in ended without one. ``person`` says it to the person, the message itself to the model."""

    def __init__(self, message: str, ru: str, en: str, *, closed_by_person: bool = False) -> None:
        super().__init__(message)
        self.person = {"ru": ru, "en": en}
        self.closed_by_person = closed_by_person


def _stopped() -> NotSignedIn:
    if in_cloud():
        return NotSignedIn("The person closed the sign-in. Ask whether to go on.",
                           "Вход не завершён. Скажите, когда захотите попробовать ещё раз.",
                           "You did not finish signing in. Tell me when you want to try again.", closed_by_person=True)
    return NotSignedIn("The person stopped before signing in. Ask whether to go on.",
                       "Вход отменён. Когда будете готовы, введите /food снова.",
                       "The sign-in was cancelled. When you are ready, type /food again.")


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


def open_in_person_browser(url: str, front: bool = True) -> Tab | None:
    """A new tab in the browser that has the bridge; None when no running browser has it."""
    deadline = time.monotonic() + START_SECONDS
    while (driver := open_bridge()) is not None:
        try:
            tab = driver.new_tab()
            driver.navigate(tab, url)
            if front:
                driver.activate(tab)
        except DriverError:
            driver.close()
            if time.monotonic() > deadline:
                raise
            time.sleep(1.0)
        else:
            return Tab(driver, tab, own_window=False)
    return None


def open_tab(url: str, front: bool = True) -> Tab:
    tab = open_in_person_browser(url, front)
    if tab is not None:
        return tab
    driver, identity = open_window(url)
    return Tab(driver, identity, own_window=True)


def sign_in(eda: Eda, ui: Any, language: str, stopped: Callable[[], bool], pause: Callable[[float], Any],
            may_skip: bool = True) -> bool:
    """Wait until the person is signed in; False when they go on without it for now."""
    if in_cloud():
        return _sign_in_beside_chat(eda, ui, language, stopped, pause, may_skip)
    ru = language != "en"
    host = eda.country.host
    guest = [(GUEST, "Пока без входа" if ru else "Go on without signing in")] if may_skip else []

    def wait(title: str, url: str, look: Callable[[], bool]) -> bool:
        dialog = LinkDialog(ui, language, title, url, guest or [("", "Отменить" if ru else "Cancel")])
        deadline = time.monotonic() + WAIT_SECONDS
        try:
            while time.monotonic() < deadline:
                if stopped() or dialog.answer == "":
                    raise _stopped()
                if dialog.answer == GUEST:
                    return False
                if look():
                    return True
                pause(POLL_SECONDS)
            raise _stopped()
        finally:
            dialog.close()

    browser = _outdated_browser(host)
    if browser and not wait(f"Закройте {browser} полностью и откройте снова: в нём работает старый мост Kvist. Я жду и продолжу сама."
                            if ru else f"Close {browser} fully and open it again: it runs an old Kvist bridge. I wait and go on by myself.",
                            "", lambda: _bridge_is_current(host)):
        return False
    url = eda.sign_in_url()
    try:
        tab = open_tab(url)
    except (DriverError, WindowError) as error:
        raise NotSignedIn(f"The sign-in page could not be opened: {error}", f"Страница входа не открылась: {error}",
                          f"The sign-in page did not open: {error}") from None
    try:
        return wait("Жду, пока вы войдёте в Яндекс." if ru else "Waiting for you to sign in to Yandex.", url, _entry(eda, tab))
    finally:
        tab.close()


def _entry(eda: Eda, source: Any) -> Callable[[], bool]:
    """Whether the person is in, asked again and again; ``source`` gives the cookies of the browser they sign in with."""
    tried = ""

    def signed_in() -> bool:
        nonlocal tried
        try:
            cookies = source.cookies(eda.country.host)
        except DriverError:
            raise NotSignedIn("The browser was closed before the sign-in. Ask whether to try again.",
                              "Браузер закрылся до входа. Введите /food снова.",
                              "The browser was closed before the sign-in. Type /food again.") from None
        session = session_of(cookies)
        # The site's own cookie comes last, when the sign-in page has led back to it.
        if not session or session == tried or not any(cookie.get("name") == "eda_web" for cookie in cookies):
            return False
        tried = session
        return eda.take_sign_in(cookies)

    return signed_in


def _sign_in_beside_chat(eda: Eda, ui: Any, language: str, stopped: Callable[[], bool], pause: Callable[[float], Any],
                         may_skip: bool) -> bool:
    """The window itself is the dialog: it closes when the person is in, and closing it is going on without that."""
    from kernel.food.cloud_window import NARROW, food_window

    try:
        window = food_window(NARROW, ui, language)
    except DriverError as error:
        raise NotSignedIn(f"The sign-in window did not open: {error}", f"Окно входа не открылось: {error}",
                          f"The sign-in window did not open: {error}") from None
    signed_in = _entry(eda, window)
    deadline = time.monotonic() + WAIT_SECONDS
    try:
        # Shown first: the person sees at once that a window is coming, however long the page takes.
        window.show("sign_in", eda.country.passport)
        window.navigate(window.front(), f"{eda.sign_in_url()}&language={'en' if language == 'en' else 'ru'}")
        while time.monotonic() < deadline and not stopped():
            if window.given_up and may_skip:
                return False
            if window.given_up:
                break
            if signed_in():
                return True
            pause(POLL_SECONDS)
        raise _stopped()
    except DriverError as error:
        raise NotSignedIn(f"The sign-in window did not open the page: {error}", f"Страница входа не открылась: {error}",
                          f"The sign-in page did not open: {error}") from None
    finally:
        window.close()


def _bridge_is_current(host: str) -> bool:
    """Whether a running browser has a bridge that can hand the sign-in over."""
    return _ask_bridge(host)[1]


def _outdated_browser(host: str) -> str:
    """The name of the browser whose bridge is too old for that, or ""."""
    name, current = _ask_bridge(host)
    return "" if current else name


def _ask_bridge(host: str) -> tuple[str, bool]:
    driver = open_bridge()
    if driver is None:
        return "", False
    try:
        driver.cookies(host)
    except DriverError:
        return driver.product.split(" ")[0], False
    else:
        return driver.product.split(" ")[0], True
    finally:
        driver.close()


def session_of(cookies: list[dict[str, Any]]) -> str:
    return next((str(cookie.get("value")) for cookie in cookies if str(cookie.get("name")).lower() == "session_id"), "")
