# -*- coding: utf-8 -*-
"""The agent's virtual screen as the person sees it: framebuffer reading and a local viewer.

Xvfb in a skill's sandbox writes its framebuffer to an XWD file (``-fbdir``) in
a core-owned directory. The core maps that file and encodes JPEG frames from
it, so the GUI preview, the enlarged view and the browser tab all show the one
screen the agent works on — nothing starts a second browser to draw a preview.

The viewer listens on 127.0.0.1 only. Loopback is not authorization: every
request needs the per-screen token (in the first URL, then exchanged for an
HttpOnly cookie) and a Host header naming this listener, which defeats DNS
rebinding from a web page.

Viewing never controls the screen. Only while the skill has handed control to the
person (``control == "person"``, see ``hand_over``) does the viewer take pointer and
keyboard events (``POST /input``) and the person's "done" (``POST /done``); the skill
reads them through the core and plays them on its own screen. Any other time an
input is refused, so nothing a page or a stale tab sends reaches the screen.
"""
from __future__ import annotations

import hmac
import html
import io
import json
import mmap
import os
import secrets
import struct
import threading
import time
from collections import deque
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

FRAME_FILE = "Xvfb_screen0"
# Written by a skill that drives the pointer (app_screen) into the screen directory the sandbox shares with the
# core: Xvfb never paints a cursor, so the viewer draws this one. Untrusted input, hence the size cap.
CURSOR_FILE = "cursor.json"
MAX_CURSOR_BYTES = 16 * 1024
# Measured at 1920x1080: reading the frame 6 ms, a JPEG at quality 90 without chroma subsampling 7 ms (so text keeps
# its colour edges), which fits a 60 fps frame of 16.7 ms. Resizing is what costs (23 ms), so a frame goes out at
# its own size up to PREVIEW_WIDTH. A still screen is not encoded again: a cheap sample of rows says whether it
# changed. KVIST_SCREEN_FPS overrides the rate (1..60). A relay over the internet asks the stream for a smaller,
# slower picture (?w=&q=&fps=); bilinear scaling with a reducing gap takes 8-11 ms to 960 px where bicubic took 12-18,
# which is what lets such a stream keep 60 frames a second.
DEFAULT_FPS = 60.0
PREVIEW_WIDTH = 1920
PREVIEW_QUALITY = 90
# A viewer reading a stream gives up on one that is silent; a still screen is sent again this often.
KEEP_ALIVE_SECONDS = 1.0
_SAMPLE_ROW_STRIDE = 4
_COOKIE = "kvist_screen"
_STATES = frozenset({"starting", "running", "paused", "unavailable", "closed"})
CONTROLS = ("agent", "person")
# A burst of pointer moves is a few hundred events; more than this is a client gone wrong, and the oldest go.
MAX_QUEUED_INPUT = 2000
MAX_INPUT_BODY = 256 * 1024
MAX_INPUT_EVENTS = 500
MAX_KEY_NAME = 32
MAX_TEXT_INPUT = 4000
MAX_WHEEL_STEPS = 20
MAX_WHEEL_PIXELS = 2000
PIXELS_A_STEP = 100
_BUTTONS = (1, 2, 3)


def _max_fps() -> float:
    try:
        return min(max(float(os.environ.get("KVIST_SCREEN_FPS", DEFAULT_FPS)), 1.0), 60.0)
    except ValueError:
        return DEFAULT_FPS


class FramebufferError(RuntimeError):
    """The framebuffer file is missing or not an XWD image this reader understands."""


def read_frame(fb_path: Path):
    """The current screen as a PIL image (RGB)."""
    from PIL import Image

    try:
        with open(fb_path, "rb") as handle, mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as data:
            header = _xwd_header(data)
            width, height = header["width"], header["height"]
            offset = header["header_size"] + header["ncolors"] * 12
            size = header["bytes_per_line"] * height
            if offset + size > len(data):
                raise FramebufferError("framebuffer file is shorter than its header says")
            raw = bytes(data[offset:offset + size])
    except (OSError, ValueError) as error:
        raise FramebufferError(f"framebuffer unavailable: {error}") from None
    if header["bits_per_pixel"] != 32:
        raise FramebufferError(f"unsupported framebuffer depth {header['bits_per_pixel']}")
    mode = "BGRX" if header["byte_order"] == 0 else "XRGB"
    return Image.frombuffer("RGB", (width, height), raw, "raw", mode, header["bytes_per_line"], 1)


def read_cursor(path: Path) -> dict | None:
    """The cursor a skill published, or None when there is none or it is unreadable."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_CURSOR_BYTES + 1)
        if len(raw) > MAX_CURSOR_BYTES:
            return None
        value = json.loads(raw)
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def frame_signature(fb_path: Path) -> bytes:
    """A sample of the frame (every few rows): equal samples mean the screen did not change, at a fraction of
    the cost of reading and encoding all of it. A change under the stride's height waits for the keep-alive."""
    try:
        with open(fb_path, "rb") as handle, mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as data:
            header = _xwd_header(data)
            start = header["header_size"] + header["ncolors"] * 12
            line = header["bytes_per_line"]
            return b"".join(data[start + row * line:start + (row + 1) * line]
                            for row in range(0, header["height"], _SAMPLE_ROW_STRIDE))
    except (OSError, ValueError) as error:
        raise FramebufferError(f"framebuffer unavailable: {error}") from None


def frame_jpeg(fb_path: Path, max_width: int = PREVIEW_WIDTH, quality: int = PREVIEW_QUALITY,
               cursor: object = None) -> bytes:
    image = read_frame(fb_path)
    if cursor:
        _draw_cursor(image, cursor)
    if image.width > max_width:
        image = image.resize((max_width, round(image.height * max_width / image.width)), _BILINEAR, reducing_gap=2.0)
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=quality, subsampling=0)
    return output.getvalue()


_BILINEAR = 2  # PIL.Image.Resampling.BILINEAR, without importing Pillow at module load


def frame_png(fb_path: Path, cursor: object = None) -> bytes:
    frame = read_frame(fb_path)
    if cursor:
        _draw_cursor(frame, cursor)
    output = io.BytesIO()
    frame.save(output, format="PNG")
    return output.getvalue()


def _draw_cursor(frame, cursor: object) -> None:
    """Paint the X server's own cursor image (ARGB, from XFixes) where the pointer is: Xvfb never draws it itself."""
    import base64

    from PIL import Image

    if not isinstance(cursor, dict):
        return
    try:
        width, height = int(cursor["width"]), int(cursor["height"])
        left, top = int(cursor["x"]) - int(cursor["xhot"]), int(cursor["y"]) - int(cursor["yhot"])
        argb = base64.b64decode(cursor["pixels"], validate=True)
    except (KeyError, TypeError, ValueError):
        return
    if not (0 < width <= 128 and 0 < height <= 128) or len(argb) != width * height * 4:
        return
    if not (-10_000 < left < 10_000 and -10_000 < top < 10_000):
        return
    sprite = Image.frombuffer("RGBA", (width, height), argb, "raw", "BGRa", 0, 1)
    frame.paste(sprite, (left, top), sprite)


def _xwd_header(data) -> dict[str, int]:
    if len(data) < 100:
        raise FramebufferError("framebuffer file has no XWD header")
    for endian in (">", "<"):
        fields = struct.unpack(endian + "25I", data[:100])
        if fields[1] == 7:  # XWD file_version
            break
    else:
        raise FramebufferError("framebuffer file is not XWD version 7")
    names = ("header_size", "file_version", "pixmap_format", "depth", "width", "height", "xoffset",
             "byte_order", "bitmap_unit", "bitmap_bit_order", "bitmap_pad", "bits_per_pixel",
             "bytes_per_line", "visual_class", "red_mask", "green_mask", "blue_mask", "bits_per_rgb",
             "colormap_entries", "ncolors")
    return dict(zip(names, fields))


class ScreenViewer:
    """A loopback HTTP viewer of one framebuffer; ``url`` carries the access token."""

    def __init__(self, fb_dir: Path, *, title: str = "Kvist") -> None:
        self.fb_path = Path(fb_dir) / FRAME_FILE
        self.cursor_path = Path(fb_dir) / CURSOR_FILE
        self.title = title
        self.token = secrets.token_urlsafe(32)
        self._session = secrets.token_urlsafe(32)
        self.state = "starting"
        self.detail = ""
        self.control = "agent"
        # Whether whoever plays the input can scroll by pixels (a finger does); else they are rounded to notches.
        self.takes_pixels = False
        self._input: deque[dict] = deque(maxlen=MAX_QUEUED_INPUT)
        self._done = False
        self._input_changed = threading.Condition()
        self._server: ThreadingHTTPServer | None = None
        self._closed = threading.Event()

    @property
    def port(self) -> int:
        assert self._server is not None
        return self._server.server_address[1]

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def url(self) -> str:
        """The page to open in a browser; the token is exchanged for a cookie on first load."""
        return f"{self.base}/?t={self.token}"

    @property
    def stream_url(self) -> str:
        return f"{self.base}/stream.mjpeg?t={self.token}"

    @property
    def frame_url(self) -> str:
        return f"{self.base}/frame.jpg?t={self.token}"

    @property
    def input_url(self) -> str:
        return f"{self.base}/input?t={self.token}"

    @property
    def done_url(self) -> str:
        return f"{self.base}/done?t={self.token}"

    def set_state(self, state: str, detail: str = "") -> None:
        if state in _STATES:
            self.state = state
            self.detail = detail

    # --- control ---------------------------------------------------------

    def hand_over(self) -> None:
        """The person drives the screen from now on; whatever was queued before is dropped."""
        with self._input_changed:
            self.control = "person"
            self._input.clear()
            self._done = False
            self._input_changed.notify_all()

    def take_back(self) -> None:
        """The screen is the agent's again: input is refused and the queue is dropped."""
        with self._input_changed:
            self.control = "agent"
            self._input.clear()
            self._done = False
            self._input_changed.notify_all()

    def push_input(self, events: list[dict]) -> bool:
        """Queue the person's input; False while the screen is not theirs to control."""
        with self._input_changed:
            if self.control != "person" or self._done:
                return False
            self._input.extend(events)
            self._input_changed.notify_all()
            return True

    def finish(self) -> bool:
        """The person says they are done; False when control was not theirs."""
        with self._input_changed:
            if self.control != "person":
                return False
            self._done = True
            self._input_changed.notify_all()
            return True

    def take_input(self, timeout: float) -> tuple[list[dict], bool]:
        """The input queued so far, waiting up to ``timeout`` for some, and whether the person said "done"."""
        with self._input_changed:
            if not self._input and not self._done and self.control == "person":
                self._input_changed.wait(timeout)
            events = list(self._input)
            self._input.clear()
            return events, self._done

    def start(self) -> None:
        viewer = self

        class Handler(_ViewerHandler):
            owner = viewer

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, name="kvist-screen-viewer", daemon=True).start()

    def close(self) -> str | None:
        self.state = "closed"
        self.take_back()
        self._closed.set()
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        return None

    def authorized(self, query_token: str, cookie_header: str) -> bool:
        if query_token and hmac.compare_digest(query_token, self.token):
            return True
        cookie = SimpleCookie()
        try:
            cookie.load(cookie_header or "")
        except CookieError:
            # A malformed Cookie header carries no session, so it is refused like a missing one.
            return False
        morsel = cookie.get(_COOKIE)
        return morsel is not None and hmac.compare_digest(morsel.value, self._session)

    def host_allowed(self, host: str, origin: str) -> bool:
        allowed = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        if host not in allowed:
            return False
        return not origin or origin in {f"http://{item}" for item in allowed} or origin == "null"


# While the person controls the screen, the picture takes their pointer and keys and sends them in order; the
# rest of the time it is a picture and nothing more. Positions go as fractions of the picture as drawn
# (object-fit: contain leaves bars around it), so they need no idea of the screen's size.
_VIEWER_PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>{title}</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>html,body{margin:0;height:100%;background:#111;color:#ddd;font:14px system-ui,sans-serif}
main{display:flex;flex-direction:column;height:100%}header{display:flex;gap:12px;align-items:center;padding:8px 12px}
header .grow{flex:1}button{font:inherit;padding:6px 14px;border-radius:6px;border:0;background:#2f6fd8;color:#fff;cursor:pointer}
body.person header{background:#16324f}img{flex:1;min-height:0;object-fit:contain;width:100%;background:#000;outline:none}
body.person img{cursor:default}</style></head>
<body><main><header><span>{title} · <span id="s">…</span></span><span class="grow" id="m"></span>
<button id="done" hidden></button></header>
<img id="v" src="/stream.mjpeg" alt="{title}" tabindex="0" draggable="false"></main>
<script>
const ru = (navigator.language || '').toLowerCase().startsWith('ru');
const T = ru ? {view: 'только просмотр', yours: 'Управление у тебя: войди в нужные аккаунты, потом нажми «Готово».',
  done: 'Готово', sent: 'Kvist забирает управление…'}
  : {view: 'view only', yours: 'You control this browser: sign in where needed, then press Done.',
  done: 'Done', sent: 'Kvist is taking control back…'};
const v = document.getElementById('v'), doneButton = document.getElementById('done');
doneButton.textContent = T.done;
document.getElementById('m').textContent = T.view;
let control = 'agent', queue = [], sending = false;
async function send() {
  if (sending || !queue.length || control !== 'person') return;
  sending = true;
  const events = queue.splice(0, 400);
  try {
    await fetch('/input', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({events})});
  } catch (e) {}
  sending = false;
  if (queue.length) send();
}
function push(event) { if (control === 'person') { queue.push(event); send(); } }
function at(e) {
  const r = v.getBoundingClientRect(), w = v.naturalWidth || r.width, h = v.naturalHeight || r.height;
  const scale = Math.min(r.width / w, r.height / h), left = r.left + (r.width - w * scale) / 2, top = r.top + (r.height - h * scale) / 2;
  const x = (e.clientX - left) / (w * scale), y = (e.clientY - top) / (h * scale);
  return x < 0 || y < 0 || x > 1 || y > 1 ? null : {x, y};
}
let moved = null;
v.addEventListener('pointermove', (e) => {
  const p = at(e); if (!p) return;
  if (!moved) requestAnimationFrame(() => { push({t: 'move', ...moved}); moved = null; });
  moved = p;
});
v.addEventListener('pointerdown', (e) => {
  const p = at(e); if (!p || control !== 'person') return;
  e.preventDefault(); v.focus(); v.setPointerCapture(e.pointerId);
  push({t: 'down', button: [1, 2, 3][e.button] || 1, ...p});
});
v.addEventListener('pointerup', (e) => { const p = at(e); if (p) push({t: 'up', button: [1, 2, 3][e.button] || 1, ...p}); });
v.addEventListener('contextmenu', (e) => { if (control === 'person') e.preventDefault(); });
v.addEventListener('wheel', (e) => {
  const p = at(e); if (!p || control !== 'person') return;
  e.preventDefault();
  const steps = (d) => d === 0 ? 0 : Math.sign(d) * Math.max(1, Math.round(Math.abs(d) / 100));
  push({t: 'wheel', dx: steps(e.deltaX), dy: steps(e.deltaY), ...p});
}, {passive: false});
for (const kind of ['keydown', 'keyup']) v.addEventListener(kind, (e) => {
  if (control !== 'person' || e.isComposing) return;
  // Ctrl+V and the like go to the remote page; the paste event below carries the text itself.
  if (!(e.ctrlKey && e.key.toLowerCase() === 'v')) e.preventDefault();
  push({t: 'key', key: e.key, down: kind === 'keydown'});
});
v.addEventListener('paste', (e) => {
  const text = e.clipboardData && e.clipboardData.getData('text/plain');
  if (text && control === 'person') { e.preventDefault(); push({t: 'text', text: text.slice(0, 4000)}); }
});
doneButton.addEventListener('click', async () => {
  doneButton.disabled = true;
  document.getElementById('m').textContent = T.sent;
  try { await fetch('/done', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'}); } catch (e) {}
});
async function poll() {
  try {
    const j = await (await fetch('/state.json', {cache: 'no-store'})).json();
    document.getElementById('s').textContent = j.state + (j.detail ? ' — ' + j.detail : '');
    if (j.control !== control) {
      control = j.control;
      const yours = control === 'person';
      document.body.classList.toggle('person', yours);
      doneButton.hidden = !yours; doneButton.disabled = false;
      document.getElementById('m').textContent = yours ? T.yours : T.view;
      if (yours) v.focus(); else queue = [];
    }
  } catch (e) { document.getElementById('s').textContent = 'closed'; }
  setTimeout(poll, 700);
}
poll();
</script></body></html>"""


def clean_input(raw: object, takes_pixels: bool = False) -> dict | None:
    """One input event in the only shapes the skill plays, or None. Positions are fractions of the screen (0..1),
    so a viewer showing a smaller picture needs no idea of the screen's size."""
    if not isinstance(raw, dict):
        return None
    kind = raw.get("t")
    if kind in ("move", "down", "up", "wheel"):
        x, y = _fraction(raw.get("x")), _fraction(raw.get("y"))
        if x is None or y is None:
            return None
        event: dict = {"t": kind, "x": x, "y": y}
        if kind in ("down", "up"):
            button = raw.get("button", 1)
            if button not in _BUTTONS:
                return None
            event["button"] = button
        if kind == "wheel":
            pixels = raw.get("px") is True
            limit = MAX_WHEEL_PIXELS if pixels else MAX_WHEEL_STEPS
            event["dx"], event["dy"] = _steps(raw.get("dx"), limit), _steps(raw.get("dy"), limit)
            if pixels and takes_pixels:
                event["px"] = True
            elif pixels:
                event["dx"], event["dy"] = round(event["dx"] / PIXELS_A_STEP), round(event["dy"] / PIXELS_A_STEP)
        return event
    if kind == "key":
        key = raw.get("key")
        if not isinstance(key, str) or not 0 < len(key) <= MAX_KEY_NAME or not isinstance(raw.get("down"), bool):
            return None
        return {"t": "key", "key": key, "down": raw["down"]}
    if kind == "text":
        text = raw.get("text")
        if not isinstance(text, str) or not 0 < len(text) <= MAX_TEXT_INPUT:
            return None
        return {"t": "text", "text": text}
    return None


def _fraction(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.0 <= value <= 1.0:
        return None
    return float(value)


def _steps(value: object, limit: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(min(max(value, -limit), limit))


def _bounded(values: list[str] | None, default: int, low: int, high: int) -> int:
    try:
        return min(max(int((values or [""])[0]), low), high)
    except ValueError:
        return default


class _ViewerHandler(BaseHTTPRequestHandler):
    owner: ScreenViewer
    server_version = "KvistScreen/1"

    def log_message(self, format: str, *args) -> None:  # noqa: A002 - BaseHTTPRequestHandler's signature
        return

    def do_GET(self) -> None:  # noqa: N802 - http.server naming
        viewer = self.owner
        parts = urlsplit(self.path)
        token = (parse_qs(parts.query).get("t") or [""])[0]
        if not viewer.host_allowed(self.headers.get("Host", ""), self.headers.get("Origin", "")):
            self._plain(HTTPStatus.FORBIDDEN, "wrong host")
            return
        if not viewer.authorized(token, self.headers.get("Cookie", "")):
            self._plain(HTTPStatus.UNAUTHORIZED, "this screen link has expired or is not yours")
            return
        if parts.path == "/":
            self.send_response(HTTPStatus.SEE_OTHER)
            self.send_header("Location", "/view")
            self.send_header("Set-Cookie", f"{_COOKIE}={viewer._session}; HttpOnly; SameSite=Strict; Path=/")
            self._common_headers()
            self.end_headers()
        elif parts.path == "/view":
            self._page()
        elif parts.path == "/frame.jpg":
            self._frame(parse_qs(parts.query))
        elif parts.path == "/stream.mjpeg":
            self._stream(parse_qs(parts.query))
        elif parts.path == "/state.json":
            body = json.dumps({"state": viewer.state, "detail": viewer.detail, "control": viewer.control}).encode()
            self._send(HTTPStatus.OK, "application/json", body)
        else:
            self._plain(HTTPStatus.NOT_FOUND, "not found")

    def do_POST(self) -> None:  # noqa: N802 - http.server naming
        viewer = self.owner
        parts = urlsplit(self.path)
        token = (parse_qs(parts.query).get("t") or [""])[0]
        if not viewer.host_allowed(self.headers.get("Host", ""), self.headers.get("Origin", "")):
            self._plain(HTTPStatus.FORBIDDEN, "wrong host")
            return
        if not viewer.authorized(token, self.headers.get("Cookie", "")):
            self._plain(HTTPStatus.UNAUTHORIZED, "this screen link has expired or is not yours")
            return
        # A cross-site form cannot send this type without a preflight, which this server never answers.
        if self.headers.get_content_type() != "application/json":
            self._plain(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "send application/json")
            return
        if parts.path == "/input":
            self._input()
        elif parts.path == "/done":
            self._finish()
        else:
            self._plain(HTTPStatus.NOT_FOUND, "not found")

    def _body(self) -> object:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if not 0 < length <= MAX_INPUT_BODY:
            return None
        try:
            return json.loads(self.rfile.read(length))
        except ValueError:
            return None

    def _input(self) -> None:
        body = self._body()
        raw = body.get("events") if isinstance(body, dict) else None
        if not isinstance(raw, list) or len(raw) > MAX_INPUT_EVENTS:
            self._plain(HTTPStatus.BAD_REQUEST, f"send {{\"events\": [...]}} with at most {MAX_INPUT_EVENTS} events")
            return
        events = [event for one in raw if (event := clean_input(one, self.owner.takes_pixels)) is not None]
        if not self.owner.push_input(events):
            self._plain(HTTPStatus.CONFLICT, "the agent controls this screen now; it is view only")
            return
        self._send(HTTPStatus.OK, "application/json", json.dumps({"accepted": len(events)}).encode())

    def _finish(self) -> None:
        self._body()
        if not self.owner.finish():
            self._plain(HTTPStatus.CONFLICT, "the agent controls this screen now; it is view only")
            return
        self._send(HTTPStatus.OK, "application/json", b'{"done": true}')

    def _page(self) -> None:
        title = html.escape(self.owner.title)
        body = (_VIEWER_PAGE.replace("{title}", title)).encode("utf-8")
        self._send(HTTPStatus.OK, "text/html; charset=utf-8", body)

    def _frame(self, query: dict[str, list[str]]) -> None:
        # A relay that forwards frames over a thin link asks for a smaller picture: ?w=<px>&q=<1..95>.
        width = _bounded(query.get("w"), PREVIEW_WIDTH, 160, PREVIEW_WIDTH)
        quality = _bounded(query.get("q"), PREVIEW_QUALITY, 20, 95)
        try:
            body = frame_jpeg(self.owner.fb_path, max_width=width, quality=quality, cursor=read_cursor(self.owner.cursor_path))
        except FramebufferError as error:
            self._plain(HTTPStatus.SERVICE_UNAVAILABLE, str(error))
            return
        self._send(HTTPStatus.OK, "image/jpeg", body)

    def _stream(self, query: dict[str, list[str]]) -> None:
        # The same knobs as one frame, and the rate: a relay sets all three to what its link carries.
        width = _bounded(query.get("w"), PREVIEW_WIDTH, 160, PREVIEW_WIDTH)
        quality = _bounded(query.get("q"), PREVIEW_QUALITY, 20, 95)
        fps = min(_bounded(query.get("fps"), 60, 1, 60), _max_fps())
        boundary = "kvistframe"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={boundary}")
        self._common_headers()
        self.end_headers()
        viewer = self.owner
        seen: tuple[bytes, dict | None] | None = None
        sent_at = 0.0
        while not viewer._closed.is_set():
            started = time.monotonic()
            frame = b""
            try:
                cursor = read_cursor(viewer.cursor_path)
                now = (frame_signature(viewer.fb_path), cursor)
                if now != seen or started - sent_at >= KEEP_ALIVE_SECONDS:
                    frame = frame_jpeg(viewer.fb_path, max_width=width, quality=quality, cursor=cursor)
                    seen, sent_at = now, started
            except FramebufferError:
                frame = b""
            if frame:
                try:
                    self.wfile.write(f"--{boundary}\r\nContent-Type: image/jpeg\r\nContent-Length: {len(frame)}\r\n\r\n"
                                     .encode("ascii") + frame + b"\r\n")
                    self.wfile.flush()
                except OSError:
                    return
            viewer._closed.wait(max(0.0, 1.0 / fps - (time.monotonic() - started)))

    def _plain(self, status: HTTPStatus, text: str) -> None:
        self._send(status, "text/plain; charset=utf-8", (text + "\n").encode("utf-8"))

    def _send(self, status: HTTPStatus, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self._common_headers()
        self.end_headers()
        self.wfile.write(body)

    def _common_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'none'")

