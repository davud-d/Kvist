# -*- coding: utf-8 -*-
"""Who made a workspace's ``.kvist`` folder: this computer's Kvist, or whoever sent the project.

``<workspace>/.kvist/`` holds sessions, memory and the undo journal. It travels with a cloned or unzipped project,
so a folder Kvist did not make here is somebody else's input: its memory would be trusted, its sessions offered
on /resume, and /undo would write chosen content on the host. Kvist marks its own folder with ``owner``: a line
``kvist-owner-v1 <nonce> <mac>`` whose mac is an HMAC of the nonce under a key that never leaves the config folder
(``<config dir>/state_key``). A folder without a valid mark is FOREIGN until the person decides (``resolve``).

Stdlib only at import: the ``--session-op`` path imports this and must stay light. The Rust crate ``kvist-session`` writes
and checks the same bytes, so the formats below are a contract with it.
"""
from __future__ import annotations

import errno
import hmac
import os
import re
import secrets
import shutil
import stat
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

OWNED = "owned"
ABSENT = "absent"
FOREIGN = "foreign"

STATE_DIRNAME = ".kvist"
OWNER_FILENAME = "owner"
KEY_FILENAME = "state_key"
OWNER_TAG = "kvist-owner-v1"
MAX_OWNER_BYTES = 1024
# Headless entry points (a cloud task, a benchmark container) cannot ask: this value sets the folder aside instead.
FOREIGN_STATE_ENV = "KVIST_FOREIGN_STATE"

_HEX64 = re.compile(r"[0-9a-f]{64}")
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)

QUESTION_TITLE = (
    "Trust the Kvist history that came with this folder? / "
    "Доверять истории Kvist, которая пришла вместе с этой папкой?"
)
QUESTION_BODY = (
    "This folder's Kvist history (sessions, memory, undo journal) was not created by Kvist on this computer: "
    "it came with the project from elsewhere, or it is from before this one-time check. "
    "YES keeps it and trusts it. NO sets it aside inside .kvist/foreign-... (nothing is deleted) and starts clean.\n\n"
    "История Kvist в этой папке (сессии, память, журнал отката) создана не Kvist на этом компьютере: "
    "она пришла с проектом откуда-то ещё или осталась от времён до этой разовой проверки. "
    "ДА оставляет её и доверяет ей. НЕТ откладывает её в .kvist/foreign-... (ничего не удаляется) "
    "и начинает с чистого листа."
)


class ForeignStateError(RuntimeError):
    """The workspace's ``.kvist`` is not Kvist's own and nobody has decided what to do with it."""


class StateKeyError(RuntimeError):
    """``state_key`` exists but is not 64 hex characters; it is never silently replaced (every owner mark would die)."""


def refusal_message(workspace: str | Path) -> str:
    return (
        f"The Kvist folder {Path(workspace) / STATE_DIRNAME} was not created by Kvist on this computer "
        "(it came with the project, or predates this check), so nothing was read or changed. Open this folder once "
        "in Kvist and answer its question, or move .kvist aside (for example: mv .kvist .kvist.old). "
        f"A headless run can set {FOREIGN_STATE_ENV}=quarantine to set it aside automatically.\n"
        f"Папку {Path(workspace) / STATE_DIRNAME} создала не Kvist на этом компьютере "
        "(она пришла с проектом или старше этой проверки), поэтому ничего не прочитано и не изменено. Откройте эту "
        "папку один раз в Kvist и ответьте на вопрос или переместите .kvist в сторону (например: mv .kvist .kvist.old). "
        f"Запуск без человека может задать {FOREIGN_STATE_ENV}=quarantine, чтобы убрать её в сторону автоматически."
    )


def _rename_failed_message(source: Path, error: OSError) -> str:
    return (
        f"Could not set {source} aside ({error.strerror or type(error).__name__}); nothing was changed and Kvist did "
        "not start. Make the folder writable or move .kvist aside by hand.\n"
        f"Не удалось убрать {source} в сторону ({error.strerror or type(error).__name__}); ничего не изменено, "
        "Kvist не запустилась. Дайте права на запись в папку или переместите .kvist вручную."
    )


# --- decided workspaces (this process only) ------------------------------------------------------------

_decided: set[str] = set()
_decided_lock = threading.Lock()


def _identity(workspace: str | Path) -> str:
    return os.path.realpath(os.fspath(workspace))


def mark_decided(workspace: str | Path) -> None:
    with _decided_lock:
        _decided.add(_identity(workspace))


def is_decided(workspace: str | Path) -> bool:
    with _decided_lock:
        return _identity(workspace) in _decided


# --- the key --------------------------------------------------------------------------------------------


def config_dir() -> Path:
    from kernel.config.user_config import get_user_config_path

    return get_user_config_path().parent


def _key_path() -> Path:
    return config_dir() / KEY_FILENAME


def _parse_key(raw: bytes, path: Path) -> bytes:
    text = raw.decode("ascii", errors="replace").rstrip("\n")
    if not _HEX64.fullmatch(text):
        raise StateKeyError(
            f"{path} is not a valid Kvist state key (64 hex characters expected); it was left as it is. "
            f"Move it aside only if you accept that every folder's owner mark becomes foreign.\n"
            f"{path} не похож на ключ состояния Kvist (ждали 64 hex-символа); файл не тронут. Уберите его, только "
            "если согласны, что метки владельца во всех папках станут чужими."
        )
    return bytes.fromhex(text)


def _read_key(path: Path) -> bytes | None:
    for _ in range(50):
        try:
            descriptor = os.open(path, os.O_RDONLY | _NOFOLLOW | _CLOEXEC)
        except FileNotFoundError:
            return None
        with os.fdopen(descriptor, "rb") as handle:
            raw = handle.read(MAX_OWNER_BYTES)
        if raw:
            return _parse_key(raw, path)
        # Another process has created the file (O_EXCL) and not written it yet: empty means "not yet", not "malformed".
        time.sleep(0.02)
    return _parse_key(b"", path)


def _read_or_create_key() -> bytes:
    path = _key_path()
    key = _read_key(path)
    if key is not None:
        return key
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW | _CLOEXEC, 0o600)
    except FileExistsError:
        key = _read_key(path)
        if key is None:
            raise
        return key
    key_hex = secrets.token_hex(32)
    with os.fdopen(descriptor, "w", encoding="ascii", newline="\n") as handle:
        handle.write(key_hex + "\n")
    return bytes.fromhex(key_hex)


def _mac(key: bytes, nonce_hex: str) -> str:
    return hmac.new(key, f"{OWNER_TAG}:{nonce_hex}".encode("ascii"), sha256).hexdigest()


def _new_nonce() -> str:
    return secrets.token_hex(32)


def _owner_line(key: bytes, nonce: str) -> str:
    return f"{OWNER_TAG} {nonce} {_mac(key, nonce)}\n"


# --- classify -------------------------------------------------------------------------------------------


def _state_path(workspace: str | Path) -> Path:
    return Path(workspace) / STATE_DIRNAME


def _is_config_dir(path: Path) -> bool:
    try:
        return os.path.samefile(path, config_dir())
    except OSError:
        return False


def _owner_nonce(state_dir: Path) -> str | None:
    """The nonce of the folder's owner mark, or None when this computer's Kvist did not make the mark."""
    try:
        key = _read_key(_key_path())
    except OSError:
        return None
    if key is None:
        return None
    owner = state_dir / OWNER_FILENAME
    try:
        info = os.lstat(owner)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_OWNER_BYTES:
            return None
        descriptor = os.open(owner, os.O_RDONLY | _NOFOLLOW | _CLOEXEC)
    except OSError:
        return None
    with os.fdopen(descriptor, "rb") as handle:
        raw = handle.read(MAX_OWNER_BYTES + 1)
    if len(raw) > MAX_OWNER_BYTES or not raw.endswith(b"\n"):
        return None
    parts = raw[:-1].decode("ascii", errors="replace").split(" ")
    if len(parts) != 3 or parts[0] != OWNER_TAG:
        return None
    _, nonce, claimed = parts
    if not _HEX64.fullmatch(nonce) or not _HEX64.fullmatch(claimed):
        return None
    return nonce if hmac.compare_digest(claimed, _mac(key, nonce)) else None


def folder_id(workspace: str | Path) -> str:
    """A name for the folder to keep things about it under in the config folder.

    The nonce of its owner mark, which goes along when the folder is renamed or moved, and into a copy of it, until
    ``mark_anew`` gives that one its own. The home folder has no mark (its ``.kvist`` is the config folder itself), so
    there the path stands for it.
    """
    return _folder_id_of(_owner_nonce(_state_path(workspace)) or sha256(os.fsencode(_identity(workspace))).hexdigest())


def _folder_id_of(nonce: str) -> str:
    return nonce[:32]


def mark_anew(workspace: str | Path, prepare: Callable[[str], None]) -> None:
    """Give a folder a mark that no copy of it carries. ``prepare`` gets its new ``folder_id`` while the old one stands.

    Nothing for a folder without a mark (the home folder): it is known by its path, which no copy has.
    """
    if _owner_nonce(_state_path(workspace)) is None:
        return
    nonce = _new_nonce()
    prepare(_folder_id_of(nonce))
    _write_owner_file(_state_path(workspace), _read_or_create_key(), nonce)


def classify(workspace: str | Path) -> str:
    """OWNED, ABSENT or FOREIGN. Reads only; never creates the key or the folder."""
    path = _state_path(workspace)
    try:
        info = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return ABSENT
    # The workspace is the home folder: ~/.kvist is Kvist's own config with the keys, owned by definition.
    if _is_config_dir(path):
        return OWNED
    if not stat.S_ISDIR(info.st_mode):
        return FOREIGN
    return OWNED if _owner_nonce(path) else FOREIGN


# --- ensure / adopt / quarantine -----------------------------------------------------------------------


def _write_owner_file(directory: Path, key: bytes, nonce: str) -> None:
    """Write ``owner`` into ``directory`` so that it replaces whatever stands there, without following it."""
    temporary = directory / f"{OWNER_FILENAME}.tmp-{secrets.token_hex(8)}"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW | _CLOEXEC, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="ascii", newline="\n") as handle:
            handle.write(_owner_line(key, nonce))
        os.replace(temporary, directory / OWNER_FILENAME)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def _create_owned(workspace: Path, key: bytes) -> bool:
    """Make ``.kvist`` with its owner mark in one rename; False when somebody else's ``.kvist`` appeared first."""
    target = workspace / STATE_DIRNAME
    staging = workspace / f"{STATE_DIRNAME}.tmp-{secrets.token_hex(8)}"
    os.mkdir(staging, 0o700)
    try:
        _write_owner_file(staging, key, _new_nonce())
        os.rename(staging, target)
    except OSError:
        shutil.rmtree(staging, ignore_errors=True)
        if os.path.lexists(target):
            return False
        raise
    return True


def ensure(workspace: str | Path) -> None:
    """Make sure an owned ``.kvist`` exists, creating it atomically when there is none.

    Quiet for OWNED. Raises ``ForeignStateError`` for FOREIGN: only ``resolve`` decides what happens to those.
    """
    root = Path(workspace)
    for _ in range(5):
        state = classify(root)
        if state == OWNED:
            return
        if state == FOREIGN:
            raise ForeignStateError(refusal_message(root))
        if not root.is_dir():
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), str(root))
        _create_owned(root, _read_or_create_key())
    raise ForeignStateError(refusal_message(root))


def adopt(workspace: str | Path) -> None:
    """YES: the person trusts the folder, so it gets this computer's owner mark.

    Only a real directory can be adopted; a symlink or a file named ``.kvist`` can only be set aside.
    """
    root = Path(workspace)
    path = root / STATE_DIRNAME
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        ensure(root)
        return
    if not stat.S_ISDIR(info.st_mode):
        raise ForeignStateError(
            f"{path} is a link or a file, not a folder, so it cannot be kept; answer NO to set it aside.\n"
            f"{path} - ссылка или файл, а не папка, поэтому оставить её нельзя; ответьте НЕТ, чтобы убрать её в сторону."
        )
    if not _is_config_dir(path):
        # Imported here: this module stays light for --session-op, and adoption is rare.
        from kernel.session.change_journal import forget_outside_entries
        from kernel.session.durable_json import JsonStorageError

        # Before the mark: a failure in between must leave the folder foreign.
        try:
            forget_outside_entries(root)
        except JsonStorageError as error:
            # A journal that cannot be rewritten may still be readable, with its paths outside the workspace.
            raise ForeignStateError(
                f"{path / 'change_journal.json'} cannot be checked and rewritten ({error}), so the folder is not "
                "kept; answer NO to set it aside.\n"
                f"Не удалось проверить и переписать {path / 'change_journal.json'}, поэтому папка не принята; "
                "ответьте НЕТ, чтобы убрать её в сторону."
            ) from error
        _write_owner_file(path, _read_or_create_key(), _new_nonce())
    mark_decided(root)


def _quarantine_name(parent: Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    candidate = parent / f"foreign-{stamp}"
    suffix = 2
    while os.path.lexists(candidate):
        candidate = parent / f"foreign-{stamp}-{suffix}"
        suffix += 1
    return candidate


def quarantine(workspace: str | Path) -> Path:
    """NO: set the foreign entry aside inside a fresh owned ``.kvist`` and return where it went.

    The entry itself is renamed (a symlink is never followed) and nothing is deleted. If the first rename fails
    everything stays as it was. If only the last move fails the entry stays beside the workspace as
    ``.kvist.quarantine-...``, which no Kvist reader looks at.
    """
    root = Path(workspace)
    path = root / STATE_DIRNAME
    if _is_config_dir(path):
        raise ForeignStateError(f"{path} is Kvist's own config folder and is never moved. / {path} - папка настроек Kvist, её не переносят.")
    aside = root / f"{STATE_DIRNAME}.quarantine-{secrets.token_hex(8)}"
    try:
        os.rename(path, aside)
    except OSError as error:
        raise ForeignStateError(_rename_failed_message(path, error)) from error
    try:
        ensure(root)
    except (OSError, ForeignStateError):
        _put_back(aside, path)
        raise
    mark_decided(root)
    target = _quarantine_name(path)
    try:
        os.rename(aside, target)
    except OSError:
        return aside
    return target


def _put_back(aside: Path, path: Path) -> None:
    if os.path.lexists(path):
        return
    try:
        os.rename(aside, path)
    except OSError:
        return


# --- the gate -------------------------------------------------------------------------------------------


def resolve(workspace: str | Path, asker: Callable[[Path], bool] | None) -> str:
    """The one gate before anything reads or writes ``.kvist``: returns what the folder was (OWNED, ABSENT, FOREIGN).

    ABSENT gets an owned folder. FOREIGN is set aside without asking when ``KVIST_FOREIGN_STATE=quarantine``;
    otherwise ``asker(workspace)`` answers True (keep and trust) or False (set aside), and with no asker
    (nobody to ask) the call refuses with ``ForeignStateError``. A refusal changes nothing.
    """
    root = Path(workspace)
    state = classify(root)
    if state == OWNED:
        return OWNED
    if state == ABSENT:
        ensure(root)
        return ABSENT
    if os.environ.get(FOREIGN_STATE_ENV, "").strip().casefold() == "quarantine":
        quarantine(root)
        return FOREIGN
    if asker is None:
        raise ForeignStateError(refusal_message(root))
    if asker(root):
        adopt(root)
    else:
        quarantine(root)
    return FOREIGN


def resolve_headless(workspace: str | Path, *, quarantine_allowed: bool = True) -> None:
    """``resolve`` for an entry point with nobody to ask: a refusal is printed and ends the process with exit 2.

    ``quarantine_allowed=False`` ignores ``KVIST_FOREIGN_STATE`` (an operation that must never act on a foreign folder).
    """
    try:
        if not quarantine_allowed and classify(workspace) == FOREIGN:
            raise ForeignStateError(refusal_message(workspace))
        resolve(workspace, None)
    except (ForeignStateError, StateKeyError) as error:
        print(error, file=sys.stderr)
        raise SystemExit(2) from error


def require_decided(workspace: str | Path) -> None:
    """The safety net in ``SafeExecutor`` and ``LocalAgent``: quiet for ABSENT and OWNED, fails for an undecided FOREIGN."""
    if classify(workspace) != FOREIGN or is_decided(workspace):
        return
    raise ForeignStateError(refusal_message(workspace))
