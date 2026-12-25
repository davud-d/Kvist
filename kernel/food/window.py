# -*- coding: utf-8 -*-
"""The browser window an order is made in: the person's installed browser with a profile of its own.

Its own profile, because the everyday one refuses remote control (Chrome 136+) and holds everything else the
person is signed in to. The Yandex sign-in stays in this profile, so it is needed once.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from kernel.browser_mcp.drivers import BidiDriver, CdpDriver, DriverError
from kernel.browser_mcp.endpoint import Candidate, _bidi_candidate, _listening, read_port_file
from kernel.browser_mcp.websocket import WebSocket, WebSocketError
from kernel.plugins.paths import make_private_data_dir
from kernel.sandbox.host_programs import host_environment, host_program

START_TIMEOUT = 40.0
OVERRIDE = "KVIST_FOOD_BROWSER"
# Chromium first: its protocol serves several Kvist windows at once, Firefox's only one.
_CHROMIUM = ("google-chrome-stable", "google-chrome", "chromium", "chromium-browser", "chrome", "brave", "brave-browser",
             "microsoft-edge-stable", "microsoft-edge", "vivaldi-stable", "vivaldi", "yandex-browser")
_FIREFOX = ("firefox", "firefox-esr", "librewolf", "waterfox")
_MAC_APPS = (("Google Chrome", True), ("Microsoft Edge", True), ("Brave Browser", True), ("Chromium", True),
             ("Vivaldi", True), ("Yandex", True), ("Firefox", False), ("LibreWolf", False), ("Waterfox", False))
_WINDOWS_APPS = (("Google/Chrome/Application/chrome.exe", True), ("Microsoft/Edge/Application/msedge.exe", True),
                 ("BraveSoftware/Brave-Browser/Application/brave.exe", True),
                 ("Vivaldi/Application/vivaldi.exe", True), ("Yandex/YandexBrowser/Application/browser.exe", True),
                 ("Mozilla Firefox/firefox.exe", False), ("LibreWolf/librewolf.exe", False),
                 ("Waterfox/waterfox.exe", False))


class WindowError(Exception):
    """The order window cannot be opened; the message says what to do."""


@dataclass(frozen=True, slots=True)
class Browser:
    path: Path
    chromium: bool


def find_browser() -> Browser | None:
    override = os.environ.get(OVERRIDE)
    if override:
        path = Path(override).expanduser()
        return Browser(path, not any(name in path.name.lower() for name in _FIREFOX))
    if sys.platform == "win32":
        return _first_file(_windows_places())
    if sys.platform == "darwin":
        found = _first_file(_mac_places())
        if found:
            return found
    for names, chromium in ((_CHROMIUM, True), (_FIREFOX, False)):
        for name in names:
            program = host_program(name)
            if program:
                return Browser(Path(program), chromium)
    return None


def _windows_places() -> list[Browser]:
    roots = [os.environ.get(name) for name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
    return [Browser(Path(root) / app, chromium) for app, chromium in _WINDOWS_APPS for root in roots if root]


def _mac_places() -> list[Browser]:
    roots = (Path("/Applications"), Path.home() / "Applications")
    return [Browser(root / f"{app}.app/Contents/MacOS/{'firefox' if app == 'Firefox' else app}", chromium)
            for app, chromium in _MAC_APPS for root in roots]


def _first_file(places: list[Browser]) -> Browser | None:
    return next((place for place in places if place.path.is_file()), None)


def profile_dir(browser: Browser) -> Path:
    family = "chromium" if browser.chromium else "firefox"
    confined = _confined_root(browser)
    if confined is None:
        return make_private_data_dir("food", family)
    folder = confined / "kvist-food"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder


def _confined_root(browser: Browser) -> Path | None:
    """Where a browser that may not open ``~/.kvist`` is allowed to keep a profile."""
    home = Path.home()
    name = "chromium" if browser.chromium else "firefox"
    if sys.platform.startswith("openbsd"):
        # OpenBSD's packages unveil only the browser's usual folder.
        return home / (".config/chromium" if browser.chromium else ".mozilla")
    snap = Path("/snap/bin") / name
    # Ubuntu's /usr/bin/chromium-browser and /usr/bin/firefox are scripts that start the snap.
    if str(browser.path).startswith("/snap/") or (sys.platform == "linux" and snap.exists()
                                                  and browser.path.name in (name, "chromium-browser")):
        return home / "snap" / name / "common"
    return None


def connect(profile: Path, chromium: bool) -> CdpDriver | BidiDriver | None:
    """The window of an earlier order that is still open, or None."""
    candidate = read_port_file(profile / "DevToolsActivePort") if chromium else _bidi_candidate(profile)
    if candidate is None or not _listening(candidate):
        return None
    try:
        return _driver(candidate, chromium)
    except (WebSocketError, DriverError) as error:
        raise WindowError(f"The order window is open but does not answer ({error}). Another Kvist may be using it: "
                          "ask the person to close that window, then try again.") from None


def _driver(candidate: Candidate, chromium: bool) -> CdpDriver | BidiDriver:
    address = f"ws://{candidate.host}:{candidate.port}{candidate.ws_path}"
    return CdpDriver(address) if chromium else BidiDriver(WebSocket(address))


def open_window(url: str) -> CdpDriver | BidiDriver:
    """The order window showing ``url`` in front: the one already open, or a new one."""
    browser = find_browser()
    if browser is None:
        raise WindowError("No browser was found. Ordering needs Chrome, Edge, Brave, Chromium or Firefox installed; "
                          f"a browser in an unusual place can be named in {OVERRIDE}.")
    if sys.platform not in ("win32", "darwin") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        raise WindowError("There is no graphical desktop here, and the person has to see the order window to pay.")
    profile = profile_dir(browser)
    driver = connect(profile, browser.chromium)
    if driver is not None:
        tab = driver.new_tab()
        driver.navigate(tab, url)
        driver.activate(tab)
        return driver
    return _launch(browser, profile, url)


def command(browser: Browser, profile: Path, url: str) -> list[str]:
    if browser.chromium:
        return [str(browser.path), f"--user-data-dir={profile}", "--remote-debugging-port=0", "--no-first-run",
                "--no-default-browser-check", url]
    return [str(browser.path), "--profile", str(profile), "--no-remote", "--remote-debugging-port", "0", url]


def _launch(browser: Browser, profile: Path, url: str) -> CdpDriver | BidiDriver:
    port_file = profile / ("DevToolsActivePort" if browser.chromium else "WebDriverBiDiServer.json")
    port_file.unlink(missing_ok=True)
    # Ctrl-C in the terminal must not close the window the person is paying in.
    detached = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if sys.platform == "win32"
                else {"start_new_session": True})
    try:
        process = subprocess.Popen(command(browser, profile, url), env=host_environment(), stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **detached)
    except OSError as error:
        raise WindowError(f"{browser.path.name} did not start: {error}") from None
    deadline = time.monotonic() + START_TIMEOUT
    while time.monotonic() < deadline:
        driver = connect(profile, browser.chromium)
        if driver is not None:
            return driver
        # A launcher script or a stub may exit with 0 while the browser itself keeps starting.
        if process.poll():
            raise WindowError(f"{browser.path.name} closed at once with code {process.returncode}.")
        time.sleep(0.1)
    raise WindowError(f"{browser.path.name} did not open its window in {START_TIMEOUT:.0f} s.")
