#!/usr/bin/env python3
"""Turn the supplied winter GIF into an indexed, delta-encoded Space asset.

Requires Pillow and NumPy for preparation only; Space reads the result itself.
Usage: python export.py /path/to/winter.gif ../assets/winter.kvw
"""
import struct
import sys
from pathlib import Path

import numpy as np
from PIL import Image


def export(source: Path, destination: Path) -> None:
    if destination.exists():
        raise FileExistsError(destination)
    image = Image.open(source)
    width, height = image.size
    frames = []
    duration = None
    for index in range(image.n_frames):
        image.seek(index)
        current = image.info.get("duration")
        if duration is None:
            duration = current
        if current != duration:
            raise ValueError("frames must have equal durations")
        rgb = np.asarray(image.convert("RGB"), dtype=np.uint32)
        frames.append((rgb[:, :, 0] << 16 | rgb[:, :, 1] << 8 | rgb[:, :, 2]).ravel())
    palette = np.unique(np.concatenate(frames))
    if len(palette) > 256 or not duration or len(frames) < 2:
        raise ValueError("expected at most 256 colours and at least two timed frames")
    indexed = [np.searchsorted(palette, frame).astype(np.uint8) for frame in frames]
    result = bytearray(struct.pack("<4s5H", b"KVW1", width, height, len(frames), duration, len(palette)))
    for color in palette:
        color = int(color)
        result.extend(((color >> 16) & 255, (color >> 8) & 255, color & 255))
    result.extend(indexed[0].tobytes())
    for previous, current in zip(indexed, indexed[1:] + indexed[:1]):
        changed = np.flatnonzero(previous != current)
        if len(changed) > 65535:
            raise ValueError("too many changes in a frame")
        result.extend(struct.pack("<H", len(changed)))
        for position in changed:
            result.extend(struct.pack("<IB", int(position), int(current[position])))
    destination.write_bytes(result)
    print(f"{width}x{height}, {len(frames)} frames, {len(palette)} colours, {len(result)} bytes")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    export(Path(sys.argv[1]), Path(sys.argv[2]))
