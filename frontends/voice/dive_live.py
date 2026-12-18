# -*- coding: utf-8 -*-
"""Only one Vision call in flight. No frame queue or on-disk screenshots."""

from __future__ import annotations

import base64
import io
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from time import monotonic

from PIL import ImageChops


class Live:
    def __init__(self, events, language):
        script = Path(__file__).with_name("dive_vision.py").resolve()
        python = script.parents[2] / ".venv/bin/python"
        self.worker = subprocess.Popen(
            [
                os.getenv("KVIST_DIVE_PYTHON")
                or (str(python) if python.exists() else sys.executable),
                str(script),
                language,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        self.events = events
        self.last = None
        self.busy = False
        self.next = 0

    def sample(self, pointer):
        if self.busy or monotonic() < self.next:
            return
        self.next = monotonic() + 0.5
        image = pointer.snapshot()
        image.thumbnail((1024, 768))
        small = image.resize((160, 100)).convert("L")
        if (
            self.last is not None
            and sum(ImageChops.difference(small, self.last).histogram()[16:]) < 16
        ):
            return
        self.last = small
        self.busy = True
        self.next = monotonic() + 3
        threading.Thread(target=self.describe, args=(image,), daemon=True).start()

    def describe(self, image):
        stream = io.BytesIO()
        image.save(stream, "JPEG", quality=85)
        try:
            self.worker.stdin.write(base64.b64encode(stream.getvalue()) + b"\n")
            self.worker.stdin.flush()
            model, text = json.loads(self.worker.stdout.readline())
            self.events.put((self, f"{model} · {text}"))
        except (OSError, ValueError, TypeError):
            self.events.put((self, None))

    def close(self):
        self.worker.kill()
        threading.Thread(target=self.worker.wait, daemon=True).start()
