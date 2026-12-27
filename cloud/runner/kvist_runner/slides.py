# -*- coding: utf-8 -*-
"""Discover slide decks and render them inside the customer's VM."""
from __future__ import annotations

import logging
import os
import stat
import subprocess
import tempfile
from pathlib import Path
from typing import BinaryIO

log = logging.getLogger(__name__)
FORMATS = {
    ".pptx": (b"PK\x03\x04", "Impress MS PowerPoint 2007 XML"),
    ".odp": (b"PK\x03\x04", "impress8"),
    ".ppt": (bytes.fromhex("d0cf11e0a1b11ae1"), "MS PowerPoint 97"),
}


# What else a person asks for as a file. Scripts and data that only served the work are not here.
DOCUMENTS = (".xlsx", ".xls", ".ods", ".csv", ".docx", ".doc", ".odt", ".pdf")
SKIPPED_FOLDERS = frozenset({"node_modules", "target", "venv", "site-packages", "__pycache__"})
MAX_FOUND = 32


def recent_files(root: Path, since: int) -> tuple[list[str], list[str]]:
    """The decks and the other documents changed since: a script writes them past the core's own file tools."""
    decks: list[str] = []
    documents: list[str] = []
    if root.is_symlink():
        return decks, documents
    remaining = 20000
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in SKIPPED_FOLDERS]
        remaining -= len(names) + len(dirs)
        for name in names:
            suffix = os.path.splitext(name)[1].lower()
            if name.startswith((".", "~$")) or not (suffix in FORMATS or suffix in DOCUMENTS):
                continue
            path = Path(folder) / name
            relative = path.relative_to(root).as_posix()
            if len(relative) > 1024 or not relative.isprintable():
                continue
            try:
                info = path.lstat()
            except OSError as error:
                log.debug("File changed during scan: %s", error)
                continue
            if stat.S_ISREG(info.st_mode) and info.st_mtime_ns >= since:
                (decks if suffix in FORMATS else documents).append(relative)
            if len(decks) + len(documents) >= MAX_FOUND:
                return decks, documents
        if remaining <= 0:
            break
    return decks, documents


# Only the selected document enters the sandbox. The private profile and pages die with it.
_RENDER = """
set -eu
mkdir -p /tmp/profile/user
cat > /tmp/profile/user/registrymodifications.xcu <<'EOF'
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting">
<prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop>
<prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop>
</item>
</oor:items>
EOF
soffice -env:UserInstallation=file:///tmp/profile --headless --infilter="$2" --convert-to pdf --outdir /tmp "$1" >&2
pdftoppm -scale-to 1600 -jpeg -jpegopt quality=88 -l 101 /tmp/deck.pdf /tmp/page
set -- /tmp/page-*.jpg
test "$#" -le 100
for page do
    base64 -w0 "$page"
    echo
done
"""


MAX_INPUT = 100 * 1024**2


def _snapshot(root: Path, relative: Path, snapshot: BinaryIO) -> None:
    # Pin each directory. An agent may still be writing, or swapping a path for a symlink.
    if relative.is_absolute() or ".." in relative.parts or not relative.name:
        raise RuntimeError("Invalid path")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    parent = os.open(root, flags)
    try:
        for part in relative.parts[:-1]:
            child = os.open(part, flags, dir_fd=parent)
            os.close(parent)
            parent = child
        fd = os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    finally:
        os.close(parent)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= MAX_INPUT:
            raise RuntimeError("Unsupported file")
        while chunk := source.read(1024**2):
            if snapshot.tell() + len(chunk) > info.st_size:
                raise RuntimeError("Deck changed")
            snapshot.write(chunk)
    snapshot.seek(0)


def render_slides(root: Path, path: Path, target: Path) -> None:
    relative = path.relative_to(root) if path.is_relative_to(root) else path
    if "\0" in str(relative):
        raise RuntimeError("Invalid path")
    suffix = relative.suffix.lower()
    if suffix not in FORMATS:
        raise RuntimeError("Unsupported deck")
    target.parent.mkdir(parents=True, exist_ok=True)
    magic, import_filter = FORMATS[suffix]
    deck = "/deck" + suffix
    args = [
        "bwrap", "--unshare-all", "--unshare-user", "--disable-userns", "--die-with-parent", "--new-session",
        "--clearenv", "--setenv", "SAL_DISABLE_OPENCL", "1", "--setenv", "MAX_CONCURRENCY", "2",
        "--setenv", "PATH", "/usr/bin:/bin", "--setenv", "HOME", "/tmp", "--setenv", "LC_ALL", "C.UTF-8",
        "--ro-bind", "/usr", "/usr", "--ro-bind", "/etc/fonts", "/etc/fonts",
        "--ro-bind-try", "/etc/libreoffice", "/etc/libreoffice",
        "--ro-bind-try", "/var/lib/libreoffice", "/var/lib/libreoffice",
        "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
        "--dev", "/dev", "--proc", "/proc", "--size", str(384 * 1024**2), "--tmpfs", "/tmp",
        "--ro-bind-data", "0", deck, "--chdir", "/tmp",
        "prlimit", "--as=4294967296", "--cpu=60", "--fsize=67108864", "--nofile=512", "--nproc=256",
        "--", "sh", "-c", _RENDER, "slides", deck, import_filter,
    ]
    # The child reads the descriptor directly, so rewinding must also reset the OS file offset.
    with tempfile.TemporaryFile(buffering=0) as snapshot, target.open("xb") as output:
        _snapshot(root, relative, snapshot)
        if snapshot.read(len(magic)) != magic:
            raise RuntimeError("Wrong document signature")
        snapshot.seek(0)
        subprocess.run(args, stdin=snapshot, stdout=output, stderr=subprocess.DEVNULL, timeout=90, check=True)
