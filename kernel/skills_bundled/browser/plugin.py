# -*- coding: utf-8 -*-
"""Kvist browser skill: Chromium driven by Playwright on the skill's own virtual screen.

The runner started Xvfb and i3 before importing this module (``DISPLAY`` is
set) and bridged 127.0.0.1:8899 to the core's network proxy. Every request
Chromium makes goes through that proxy, including ``localhost``: the core
routes it to an exposed server of the task or refuses it.

Playwright's sync API belongs to the thread that started it, while the runner
serves each call on a new thread; one worker thread therefore owns Playwright
and runs every browser operation in order.

The profile (``/kvist/profile``, the workspace's ``.kvist/skills/browser/profile``
on the host) outlives the task, so what the person signed in to while they held
the controls (``hand_over``) is still signed in next time. Chromium's own cookie
file is written lazily and the runner may be stopped at any moment, so the
cookies are also saved as ``state.json`` whenever the person hands control back,
and put back at the next start for any the profile lost.
"""
from __future__ import annotations

import fcntl
import http.server
import json
import os
import queue
import re
import shutil
import threading
import time
import uuid
from concurrent.futures import Future
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

PROXY = "http://127.0.0.1:8899"
EXCHANGE_OUT = Path("/kvist/exchange/out")
PROFILE = Path("/kvist/profile")
SAVED_STATE = PROFILE / "state.json"
MAX_HAND_OVER_MINUTES = 29
SITE_ROOT = Path("/tmp/kvist-site")
SITE_PORT = 8765
MAX_SITE_FILES = 400
MAX_SITE_BYTES = 30 * 1024 * 1024
MAX_TEXT = 6000
MAX_EVENTS = 300
_CHROMIUM_CANDIDATES = ("/usr/lib/chromium/chromium", "/usr/bin/chromium", "/usr/bin/chromium-browser",
                        "/usr/bin/google-chrome")
_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")

_CURSOR_JS = """
() => {
  let cursor = document.getElementById('kvist-cursor');
  if (cursor) return cursor;
  const ns = 'http://www.w3.org/2000/svg';
  cursor = document.createElementNS(ns, 'svg');
  cursor.id = 'kvist-cursor';
  cursor.setAttribute('aria-hidden', 'true');
  cursor.setAttribute('viewBox', '0 0 32 32');
  cursor.style.cssText = 'position:fixed;left:0;top:0;width:32px;height:32px;z-index:2147483647;' +
    'pointer-events:none;will-change:transform;filter:drop-shadow(0 0 5px rgba(40,110,220,.95)) ' +
    'drop-shadow(0 0 12px rgba(40,110,220,.55))';
  cursor.style.transform = `translate(${innerWidth / 2 - 3}px, ${innerHeight / 2 - 3}px)`;
  const arrow = document.createElementNS(ns, 'path');
  arrow.setAttribute('d', 'M3 3 L27 12 L13.5 13.5 L12 27 Z');
  arrow.setAttribute('fill', '#000');
  arrow.setAttribute('stroke', '#c9ced6');
  arrow.setAttribute('stroke-width', '2.2');
  arrow.setAttribute('stroke-linejoin', 'round');
  cursor.appendChild(arrow);
  document.documentElement.appendChild(cursor);
  return cursor;
}
"""
# A new document loses its overlay, including after a link click or redirect.
_CURSOR_INIT_JS = f"if (window === window.top) document.addEventListener('DOMContentLoaded', ({_CURSOR_JS}), {{once:true}})"
_GLIDE_JS = """
to => {
  const cursor = (CURSOR_FACTORY)();
  const rect = cursor.getBoundingClientRect();
  const from = [rect.left + 3, rect.top + 3];
  const draw = (x, y) => {
    cursor.style.transform = `translate(${x - 3}px, ${y - 3}px)`;
  };
  const dx = to[0] - from[0], dy = to[1] - from[1];
  const distance = Math.hypot(dx, dy);
  if (distance < 1.5) return draw(...to);
  const random = (min, max) => min + Math.random() * (max - min);
  const total = Math.min(1100, Math.max(180, (120 + 110 * Math.log2(1 + distance / 24)) * random(0.8, 1.25)));
  const tau = 2 * Math.PI;
  const speedPhase = random(0, tau);
  const speedVariation = random(0.15, 0.4);
  const bend = distance * random(-0.12, 0.12);
  const endBend = bend * random(-0.5, 1.2);
  const wobble = Math.min(distance * 0.05, random(1, 3));
  const phase = random(0, tau);
  const frequency = random(3, 6) * tau;
  return new Promise(resolve => {
    const start = performance.now();
    const frame = now => {
      const t = Math.max(0, (now - start) / total);
      if (t >= 1) {
        draw(...to);
        resolve();
        return;
      }
      // Vary the speed without turning the trajectory back toward the start.
      const clock = t + speedVariation * (Math.sin(tau * t + speedPhase) - Math.sin(speedPhase)) / tau;
      const progress = clock ** 3 * (10 + clock * (-15 + 6 * clock));
      const rest = 1 - progress;
      const curve = 3 * progress * rest * (rest * bend + progress * endBend);
      const tremor = wobble * Math.sin(Math.PI * t) ** 2 * Math.sin(frequency * t + phase);
      const offset = (curve + tremor) / distance;
      const x = from[0] + dx * progress - dy * offset;
      const y = from[1] + dy * progress + dx * offset;
      draw(Math.min(innerWidth, Math.max(0, x)), Math.min(innerHeight, Math.max(0, y)));
      requestAnimationFrame(frame);
    };
    requestAnimationFrame(frame);
  });
}
""".replace("CURSOR_FACTORY", _CURSOR_JS)

_SNAPSHOT_JS = """
(maxItems) => {
  for (const old of document.querySelectorAll('[data-kvist-ref]')) old.removeAttribute('data-kvist-ref');
  const selector = 'a[href],button,input,select,textarea,summary,[role=button],[role=link],[role=checkbox],' +
    '[role=menuitem],[role=tab],[role=switch],[contenteditable=true],[onclick]';
  const items = [];
  let n = 0;
  for (const el of document.querySelectorAll(selector)) {
    const box = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    if (box.width === 0 || box.height === 0 || style.visibility === 'hidden' || style.display === 'none') continue;
    n += 1;
    const ref = 'e' + n;
    el.setAttribute('data-kvist-ref', ref);
    const tag = el.tagName.toLowerCase();
    const labelled = el.labels && el.labels.length ? el.labels[0].innerText : '';
    const name = (el.getAttribute('aria-label') || labelled || el.innerText || el.placeholder || el.title ||
                  el.getAttribute('name') || el.getAttribute('alt') || '').trim().replace(/\\s+/g, ' ').slice(0, 100);
    const item = {ref, tag, role: el.getAttribute('role') || el.type || '', name};
    if (el.getAttribute('href')) item.href = el.getAttribute('href').slice(0, 200);
    if (el.disabled) item.disabled = true;
    if (el.checked) item.checked = true;
    if ((tag === 'input' || tag === 'textarea') && el.type !== 'password') item.value = (el.value || '').slice(0, 100);
    if (tag === 'select') item.value = el.value;
    items.push(item);
    if (items.length >= maxItems) break;
  }
  // Grids of tiles and image cells are often plain divs whose click handler is attached by a script.
  // The pointer cursor is how the page itself says they are clickable; only the outermost one counts.
  if (items.length < maxItems && document.body) {
    for (const el of document.body.querySelectorAll('div,span,li,td,img,canvas,svg,label,figure')) {
      if (items.length >= maxItems) break;
      if (el.closest(selector) || el.hasAttribute('data-kvist-ref')) continue;
      const box = el.getBoundingClientRect();
      if (box.width < 8 || box.height < 8 || box.bottom < 0 || box.top > innerHeight) continue;
      const style = getComputedStyle(el);
      if (style.cursor !== 'pointer' || style.visibility === 'hidden' || style.display === 'none') continue;
      if (el.parentElement && getComputedStyle(el.parentElement).cursor === 'pointer') continue;
      n += 1;
      const ref = 'e' + n;
      el.setAttribute('data-kvist-ref', ref);
      const name = (el.getAttribute('aria-label') || el.innerText || el.getAttribute('alt') || el.title || '')
        .trim().replace(/\\s+/g, ' ').slice(0, 100);
      items.push({ref, tag: el.tagName.toLowerCase(), role: 'clickable', name,
                  box: [box.x, box.y, box.width, box.height].map(Math.round)});
    }
  }
  const text = document.body ? document.body.innerText : '';
  return {title: document.title, url: location.href, elements: items, truncated: n > items.length, text};
}
"""


class _Worker:
    """One thread that owns Playwright; ``run`` executes a function there and waits for it."""

    def __init__(self) -> None:
        self._jobs: queue.Queue = queue.Queue()
        self._thread = threading.Thread(target=self._loop, name="kvist-playwright", daemon=True)
        self._thread.start()

    def run(self, function: Callable[[], Any], timeout: float = 110.0) -> Any:
        future: Future = Future()
        self._jobs.put((function, future))
        return future.result(timeout=timeout)

    def _loop(self) -> None:
        while True:
            function, future = self._jobs.get()
            try:
                future.set_result(function())
            except BaseException as error:  # noqa: BLE001 - handed to the waiting call as its error
                future.set_exception(error)


class _Tab:
    def __init__(self, tab_id: str, page: Any) -> None:
        self.id = tab_id
        self.page = page
        self.events: list[dict[str, Any]] = []
        self.seq = 0
        self.last_text = ""

    def add(self, kind: str, **data: Any) -> None:
        self.seq += 1
        self.events.append({"seq": self.seq, "kind": kind, "at": round(time.time(), 3), **data})
        del self.events[:-MAX_EVENTS]


class Browser:
    def __init__(self) -> None:
        self.worker = _Worker()
        self.playwright: Any = None
        self.browser: Any = None
        self.context: Any = None
        self.tabs: dict[str, _Tab] = {}
        self.current = ""
        self.tab_seq = 0
        self.resource_id = ""
        self.allowed_hosts: set[str] = set()
        self.site_server: threading.Thread | None = None
        self.profile_lock: Any = None
        self.profile_note = ""

    # --- lifecycle -------------------------------------------------------

    def ensure(self, ctx: Any) -> None:
        if self.browser is not None:
            return
        executable = next((path for path in _CHROMIUM_CANDIDATES if os.path.exists(path)), None)
        if executable is None:
            raise RuntimeError("Chromium is not installed")
        width, height = (int(part) for part in ctx.display.info()["size"].split("x"))

        args = [
            f"--proxy-server={PROXY}",
            # Loopback goes through the core too (it is where the task's
            # servers are routed), except the skill's own page server.
            f"--proxy-bypass-list=<-loopback>;127.0.0.1:{SITE_PORT}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-features=Translate,MediaRouter",
            "--disable-gpu",
            # No keyring in the sandbox: the profile's own folder is what keeps sign-ins private.
            "--password-store=basic",
            f"--window-size={width},{height}",
            "--window-position=0,0",
        ]
        profile = self._lock_profile()

        def launch() -> None:
            from playwright.sync_api import sync_playwright

            self.playwright = sync_playwright().start()
            if profile is None:
                self.browser = self.playwright.chromium.launch(executable_path=executable, headless=False, args=args)
                self.context = self.browser.new_context(no_viewport=True, accept_downloads=True)
            else:
                self.context = self.playwright.chromium.launch_persistent_context(
                    str(profile), executable_path=executable, headless=False, args=args, no_viewport=True,
                    accept_downloads=True)
                self.browser = self.context
                self.profile_note = _restore_cookies(self.context)
            self.context.add_init_script(script=_CURSOR_INIT_JS)
            self.context.on("page", self._adopt)
            for page in self.context.pages:
                self._adopt(page)

        self.worker.run(launch)
        self.resource_id = ctx.runtime.register_resource("Chromium browser", kind="browser")
        ctx.ui.notify(self.profile_note or "browser started on its own screen")

    def close(self, ctx: Any) -> dict[str, Any]:
        if self.browser is None:
            return {"closed": False, "note": "the browser was not running"}

        def shutdown() -> None:
            if self.profile_lock is not None:
                self._save_sign_ins()
            self.context.close()
            if self.browser is not self.context:
                self.browser.close()
            self.playwright.stop()

        self.worker.run(shutdown)
        self.browser = self.context = self.playwright = None
        self.tabs.clear()
        self.current = ""
        if self.resource_id:
            ctx.runtime.release_resource(self.resource_id)
            self.resource_id = ""
        return {"closed": True}

    # --- profile ---------------------------------------------------------

    def _lock_profile(self) -> Path | None:
        """The kept profile, locked for this runner; None without one (an older core), so pages still open.
        Chromium's own lock names a pid, and every runner has its own pid namespace, so a lock left by a stopped
        runner could look alive: this flock on the folder is what tells, and Chromium's lock files are cleared."""
        if not PROFILE.is_dir():
            return None
        if self.profile_lock is None:
            handle = open(PROFILE / ".kvist-lock", "w")  # noqa: SIM115 - held for the runner's life
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                handle.close()
                raise RuntimeError("this project's browser profile is open in another task; finish that task first, "
                                   "or close its browser") from None
            self.profile_lock = handle
        chromium = PROFILE / "chromium"
        chromium.mkdir(mode=0o700, exist_ok=True)
        for name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
            (chromium / name).unlink(missing_ok=True)
        return chromium

    def _save_sign_ins(self) -> None:
        """Runs on the worker thread. Written atomically and private: it holds the person's session cookies."""
        temporary = SAVED_STATE.with_suffix(".tmp")
        self.context.storage_state(path=str(temporary))
        os.chmod(temporary, 0o600)
        os.replace(temporary, SAVED_STATE)

    def save_sign_ins(self) -> bool:
        if self.profile_lock is None or self.context is None:
            return False
        self.worker.run(self._save_sign_ins)
        return True

    # --- tabs and events -------------------------------------------------

    def _adopt(self, page: Any) -> _Tab:
        for tab in self.tabs.values():
            if tab.page is page:
                return tab
        self.tab_seq += 1
        tab = _Tab(f"t{self.tab_seq}", page)
        self.tabs[tab.id] = tab
        self.current = tab.id
        page.on("console", lambda message: tab.add("console", level=message.type, text=message.text[:1000]))
        page.on("pageerror", lambda error: tab.add("console", level="error", text=f"uncaught: {str(error)[:1000]}"))
        page.on("requestfailed", lambda request: tab.add(
            "network", url=request.url[:500], method=request.method,
            error=(request.failure or "failed")[:300]))
        page.on("response", lambda response: tab.add(
            "network", url=response.url[:500], status=response.status,
            denied=response.headers.get("x-kvist-denied") == "1") if response.status >= 400 else None)
        page.on("dialog", lambda dialog: (tab.add("dialog", kind=dialog.type, text=dialog.message[:500]),
                                          dialog.dismiss()))
        page.on("download", lambda download: tab.add("download", url=download.url[:500],
                                                     name=download.suggested_filename,
                                                     path=self._keep_download(download)))
        return tab

    def _keep_download(self, download: Any) -> str:
        EXCHANGE_OUT.mkdir(parents=True, exist_ok=True)
        target = EXCHANGE_OUT / f"download-{uuid.uuid4().hex[:6]}-{Path(download.suggested_filename).name}"
        download.save_as(str(target))
        return str(target)

    def tab(self, tab_id: str | None) -> _Tab:
        key = tab_id or self.current
        if key not in self.tabs:
            raise ValueError(f"no tab {key!r}; open a page first" if not self.tabs else
                             f"no tab {key!r}; tabs: {', '.join(self.tabs)}")
        return self.tabs[key]

    def new_tab(self) -> _Tab:
        return self.worker.run(lambda: self._adopt(self.context.new_page()))


def _restore_cookies(context: Any) -> str:
    """Put back saved cookies the profile lost (it writes its cookie file lazily), never over ones it kept:
    those are as new or newer. Returns what went wrong, "" when nothing did."""
    try:
        saved = json.loads(SAVED_STATE.read_text(encoding="utf-8")).get("cookies") or []
    except FileNotFoundError:
        return ""
    except (OSError, ValueError, AttributeError) as error:
        return f"saved sign-ins were not restored ({type(error).__name__}); the profile's own are used"
    present = {(c["name"], c["domain"], c["path"]) for c in context.cookies()}
    missing = [c for c in saved if isinstance(c, dict) and (c.get("name"), c.get("domain"), c.get("path")) not in present]
    if missing:
        context.add_cookies(missing)
    return ""


BROWSER = Browser()


# --- entry points ---------------------------------------------------------


def describe() -> dict[str, Any]:
    return {"tools": list(_TOOLS)}


def execute(tool_name: str, arguments: dict[str, Any], context: Any) -> Any:
    handler = _TOOLS.get(tool_name)
    if handler is None:
        raise ValueError(f"unknown tool {tool_name}")
    if tool_name != "close_browser":
        BROWSER.ensure(context)
    return handler(arguments, context)


# --- tools ----------------------------------------------------------------


def _open_page(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    url = args["url"].strip()
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("url must be http(s)://host/…; for workspace files use open_workspace_page")
    _allow_host(parts.hostname, ctx)
    tab = BROWSER.new_tab() if args.get("new_tab") or not BROWSER.tabs else BROWSER.tab(args.get("tab"))
    ctx.ui.notify(f"opening {url}")
    response = _navigate(tab, url, args.get("wait_until", "load"))
    result = _snapshot(tab, 120)
    result["tab"] = tab.id
    result["http_status"] = response
    return result


def _allow_host(host: str, ctx: Any) -> None:
    if host in _LOCAL_HOSTS or host.endswith(".localhost") or host in BROWSER.allowed_hosts:
        return
    granted = ctx.permissions.current()
    domains = (granted["granted"].get("network.internet") or {}).get("domains", []) + \
        (granted["for_this_task"].get("network.internet") or {}).get("domains", [])
    if "*" in domains and "network.internet" in granted["for_this_task"] or host in domains:
        BROWSER.allowed_hosts.add(host)
        return
    answer = ctx.permissions.request("network.internet", f"open {host} in the agent's browser",
                                     scope={"domains": [host]})
    if not answer.get("granted"):
        raise PermissionError(f"the person did not allow opening {host} ({answer.get('status')})")
    BROWSER.allowed_hosts.add(host)


def _navigate(tab: _Tab, url: str, wait_until: str) -> int | None:
    def go() -> int | None:
        response = tab.page.goto(url, wait_until=wait_until, timeout=45000)
        return response.status if response is not None else None

    return BROWSER.worker.run(go)


def _open_workspace_page(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    path = args["path"].strip().strip("/")
    entry = path if path.endswith((".html", ".htm")) else f"{path}/index.html".lstrip("/")
    folder = str(Path(entry).parent) if "/" in entry else "."
    copied, skipped, truncated = _sync_folder(ctx, folder)
    _ensure_site_server()
    relative = Path(entry).name if folder == "." else Path(entry).relative_to(folder).as_posix()
    url = f"http://127.0.0.1:{SITE_PORT}/{relative}?v={int(time.time())}"
    tab = BROWSER.new_tab() if args.get("new_tab") or not BROWSER.tabs else BROWSER.tab(None)
    status = _navigate(tab, url, "load")
    result = _snapshot(tab, 120)
    result.update({"tab": tab.id, "http_status": status, "files_copied": copied, "workspace_path": entry})
    if skipped:
        result["files_not_copied"] = skipped
    if truncated:
        result["note"] = "the folder listing was truncated; deeper files were not copied"
    return result


def _open_visualization(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    artifact_id = args["artifact_id"]
    if not re.fullmatch(r"art_[0-9a-f]{12}", artifact_id):
        raise ValueError("invalid visualization id")
    path = Path("/kvist/exchange/in") / f"{artifact_id}.html"
    if not path.is_file() or path.is_symlink():
        raise ValueError("this visualization is not on the browser's screen")
    tab = BROWSER.new_tab()
    _navigate(tab, path.as_uri(), "load")
    BROWSER.worker.run(tab.page.bring_to_front)
    return {"tab": tab.id, "title": BROWSER.worker.run(tab.page.title)}


def _sync_folder(ctx: Any, folder: str) -> tuple[int, list[str], bool]:
    from kvist_skill import SkillError

    listing = ctx.files.tree(folder, max_depth=8)
    files = tree_files(str(listing.get("tree") or ""))
    if len(files) > MAX_SITE_FILES:
        raise ValueError(f"{folder} has more than {MAX_SITE_FILES} files; point at a smaller folder")
    shutil.rmtree(SITE_ROOT, ignore_errors=True)
    SITE_ROOT.mkdir(parents=True)
    total = 0
    skipped: list[str] = []
    for relative in files:
        ctx.runtime.check()
        source = f"{folder}/{relative}" if folder != "." else relative
        try:
            exchange_path = ctx.files.read_bytes(source)
        except SkillError as error:
            # Protected files (.env, keys) and unreadable ones stay out of the copy.
            skipped.append(f"{relative}: {error.code}")
            continue
        target = SITE_ROOT / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(exchange_path, target)
        total += target.stat().st_size
        if total > MAX_SITE_BYTES:
            raise ValueError(f"{folder} is larger than {MAX_SITE_BYTES // (1024 * 1024)} MiB")
    return len(files) - len(skipped), skipped, bool(listing.get("truncated"))


def tree_files(tree: str) -> list[str]:
    """File paths from the core's list_tree drawing ("├── css/", "│   └── a.css"), relative to its root."""
    files: list[str] = []
    stack: list[str] = []
    for line in tree.splitlines():
        if "── " not in line:
            continue
        prefix, _, name = line.rpartition("── ")
        depth = (len(prefix) + 3) // 4 - 1
        del stack[depth:]
        if name.endswith("/"):
            stack.append(name.rstrip("/"))
        elif name:
            files.append("/".join([*stack, name]))
    return files


def _ensure_site_server() -> None:
    if BROWSER.site_server is not None:
        return
    import functools

    handler = functools.partial(_QuietHandler, directory=str(SITE_ROOT))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", SITE_PORT), handler)
    BROWSER.site_server = threading.Thread(target=server.serve_forever, name="kvist-site", daemon=True)
    BROWSER.site_server.start()


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - http.server signature
        return

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


def _snapshot_tool(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    tab = BROWSER.tab(args.get("tab"))
    result = _snapshot(tab, int(args.get("max_items") or 150))
    result["tab"] = tab.id
    return result


def _snapshot(tab: _Tab, max_items: int) -> dict[str, Any]:
    data = BROWSER.worker.run(lambda: tab.page.evaluate(_SNAPSHOT_JS, max_items))
    text = data.pop("text", "") or ""
    tab.last_text = text
    data["text"] = text[:MAX_TEXT]
    data["text_truncated"] = len(text) > MAX_TEXT
    data["errors_since_open"] = sum(1 for event in tab.events if event["kind"] == "console" and event["level"] == "error")
    data["untrusted"] = True
    return data


def _locator(tab: _Tab, args: dict[str, Any]) -> Any:
    page = tab.page
    if args.get("ref"):
        return page.locator(f'[data-kvist-ref="{args["ref"]}"]')
    if args.get("selector"):
        return page.locator(args["selector"]).first
    if args.get("label"):
        return page.get_by_label(args["label"]).first
    if args.get("text"):
        return page.get_by_text(args["text"]).first
    raise ValueError("give ref (from snapshot), selector, label or text")


def _glide_to(tab: _Tab, target: Any) -> None:
    """Move the visible cursor to the middle of ``target`` (a locator, or an (x, y) point); the page then
    sees a real mouse move there."""
    if isinstance(target, tuple):
        end = target
    else:
        target.scroll_into_view_if_needed(timeout=15000)
        box = target.bounding_box(timeout=15000)
        if box is None:
            return
        end = (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    tab.page.evaluate(_GLIDE_JS, end)
    tab.page.mouse.move(*end)


def _act(tab: _Tab, args: dict[str, Any], ctx: Any, action: Callable[[], None], what: str,
         target: Any = None) -> dict[str, Any]:
    before_url = BROWSER.worker.run(lambda: tab.page.url)
    before_text = tab.last_text or BROWSER.worker.run(lambda: tab.page.evaluate("document.body ? document.body.innerText : ''"))
    seq = tab.seq
    ctx.ui.notify(what)

    def perform() -> None:
        if target is not None:
            _glide_to(tab, target)
        action()
        try:
            tab.page.wait_for_load_state("domcontentloaded", timeout=5000)
        except Exception:  # noqa: BLE001 - a page that does not navigate simply has nothing to wait for
            pass
        tab.page.wait_for_timeout(400)

    BROWSER.worker.run(perform)
    snapshot = _snapshot(tab, 120)
    after_lines = [line.strip() for line in snapshot["text"].splitlines() if line.strip()]
    before_lines = {line.strip() for line in before_text.splitlines()}
    new_text = [line for line in after_lines if line not in before_lines][:12]
    events = [event for event in tab.events if event["seq"] > seq]
    observation: dict[str, Any] = {
        "action": what,
        "url_before": before_url,
        "url": snapshot["url"],
        "navigated": snapshot["url"] != before_url,
        "new_text": new_text,
        "console_errors": [e["text"] for e in events if e["kind"] == "console" and e["level"] == "error"][:10],
        "failed_requests": [e for e in events if e["kind"] == "network"][:10],
        "dialogs": [e for e in events if e["kind"] == "dialog"],
        "page": {"title": snapshot["title"], "elements": snapshot["elements"][:60]},
        "untrusted": True,
    }
    expected = args.get("expect_text")
    if expected:
        observation["expectation"] = expected
        observation["expectation_met"] = expected in snapshot["text"]
    else:
        observation["note"] = ("The action ran; whether it had the intended effect is shown only by the changes "
                               "above. Pass expect_text to check a specific result.")
    return observation


def _click(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    tab = BROWSER.tab(args.get("tab"))
    if args.get("x") is not None and args.get("y") is not None:
        point = (float(args["x"]), float(args["y"]))
        return _act(tab, args, ctx, lambda: tab.page.mouse.click(*point), f"click at ({point[0]:.0f}, {point[1]:.0f})", point)
    target = _locator(tab, args)
    return _act(tab, args, ctx, lambda: target.click(timeout=15000), f"click {_describe_target(args)}", target)


def _type(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    tab = BROWSER.tab(args.get("tab"))
    target = _locator(tab, args)

    def action() -> None:
        if args.get("clear", True):
            target.fill(args["value"], timeout=15000)
        else:
            target.press_sequentially(args["value"], timeout=15000)
        if args.get("submit"):
            target.press("Enter")

    return _act(tab, args, ctx, action, f"type into {_describe_target(args)}", target)


def _select(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    tab = BROWSER.tab(args.get("tab"))
    target = _locator(tab, args)
    choice = {"value": args["value"]} if args.get("value") else {"label": args.get("label")}
    if not any(choice.values()):
        raise ValueError("give value or label")
    return _act(tab, args, ctx, lambda: target.select_option(**choice, timeout=15000),
                f"select in {_describe_target(args)}")


def _press(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    tab = BROWSER.tab(args.get("tab"))
    key = args["key"]
    if args.get("ref"):
        target = _locator(tab, args)
        return _act(tab, args, ctx, lambda: target.press(key, timeout=15000), f"press {key}")
    return _act(tab, args, ctx, lambda: tab.page.keyboard.press(key), f"press {key}")


def _scroll(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    tab = BROWSER.tab(args.get("tab"))

    def action() -> None:
        if args.get("ref"):
            _locator(tab, args).scroll_into_view_if_needed(timeout=10000)
        elif args.get("to") == "top":
            tab.page.evaluate("window.scrollTo(0, 0)")
        elif args.get("to") == "bottom":
            tab.page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        else:
            tab.page.mouse.wheel(0, int(args.get("by") or 600))

    BROWSER.worker.run(action)
    position = BROWSER.worker.run(lambda: tab.page.evaluate("[window.scrollY, document.body.scrollHeight]"))
    return {"scroll_y": position[0], "page_height": position[1], "tab": tab.id}


def _wait_for(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    tab = BROWSER.tab(args.get("tab"))
    timeout = float(args.get("timeout_seconds") or 10)
    deadline = time.monotonic() + timeout
    while True:
        ctx.runtime.check()
        met = BROWSER.worker.run(lambda: _condition_met(tab, args))
        if met or time.monotonic() >= deadline:
            break
        time.sleep(0.25)
    return {"met": met, "waited_seconds": round(timeout - max(0.0, deadline - time.monotonic()), 2),
            "url": BROWSER.worker.run(lambda: tab.page.url)}


def _condition_met(tab: _Tab, args: dict[str, Any]) -> bool:
    page = tab.page
    if args.get("url_contains") and args["url_contains"] not in page.url:
        return False
    if args.get("selector") and page.locator(args["selector"]).count() == 0:
        return False
    if args.get("text"):
        body = page.evaluate("document.body ? document.body.innerText : ''")
        if args["text"] not in body:
            return False
    return bool(args.get("url_contains") or args.get("selector") or args.get("text"))


def _may_analyze(ctx: Any) -> bool:
    """images.analyze is optional, so it is asked for the first time a screenshot is to be described."""
    granted = ctx.permissions.current()
    if "images.analyze" in granted["granted"] or "images.analyze" in granted["for_this_task"]:
        return True
    answer = ctx.permissions.request("images.analyze", "describe a screenshot of the page with the Vision model")
    return bool(answer.get("granted"))


def _screenshot(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    tab = BROWSER.tab(args.get("tab"))
    EXCHANGE_OUT.mkdir(parents=True, exist_ok=True)
    target = EXCHANGE_OUT / f"screenshot-{uuid.uuid4().hex[:8]}.png"

    def shoot() -> None:
        if args.get("ref"):
            _locator(tab, args).screenshot(path=str(target), timeout=15000)
        else:
            tab.page.screenshot(path=str(target), full_page=bool(args.get("full_page")))

    BROWSER.worker.run(shoot)
    url = BROWSER.worker.run(lambda: tab.page.url)
    artifact = ctx.artifacts.save(str(target), name=target.name, kind="screenshot", caption=f"Screenshot of {url}")
    attachment = ctx.images.add(str(target), name=target.name)
    result: dict[str, Any] = {"artifact_id": artifact["id"], "artifact_path": artifact["path"],
                              "attachment_id": attachment["id"], "width": attachment["width"],
                              "height": attachment["height"], "url": url}
    question = args.get("question")
    if question and not _may_analyze(ctx):
        result["description_error"] = "the person did not allow describing screenshots with the Vision model"
    elif question:
        try:
            result["description"] = ctx.images.analyze([attachment["id"]], question)["text"]
        except Exception as error:  # noqa: BLE001 - Vision being unavailable is reported, the screenshot stays
            result["description_error"] = str(error)
    return result


_MEDIA_STATE = """() => ({width: innerWidth, height: innerHeight,
  color_scheme: matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light',
  reduced_motion: matchMedia('(prefers-reduced-motion: reduce)').matches})"""


def _emulate(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    tab = BROWSER.tab(args.get("tab"))

    def apply() -> dict[str, Any]:
        page = tab.page
        if args.get("width") or args.get("height"):
            current = page.evaluate(_MEDIA_STATE)
            page.set_viewport_size({"width": int(args.get("width") or current["width"]),
                                    "height": int(args.get("height") or current["height"])})
        media = {key: args[key] for key in ("color_scheme", "reduced_motion") if args.get(key)}
        if media:
            page.emulate_media(**media)
        return page.evaluate(_MEDIA_STATE)

    state = BROWSER.worker.run(apply)
    return {**state, "tab": tab.id, "note": "Applies to this tab until it is changed again or the tab closes."}


# Measures what a description of a screenshot can get wrong. Colours go through a canvas, so any
# CSS colour syntax (oklch, color-mix, named) is compared as the sRGB the browser actually paints.
_CHECK_PAGE = r"""(limit) => {
  const vw = innerWidth, vh = innerHeight, root = document.documentElement;
  const g = Object.assign(document.createElement('canvas'), {width: 1, height: 1})
    .getContext('2d', {willReadFrequently: true});
  const rgba = (css) => {
    g.clearRect(0, 0, 1, 1); g.fillStyle = 'rgba(0,0,0,0)'; g.fillStyle = css; g.fillRect(0, 0, 1, 1);
    const d = g.getImageData(0, 0, 1, 1).data; return [d[0], d[1], d[2], d[3] / 255];
  };
  const over = (top, under) => top.slice(0, 3).map((c, i) => c * top[3] + under[i] * (1 - top[3])).concat(1);
  const lum = (c) => { const [r, gg, b] = c.slice(0, 3).map((v) => { v /= 255;
    return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }); return 0.2126 * r + 0.7152 * gg + 0.0722 * b; };
  const ratio = (a, b) => { const [h, l] = [lum(a), lum(b)].sort((x, y) => y - x); return (h + 0.05) / (l + 0.05); };
  const hex = (c) => '#' + c.slice(0, 3).map((v) => Math.round(v).toString(16).padStart(2, '0')).join('');
  const shown = (el) => { const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && (!el.checkVisibility || el.checkVisibility({opacityProperty: true, visibilityProperty: true})); };
  const label = (el) => { let s = el.tagName.toLowerCase();
    if (el.id) s += '#' + el.id; else if (el.classList.length) s += '.' + [...el.classList].slice(0, 2).join('.');
    const t = (el.innerText || el.getAttribute('aria-label') || el.getAttribute('alt') || el.value || '').trim().replace(/\s+/g, ' ').slice(0, 60);
    return t ? s + ' "' + t + '"' : s; };
  const ownText = (el) => [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim());
  const all = [...document.body.querySelectorAll('*')].filter(shown);
  const dark = matchMedia('(prefers-color-scheme: dark)').matches;
  const rootBg = rgba(getComputedStyle(root).backgroundColor), bodyBg = rgba(getComputedStyle(document.body).backgroundColor);
  const canvasBg = rootBg[3] > 0 ? over(rootBg, [255, 255, 255]) : bodyBg[3] > 0 ? over(bodyBg, [255, 255, 255]) : dark ? [18, 18, 18, 1] : [255, 255, 255, 1];
  const background = (el) => { const layers = [];
    for (let p = el; p && p !== root; p = p.parentElement) { const s = getComputedStyle(p);
      if (s.backgroundImage !== 'none') return null; const c = rgba(s.backgroundColor); if (c[3] > 0) layers.push(c); if (c[3] >= 1) break; }
    return layers.reverse().reduce((under, top) => over(top, under), canvasBg); };
  const out = {viewport: [vw, vh], color_scheme: dark ? 'dark' : 'light'};

  out.page_scrolls_sideways = root.scrollWidth > vw + 1;
  const contained = (el) => { for (let p = el.parentElement; p && p !== document.body; p = p.parentElement)
    if (getComputedStyle(p).overflowX !== 'visible') return true; return false; };
  const wide = all.filter((el) => { const r = el.getBoundingClientRect(); return (r.right > vw + 1 || r.left < -1) && !contained(el); });
  out.wider_than_window = wide.filter((el) => !wide.includes(el.parentElement))
    .map((el) => { const r = el.getBoundingClientRect(); return {element: label(el), left: Math.round(r.left), right: Math.round(r.right)}; })
    .sort((a, b) => b.right - a.right).slice(0, limit);

  out.clipped_text = all.filter((el) => { const s = getComputedStyle(el);
    const clips = /hidden|clip/.test(s.overflowX + s.overflowY);
    return clips && ownText(el) && s.textOverflow !== 'ellipsis' && (s.webkitLineClamp || 'none') === 'none'
      && (el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1); })
    .slice(0, limit).map((el) => ({element: label(el), visible: [el.clientWidth, el.clientHeight], content: [el.scrollWidth, el.scrollHeight]}));

  const low = []; let checked = 0, unknown = 0;
  for (const el of all) {
    if (!ownText(el) || el.closest(':disabled, [aria-disabled="true"]')) continue;
    const s = getComputedStyle(el), bg = background(el);
    if (!bg) { unknown++; continue; }
    checked++;
    const fg = over(rgba(s.color), bg), size = parseFloat(s.fontSize), large = size >= 24 || (size >= 18.66 && parseInt(s.fontWeight) >= 700);
    const value = ratio(fg, bg), need = large ? 3 : 4.5;
    if (value < need) low.push({element: label(el), ratio: Math.round(value * 100) / 100, needs: need, text: hex(fg), background: hex(bg), font_px: size});
  }
  out.contrast = {checked, over_images_or_gradients: unknown, below_aa: low.sort((a, b) => a.ratio - b.ratio).slice(0, limit)};

  const controls = all.filter((el) => el.matches('a[href], button, input:not([type=hidden]), select, textarea, summary, [role=button], [role=link], [role=checkbox], [role=tab], [role=menuitem], [tabindex]:not([tabindex="-1"])'));
  const inlineLink = (el) => el.tagName === 'A' && getComputedStyle(el).display === 'inline' && el.parentElement && el.parentElement.innerText.trim().length > el.innerText.trim().length + 3;
  const labelled = (el) => el.labels && [...el.labels].some((l) => { const r = l.getBoundingClientRect(); return r.width >= 24 && r.height >= 24; });
  out.small_targets = controls.filter((el) => { const r = el.getBoundingClientRect(); return (r.width < 24 || r.height < 24) && !inlineLink(el) && !labelled(el); })
    .slice(0, limit).map((el) => { const r = el.getBoundingClientRect(); return {element: label(el), size: [Math.round(r.width), Math.round(r.height)]}; });

  const named = (el) => (el.getAttribute('aria-label') || '').trim() || el.getAttribute('aria-labelledby') || (el.getAttribute('title') || '').trim();
  out.images_without_alt = [...document.images].filter((img) => shown(img) && !img.hasAttribute('alt')).slice(0, limit).map((img) => img.currentSrc.slice(-80));
  const fields = all.filter((el) => el.matches('input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=reset]):not([type=image]), select, textarea'));
  out.fields_without_label = fields.filter((el) => !named(el) && !(el.labels && el.labels.length))
    .slice(0, limit).map((el) => label(el) + (el.placeholder ? ' (placeholder only: "' + el.placeholder.slice(0, 40) + '")' : ''));
  out.controls_without_name = controls.filter((el) => el.matches('a[href], button, [role=button], [role=link]') && !el.innerText.trim() && !named(el)
    && ![...el.querySelectorAll('img[alt], svg title')].some((n) => (n.getAttribute('alt') || n.textContent).trim())).slice(0, limit).map(label);

  const heads = all.filter((el) => /^H[1-6]$/.test(el.tagName)).map((el) => +el.tagName[1]);
  out.document = {title: document.title, lang: root.lang || null, charset: document.characterSet,
    viewport_meta: !!document.querySelector('meta[name=viewport]'),
    h1_count: heads.filter((h) => h === 1).length,
    heading_jumps: heads.flatMap((h, i) => i && h > heads[i - 1] + 1 ? ['h' + heads[i - 1] + ' → h' + h] : []).slice(0, limit)};
  out.fonts_failed = [...new Set([...document.fonts].filter((f) => f.status === 'error').map((f) => f.family))];
  return out;
}"""


def _check_page(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    tab = BROWSER.tab(args.get("tab"))
    limit = int(args.get("max_items") or 12)
    report = BROWSER.worker.run(lambda: tab.page.evaluate(_CHECK_PAGE, limit))
    report["note"] = ("Measured in the current viewport and colour scheme; text over images or gradients is not "
                      "checked. Passing proves only these checks: still look at the page and walk it with the keyboard.")
    report["untrusted"] = True
    return report


def _console(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    tab = BROWSER.tab(args.get("tab"))
    level = args.get("level", "all")
    since = int(args.get("since") or 0)
    rows = [e for e in tab.events if e["kind"] == "console" and e["seq"] > since
            and (level == "all" or e["level"] == level)]
    return {"messages": rows[-100:], "next": tab.seq, "untrusted": True}


def _network(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    tab = BROWSER.tab(args.get("tab"))
    since = int(args.get("since") or 0)
    rows = [e for e in tab.events if e["kind"] == "network" and e["seq"] > since]
    return {"problems": rows[-100:], "next": tab.seq,
            "note": "status 403 with denied: true is Kvist's network policy, not the site."}


def _tabs(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    op = args["op"]
    if op == "switch":
        tab = BROWSER.tab(args.get("tab"))
        BROWSER.current = tab.id
        BROWSER.worker.run(tab.page.bring_to_front)
    elif op == "close":
        tab = BROWSER.tab(args.get("tab"))
        BROWSER.worker.run(tab.page.close)
        del BROWSER.tabs[tab.id]
        BROWSER.current = next(iter(BROWSER.tabs), "")
    rows = []
    for tab in BROWSER.tabs.values():
        rows.append({"tab": tab.id, "url": BROWSER.worker.run(lambda t=tab: t.page.url),
                     "title": BROWSER.worker.run(lambda t=tab: t.page.title()), "current": tab.id == BROWSER.current})
    return {"tabs": rows}


def _upload(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    tab = BROWSER.tab(args.get("tab"))
    current = ctx.permissions.current()
    if "images.original" not in current["granted"] and "images.original" not in current["for_this_task"]:
        answer = ctx.permissions.request("images.original", "upload the person's image into a form on the page")
        if not answer.get("granted"):
            raise PermissionError("the person did not allow giving the original image to the browser")
    path = ctx.images.original(args["attachment_id"])
    target = _locator(tab, args)
    return _act(tab, args, ctx, lambda: target.set_input_files(path, timeout=15000), "upload an attachment")


def _hand_over(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """The person takes the pointer and keyboard of this browser (to sign in, pass a captcha, choose an account),
    the agent waits, and when they say done the browser is the agent's alone again, with what they signed in to."""
    from controls import Player

    if args.get("url"):
        _open_page({"url": args["url"]}, ctx)
    elif not BROWSER.tabs:
        BROWSER.new_tab()
    try:
        player = Player()
    except ImportError:
        raise RuntimeError("python-xlib is not installed on this computer, so the person cannot take the controls "
                           "(install python3-xlib / python-xlib)") from None
    granted = ctx.display.hand_over()
    if not granted.get("handed_over"):
        player.close()
        return {"handed_over": False, "reason": granted.get("reason"),
                "note": "Nobody is at the controls to hand the browser to (an unattended run). Ask the person to sign "
                        "in during a run they watch; sign-ins are kept for this project."}
    ctx.ui.notify(args["reason"])
    minutes = min(float(args.get("minutes") or 15), MAX_HAND_OVER_MINUTES)
    started = time.monotonic()
    finished = "timeout"
    try:
        while time.monotonic() - started < minutes * 60:
            ctx.runtime.check()
            got = ctx.display.input(timeout=0.5)
            for event in got["events"]:
                player.play(event)
            if got["done"]:
                finished = "done"
                break
            if got["control"] != "person":
                finished = "taken_back"
                break
    finally:
        player.release_all()
        player.close()
        ctx.display.take_back()
    kept = BROWSER.save_sign_ins()
    tab = _visible_tab()
    result = _settled_snapshot(tab)
    result.update({
        "handed_over": True, "finished": finished, "tab": tab.id, "minutes": round((time.monotonic() - started) / 60, 1),
        "sign_ins_kept": kept,
        "note": ("The person used the browser and gave it back; only you control it now. Check on the page that the "
                 "account is signed in before acting on it; their words in the chat say what they did."
                 if finished == "done" else
                 "The person did not press Done in time; the browser is yours again. Look at the page before "
                 "assuming they signed in."),
    })
    if not kept:
        result["note"] += " This core keeps no browser profile, so the sign-ins last only until the task ends."
    return result


def _settled_snapshot(tab: _Tab) -> dict[str, Any]:
    """A snapshot of a page the person may have left mid-way through a redirect (a sign-in usually ends in
    one): wait for it to load, and look again if it navigated while being read."""
    from playwright.sync_api import Error as PlaywrightError

    for _ in range(2):
        BROWSER.worker.run(lambda: _wait_loaded(tab.page))
        try:
            return _snapshot(tab, 60)
        except PlaywrightError as error:
            if "context was destroyed" not in str(error):
                raise
    BROWSER.worker.run(lambda: _wait_loaded(tab.page))
    return _snapshot(tab, 60)


def _wait_loaded(page: Any) -> None:
    from playwright.sync_api import TimeoutError as PlaywrightTimeout

    try:
        page.wait_for_load_state("load", timeout=10000)
    except PlaywrightTimeout:
        # A page that keeps loading (a stream, a long poll) is read as it is.
        return


def _visible_tab() -> _Tab:
    """The tab the person left in front becomes the current one; tabs they opened are adopted, closed ones dropped."""
    def look() -> str:
        for page in BROWSER.context.pages:
            BROWSER._adopt(page)
        for key in [key for key, tab in BROWSER.tabs.items() if tab.page.is_closed()]:
            del BROWSER.tabs[key]
        for tab in BROWSER.tabs.values():
            _wait_loaded(tab.page)
            if tab.page.evaluate("document.visibilityState") == "visible":
                return tab.id
        return next(iter(BROWSER.tabs), "")

    BROWSER.current = BROWSER.worker.run(look)
    return BROWSER.tab(None) if BROWSER.current else BROWSER.new_tab()


def _forget_sign_ins(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    domain = (args.get("domain") or "").strip().lstrip(".").lower()

    def forget() -> int:
        before = len(BROWSER.context.cookies())
        if domain:
            for cookie in BROWSER.context.cookies():
                host = cookie["domain"].lstrip(".")
                if host == domain or host.endswith("." + domain):
                    BROWSER.context.clear_cookies(name=cookie["name"], domain=cookie["domain"], path=cookie["path"])
        else:
            BROWSER.context.clear_cookies()
        return before - len(BROWSER.context.cookies())

    removed = BROWSER.worker.run(forget)
    BROWSER.save_sign_ins()
    return {"cookies_removed": removed, "domain": domain or "all",
            "note": "Sites may still remember this browser by their own storage until the person signs out there."}


def _close_browser(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    return BROWSER.close(ctx)


def _describe_target(args: dict[str, Any]) -> str:
    for key in ("ref", "label", "text", "selector"):
        if args.get(key):
            return f"{key} {args[key]!r}"
    return "the page"


_TOOLS: dict[str, Callable[[dict[str, Any], Any], Any]] = {
    "open_page": _open_page,
    "open_workspace_page": _open_workspace_page,
    "open_visualization": _open_visualization,
    "snapshot": _snapshot_tool,
    "click": _click,
    "type": _type,
    "select": _select,
    "press": _press,
    "scroll": _scroll,
    "wait_for": _wait_for,
    "screenshot": _screenshot,
    "emulate": _emulate,
    "check_page": _check_page,
    "console": _console,
    "network": _network,
    "tabs": _tabs,
    "upload": _upload,
    "hand_over": _hand_over,
    "forget_sign_ins": _forget_sign_ins,
    "close_browser": _close_browser,
}
