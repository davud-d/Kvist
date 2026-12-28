# -*- coding: utf-8 -*-
"""Update of an installed ``kvist-core`` from the rolling ``main`` release.

A background check installs a new build by itself and then says so ("type /restart"): the
running Kvist is untouched, since it keeps reading the build it started from
(``kernel/own_archive.py``), and becomes the new version when the person restarts it
(``kernel/restart.py``). ``/update`` (``run_update``) does the same check at once. A Kvist that another one updated meanwhile notices
its file changed and says the same.

The release ``latest-plugin-build`` is rebuilt only from ``main``, so following it *is*
following ``main``. Only a binary placed by the release installer (frozen, named
``kvist-core``) updates itself. A source checkout, whatever branch it sits on, a
PyInstaller build in ``dist/`` and a copy under another name are never touched: they have
no business being replaced by a build of a different branch.

A new version is recognised by the SHA-256 GitHub publishes for each release asset, so a
platform whose binary was not rebuilt (the macOS ones lag) is not "updated" to itself.
The replacement is downloaded beside the installed file, verified against that digest and
run once with ``--help`` before it is moved into place; nothing changes until all of that
passed, and only then the person is told to restart. The one file carries the terminal
interfaces too, so they change with it.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from kernel.lazy import lazy_import

httpx = lazy_import("httpx")

from kernel import restart
from kernel.config.user_config import get_user_config_path, load_user_config
from kernel.launcher import is_unpacked_build

RELEASE_REPO = "davud-d/Kvist"
RELEASE_TAG = "latest-plugin-build"
RELEASE_API = f"https://api.github.com/repos/{RELEASE_REPO}/releases/tags/{RELEASE_TAG}"
DOWNLOAD_BASE = f"https://github.com/{RELEASE_REPO}/releases/download/{RELEASE_TAG}"

DISABLE_ENV = "KVIST_AUTO_UPDATE"
CONFIG_KEY = "auto_update"
CHECK_INTERVAL_SECONDS = 6 * 3600
# Several cores can start at once (an IDE and a terminal); one check per hour is plenty.
MIN_GAP_SECONDS = 3600
# How often a running core looks at its own file for an update another Kvist installed.
LOCAL_CHECK_SECONDS = 60
STATE_FILENAME = "update.json"
_CORE_NAMES = ("kvist-core", "kvist-core.exe")

_ASSETS = {
    ("linux", "x86_64"): "kvist-linux-x64",
    ("linux", "aarch64"): "kvist-linux-arm64",
    ("linux", "arm64"): "kvist-linux-arm64",
    ("darwin", "arm64"): "kvist-macos-arm64",
    ("darwin", "x86_64"): "kvist-macos-x64",
    ("win32", "amd64"): "kvist-windows-x64.exe",
    ("win32", "x86_64"): "kvist-windows-x64.exe",
}

# One checker per process; a rebuilt agent (new provider) only repoints where the news goes.
_started = False
_listeners: tuple[Callable[[str], None], Callable[[str], None]] | None = None


class UpdateError(RuntimeError):
    """A check or download failed; the installed binary is unchanged."""


def auto_update_enabled() -> bool:
    """Whether the background update runs; on by default. ``auto_update: false`` in config.json or
    ``KVIST_AUTO_UPDATE=0`` turns it off (``/update`` keeps working)."""
    if os.environ.get(DISABLE_ENV, "").strip().lower() in {"0", "false", "no", "off"}:
        return False
    return load_user_config().get(CONFIG_KEY) is not False


def release_asset_name() -> str | None:
    return _ASSETS.get((sys.platform, platform.machine().lower()))


def installed_core() -> Path | None:
    """The running binary when it is the installer's ``kvist-core`` in a writable folder, else None."""
    if not getattr(sys, "frozen", False):
        return None
    path = Path(sys.executable).resolve()
    # The unpacked build the installer from source puts beside it is a source build, not a release to follow.
    if path.name not in _CORE_NAMES or not os.access(path.parent, os.W_OK) or is_unpacked_build(path):
        return None
    return path


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fetch_release_digests() -> dict[str, str]:
    """Asset name -> SHA-256 of the rolling release, as GitHub reports them."""
    try:
        response = httpx.get(RELEASE_API, timeout=20, headers={"Accept": "application/vnd.github+json"})
        response.raise_for_status()
        assets = response.json().get("assets", [])
    except (httpx.HTTPError, ValueError) as error:
        raise UpdateError(f"release lookup failed: {error}") from error
    digests: dict[str, str] = {}
    for asset in assets:
        digest = str(asset.get("digest") or "")
        if digest.startswith("sha256:"):
            digests[str(asset.get("name"))] = digest.removeprefix("sha256:")
    return digests


def _download(asset: str, target: Path) -> None:
    try:
        with httpx.stream("GET", f"{DOWNLOAD_BASE}/{asset}", timeout=60, follow_redirects=True) as response:
            response.raise_for_status()
            with target.open("wb") as handle:
                for chunk in response.iter_bytes(1 << 20):
                    handle.write(chunk)
    except (httpx.HTTPError, OSError) as error:
        raise UpdateError(f"download failed: {error}") from error


def _runs(binary: Path) -> bool:
    # The installer does the same check: a binary built against a newer C library than this
    # system has must not replace one that works.
    try:
        done = subprocess.run([str(binary), "--help"], capture_output=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0


def _put_in_place(new: Path, core: Path) -> None:
    try:
        os.replace(new, core)
        return
    except PermissionError:
        if sys.platform != "win32":
            raise
    # Windows cannot overwrite a running exe but can rename it away.
    old = core.with_name(core.name + ".old")
    old.unlink(missing_ok=True)
    os.replace(core, old)
    os.replace(new, core)


def update_available(core: Path, asset: str, digests: dict[str, str]) -> bool:
    """True when the release carries a build of ``asset`` that differs from the installed ``core``."""
    wanted = digests.get(asset)
    return wanted is not None and sha256_file(core) != wanted


def update_core(core: Path, asset: str, digests: dict[str, str]) -> bool:
    """Replace ``core`` with the release build when it differs. True when it was replaced."""
    if not update_available(core, asset, digests):
        return False
    wanted = digests[asset]
    # Named after this process: two cores updating at once must not write over each other's download.
    staging = core.with_name(f".{core.stem}.{os.getpid()}.update")
    try:
        _download(asset, staging)
        if sha256_file(staging) != wanted:
            raise UpdateError("the downloaded file does not match the published SHA-256")
        staging.chmod(0o755)
        if not _runs(staging):
            raise UpdateError("the downloaded build does not start on this system")
        _put_in_place(staging, core)
    except OSError as error:
        raise UpdateError(f"could not install the update: {error}") from error
    finally:
        staging.unlink(missing_ok=True)
    return True


def _state_path() -> Path:
    return get_user_config_path().parent / STATE_FILENAME


def _last_check() -> float:
    try:
        return float(json.loads(_state_path().read_text(encoding="utf-8")).get("last_check", 0))
    except (OSError, ValueError, AttributeError):
        return 0.0


def _remember_check() -> None:
    path = _state_path()
    temporary = path.with_name(path.name + ".tmp")
    try:
        temporary.write_text(json.dumps({"last_check": time.time()}), encoding="utf-8")
        os.replace(temporary, path)
    except OSError:
        pass  # only costs one extra check at the next start


def _russian() -> bool:
    locale = (os.environ.get("LC_ALL") or os.environ.get("LANG") or "").lower()
    return locale.startswith("ru")


def installed_notice(russian: bool) -> str:
    """What is said once a new build is in place, by the background update and by ``/update``."""
    done = "Установлена новая версия Kvist." if russian else "A new version of Kvist has been installed."
    return f"{done} {restart.restart_hint(russian)}"


def run_update(russian: bool) -> tuple[bool, str]:
    """The ``/update`` command: install the newest build now. Returns ``(ok, message)``."""
    core = installed_core()
    asset = release_asset_name()
    if core is None or asset is None:
        return False, (
            "Это не установленная сборка kvist-core (или папка недоступна для записи): обновляй исходники через git."
            if russian
            else "This is not an installed kvist-core build (or its folder is not writable): update a source checkout with git."
        )
    try:
        replaced = update_core(core, asset, fetch_release_digests())
    except UpdateError as error:
        return False, f"[update] {error}"
    if replaced:
        return True, installed_notice(russian)
    return True, "Уже последняя версия." if russian else "Already up to date."


def _file_mark(core: Path) -> tuple[int, int] | None:
    """What changes when the file at ``core`` is replaced; None while it is briefly absent (Windows renames it away)."""
    try:
        status = core.stat()
    except OSError:
        return None
    return status.st_ino, status.st_mtime_ns


def _install_if_newer(core: Path, asset: str) -> None:
    try:
        update_core(core, asset, fetch_release_digests())
    except (UpdateError, OSError) as error:
        _listeners[1](f"[update] {error}")
    finally:
        _remember_check()


def _loop(core: Path, asset: str) -> None:
    """Install a newer build when the release has one, and say so once the file of this program is another one.

    The file is watched rather than the result of this process's own install, so a Kvist that a second
    one updated says it too.
    """
    started_as = _file_mark(core)
    next_check = max(time.time(), _last_check() + MIN_GAP_SECONDS)
    while True:
        time.sleep(LOCAL_CHECK_SECONDS)
        if time.time() >= next_check:
            next_check = time.time() + CHECK_INTERVAL_SECONDS
            _install_if_newer(core, asset)
        mark = _file_mark(core)
        if mark is not None and mark != started_as:
            _listeners[0](installed_notice(_russian()))
            return


def start(notify: Callable[[str], None], debug: Callable[[str], None]) -> None:
    """Begin checking in a daemon thread unless this process is not an updatable install."""
    global _started, _listeners
    _listeners = (notify, debug)
    core = installed_core()
    asset = release_asset_name()
    if _started or core is None or asset is None or not auto_update_enabled():
        return
    _started = True
    threading.Thread(target=_loop, args=(core, asset), name="kvist-update", daemon=True).start()
