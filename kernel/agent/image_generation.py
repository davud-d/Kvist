# -*- coding: utf-8 -*-
"""``generate_image``: a picture from an image model, saved into the workspace.

Which models draw: what ``/image-model`` chose (any provider on the OpenAI
images endpoint, ``choose`` below), otherwise the session provider's built-in
image models from ``catalog.json`` (``image_models``). Without either there is
no tool. The model gives a description and a name without extension; the file
type is whatever the provider returned, read from the bytes. Models listed in
``animated_image_models`` can also draw an animated GIF.
"""
from __future__ import annotations

import base64
import binascii
import io
import itertools
import mimetypes
import threading
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import Any

from kernel.lazy import lazy_import

openai = lazy_import("openai")
httpx = lazy_import("httpx")

from kernel.agent.agent_state import RunCancelled
from kernel.agent.cancellable_call import call_cancellable
from kernel.agent.metered import report_usage
from kernel.llm.catalog import CATALOG
from kernel.plan.end_session import _ALLOWED_ACTIONS_LINE_RE, _append_to_section
from kernel.sandbox.executor import ExecutorError
from kernel.sandbox.redaction import quote_outside_text, redact_text

ACTION = "generate_image"
# Image models run for tens of seconds; the chat timeout would cut them off.
MIN_TIMEOUT_SECONDS = 300.0
_ROLES = frozenset({"coder", "devops", "universal"})
_PROMPT_FILE = Path(__file__).parent.parent / "prompts" / "system" / "generate_image.txt"
_KNOWN_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif"})
# Each picture is paid for; a model that fires off many at once spends the person's money in one breath.
MAX_RUNNING = 3
# The OpenAI images endpoint's GIF bounds.
MIN_FRAMES, MAX_FRAMES, MIN_FRAME_MS = 2, 16, 20
_ANIMATED_MODELS = frozenset(CATALOG["animated_image_models"]["models"])
# A provider that answers with a link instead of the bytes: the picture is fetched, up to this size.
_MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024
_PREVIEW_SIDE = 640
# An animated preview carries every frame, so it is kept smaller.
_ANIMATED_PREVIEW_SIDE = 320


class ImageError(Exception):
    """A failure the model can read and act on (another name, a clearer prompt)."""


@dataclass(frozen=True, slots=True)
class ImageModel:
    model: str
    # Empty: the provider's own address. OpenCode serves pictures on other APIs than its chat.
    base_url: str = ""

    @property
    def animates(self) -> bool:
        return self.model.rsplit("/", 1)[-1] in _ANIMATED_MODELS


@dataclass(frozen=True, slots=True)
class ImageSetup:
    provider: str
    standard: ImageModel
    high_quality: ImageModel | None = None

    @property
    def animates(self) -> bool:
        return any(model.animates for model in self._models())

    def pick(self, high_quality: bool, animated: bool) -> ImageModel:
        """The asked-for quality, unless only the other model can animate."""
        preferred = self.high_quality if high_quality and self.high_quality else self.standard
        if animated and not preferred.animates:
            return next((model for model in self._models() if model.animates), preferred)
        return preferred

    def _models(self) -> tuple[ImageModel, ...]:
        return (self.standard,) if self.high_quality is None else (self.standard, self.high_quality)


def builtin_models(provider: str) -> ImageSetup | None:
    """The provider's built-in image models from the catalog, if it has any."""
    entry = CATALOG["image_models"].get(provider)
    if not isinstance(entry, dict):
        return None
    high = entry.get("high_quality")
    return ImageSetup(provider, ImageModel(**entry["standard"]), ImageModel(**high) if high else None)


def setup_for(provider: str, choice: tuple[str, str] | None) -> ImageSetup | None:
    """What draws in a session on ``provider`` given the /image-model choice (None: nothing chosen)."""
    from kernel.config.user_config import IMAGE_MODEL_OFF

    if choice is None:
        return builtin_models(provider)
    chosen_provider, model = choice
    if chosen_provider == IMAGE_MODEL_OFF:
        return None
    builtin = builtin_models(chosen_provider)
    if not model:
        return builtin
    # A built-in model picked by name still needs the address it is served at.
    known = {entry.model: entry for entry in (builtin._models() if builtin else ())}
    return ImageSetup(chosen_provider, known.get(model, ImageModel(model)))


def available(agent: Any, role: str) -> bool:
    """The tool exists for the main agent of a session with image models, in a role that may write files."""
    return role in _ROLES and not agent.is_helper and agent.images.setup(agent) is not None


def with_tool_in_prompt(role_prompt: str, setup: ImageSetup) -> str:
    """The role prompt with generate_image in ALLOWED ACTIONS, its block, and its schema line.

    The block's lines about high_quality and animated are kept only where the models can do that.
    """
    listed = _ALLOWED_ACTIONS_LINE_RE.sub(
        lambda match: f"{match.group(1)}{match.group(2).rstrip().rstrip('.')}, {ACTION}.",
        role_prompt,
        count=1,
    )
    offered = _optional_arguments(setup)
    lines = _PROMPT_FILE.read_text(encoding="utf-8").strip().splitlines()
    block = "\n".join(
        line for line in lines
        if not any(line.startswith(f"{name}:") for name in ("high_quality", "animated") if name not in offered)
    )
    with_block = _append_to_section(listed, "allowed actions", block)
    return with_block.replace("\n\nno extra keys", f"\n{_schema_line(offered)}\n\nno extra keys", 1)


def tool_definition_for(definition: dict[str, Any], setup: ImageSetup) -> dict[str, Any]:
    """The native tool without the arguments these models cannot honour."""
    offered = _optional_arguments(setup)
    parameters = definition["function"]["parameters"]
    properties = {
        name: spec for name, spec in parameters["properties"].items()
        if name not in (*_OPTIONAL_ARGUMENTS, *_ANIMATION_ARGUMENTS) or name in offered
    }
    return {**definition, "function": {**definition["function"], "parameters": {**parameters, "properties": properties}}}


_OPTIONAL_ARGUMENTS = {
    "high_quality": '"high_quality": false',
    "animated": '"animated": false, "frames": 9, "frame_ms": 200',
}
_ANIMATION_ARGUMENTS = ("frames", "frame_ms")


def _optional_arguments(setup: ImageSetup) -> set[str]:
    offered: set[str] = set()
    if setup.high_quality is not None:
        offered.add("high_quality")
    if setup.animates:
        offered.update({"animated", *_ANIMATION_ARGUMENTS})
    return offered


def _schema_line(offered: set[str]) -> str:
    fields = ['"prompt": "<str>"', '"path": "<str, no extension>"']
    fields += [text for name, text in _OPTIONAL_ARGUMENTS.items() if name in offered]
    return f"generate_image: {{{', '.join(fields)}}}"


class ImageJobs:
    """Pictures being drawn while the agent works on: the monitor of this tool.

    ``start`` returns at once; a thread draws and saves the picture, tells the
    frontend, and leaves a notice the model reads at its next step. Like a
    background command it can end on its own, which wakes an idle agent.
    It also holds the /image-model choice (read once) and the clients of other providers.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._ids = itertools.count(1)
        self._running: set[str] = set()
        self._notices: list[str] = []
        self._choice: tuple[str, str] | None = None
        self._choice_read = False
        self._clients: dict[tuple[str, str], Any] = {}

    def setup(self, agent: Any) -> ImageSetup | None:
        if not self._choice_read:
            from kernel.config.user_config import get_saved_image_model

            self._choice, self._choice_read = get_saved_image_model(), True
        return setup_for(agent.config.provider, self._choice)

    def choose(self, choice: tuple[str, str] | None) -> None:
        """Take a new /image-model choice in this session (it is saved by the caller)."""
        with self._lock:
            self._choice, self._choice_read = choice, True
            self._clients.clear()

    def client(self, agent: Any, provider: str, base_url: str) -> Any:
        if provider == agent.config.provider and not base_url:
            return agent.client
        key = (provider, base_url)
        with self._lock:
            if key not in self._clients:
                self._clients[key] = _provider_client(provider, base_url)
            return self._clients[key]

    def start(self, agent: Any, prompt: str, name: str, request: _Request) -> dict[str, Any]:
        with self._lock:
            if len(self._running) >= MAX_RUNNING:
                raise ImageError(f"{MAX_RUNNING} pictures are already being drawn; wait for one to finish.")
            image_id = f"img_{next(self._ids)}"
            self._running.add(image_id)
            cancel = self._cancel
        _announce(agent, {"image_id": image_id, "state": "generating", "name": Path(name).name, "prompt": prompt})
        threading.Thread(
            target=self._draw, args=(agent, image_id, prompt, name, request, cancel), daemon=True, name="kvist-image"
        ).start()
        return {
            "image_id": image_id,
            "status": "drawing",
            "note": "The picture is being drawn in the background, usually 10 to 120 seconds, and you are woken with a note "
                    "when it is ready or has failed. So do not poll for it (no wait, no listing of folders). Either carry on "
                    "with other work, or end the turn with an ordinary final answer saying you will report when it is ready. "
                    "Do not mark that answer incomplete: an incomplete answer stops the task, and a stopped task is not woken, "
                    "so the picture would arrive to nobody until the person writes again.",
        }

    def _draw(self, agent: Any, image_id: str, prompt: str, name: str, request: _Request, cancel: threading.Event) -> None:
        began = time.monotonic()
        try:
            saved = draw_now(agent, prompt, name, request, cancel)["path"]
        except RunCancelled:
            notice = None
        except ImageError as error:
            _announce(agent, {"image_id": image_id, "state": "failed", "name": Path(name).name, "error": str(error)})
            notice = f"- the picture {name!r} was not made: {quote_outside_text(error)}"
        else:
            notice = (f"- {saved} is ready ({request.model.model}, {time.monotonic() - began:.0f} s). "
                      "Read it with read_file to see it.")
        with self._lock:
            self._running.discard(image_id)
            if notice is not None:
                self._notices.append(notice)
        if notice is not None:
            agent._background_finished()

    def has_notice(self) -> bool:
        with self._lock:
            return bool(self._notices)

    def take_notices(self) -> str:
        with self._lock:
            notices, self._notices = self._notices, []
        return "Images:\n" + "\n".join(notices) if notices else ""

    def stop_all(self) -> list[str]:
        """Give up the pictures still being drawn (a stop, a new session); their results are dropped."""
        with self._lock:
            stopped = sorted(self._running)
            self._running.clear()
            self._notices.clear()
        self._cancel.set()
        self._cancel = threading.Event()
        return stopped


@dataclass(frozen=True, slots=True)
class _Request:
    provider: str
    model: ImageModel
    # None: a still picture.
    animation: tuple[int, int] | None = None


def generate(agent: Any, args: dict[str, Any]) -> dict[str, Any]:
    setup = agent.images.setup(agent)
    if setup is None:
        raise ImageError("No image model is set up any more; the person can choose one with /image-model.")
    request = _request(setup, args)
    prompt, name = str(args["prompt"]), str(args["path"])
    if agent.wake_listener is None:
        # Nothing can wake the agent in this interface, so it waits for the picture.
        return draw_now(agent, prompt, name, request, agent._cancel_event)
    return agent.images.start(agent, prompt, name, request)


def _request(setup: ImageSetup, args: dict[str, Any]) -> _Request:
    animated = bool(args.get("animated"))
    model = setup.pick(bool(args.get("high_quality")), animated)
    if not animated:
        return _Request(setup.provider, model)
    if not model.animates:
        raise ImageError(f"{model.model} cannot draw an animated GIF; draw a still picture instead.")
    frames = int(args.get("frames", 9))
    frame_ms = int(args.get("frame_ms", 200))
    if not MIN_FRAMES <= frames <= MAX_FRAMES:
        raise ImageError(f"frames must be {MIN_FRAMES} to {MAX_FRAMES}.")
    if frame_ms < MIN_FRAME_MS:
        raise ImageError(f"frame_ms must be at least {MIN_FRAME_MS}.")
    return _Request(setup.provider, model, (frames, frame_ms))


def draw_now(agent: Any, prompt: str, name: str, request: _Request, cancel: threading.Event) -> dict[str, Any]:
    data = _request_image(agent, request, prompt, cancel)
    suffix = _suffix(data)
    path = _with_suffix(name, suffix)
    try:
        saved = agent.executor.create_binary_file(path, data)
    except ExecutorError as error:
        raise ImageError(str(error)) from error
    _show(agent, saved, suffix, prompt, data)
    result: dict[str, Any] = {"path": saved, "bytes_written": len(data), "model": request.model.model}
    if request.animation is not None:
        result["frames"] = _frame_count(data)
    return result


def _request_image(agent: Any, request: _Request, prompt: str, cancel: threading.Event) -> bytes:
    model = request.model.model
    timeout = max(float(agent.config.api_timeout), MIN_TIMEOUT_SECONDS)
    client = agent.images.client(agent, request.provider, request.model.base_url)
    extra: dict[str, Any] = {}
    if request.animation is not None:
        frames, frame_ms = request.animation
        # Sent as extra body: an older SDK does not know the GIF arguments yet.
        extra["extra_body"] = {"output_format": "gif", "frame_count": frames, "frame_duration_ms": frame_ms}
    started = time.monotonic()
    try:
        response = call_cancellable(
            cancel,
            lambda: client.images.generate(model=model, prompt=prompt, n=1, timeout=timeout, **extra),
        )
    except openai.OpenAIError as error:
        raise ImageError(f"{model} did not produce a picture: {redact_text(str(error))}") from error
    _count_picture(agent, model, prompt, response, time.monotonic() - started)
    # A reply that lands in the same instant as a stop is still a stopped picture.
    if cancel.is_set():
        raise RunCancelled
    picture = response.data[0] if response.data else None
    encoded = getattr(picture, "b64_json", None)
    if encoded:
        try:
            return base64.b64decode(encoded, validate=True)
        except binascii.Error as error:
            raise ImageError(f"{model} returned a damaged picture.") from error
    url = getattr(picture, "url", None)
    if url:
        return call_cancellable(cancel, lambda: _download(model, url, timeout))
    raise ImageError(f"{model} answered without a picture; try another description.")


def _count_picture(agent: Any, model: str, prompt: str, response: Any, seconds: float) -> None:
    """One picture in the session's spend. The images API names its counts differently from a chat's, and a
    provider that sends none leaves a call without a price: the total then reads as approximate."""
    usage = getattr(response, "usage", None)
    counts = SimpleNamespace(prompt_tokens=getattr(usage, "input_tokens", None),
                             completion_tokens=getattr(usage, "output_tokens", None))
    report_usage(agent, "image", model, [{"content": prompt}], usage=counts, text="", seconds=seconds)


def _download(model: str, url: str, timeout: float) -> bytes:
    """The picture behind the link some providers answer with (Together, DeepInfra and others by default)."""
    try:
        with httpx.stream("GET", url, timeout=timeout, follow_redirects=True) as response:
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_bytes():
                data += chunk
                if len(data) > _MAX_DOWNLOAD_BYTES:
                    raise ImageError(f"{model}'s picture is larger than {_MAX_DOWNLOAD_BYTES // (1024 * 1024)} MiB.")
            return bytes(data)
    except httpx.HTTPError as error:
        raise ImageError(f"{model}'s picture could not be fetched: {redact_text(str(error))}") from error


def _provider_client(provider: str, base_url: str) -> Any:
    """An OpenAI-compatible client of another provider than the session's, from its saved key."""
    from kernel.config.user_config import ensure_provider_credentials
    from kernel.llm.llm_clients import create_llm_client, required_secret_keys_for_provider
    from kernel.llm.provider_registry import MANUAL_OPENAI_PROVIDERS

    try:
        credentials = ensure_provider_credentials(
            provider=provider,
            validation_model="",
            required_keys=required_secret_keys_for_provider(provider, []),
            skip_validation=True,
            # Nobody is asked here: a missing key is an error the model reports.
            prompt_secret_fn=lambda _label: "",
        )
        if base_url:
            credentials[MANUAL_OPENAI_PROVIDERS[provider]["base_url_key"]] = base_url
        client = create_llm_client(provider, credentials)
    except RuntimeError as error:
        raise ImageError(f"The image provider is not usable: {redact_text(str(error))}") from error
    if not hasattr(client, "images"):
        raise ImageError("The chosen image provider does not serve the OpenAI images endpoint; choose another with /image-model.")
    return client


def _suffix(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    raise ImageError("The provider returned data that is not a PNG, JPEG, WebP or GIF picture.")


def _with_suffix(path: str, suffix: str) -> str:
    """The name the model gave, with the real extension in place of any it guessed."""
    given = PurePosixPath(path)
    if given.suffix.lower() in _KNOWN_SUFFIXES:
        given = given.with_suffix("")
    return f"{given}{suffix}"


def _frame_count(data: bytes) -> int:
    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(io.BytesIO(data)) as image:
            return int(getattr(image, "n_frames", 1))
    except (OSError, UnidentifiedImageError):
        return 1


def _announce(agent: Any, payload: dict[str, Any]) -> None:
    """Tell a frontend a picture is being drawn or failed (live only; the finished one is an artifact event)."""
    printer = getattr(agent._ui, "print_image_job", None)
    if printer is not None:
        printer(payload)


def _show(agent: Any, relative_path: str, suffix: str, prompt: str, data: bytes) -> None:
    """Hand the picture to a frontend that can display it (Glass puts it beside the chat, a GUI in the thread)."""
    printer = getattr(agent._ui, "print_artifact", None)
    if printer is None:
        return
    payload = {
        "skill": "image",
        "name": Path(relative_path).name,
        "mime": mimetypes.guess_type(f"x{suffix}")[0] or "image/png",
        "path": str(Path(agent.executor.workspace) / relative_path),
        "caption": prompt,
    }
    preview = _preview(data)
    if preview:
        payload["preview"] = preview
    printer(payload)


def _preview(data: bytes) -> str:
    """A small copy as a data URL: an animated GIF stays animated, anything else becomes a JPEG."""
    from PIL import Image, ImageSequence, UnidentifiedImageError

    output = io.BytesIO()
    try:
        with Image.open(io.BytesIO(data)) as image:
            if getattr(image, "n_frames", 1) > 1:
                frames, durations = [], []
                for frame in ImageSequence.Iterator(image):
                    durations.append(int(frame.info.get("duration", 100)))
                    small = frame.convert("RGBA")
                    small.thumbnail((_ANIMATED_PREVIEW_SIDE, _ANIMATED_PREVIEW_SIDE))
                    frames.append(small)
                frames[0].save(output, format="GIF", save_all=True, append_images=frames[1:],
                               duration=durations, loop=0, disposal=2)
                mime = "image/gif"
            else:
                still = image.convert("RGB")
                still.thumbnail((_PREVIEW_SIDE, _PREVIEW_SIDE))
                still.save(output, format="JPEG", quality=80)
                mime = "image/jpeg"
    except (OSError, UnidentifiedImageError):
        return ""
    return f"data:{mime};base64," + base64.b64encode(output.getvalue()).decode("ascii")
