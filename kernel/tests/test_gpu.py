# -*- coding: utf-8 -*-
"""run_shell's gpu: which device nodes a command gets, and what the model is told when there are none."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from kernel.sandbox import gpu
from kernel.sandbox.sandbox import SandboxMode, wrap_command_for_sandbox
from kernel.tests.conftest import requires_posix


def _touch(path: Path, text: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_render_and_compute_nodes_are_given_never_the_display(tmp_path):
    for name in ("nvidia0", "nvidiactl", "nvidia-uvm", "nvidia-modeset", "nvidia-caps", "dri/renderD128", "dri/card1"):
        _touch(tmp_path / name)

    names = [Path(node).name for node in gpu.gpu_devices(tmp_path)]

    assert names == ["renderD128", "nvidia-uvm", "nvidia0", "nvidiactl"]


@requires_posix  # PCI addresses in the folder names hold colons
def test_display_cards_read_the_pci_bus(tmp_path):
    _touch(tmp_path / "0000:08:00.0" / "class", "0x030000\n")
    _touch(tmp_path / "0000:08:00.0" / "vendor", "0x10de\n")
    _touch(tmp_path / "0000:00:1f.3" / "class", "0x040300\n")
    _touch(tmp_path / "0000:00:1f.3" / "vendor", "0x8086\n")
    driver = tmp_path / "drivers" / "amdgpu"
    driver.mkdir(parents=True)
    _touch(tmp_path / "0000:0a:00.0" / "class", "0x030000\n")
    _touch(tmp_path / "0000:0a:00.0" / "vendor", "0x1002\n")
    (tmp_path / "0000:0a:00.0" / "driver").symlink_to(driver)

    assert gpu.display_cards(tmp_path) == [("NVIDIA", ""), ("AMD", "amdgpu")]


def test_the_note_says_why_there_is_no_card():
    none = gpu.gpu_note(True, (), [], "")
    unloaded = gpu.gpu_note(True, (), [("NVIDIA", "")], "")
    elsewhere = gpu.gpu_note(False, (), [], "")

    assert "no graphics card" in none and "CPU" in none
    assert "NVIDIA graphics card is installed, but no driver for it is loaded" in unloaded and "libx264" in unloaded
    assert "not isolated" in elsewhere


def test_the_note_names_the_card_and_a_missing_uvm_node():
    given = gpu.gpu_note(True, ("/dev/nvidia0", "/dev/nvidia-uvm", "/dev/nvidiactl"), [], "615.78.08")
    no_uvm = gpu.gpu_note(True, ("/dev/nvidia0", "/dev/nvidiactl"), [], "615.78.08")

    assert given == "gpu: the command was given NVIDIA (driver 615.78.08)."
    assert "modprobe nvidia-uvm" in no_uvm


def test_mounts_bind_the_nodes_and_follow_the_sandbox_dev(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    mounts = ("--dev-bind-try", "/dev/nvidia0", "/dev/nvidia0")

    wrapped = wrap_command_for_sandbox(["ffmpeg"], SandboxMode.BUBBLEWRAP, workspace, workspace,
                                       bwrap_path="/usr/bin/bwrap", gpu_mounts=mounts)

    dev = wrapped.index("--dev")
    assert wrapped[dev + 1] == "/dev" and wrapped[dev + 4:dev + 7] == list(mounts)
    assert "--dev-bind-try" not in wrap_command_for_sandbox(["ffmpeg"], SandboxMode.BUBBLEWRAP, workspace, workspace,
                                                            bwrap_path="/usr/bin/bwrap")


def test_nvidia_runs_get_only_their_sysfs_modules():
    args = gpu.gpu_mounts(("/dev/nvidia0", "/dev/nvidiactl"))

    bound = [args[i + 1] for i, item in enumerate(args) if item == "--ro-bind"]
    assert all(path.startswith("/sys/module/nvidia") for path in bound)
    assert "/sys" not in bound


def _nvenc_on_host() -> bool:
    if not Path("/dev/nvidiactl").exists() or shutil.which("ffmpeg") is None or shutil.which("bwrap") is None:
        return False
    done = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=d=0.2",
                           "-c:v", "h264_nvenc", "-f", "null", "-"], capture_output=True)
    return done.returncode == 0


@requires_posix
@pytest.mark.skipif(not _nvenc_on_host(), reason="needs an NVIDIA card with NVENC, FFmpeg and Bubblewrap")
def test_nvenc_works_in_the_sandbox_only_with_gpu(tmp_path, monkeypatch):
    from kernel.sandbox.executor import SafeExecutor
    from kernel.tests.conftest import AllowAllApprovals

    monkeypatch.setenv("AGENT_SANDBOX_MODE", "bubblewrap")
    executor = SafeExecutor(tmp_path, approvals=AllowAllApprovals())
    command = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=d=0.5",
               "-c:v", "h264_nvenc", "-f", "null", "-"]

    hidden = executor._run_shell(command, heavy=True)
    given = executor._run_shell(command, heavy=True, gpu=True)

    assert not hidden.ok and "gpu_note" not in hidden.data
    assert given.ok, given.data.get("stderr")
    assert given.data["gpu_note"].startswith("gpu: the command was given NVIDIA")
