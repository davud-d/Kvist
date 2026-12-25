# -*- coding: utf-8 -*-
"""Find browsers exposed through the Kvist bridge, CDP or WebDriver BiDi.

Chromium family browsers write ``DevToolsActivePort`` into their profile folder
while remote debugging is on (``--remote-debugging-port``, or the switch on
chrome://inspect/#remote-debugging), so it is checked first: port 9222 is also
what Electron apps such as Spotify open, and those are not the person's browser.
"""
from __future__ import annotations

import json
import os
import socket
import sys
import urllib.error
import urllib.request
from configparser import ConfigParser, Error as ConfigError
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from kernel.browser_mcp.drivers import BidiDriver, BridgeDriver, CdpDriver, DriverError
from kernel.browser_mcp.relay import LineSocket, owned_socket, private_folder, socket_path
from kernel.browser_mcp.websocket import WebSocket, WebSocketError

DEFAULT_PORT = 9222
# Desktop apps built on Chromium open the same debugging port; their user agent names them.
_NOT_BROWSERS = ("Electron/", "Spotify/", "Discord/", "Slack/", "Code/", "Teams/")
_PROFILE_DIRS = {
    "linux": ("google-chrome", "google-chrome-beta", "google-chrome-unstable", "chromium",
              "BraveSoftware/Brave-Browser", "microsoft-edge", "vivaldi", "yandex-browser"),
    "darwin": ("Google/Chrome", "Google/Chrome Beta", "Chromium", "BraveSoftware/Brave-Browser",
               "Microsoft Edge", "Vivaldi", "Yandex/YandexBrowser"),
    "win32": ("Google/Chrome/User Data", "Chromium/User Data", "BraveSoftware/Brave-Browser/User Data",
              "Microsoft/Edge/User Data", "Vivaldi/User Data", "Yandex/YandexBrowser/User Data"),
}

HOW_TO_START = (
    "Kvist found no browser it can use. Ask the person to set one up and try again:\n"
    "  Firefox, Waterfox, LibreWolf: the Kvist browser bridge (kvist --browser-bridge install, then restart the "
    "browser); it keeps sites from seeing an automated browser;\n"
    "  Chrome/Chromium/Brave/Edge: open chrome://inspect/#remote-debugging and turn it on, or start the browser "
    "with --remote-debugging-port=9222 (Chrome 136+ honours the flag only with a non-default --user-data-dir).\n"
    "Then the server finds it by itself; another port goes in --browser-endpoint."
)


def bridge_sockets() -> list[Path]:
    """Where the bridge inside a Firefox-family browser listens (firefox/bridge.js picks the same).

    Both places belong to this user alone; there is no shared-folder fallback, where another user could
    create the socket first.
    """
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return [Path(runtime) / "kvist-browser-bridge.sock", bridge_folder() / "bridge.sock"]


class EndpointError(Exception):
    """No browser could be reached; the message says what to do."""


class NotABrowser(EndpointError):
    """A desktop app built on Chromium holds the port; it is skipped, not reported as a failed browser."""


BRIDGE_NOT_LOADED = (
    "The Kvist browser bridge is installed, but no running browser has loaded it. Almost always the browser "
    "was not restarted after the bridge was installed: ask the person to close it fully (every window) and "
    "open it again; `kvist --browser-bridge status` shows anything still missing. Do not look for the "
    "browser on debugging ports: with the bridge, Firefox-family browsers do not open one."
)


def bridge_folder() -> Path:
    return private_folder()


@dataclass(frozen=True, slots=True)
class Candidate:
    host: str
    port: int
    ws_path: str  # known browser WebSocket path, or "" to discover it


@dataclass(frozen=True, slots=True)
class Browser:
    id: str
    name: str
    candidate: Candidate | None  # None for the local bridge


def _config_root() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def port_files() -> list[Path]:
    root = _config_root()
    names = _PROFILE_DIRS.get(sys.platform, _PROFILE_DIRS["linux"])
    found = [root / name / "DevToolsActivePort" for name in names]
    existing = [path for path in found if path.is_file()]
    return sorted(existing, key=lambda path: path.stat().st_mtime, reverse=True)


def read_port_file(path: Path) -> Candidate | None:
    try:
        lines = path.read_text(encoding="utf-8").split()
    except OSError:
        return None
    if len(lines) < 2 or not lines[0].isascii() or not lines[0].isdigit() or len(lines[0]) > 5:
        return None
    port = int(lines[0])
    if 0 < port <= 65535 and lines[1].startswith("/devtools/"):
        return Candidate("127.0.0.1", port, lines[1])
    return None


def _gecko_profiles() -> list[tuple[str, Path]]:
    home = Path.home()
    if sys.platform == "darwin":
        root = _config_root()
        locations = [(name, root / name) for name in ("Firefox", "Waterfox", "LibreWolf", "Zen")]
    elif sys.platform == "win32":
        root = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
        locations = [(name, root / directory) for name, directory in (
            ("Firefox", "Mozilla/Firefox"), ("Waterfox", "Waterfox"), ("LibreWolf", "LibreWolf"), ("Zen", "zen"))]
    else:
        locations = [("Firefox", home / ".mozilla/firefox"), ("Waterfox", home / ".waterfox"),
                     ("LibreWolf", home / ".librewolf"), ("Zen", _config_root() / "zen"), ("Zen", home / ".zen")]
    profiles = []
    for name, directory in locations:
        config = ConfigParser(interpolation=None)
        try:
            config.read(directory / "profiles.ini", encoding="utf-8")
        except (ConfigError, OSError, UnicodeError):
            continue  # one damaged profile registry must not hide the other browsers
        for section in config.sections():
            path = config.get(section, "Path", fallback="")
            if section.startswith("Profile") and path:
                profiles.append((name, directory / path))
    return profiles


def _bidi_candidate(profile: Path) -> Candidate | None:
    try:
        data = json.loads((profile / "WebDriverBiDiServer.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("ws_host") not in ("localhost", "127.0.0.1"):
        return None
    port = data.get("ws_port")
    if type(port) is int and 0 < port <= 65535:
        return Candidate("127.0.0.1", port, "/session")
    return None


def parse_spec(spec: str) -> Candidate:
    """``9222``, ``host:9222``, ``http://host:9222`` or a full ``ws://`` address."""
    spec = spec.strip()
    if spec.isdigit():
        return Candidate("127.0.0.1", int(spec), "")
    if "://" not in spec:
        spec = "http://" + spec
    parts = urlsplit(spec)
    if not parts.hostname or not parts.port:
        raise EndpointError(f"cannot read a host and port from {spec!r}")
    path = parts.path if parts.scheme == "ws" and parts.path not in ("", "/") else ""
    return Candidate(parts.hostname, parts.port, path)


def _listening(candidate: Candidate) -> bool:
    try:
        with socket.create_connection((candidate.host, candidate.port), timeout=0.5):
            return True
    except OSError:
        return False


def _bidi_listening(candidate: Candidate) -> bool:
    # Verify the endpoint without starting the browser's single BiDi session.
    if not _listening(candidate):
        return False
    if owned_socket(socket_path(candidate.port)):
        try:
            relay = LineSocket(socket_path(candidate.port))
        except WebSocketError:
            pass
        else:
            relay.close()
            return True
    try:
        ws = WebSocket(f"ws://{candidate.host}:{candidate.port}/session", timeout=1.0)
    except WebSocketError:
        return False
    ws.close()
    return True


def _cdp_version(candidate: Candidate) -> dict | None:
    url = f"http://{candidate.host}:{candidate.port}/json/version"
    try:
        with urllib.request.urlopen(url, timeout=2.0) as response:  # noqa: S310 - local debugging port
            value = json.loads(response.read(65536))
    except (urllib.error.URLError, OSError, ValueError):
        return None
    if isinstance(value, dict) and isinstance(value.get("webSocketDebuggerUrl"), str):
        return value if value["webSocketDebuggerUrl"] else None
    return None


def _desktop_app(version: dict) -> str:
    agent = str(version.get("User-Agent", ""))
    return next((name.rstrip("/") for name in _NOT_BROWSERS if name in agent), "")


def _cdp_browser(candidate: Candidate, profile: Path) -> Browser | None:
    if not _listening(candidate):
        return None
    version = _cdp_version(candidate)
    if version is not None and (
        _desktop_app(version)
        or not version["webSocketDebuggerUrl"].endswith(candidate.ws_path)
    ):
        return None
    folder = profile.parent
    name = folder.parent.name if folder.name == "User Data" else folder.name
    return Browser(f"cdp:{candidate.port}", name, candidate)


def _debug_browsers() -> list[Browser]:
    browsers: dict[int, Browser] = {}
    for path in port_files():
        candidate = read_port_file(path)
        if candidate is not None and candidate.port not in browsers:
            browser = _cdp_browser(candidate, path)
            if browser is not None:
                browsers[candidate.port] = browser
    for name, profile in _gecko_profiles():
        candidate = _bidi_candidate(profile)
        if candidate is not None and candidate.port not in browsers and _bidi_listening(candidate):
            browsers[candidate.port] = Browser(f"bidi:{candidate.port}", name, candidate)
    if DEFAULT_PORT not in browsers:
        candidate = Candidate("127.0.0.1", DEFAULT_PORT, "")
        version = _cdp_version(candidate) if _listening(candidate) else None
        if version is not None:
            if not _desktop_app(version):
                name = str(version.get("Browser") or "Chromium")
                browsers[DEFAULT_PORT] = Browser(f"cdp:{DEFAULT_PORT}", name, candidate)
        elif _bidi_listening(candidate):
            bidi = Candidate(candidate.host, candidate.port, "/session")
            browsers[DEFAULT_PORT] = Browser(f"bidi:{DEFAULT_PORT}", "Firefox-family browser", bidi)
    return list(browsers.values())


def _bidi(candidate: Candidate) -> BidiDriver:
    relay = socket_path(candidate.port)
    if candidate.host in ("127.0.0.1", "localhost") and owned_socket(relay):
        return BidiDriver(LineSocket(relay))
    try:
        return BidiDriver(WebSocket(f"ws://{candidate.host}:{candidate.port}/session"))
    except DriverError as error:
        if "Maximum number of active sessions" not in str(error):
            raise
        raise EndpointError(
            f"{error}. Firefox-family browsers keep one automation session and cannot always end it; "
            f"start the session relay once beside the browser (kvist --browser-relay --browser-endpoint "
            f"{candidate.port}) and restart the browser") from None


def connect_candidate(candidate: Candidate) -> CdpDriver | BidiDriver:
    base = f"ws://{candidate.host}:{candidate.port}"
    if candidate.ws_path.startswith("/devtools/"):
        return CdpDriver(base + candidate.ws_path)
    if candidate.ws_path == "/session":
        return _bidi(candidate)
    version = _cdp_version(candidate)
    if version is not None:
        app = _desktop_app(version)
        if app:
            raise NotABrowser(f"port {candidate.port} belongs to {app}, an app, not a browser")
        return CdpDriver(version["webSocketDebuggerUrl"], product=str(version.get("Browser", "")))
    return _bidi(candidate)


def _bridge(errors: list[str]) -> BridgeDriver | None:
    for path in bridge_sockets():
        if not path.exists():
            continue
        if not owned_socket(path):
            errors.append(f"bridge {path}: not a socket of yours, skipped / сокет не твой, пропущен")
            continue
        try:
            return BridgeDriver(LineSocket(path))
        except (DriverError, WebSocketError) as error:
            errors.append(f"bridge {path}: {error}")
    return None


def open_bridge() -> BridgeDriver | None:
    """The person's own browser through its bridge, or None when no running browser has it."""
    return _bridge([]) if sys.platform != "win32" else None


def connect(spec: str = "", *, browser: str = "") -> CdpDriver | BidiDriver | BridgeDriver:
    errors: list[str] = []
    if spec and browser:
        raise EndpointError("This MCP server already has a fixed --browser-endpoint. / У сервера задан фиксированный адрес браузера.")
    if spec and spec != "bridge":
        candidate = parse_spec(spec)
        try:
            if _listening(candidate):
                return connect_candidate(candidate)
        except (DriverError, WebSocketError, EndpointError) as error:
            errors.append(f"{candidate.host}:{candidate.port}: {error}")
    else:
        bridge = _bridge(errors)
        if spec == "bridge" and bridge is not None:
            return bridge
        options = [] if spec else _debug_browsers()
        if bridge is not None:
            options.insert(0, Browser(f"bridge:{bridge.product}", bridge.product, None))
        chosen = next((option for option in options if option.id == browser), None) if browser else None
        if not browser and len(options) == 1:
            chosen = options[0]
        if chosen is not None and chosen.candidate is None and bridge is not None:
            return bridge
        if bridge is not None:
            bridge.close()
        if chosen is not None and chosen.candidate is not None:
            try:
                return connect_candidate(chosen.candidate)
            except (DriverError, WebSocketError, EndpointError) as error:
                raise EndpointError(f"{chosen.name}: {error}") from None
        if options or browser:
            listed = "\n".join(f"- {option.name} (browser: {json.dumps(option.id, ensure_ascii=False)})"
                               for option in options) or "No browsers available / Нет доступных браузеров"
            reason = ("That browser is no longer available. / Выбранный браузер больше недоступен." if browser else
                      "Several browsers are available. / Доступно несколько браузеров.")
            raise EndpointError(f"{reason}\n{listed}\n"
                                "Ask the user which browser to use. After they answer, retry with its exact browser ID.\n"
                                "Спроси пользователя, какой браузер использовать. После ответа повтори вызов с его ID в поле browser.")
    if errors:
        raise EndpointError("A browser is listening, but Kvist could not use it:\n" + "\n".join(errors))
    if (bridge_folder() / "bridge.js").is_file():
        raise EndpointError(BRIDGE_NOT_LOADED)
    raise EndpointError(HOW_TO_START)
