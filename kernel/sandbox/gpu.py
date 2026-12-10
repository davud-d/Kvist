# -*- coding: utf-8 -*-
"""The graphics card for a command run with ``gpu``: which device nodes to give it, and what to tell the model.

Only the Linux sandbox hides the card (Bubblewrap builds a fresh /dev); elsewhere commands reach it as any
program does. Render nodes and NVIDIA's compute nodes are given, never ``/dev/dri/card*``, which drive the
display. When there is nothing to give, the note says why in words the model can repeat to the person:
no card at all, a card whose driver is not loaded, or an NVIDIA driver missing the part CUDA needs.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

_DEV = Path("/dev")
_PCI = Path("/sys/bus/pci/devices")
_NVIDIA_VERSION = Path("/proc/driver/nvidia/version")
_VENDORS = {"0x10de": "NVIDIA", "0x1002": "AMD", "0x8086": "Intel"}
_NVIDIA_NODE = re.compile(r"nvidia(\d+|ctl|-uvm|-uvm-tools)$")


def gpu_devices(dev: Path = _DEV) -> tuple[str, ...]:
    """The device nodes a command needs to encode or compute on the card."""
    nodes = [path for path in dev.glob("nvidia*") if _NVIDIA_NODE.match(path.name)]
    nodes += list((dev / "dri").glob("renderD*"))
    return tuple(sorted(str(path) for path in nodes))


def gpu_mounts(devices: tuple[str, ...]) -> tuple[str, ...]:
    """Bubblewrap arguments that give the card: its nodes, and only the sysfs its user-space drivers read.

    CUDA (and so NVENC) refuses to start without /sys/module/nvidia and nvidia_uvm (measured: either one
    alone fails); libdrm, under VAAPI and QSV, finds a render node's card through /sys/dev/char. The rest
    of /sys, a map of the machine, stays out.
    """
    args: list[str] = []
    for node in devices:
        args += ["--dev-bind-try", node, node]
    if any(Path(node).name.startswith("nvidia") for node in devices):
        for module in ("nvidia", "nvidia_uvm"):
            path = Path("/sys/module") / module
            if path.is_dir():
                args += ["--ro-bind", str(path), str(path)]
    for node in devices:
        if not Path(node).name.startswith("renderD"):
            continue
        try:
            rdev = os.stat(node).st_rdev
        except OSError:
            continue
        link = Path(f"/sys/dev/char/{os.major(rdev)}:{os.minor(rdev)}")
        target = link.resolve()
        card = target.parent.parent
        if card.is_dir() and card != Path("/sys"):
            args += ["--ro-bind", str(card), str(card), "--symlink", str(target), str(link)]
    return tuple(args)


def display_cards(pci: Path = _PCI) -> list[tuple[str, str]]:
    """(vendor, kernel driver or "") of every display controller on the PCI bus."""
    cards = []
    for device in sorted(pci.glob("*")):
        try:
            if not (device / "class").read_text().startswith("0x03"):
                continue
            vendor = (device / "vendor").read_text().strip()
        except OSError:
            continue
        driver = device / "driver"
        cards.append((_VENDORS.get(vendor, f"vendor {vendor}"), driver.resolve().name if driver.exists() else ""))
    return cards


def _nvidia_driver() -> str:
    try:
        # "NVRM version: NVIDIA UNIX Open Kernel Module for x86_64  615.78.08  Release Build ..."
        match = re.search(r"Kernel Module.*?\s(\d+\.\d+(?:\.\d+)?)\s", _NVIDIA_VERSION.read_text())
    except OSError:
        return ""
    return match.group(1) if match else "loaded"


def gpu_note(isolated: bool, devices: tuple[str, ...], cards: list[tuple[str, str]], nvidia_driver: str) -> str:
    """What the model learns about the card for this run; empty when there is nothing to say."""
    if not isolated:
        return ("gpu: commands here are not isolated from the graphics card, so nothing was added; whether an "
                "encoder can use it shows in its own output.")
    names = [Path(node).name for node in devices]
    has_nvidia = any(name.startswith("nvidia") for name in names)
    if devices:
        parts = []
        if has_nvidia:
            parts.append(f"NVIDIA (driver {nvidia_driver or 'version unknown'})")
            if "nvidia-uvm" not in names:
                parts.append("but no /dev/nvidia-uvm: CUDA and NVENC fail until the nvidia-uvm module is loaded "
                             "(the person runs `sudo modprobe nvidia-uvm`, or any CUDA program once)")
        for name in names:
            if name.startswith("renderD"):
                driver = _render_driver(name)
                parts.append(f"{name} ({driver})" if driver else name)
        return "gpu: the command was given " + ", ".join(parts) + "."
    unloaded = sorted({vendor for vendor, driver in cards if not driver})
    if unloaded:
        return (f"gpu: an {' and an '.join(unloaded)} graphics card is installed, but no driver for it is loaded, so "
                "there is nothing to give the command. It ran on the CPU only: encode with a CPU encoder (libx264) "
                "and tell the person the card's driver is missing.")
    if cards:
        listed = ", ".join(f"{vendor} ({driver})" for vendor, driver in cards)
        return (f"gpu: the graphics card ({listed}) offers no render or compute device, so the command ran on the "
                "CPU only: encode with a CPU encoder (libx264).")
    return ("gpu: this computer has no graphics card Kvist can see (no NVIDIA device, no /dev/dri render node), so "
            "the command ran on the CPU only: encode with a CPU encoder (libx264); the result is the same, slower.")


def _render_driver(name: str) -> str:
    driver = Path("/sys/class/drm") / name / "device" / "driver"
    return driver.resolve().name if driver.exists() else ""


def describe_gpu_access(isolated: bool) -> tuple[tuple[str, ...], str]:
    """The Bubblewrap arguments and the note for one run with ``gpu``."""
    devices = gpu_devices() if isolated else ()
    cards = display_cards() if isolated and not devices else []
    return gpu_mounts(devices), gpu_note(isolated, devices, cards, _nvidia_driver() if devices else "")
