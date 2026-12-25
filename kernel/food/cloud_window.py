# -*- coding: utf-8 -*-
"""The browser window a person signs in and pays in when Kvist works in Kvist Cloud.

A cloud machine has no screen, and no browser of the person's is on it. So Kvist starts one there on a hidden display, shaped
like a phone, and the person sees and drives it beside the chat: a ``screen`` event with ``control: "person"``, as when the
browser skill hands its browser over (docs/UI_API.md). What they type goes to the page alone: not to the model, a log or the
disk. What stays is the browser's own profile with the sign-in, on their machine.
"""
from __future__ import annotations

import atexit
import fcntl  # this module is for the cloud's Linux machines and is imported only there
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kernel.browser_mcp.drivers import CdpDriver, DriverError, Tab
from kernel.browser_mcp.endpoint import _listening, read_port_file
from kernel.browser_mcp.keys import parse_chord
from kernel.browser_mcp.websocket import WebSocketError
from kernel.plugins.paths import make_private_data_dir
from kernel.plugins.screen import FRAME_FILE, ScreenViewer
from kernel.plugins.service_browser import private_json
from kernel.sandbox.host_programs import host_environment, host_program

START_SECONDS = 25.0
CLOSE_SECONDS = 5.0
LOOK_SECONDS = 0.5
# The person is shown the page itself, not the redirects on the way to it, unless it takes longer than this.
READY_SECONDS = 9.0
# One notch of a wheel, in pixels of the page.
NOTCH = 100
DOUBLE_CLICK_SECONDS = 0.4
NEAR = 6.0
MAX_FIELDS = 40
# An app window begins with a page of its own; about:blank would open an ordinary browser window instead.
_FIRST_PAGE = "data:text/html,<title>Kvist</title><style>:root{color-scheme:light dark}</style>"
_CHROMIUM = ("chromium", "chromium-browser", "google-chrome-stable", "google-chrome")
_MODIFIERS = {"Control": "Ctrl", "Shift": "Shift", "Alt": "Alt", "Meta": "Meta"}
# Nobody is there to answer the browser's own questions, and the page is already in the person's language.
_PREFERENCES = {"translate": {"enabled": False}, "credentials_enable_service": False,
                "profile": {"password_manager_enabled": False,
                            "default_content_setting_values": {"geolocation": 2, "notifications": 2}}}
# Where the page takes words, so that a phone can open the right keyboard at the touch itself.
_LOOK_JS = """(() => {
  const kinds = { tel: "tel", email: "email", password: "password", search: "search", number: "number" };
  const kind = (e) => e.autocomplete === "one-time-code" ? "code" : kinds[e.inputMode] || (e.inputMode === "numeric" ? "number" : kinds[e.type] || "text");
  const fields = [];
  for (const e of document.querySelectorAll("input, textarea, [contenteditable=''], [contenteditable=true]")) {
    if (e.disabled || e.readOnly || /^(hidden|checkbox|radio|button|submit|reset|file|range|color|image)$/.test(e.type || "")) continue;
    const r = e.getBoundingClientRect();
    if (r.width < 8 || r.height < 8 || r.bottom < 0 || r.top > innerHeight || r.right < 0 || r.left > innerWidth) continue;
    fields.push([r.left, r.top, r.width, r.height, kind(e)]);
  }
  return JSON.stringify({ host: location.hostname, loaded: document.readyState === "complete", left: screenX + (outerWidth - innerWidth) / 2, top: screenY + outerHeight - innerHeight, fields });
})()"""


@dataclass(frozen=True, slots=True)
class Shape:
    width: int
    height: int
    scale: int
    # Whether sites are asked for their layout for phones.
    phone_site: bool


# To pay in: the site of Yandex Eda fits a window this narrow only in that layout.
PHONE = Shape(420, 760, 2, phone_site=True)
# To sign in: the sign-in pages fit by themselves, and Yandex offers its QR code only where it does not take the window for a phone.
NARROW = Shape(420, 760, 2, phone_site=False)
DESK = Shape(1280, 900, 1, phone_site=False)


class CloudWindow:
    """A browser with the calls of ``browser_mcp``'s drivers; ``show`` puts it in front of the person."""

    def __init__(self, service: str, profile: Path, shape: Shape, ui: Any, language: str) -> None:
        self.service = service
        self.shape = shape
        self.given_up = False  # the person closed the window
        self._ui, self._language = ui, language
        self._lock_file = _own(profile)
        self._folder = Path(tempfile.mkdtemp(prefix="kvist-window-"))
        self._viewer: ScreenViewer | None = None
        self._purpose = ""
        self._seen: dict[str, Any] = {"host": "", "loaded": False, "left": 0, "top": 0, "fields": []}
        self._state = "starting"
        self._expected = ""
        self._held: set[str] = set()
        self._clicked = (0.0, 0.0, 0.0, 0)
        self._closed = threading.Event()
        self._closing = threading.Lock()
        self._processes: list[subprocess.Popen] = []
        self._driver: CdpDriver | None = None
        self._pages: list[str] = []  # oldest first
        atexit.register(self.close)
        try:
            display = self._start_display()
            self._driver = self._start_browser(profile, display)
        except (OSError, subprocess.SubprocessError) as error:
            self.close()
            raise DriverError(f"the window did not open: {error}") from None
        except BaseException:
            self.close()
            raise

    # --- what the drivers offer ------------------------------------------

    def tabs(self) -> list[Tab]:
        return [] if self._closed.is_set() else self._driver.tabs()

    def front(self) -> str:
        """The page in front: a sign-in through another service opens one over the first."""
        tabs = self.tabs()
        if not tabs:
            raise DriverError("the window is closed")
        open_now = [tab.id for tab in tabs]
        fresh = [page for page in open_now if page not in self._pages]
        for page in fresh:
            # Without a window manager no window has the focus, and a page without it shows no caret.
            self._driver.emulate_focus(page)
        self._pages = [page for page in self._pages if page in open_now] + fresh
        return self._pages[-1]

    def navigate(self, tab: str, url: str) -> None:
        self._driver.navigate(tab, url)

    def evaluate(self, tab: str, expression: str, timeout: float = 15.0) -> str:
        return self._driver.evaluate(tab, expression, timeout)

    def activate(self, tab: str) -> None:
        self._driver.activate(tab)

    def cookies(self, host: str) -> list[dict[str, Any]]:
        return self._driver.cookies(host)

    def set_cookies(self, cookies: list[dict[str, Any]]) -> None:
        self._driver.set_cookies(self.front(), cookies)

    def close_tab(self, _tab: str) -> None:
        self.close()

    def quit(self) -> None:
        self.close()

    def close(self) -> None:
        # Whoever comes second waits: Kvist may be ending while the order's thread is still closing the browser.
        with self._closing:
            if not self._closed.is_set():
                self._closed.set()
                self._end_everything()
                atexit.unregister(self.close)

    def _end_everything(self) -> None:
        if self._viewer is not None:
            self._announce("closed")
            self._viewer.close()
            self._ui.person_is_asked(False)
        if self._driver is not None:
            try:
                self._driver.quit()  # an orderly end writes the cookies down
                self._processes[-1].wait(CLOSE_SECONDS)
            except (DriverError, subprocess.TimeoutExpired):
                pass  # it is gone already, or is stopped below
            self._driver.close()
        for process in reversed(self._processes):
            _end(process)
        shutil.rmtree(self._folder, ignore_errors=True)
        self._lock_file.close()

    # --- in front of the person ------------------------------------------

    def show(self, purpose: str, expected: str = "") -> None:
        """``purpose``: "sign_in" or "pay". The picture comes when the page of the host ``expected`` is there."""
        self._purpose, self._expected, self._state, self.given_up = purpose, expected, "starting", False
        if self._viewer is None:
            self._viewer = ScreenViewer(self._folder, title="Kvist")
            self._viewer.takes_pixels = True
            self._viewer.start()
            self._viewer.set_state("running")
        self._viewer.hand_over()
        self._announce(self._state)
        self._ui.person_is_asked(True)
        for name, work in (("input", self._serve_input), ("look", self._keep_looking)):
            threading.Thread(target=work, name=f"kvist-window-{name}", daemon=True).start()

    def _announce(self, state: str) -> None:
        viewer, shown = self._viewer, state != "closed"
        width, height = self.shape.width, self.shape.height
        left, top = self._seen["left"], self._seen["top"]
        fields = [{"x": round((x + left) / width, 4), "y": round((y + top) / height, 4), "w": round(w / width, 4),
                   "h": round(h / height, 4), "kind": kind} for x, y, w, h, kind in self._seen["fields"][:MAX_FIELDS]]
        self._ui.print_screen({
            "screen_id": f"window-{self.service}", "skill": "window", "title": "Kvist", "state": state,
            "url": viewer.url if shown else "", "stream_url": viewer.stream_url if shown else "",
            "frame_url": viewer.frame_url if shown else "", "control": "person" if shown else "agent",
            "input_url": viewer.input_url if shown else "", "done_url": viewer.done_url if shown else "",
            "purpose": self._purpose, "service": self.service, "address": self._seen["host"] if shown else "",
            "fields": fields if shown else []})

    def _keep_looking(self) -> None:
        """Tell the person's page whose site they see and where it takes words."""
        ready_by = time.monotonic() + READY_SECONDS
        while not self._closed.wait(LOOK_SECONDS):
            try:
                seen = json.loads(self.evaluate(self.front(), _LOOK_JS, 3.0))
            except (DriverError, ValueError, TypeError):
                seen = self._seen  # between two pages
            # A sign-in without a field is still being put together, whatever the page says of itself.
            drawn = seen["fields"] or (seen["loaded"] and self._purpose != "sign_in")
            there = bool(drawn and seen["host"] and seen["host"].endswith(self._expected))
            state = "running" if self._state == "running" or there or time.monotonic() > ready_by else "starting"
            if (seen, state) != (self._seen, self._state) and not self._closed.is_set():
                self._seen, self._state = seen, state
                self._announce(state)

    def _serve_input(self) -> None:
        while not self._closed.is_set():
            events, done = self._viewer.take_input(0.5)
            if done:
                self.given_up = True
                return
            try:
                self._play(events)
            except DriverError:
                continue  # the page changed under the finger

    def _play(self, events: list[dict[str, Any]]) -> None:
        if not events:
            return
        tab = self.front()
        for event, following in zip(events, [*events[1:], None], strict=True):
            kind = event["t"]
            if kind == "key":
                self._key(tab, event["key"], event["down"])
            elif kind == "text":
                self._driver.insert_text(tab, event["text"])
            elif kind != "move" or following is None or following["t"] != "move":
                # Of a run of moves only the last matters.
                self._point(tab, kind, event)

    def _point(self, tab: str, kind: str, event: dict[str, Any]) -> None:
        x = event["x"] * self.shape.width - self._seen["left"]
        y = event["y"] * self.shape.height - self._seen["top"]
        if kind == "move":
            self._driver.move(tab, [(x, y)], self._closed.is_set)
        elif kind == "wheel":
            step = 1 if event.get("px") else NOTCH
            self._driver.wheel(tab, x, y, event["dx"] * step, event["dy"] * step)
        else:
            button = {1: "left", 2: "middle", 3: "right"}[event["button"]]
            self._driver.button(tab, x, y, kind == "down", button, self._clicks(x, y, kind == "down"))

    def _clicks(self, x: float, y: float, pressed: bool) -> int:
        """Which click of a double one this is."""
        at, last_x, last_y, count = self._clicked
        if not pressed:
            return count
        now = time.monotonic()
        near = now - at < DOUBLE_CLICK_SECONDS and abs(x - last_x) < NEAR and abs(y - last_y) < NEAR
        count = count % 3 + 1 if near else 1
        self._clicked = (now, x, y, count)
        return count

    def _key(self, tab: str, key: str, down: bool) -> None:
        if key in _MODIFIERS:
            (self._held.add if down else self._held.discard)(key)
            return
        if not down:
            return
        chords = [_MODIFIERS[held] for held in ("Control", "Alt", "Meta") if held in self._held]
        if len(key) == 1 and not chords:
            self._driver.type_text(tab, key, [0.0])
            return
        shift = ["Shift"] if "Shift" in self._held else []
        try:
            chord = parse_chord("+".join([*chords, *shift, key]))
        except ValueError:
            return  # a key that no page of a shop waits for
        self._driver.press(tab, chord)

    # --- starting --------------------------------------------------------

    def _start_display(self) -> str:
        program = host_program("Xvfb")
        if program is None:
            raise DriverError("the virtual screen (Xvfb) is not installed on this machine")
        shape = self.shape
        reading, writing = os.pipe()
        try:
            self._processes.append(subprocess.Popen(
                [program, "-displayfd", str(writing), "-screen", "0", f"{shape.width * shape.scale}x{shape.height * shape.scale}x24",
                 "-nolisten", "tcp", "-dpi", "96", "-nocursor", "-extension", "GLX", "-fbdir", str(self._folder)],
                env=host_environment(), pass_fds=(writing,), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL))
        finally:
            os.close(writing)
        # The server names the free display it took; an early end closes the pipe.
        with os.fdopen(reading, "rb") as answer:
            number = answer.readline().decode("ascii", "replace").strip()
        if not number.isdigit() or not (self._folder / FRAME_FILE).exists():
            raise DriverError("the virtual screen did not start")
        return f":{number}"

    def _start_browser(self, profile: Path, display: str) -> CdpDriver:
        program = next((found for name in _CHROMIUM if (found := host_program(name))), None)
        if program is None:
            raise DriverError("Chromium is not installed on this machine")
        port_file = profile / "DevToolsActivePort"
        # The lock of this module says that no browser uses the profile, whatever a killed one left there.
        for name in ("DevToolsActivePort", "SingletonLock", "SingletonCookie", "SingletonSocket"):
            (profile / name).unlink(missing_ok=True)
        preferences = profile / "Default" / "Preferences"
        if not preferences.exists():
            preferences.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            private_json(preferences, _PREFERENCES)
        shape = self.shape
        language = "ru" if self._language == "ru" else "en"
        arguments = [program, f"--user-data-dir={profile}", "--remote-debugging-port=0", "--no-first-run",
                     "--no-default-browser-check", "--ozone-platform=x11", "--password-store=basic", "--disable-gpu",
                     "--disable-features=Translate,MediaRouter", "--deny-permission-prompts", f"--lang={language}",
                     f"--force-device-scale-factor={shape.scale}", "--window-position=0,0",
                     # One more than the display: a window of its very size leaves a black line at the edge.
                     f"--window-size={shape.width + 1},{shape.height + 1}"]
        if shape.phone_site:
            arguments += ["--hide-scrollbars", f"--user-agent={_phone_agent(program)}"]
        environment = {**host_environment(), "DISPLAY": display, "LANGUAGE": language}
        environment.pop("WAYLAND_DISPLAY", None)
        # An app window: the page alone, without tabs and an address line. Whose page it is stands above the picture.
        self._processes.append(subprocess.Popen([*arguments, f"--app={_FIRST_PAGE}"], env=environment, stdin=subprocess.DEVNULL,
                                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        deadline = time.monotonic() + START_SECONDS
        while time.monotonic() < deadline:
            candidate = read_port_file(port_file)
            if candidate is not None and _listening(candidate):
                try:
                    driver = CdpDriver(f"ws://{candidate.host}:{candidate.port}{candidate.ws_path}")
                except WebSocketError as error:
                    raise DriverError(f"the window's browser did not answer: {error}") from None
                self._wait_for_page(driver, deadline)
                return driver
            if self._processes[-1].poll() is not None:
                raise DriverError(f"the window's browser closed at once with code {self._processes[-1].returncode}")
            time.sleep(0.05)
        raise DriverError(f"the window's browser did not start in {START_SECONDS:.0f} s")

    def _wait_for_page(self, driver: CdpDriver, deadline: float) -> None:
        while time.monotonic() < deadline:
            if driver.tabs():
                return
            time.sleep(0.05)
        driver.close()
        raise DriverError("the window's browser opened without a page")


def _phone_agent(program: str) -> str:
    """The browser's own name with the word that asks a site for its phone layout."""
    said = subprocess.run([program, "--version"], capture_output=True, text=True, timeout=10, check=False).stdout
    major = next((word.split(".")[0] for word in said.split() if word[:1].isdigit()), "150")
    return (f"Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Mobile Safari/537.36")


def _own(profile: Path) -> Any:
    """The profile belongs to one window at a time, also between two tasks of the person."""
    lock = open(profile / "kvist.lock", "w", encoding="utf-8")  # noqa: SIM115 - held as long as the window
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        raise DriverError("another task of the person has this window open now; it is free again when that task ends") from None
    return lock


def _end(process: subprocess.Popen) -> None:
    process.terminate()
    try:
        process.wait(CLOSE_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def food_window(shape: Shape, ui: Any, language: str) -> CloudWindow:
    return CloudWindow("eda", make_private_data_dir("food", "window"), shape, ui, language)


def shop_window(code: str, shape: Shape, ui: Any, language: str) -> CloudWindow:
    return CloudWindow(code, make_private_data_dir("marketplace", code), shape, ui, language)

