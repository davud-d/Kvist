# -*- coding: utf-8 -*-
"""A browser window with a profile of its own, for a person whose browser has no Kvist bridge.

It opens for the sign-in, and again for the payment, since the everyday browser may be signed in to another account or to
none. Its own profile, because the everyday one refuses remote control (Chrome 136+) and holds everything else the person
is signed in to.
"""
from __future__ import annotations

import os
import plistlib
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
        found = [place for place in _windows_places() if place.path.is_file()]
    else:
        found = [place for place in _mac_places() if place.path.is_file()] if sys.platform == "darwin" else []
        found += [Browser(Path(program), chromium) for names, chromium in ((_CHROMIUM, True), (_FIREFOX, False))
                  for name in names if (program := host_program(name))]
    usual = _default_browser()
    # The person's usual browser first, by the word its path and its registration share.
    return next((place for place in found if usual and _family(str(place.path)) == usual), found[0] if found else None)


_FAMILIES = ("waterfox", "librewolf", "firefox", "msedge", "edge", "brave", "vivaldi", "yandex", "chromium", "chrome")


def _family(text: str) -> str:
    # ``Mozilla Firefox/firefox.exe`` and ``FirefoxURL-308046B0AF4A39CB`` are one browser.
    name = next((family for family in _FAMILIES if family in text.lower()), "")
    return "edge" if name == "msedge" else name


def _default_browser() -> str:
    """The family of the system's default browser, or ""."""
    try:
        if sys.platform == "win32":
            import winreg

            choice = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, choice) as key:
                return _family(str(winreg.QueryValueEx(key, "ProgId")[0]))
        if sys.platform == "darwin":
            handlers = plistlib.loads((Path.home() / "Library/Preferences/com.apple.LaunchServices"
                                       / "com.apple.launchservices.secure.plist").read_bytes()).get("LSHandlers") or []
            return _family(next((str(item.get("LSHandlerRoleAll")) for item in handlers
                                 if item.get("LSHandlerURLScheme") == "https"), ""))
        settings = host_program("xdg-settings")
        if settings is None:
            return ""
        asked = subprocess.run([settings, "get", "default-web-browser"], capture_output=True, text=True, timeout=5)
        return _family(asked.stdout)
    except (OSError, ValueError, subprocess.SubprocessError, plistlib.InvalidFileException):
        return ""


def _windows_places() -> list[Browser]:
    roots = [os.environ.get(name) for name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
    return [Browser(Path(root) / app, chromium) for app, chromium in _WINDOWS_APPS for root in roots if root]


def _mac_places() -> list[Browser]:
    roots = (Path("/Applications"), Path.home() / "Applications")
    return [Browser(root / f"{app}.app/Contents/MacOS/{'firefox' if app == 'Firefox' else app}", chromium)
            for app, chromium in _MAC_APPS for root in roots]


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


def open_window(url: str) -> tuple[CdpDriver | BidiDriver, str]:
    """The window with ``url`` in a front tab, and that tab: the one already open, or a new one."""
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
        return driver, tab
    driver = _launch(browser, profile, url)
    tabs = driver.tabs()
    if not tabs:
        raise WindowError("The browser opened without a page.")
    return driver, tabs[0].id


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
