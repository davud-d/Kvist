# -*- coding: utf-8 -*-
from __future__ import annotations

import getpass
import os
from dataclasses import dataclass
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal


from kernel.lazy import lazy_import
from kernel.llm.catalog import CATALOG
from kernel.session.durable_json import (
    JsonStorageCorruptError,
    JsonStorageError,
    read_json_object,
    resolve_boundary,
    update_json_object,
    write_json_object,
)
from kernel.llm.llm_clients import (
    FREEFLOW_PROVIDER, OPENAI_PROVIDER, OMNIROUTE_PROVIDER, OPENROUTER_PROVIDER,
    ANTHROPIC_PROVIDER, DEEPSEEK_PROVIDER, MANUAL_OPENAI_PROVIDERS,
    CUSTOM_PROVIDER_PREFIX, is_custom_provider, extract_custom_provider_name,
    normalize_provider, OpenAI,
)

openai = lazy_import("openai")

USER_CONFIG_DIRNAME = ".kvist"
USER_CONFIG_FILENAME = "config.json"
USER_CONFIG_KEY = "openai_api_key"
LEGACY_USER_CONFIG_KEY = "OPENAI_API_KEY"
USER_CONFIG_KEYS = (USER_CONFIG_KEY, LEGACY_USER_CONFIG_KEY)
LLM_PROVIDER_KEY = "llm_provider"
LLM_MODELS_KEY = "llm_models"
ROLE_SELECTION_KEY = "role_selection"
REASONING_EFFORT_KEY = "reasoning_effort"
REASONING_EFFORT_ENV = "KVIST_REASONING_EFFORT"
EDIT_MODE_KEY = "edit_mode"
EDIT_MODES = ("manual", "accept_edits")
TITLE_MODEL_KEY = "title_model"
COMPACT_MODEL_KEY = "compact_model"
API_SETTINGS_KEY = "api_settings"
DEFAULT_LLM_PROVIDER = OPENAI_PROVIDER
FALLBACK_LLM_PROVIDER = FREEFLOW_PROVIDER
GEMINI_API_KEY_KEY = "gemini_api_key"
GROQ_API_KEY_KEY = "groq_api_key"
OMNIROUTE_API_KEY_KEY = "omniroute_api_key"
OMNIROUTE_BASE_URL_KEY = "omniroute_base_url"
OMNIROUTE_HEADERS_KEY = "omniroute_headers"
OPENROUTER_API_KEY_KEY = "openrouter_api_key"
OPENROUTER_BASE_URL_KEY = "openrouter_base_url"
ANTHROPIC_API_KEY_KEY = "anthropic_api_key"
ANTHROPIC_BASE_URL_KEY = "anthropic_base_url"
DEEPSEEK_API_KEY_KEY = "deepseek_api_key"
DEEPSEEK_BASE_URL_KEY = "deepseek_base_url"
CUSTOM_PROVIDERS_KEY = "custom_providers"
WEB_SEARCH_PROVIDER_KEY = "web_search_provider"
TAVILY_API_KEY_KEY = "tavily_api_key"
BRAVE_API_KEY_KEY = "brave_search_api_key"
SEARXNG_BASE_URL_KEY = "searxng_base_url"
EXA_API_KEY_KEY = "exa_api_key"
GEMINI_SEARCH_API_KEY_KEY = "gemini_search_api_key"
WEB_SEARCH_PROVIDERS = ("auto", "tavily", "brave", "exa", "gemini", "searxng")

# Config key -> the environment variables that supply it, and the name a person
# is shown for each secret (catalog.json); every manual-tier provider adds its own.
_ENV_KEY_ALIASES: dict[str, tuple[str, ...]] = {key: tuple(names) for key, names in CATALOG["secret_env"].items()}
_SECRET_LABELS: dict[str, str] = dict(CATALOG["secret_labels"])
for _manual_config in MANUAL_OPENAI_PROVIDERS.values():
    _ENV_KEY_ALIASES[_manual_config["api_key_key"]] = (_manual_config["api_key_key"].upper(),)
    _ENV_KEY_ALIASES[_manual_config["base_url_key"]] = (_manual_config["base_url_key"].upper(),)
    _SECRET_LABELS[_manual_config["api_key_key"]] = f"{_manual_config['label']} API key"
del _manual_config

StyleType = Literal["chat", "agents"]

STYLES_KEY = "styles"
IMAGE_MODEL_KEY = "image_model"
# The name or nickname /name saved, and optionally the grammatical form to address the person with.
PERSON_KEY = "person"
IMAGE_MODEL_OFF = "off"
DEFAULT_STYLE = "Default"
# An agent style name here overrides the saved one; Kvist Cloud starts every task with it set.
STYLE_ENV = "KVIST_STYLE"

# One-line summaries shown in the `/style` picker. The keys are the agent style
# names; each one has a prompt file under prompts/styles/agents/.
_STYLE_DESCRIPTIONS = {
    "Default": "Does what was asked. Answers for everything it touched, and nothing else.",
    "Senior-dev": "Does what the result needs, not only what was asked. Never makes a point of it.",
    "Friendly Developer": "The same work, but the person is never left alone with the result.",
    "Perfectionist": "Quality is part of the task, not a task for later. Pays in time.",
    "Paranoid": "An outage costs more than time spent checking. Looks before irreversible steps.",
    "Minimalist": "Every line is an obligation for years. Extends a task only toward deletion.",
    "Explainer": "A fix it cannot explain is no different from a wrong one. Finds the cause.",
    "Fast-and-dirty": "A prototype may be bad if it is honestly called one. Says so first.",
    "Architect": "A change that blurs the structure is negative even when the task is done.",
    "Done-for-you": "The work is handed over, often unattended. Carries it to a usable result on its own.",
}

# The one choice is the agent style; the chat style is derived from it here and
# nowhere else. Every value names a file under prompts/styles/chat/.
_CHAT_STYLE_FOR_AGENT_STYLE = {
    "Default": "Default",
    "Architect": "Default",
    "Senior-dev": "Honest",
    "Paranoid": "Honest",
    "Perfectionist": "Honest",
    "Friendly Developer": "Friendly",
    "Explainer": "Friendly",
    "Minimalist": "No-Friendly",
    "Fast-and-dirty": "Energetic",
    "Done-for-you": "Friendly",
}

# The system-prompt text for each style lives in its own file under
# prompts/styles/<chat|agents>/<slug>.txt (slug = style_slug(name)). A missing
# or empty file leaves the shared voice without that style's accent. Chat also
# receives the selected working style's HOW IT SOUNDS section, so styles that
# share a chat palette still retain their own emphasis.


def chat_style_for(agent_style: str) -> str:
    """The chat style that goes with an agent style name from `get_style_options`."""
    return _CHAT_STYLE_FOR_AGENT_STYLE[agent_style]


def style_slug(name: str) -> str:
    """Style name -> its prompt-file stem, e.g. 'Friendly Developer' -> 'friendly-developer'."""
    return name.strip().lower().replace(" ", "-")


def get_style_options() -> dict[str, str]:
    """Agent style name -> one-line description, for the `/style` picker.

    The line ends with the chat style the choice brings with it.
    """
    return {
        name: f"{description} Chat: {chat_style_for(name)}."
        for name, description in _STYLE_DESCRIPTIONS.items()
    }


def get_saved_style(style_type: StyleType, config_path: Path | None = None) -> str:
    """The saved agent style, or the chat style that goes with it.

    A known name in `KVIST_STYLE` wins over the file; an unknown one is ignored.
    Only `styles.agents` is read: a `styles.chat` left in the file by an older
    build is ignored. "Default" when nothing valid is set.
    """
    from_env = os.environ.get(STYLE_ENV, "").strip()
    if from_env in _STYLE_DESCRIPTIONS:
        return from_env if style_type == "agents" else chat_style_for(from_env)
    payload = load_user_config(config_path)
    styles = payload.get(STYLES_KEY)
    agent_style = DEFAULT_STYLE
    if isinstance(styles, dict):
        value = styles.get("agents")
        if isinstance(value, str) and value in _STYLE_DESCRIPTIONS:
            agent_style = value
    return agent_style if style_type == "agents" else chat_style_for(agent_style)

# A folder to keep the user config in instead of ~/.kvist. It exists so a first run can be tried
# without pretending to be someone else: replacing HOME also changes where the browser opened for
# the registration page looks for its profile and default-browser settings.
CONFIG_DIR_ENV = "KVIST_CONFIG_DIR"


def _override_config_path() -> Path | None:
    raw = os.environ.get(CONFIG_DIR_ENV, "").strip()
    return Path(raw).expanduser() / USER_CONFIG_FILENAME if raw else None


def get_user_config_path() -> Path:
    return _override_config_path() or Path.home() / USER_CONFIG_DIRNAME / USER_CONFIG_FILENAME


def config_sibling(filename: str) -> tuple[Path, Path]:
    """A file beside ``config.json`` and the storage boundary it must stay inside (the folder is not created)."""
    path, boundary = _config_path_and_boundary(None)
    return path.with_name(filename), boundary


def _config_path_and_boundary(config_path: Path | None) -> tuple[Path, Path]:
    if config_path is None:
        config_path = _override_config_path()
    if config_path is None:
        boundary = resolve_boundary(Path.home())
        return boundary / USER_CONFIG_DIRNAME / USER_CONFIG_FILENAME, boundary
    unresolved = Path(os.path.abspath(Path(config_path).expanduser()))
    ancestor = unresolved.parent
    while not ancestor.exists():
        if ancestor.parent == ancestor:
            raise RuntimeError("User config parent directory is unavailable.")
        ancestor = ancestor.parent
    if ancestor.is_symlink():
        # The config directory is itself a link, so it may point anywhere; the unresolved path is
        # handed to storage as it came, which refuses it instead of following the link.
        return unresolved, resolve_boundary(ancestor)
    # Storage compares the path with its resolved boundary, so the path is rebuilt on the resolved
    # ancestor. A link above the config directory (on macOS every temporary directory is under
    # /var, which links to /private/var) would otherwise read as a path outside its own directory.
    boundary = resolve_boundary(ancestor)
    return boundary / unresolved.relative_to(ancestor), boundary


def beside_user_config(name: str) -> tuple[Path, Path]:
    """A file kept in the config folder, and the storage boundary that goes with it."""
    path, boundary = _config_path_and_boundary(None)
    return path.with_name(name), boundary


# A core that serves someone else's frontend (kernel/ssh) works with that person's provider, key and models, and must
# never write them to this machine's disk. While they are held, those keys live here and nowhere else: reads take them
# from memory (whatever the file says about a provider is ignored), writes put them back into memory, and the file keeps
# exactly what it had for them.
_held_in_memory: dict[str, object] | None = None
# Where the held settings of a provider the core does not have yet come from: the frontend that lent the others.
_lender: Callable[[str], bool] | None = None
CHATGPT_OAUTH_KEY = "chatgpt_oauth"


def provider_key_is_secret_or_choice(key: str) -> bool:
    """The keys that say which provider is used and how to reach it."""
    return key in (LLM_PROVIDER_KEY, LLM_MODELS_KEY, CUSTOM_PROVIDERS_KEY, LEGACY_USER_CONFIG_KEY, CHATGPT_OAUTH_KEY) or key.endswith(
        ("_api_key", "_base_url")
    )


def hold_provider_in_memory(settings: dict[str, object]) -> None:
    global _held_in_memory
    _held_in_memory = {key: value for key, value in settings.items() if provider_key_is_secret_or_choice(key)}


def add_to_held(settings: dict[str, object]) -> None:
    """Add another provider's settings (or a renewed token) to what is held, keeping the provider that is in use."""
    global _held_in_memory
    if _held_in_memory is None:
        return
    held = dict(_held_in_memory)
    for key, value in settings.items():
        if not provider_key_is_secret_or_choice(key) or key == LLM_PROVIDER_KEY:
            continue
        if isinstance(value, dict) and isinstance(held.get(key), dict):
            value = _merged(held[key], value)
        held[key] = value
    _held_in_memory = held


def _merged(old: dict, new: dict) -> dict:
    """``new`` over ``old``, a level deeper for what is itself a table (models by provider, accounts by id)."""
    return {key: {**old[key], **value} if isinstance(value, dict) and isinstance(old.get(key), dict) else value for key, value in {**old, **new}.items()}


def set_credential_lender(lender: Callable[[str], bool] | None) -> None:
    global _lender
    _lender = lender


def provider_is_held_in_memory() -> bool:
    return _held_in_memory is not None


def _with_held(on_disk: dict[str, object]) -> dict[str, object]:
    if _held_in_memory is None:
        return on_disk
    kept = {key: value for key, value in on_disk.items() if not provider_key_is_secret_or_choice(key)}
    return {**kept, **_held_in_memory}


def _take_held_and_keep_the_rest(updated: dict[str, object], on_disk: dict[str, object]) -> dict[str, object]:
    """Put the provider keys of ``updated`` into memory; what goes to the file is its other keys and the file's own provider keys."""
    global _held_in_memory
    _held_in_memory = {key: value for key, value in updated.items() if provider_key_is_secret_or_choice(key)}
    own = {key: value for key, value in on_disk.items() if provider_key_is_secret_or_choice(key)}
    return {**{key: value for key, value in updated.items() if not provider_key_is_secret_or_choice(key)}, **own}


def load_user_config(config_path: Path | None = None) -> dict[str, object]:
    path, boundary = _config_path_and_boundary(config_path)
    try:
        return _with_held(
            read_json_object(
                path,
                boundary=boundary,
                empty_as_missing=True,
            )
        )
    except JsonStorageCorruptError as error:
        raise RuntimeError("User config is invalid.") from error
    except JsonStorageError as error:
        raise RuntimeError("Failed to read user config.") from error


def save_user_config(payload: dict[str, object], config_path: Path | None = None) -> None:
    if _held_in_memory is not None:
        _update_user_config(lambda _current: payload, config_path)
        return
    path, boundary = _config_path_and_boundary(config_path)
    try:
        write_json_object(path, payload, boundary=boundary)
    except JsonStorageError as error:
        raise RuntimeError("Failed to save user config.") from error


WEB_LOCAL_CONFIG_KEY = "web_local"


def get_web_local_config(config_path: Path | None = None) -> dict[str, object]:
    """Return the non-secret local-web settings from Kvist's global config."""
    value = load_user_config(config_path).get(WEB_LOCAL_CONFIG_KEY)
    return dict(value) if isinstance(value, dict) else {}


def save_web_local_config(
    value: dict[str, object], config_path: Path | None = None
) -> None:
    """Atomically replace local-web settings without touching core settings."""
    if not isinstance(value, dict):
        raise TypeError("Web configuration must be an object.")

    def update(payload: dict[str, object]) -> dict[str, object]:
        payload[WEB_LOCAL_CONFIG_KEY] = value
        return payload

    _update_user_config(update, config_path)


def _update_user_config(
    update: Callable[[dict[str, object]], dict[str, object]],
    config_path: Path | None = None,
) -> dict[str, object]:
    path, boundary = _config_path_and_boundary(config_path)

    def change(on_disk: dict[str, object]) -> dict[str, object]:
        if _held_in_memory is None:
            return update(on_disk)
        return _take_held_and_keep_the_rest(update(_with_held(on_disk)), on_disk)

    try:
        return update_json_object(
            path,
            change,
            boundary=boundary,
            empty_as_missing=True,
        )
    except JsonStorageCorruptError as error:
        raise RuntimeError(
            "User config is invalid; refusing to overwrite it."
        ) from error
    except JsonStorageError as error:
        raise RuntimeError("Failed to save user config.") from error


def load_api_key_or_bootstrap(validation_model: str) -> str:
    credentials = ensure_provider_credentials(
        provider=OPENAI_PROVIDER,
        validation_model=validation_model,
        required_keys=(USER_CONFIG_KEY,),
    )
    return credentials[USER_CONFIG_KEY]


def load_api_key(config_path: Path | None = None) -> str:
    payload = load_user_config(config_path)

    api_key = next(
        (
            value
            for key in USER_CONFIG_KEYS
            if isinstance((value := payload.get(key)), str) and value.strip()
        ),
        None,
    )
    if not isinstance(api_key, str) or not api_key.strip():
        raise RuntimeError("OpenAI API key is missing in user config.")

    return api_key.strip()


def get_saved_provider(config_path: Path | None = None) -> str:
    payload = load_user_config(config_path)
    raw_provider = payload.get(LLM_PROVIDER_KEY, DEFAULT_LLM_PROVIDER)
    return normalize_provider(str(raw_provider))


def get_saved_models(
    provider: str,
    config_path: Path | None = None,
) -> dict[str, str]:
    payload = load_user_config(config_path)
    all_models = payload.get(LLM_MODELS_KEY)
    if not isinstance(all_models, dict):
        return {}
    provider_models = all_models.get(normalize_provider(provider))
    if not isinstance(provider_models, dict):
        return {}
    resolved: dict[str, str] = {}
    for key in ("fast", "smart"):
        value = provider_models.get(key)
        if isinstance(value, str) and value.strip():
            resolved[key] = value.strip()
    return resolved


def save_models_for_provider(
    provider: str,
    models: dict[str, str],
    config_path: Path | None = None,
) -> None:
    normalized_provider = normalize_provider(provider)
    normalized_models = {
        key: value.strip()
        for key, value in models.items()
        if isinstance(value, str) and value.strip()
    }

    def save_models(payload: dict[str, object]) -> dict[str, object]:
        existing_models = payload.get(LLM_MODELS_KEY)
        all_models = (
            dict(existing_models)
            if isinstance(existing_models, dict)
            else {}
        )
        all_models[normalized_provider] = normalized_models
        payload[LLM_MODELS_KEY] = all_models
        return payload

    _update_user_config(save_models, config_path)


def get_saved_role(config_path: Path | None = None) -> str | None:
    """Get the saved role selection, or None if not set (auto mode)."""
    payload = load_user_config(config_path)
    role = payload.get(ROLE_SELECTION_KEY)
    if isinstance(role, str) and role.strip():
        return role.strip()
    return None


FRONTEND_KEY = "frontend"


SAVED_FRONTENDS = ("terminal", "tui", "claude", "claude-full", "glass", "voice", "opencode", "codex", "codex-full", "space")


def get_saved_frontend(config_path: Path | None = None) -> str:
    """Return the saved terminal frontend (plain terminal by default)."""
    payload = load_user_config(config_path)
    value = payload.get(FRONTEND_KEY)
    return value if value in SAVED_FRONTENDS else "terminal"


def save_frontend(frontend: str, config_path: Path | None = None) -> None:
    """Persist the frontend used on the next launch."""
    normalized = str(frontend).strip().casefold()
    if normalized not in SAVED_FRONTENDS:
        raise ValueError(
            "Frontend must be 'terminal', 'tui', 'claude', 'claude-full', 'glass', 'voice', 'opencode', 'codex', 'codex-full' or 'space'."
        )

    def update(payload: dict[str, object]) -> dict[str, object]:
        if normalized == "terminal":
            payload.pop(FRONTEND_KEY, None)
        else:
            payload[FRONTEND_KEY] = normalized
        return payload

    _update_user_config(update, config_path)


TRAY_ENABLED_KEY = "tray_enabled"


def get_tray_enabled(config_path: Path | None = None) -> bool:
    """Whether terminal cores may start and report to the tray icon (on by default)."""
    return load_user_config(config_path).get(TRAY_ENABLED_KEY) is not False


def save_tray_enabled(enabled: bool, config_path: Path | None = None) -> None:
    """Persist the tray switch; only the non-default ``false`` is stored."""

    def update(payload: dict[str, object]) -> dict[str, object]:
        if enabled:
            payload.pop(TRAY_ENABLED_KEY, None)
        else:
            payload[TRAY_ENABLED_KEY] = False
        return payload

    _update_user_config(update, config_path)


MEMORY_PROCESSING_KEY = "memory_processing"


def cloud_memory_answer() -> bool | None:
    """In Kvist Cloud the question is asked and the answer kept by its pages; None while it was not answered."""
    if os.environ.get("KVIST_CLOUD_WORKSPACE") != "1":
        return None
    return {"on": True, "off": False}.get(os.environ.get("KVIST_CLOUD_MEMORY", ""))


def get_memory_processing_allowed(config_path: Path | None = None) -> bool:
    """Whether the person agreed to send filtered conversation events to the provider for memory extraction."""
    if (answer := cloud_memory_answer()) is not None:
        return answer
    return load_user_config(config_path).get(MEMORY_PROCESSING_KEY) is True


def get_memory_processing_refused(config_path: Path | None = None) -> bool:
    """Whether the person said that nothing is to be sent for memory; not the same as never having been asked."""
    if (answer := cloud_memory_answer()) is not None:
        return not answer
    return load_user_config(config_path).get(MEMORY_PROCESSING_KEY) is False


def save_memory_processing_allowed(allowed: bool, config_path: Path | None = None) -> None:
    """Persist the person's answer, a refusal too."""

    def update(payload: dict[str, object]) -> dict[str, object]:
        payload[MEMORY_PROCESSING_KEY] = allowed
        return payload

    _update_user_config(update, config_path)


MEMORY_PAUSED_KEY = "memory_paused"


def get_memory_paused(config_path: Path | None = None) -> bool:
    """Whether agents and skills are kept from writing memory (`/memory pause`); off by default."""
    return load_user_config(config_path).get(MEMORY_PAUSED_KEY) is True


def save_memory_paused(paused: bool, config_path: Path | None = None) -> None:
    """Persist the pause; only the non-default ``true`` is stored."""

    def update(payload: dict[str, object]) -> dict[str, object]:
        if paused:
            payload[MEMORY_PAUSED_KEY] = True
        else:
            payload.pop(MEMORY_PAUSED_KEY, None)
        return payload

    _update_user_config(update, config_path)


AUTO_APPROVAL_KEY = "auto_approval"


def get_auto_approval(config_path: Path | None = None) -> bool:
    """Whether a classifier model answers approval questions (`/permissions auto`); off by default."""
    return load_user_config(config_path).get(AUTO_APPROVAL_KEY) is True


def save_auto_approval(enabled: bool, config_path: Path | None = None) -> None:
    """Persist auto mode; only the non-default ``true`` is stored."""

    def update(payload: dict[str, object]) -> dict[str, object]:
        if enabled:
            payload[AUTO_APPROVAL_KEY] = True
        else:
            payload.pop(AUTO_APPROVAL_KEY, None)
        return payload

    _update_user_config(update, config_path)


def save_role_selection(role: str, config_path: Path | None = None) -> None:
    """Save the role selection. Use 'auto' for automatic role detection."""
    normalized_role = role.strip()

    def save_role(payload: dict[str, object]) -> dict[str, object]:
        payload[ROLE_SELECTION_KEY] = normalized_role
        return payload

    _update_user_config(save_role, config_path)


def get_saved_reasoning_effort(config_path: Path | None = None) -> str:
    """The persisted global reasoning-effort level. Defaults to 'medium'.

    Kept as a plain string here to avoid importing the level scale into the
    config layer; callers normalize it (reasoning_effort.normalize_effort).
    """
    # A host that runs Kvist for someone else (the cloud) sets the level in the environment: it has no config to edit.
    from_environment = os.environ.get(REASONING_EFFORT_ENV, "").strip().casefold()
    if from_environment:
        return from_environment
    payload = load_user_config(config_path)
    value = payload.get(REASONING_EFFORT_KEY)
    if isinstance(value, str) and value.strip():
        return value.strip().casefold()
    return "medium"


def save_reasoning_effort(level: str, config_path: Path | None = None) -> None:
    """Persist the global reasoning-effort preference for future sessions."""
    normalized = str(level).strip().casefold()

    def save_effort(payload: dict[str, object]) -> dict[str, object]:
        payload[REASONING_EFFORT_KEY] = normalized
        return payload

    _update_user_config(save_effort, config_path)


def get_saved_edit_mode(config_path: Path | None = None) -> str:
    """The persisted file-edit approval mode: 'manual' (default) or 'accept_edits'."""
    value = load_user_config(config_path).get(EDIT_MODE_KEY)
    return value if value in EDIT_MODES else "manual"


def save_edit_mode(mode: str, config_path: Path | None = None) -> None:
    """Persist the file-edit approval mode for future sessions."""
    if mode not in EDIT_MODES:
        raise ValueError(f"edit mode must be one of {EDIT_MODES}, got {mode!r}")

    def save_mode(payload: dict[str, object]) -> dict[str, object]:
        payload[EDIT_MODE_KEY] = mode
        return payload

    _update_user_config(save_mode, config_path)


def get_saved_title_model(config_path: Path | None = None) -> str | None:
    """The model id saved for session-title generation, or None (derive it
    from the active provider's fast/cheap tier — see ``AgentConfig.title_model``)."""
    payload = load_user_config(config_path)
    value = payload.get(TITLE_MODEL_KEY)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def save_title_model(model: str, config_path: Path | None = None) -> None:
    """Persist the session-title model, or clear it back to "derive" on empty."""
    normalized = str(model).strip()

    def save_model(payload: dict[str, object]) -> dict[str, object]:
        if normalized:
            payload[TITLE_MODEL_KEY] = normalized
        else:
            payload.pop(TITLE_MODEL_KEY, None)
        return payload

    _update_user_config(save_model, config_path)


def get_saved_compact_model(config_path: Path | None = None) -> str | None:
    """The model id saved for conversation compaction, or None (the fast model does it)."""
    payload = load_user_config(config_path)
    value = payload.get(COMPACT_MODEL_KEY)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def save_compact_model(model: str, config_path: Path | None = None) -> None:
    """Persist the compaction model, or clear it back to "the fast model" on empty."""
    normalized = str(model).strip()

    def save_model(payload: dict[str, object]) -> dict[str, object]:
        if normalized:
            payload[COMPACT_MODEL_KEY] = normalized
        else:
            payload.pop(COMPACT_MODEL_KEY, None)
        return payload

    _update_user_config(save_model, config_path)


def get_saved_api_settings(config_path: Path | None = None) -> dict[str, object]:
    """The persisted API transport overrides, as stored.

    Only the knobs the user actually changed are present; ``api_settings.py``
    owns the defaults and the validation, so this layer stays a plain reader.
    """
    payload = load_user_config(config_path)
    value = payload.get(API_SETTINGS_KEY)
    if not isinstance(value, dict):
        return {}
    return {
        str(key): item
        for key, item in value.items()
        if isinstance(item, (bool, int, float))
    }


def save_api_settings(
    settings: dict[str, object],
    config_path: Path | None = None,
) -> None:
    """Replace the persisted API transport overrides with *settings*."""
    stored = {
        str(key): item
        for key, item in settings.items()
        if isinstance(item, (bool, int, float))
    }

    def save_settings(payload: dict[str, object]) -> dict[str, object]:
        payload[API_SETTINGS_KEY] = stored
        return payload

    _update_user_config(save_settings, config_path)


@dataclass(frozen=True, slots=True)
class WebSearchSettings:
    """Web search provider choice and credentials: saved value first, then the environment."""

    provider: str = "auto"
    tavily_api_key: str = ""
    brave_api_key: str = ""
    exa_api_key: str = ""
    gemini_api_key: str = ""
    searxng_base_url: str = ""
    # Set by Kvist Cloud on its machines: the cloud's shared search, with a per-account quota (cloud search.py).
    cloud_search_url: str = ""
    cloud_search_token: str = ""


def get_web_search_settings(config_path: Path | None = None) -> WebSearchSettings:
    """Resolve the web search provider and its credentials (`/web-search-provider`)."""
    payload = load_user_config(config_path)
    saved = payload.get(WEB_SEARCH_PROVIDER_KEY)
    provider = saved if isinstance(saved, str) else os.getenv("SEARCH_PROVIDER", "")
    provider = provider.strip().casefold()
    return WebSearchSettings(
        provider=provider if provider in WEB_SEARCH_PROVIDERS else "auto",
        tavily_api_key=_resolve_secret(payload, TAVILY_API_KEY_KEY) or "",
        brave_api_key=_resolve_secret(payload, BRAVE_API_KEY_KEY) or "",
        exa_api_key=_resolve_secret(payload, EXA_API_KEY_KEY) or "",
        gemini_api_key=_resolve_secret(payload, GEMINI_SEARCH_API_KEY_KEY) or "",
        searxng_base_url=(_resolve_secret(payload, SEARXNG_BASE_URL_KEY) or "").rstrip("/"),
        cloud_search_url=os.getenv("KVIST_CLOUD_SEARCH_URL", "").strip(),
        cloud_search_token=os.getenv("KVIST_CLOUD_SEARCH_API_KEY", "").strip(),
    )


def save_web_search_settings(
    provider: str,
    secrets: dict[str, str],
    config_path: Path | None = None,
) -> None:
    """Persist the provider choice together with the credential it needs, in one write."""
    if provider not in WEB_SEARCH_PROVIDERS:
        raise ValueError(f"Unknown web search provider: {provider}")

    def save(payload: dict[str, object]) -> dict[str, object]:
        payload[WEB_SEARCH_PROVIDER_KEY] = provider
        for key_name, value in secrets.items():
            payload[key_name] = value.strip()
        return payload

    _update_user_config(save, config_path)


def _held_has_what_it_needs(provider: str, required_keys: tuple[str, ...]) -> bool:
    normalized = normalize_provider(provider)
    held = _held_in_memory or {}
    if normalized == "chatgpt":
        from kernel.providers.chatgpt_auth import has_credentials

        return has_credentials()
    if is_custom_provider(normalized):
        return extract_custom_provider_name(normalized) in (held.get(CUSTOM_PROVIDERS_KEY) or {})
    keys = required_keys or ((USER_CONFIG_KEY,) if normalized == OPENAI_PROVIDER else ())
    return all(_resolve_secret(_with_held({}), key) for key in keys)


def ensure_provider_credentials(
    provider: str,
    validation_model: str,
    required_keys: tuple[str, ...] = (),
    config_path: Path | None = None,
    language_hint: str | None = None,
    skip_validation: bool = False,
    prompt_secret_fn: Callable[[str], str] | None = None,
    save_selection: bool = False,
) -> dict[str, str]:
    """Resolve (and persist) the secrets a provider needs, prompting for any
    that are missing.

    ``save_selection`` makes the provider the person's main one in the config.
    Only an explicit pick (the setup wizard, ``/provider``) passes True; a
    provider given by ``--provider`` or ``AGENT_LLM_PROVIDER`` or merely
    checked must not replace the saved choice.

    ``prompt_secret_fn`` overrides how a missing secret is collected. It
    defaults to the bare ``getpass``-based :func:`prompt_secret` in this
    module, which has no masking feedback at all (not even asterisks — that
    is ``getpass``'s actual behavior) and can fall back to fully visible
    input if the terminal can't disable echo. Frontends with a real input
    widget (the Rich/prompt_toolkit masked field in ``TerminalBannerUI``)
    should pass their own so first-time key entry gets the same visible
    feedback as `/change-api` already has, instead of silently dropping to
    this primitive fallback.
    """
    if normalize_provider(provider) == "claude-agent":
        from kernel.providers.claude_agent import login
        login(config_path)
        if save_selection:
            set_provider_secret(LLM_PROVIDER_KEY, "claude-agent", config_path)
        return {}
    if _lender is not None and not _held_has_what_it_needs(provider, required_keys):
        _lender(normalize_provider(provider))
    if normalize_provider(provider) == "chatgpt":
        from kernel.providers.chatgpt_auth import ChatGPTAuthError, account_status, has_credentials, login
        if not has_credentials(config_path):
            if _held_in_memory is not None:
                # A browser opened on the server is of no use to the person; the sign-in is on their own computer.
                raise ChatGPTAuthError(
                    "ChatGPT is not signed in on your computer. Sign in there first (/provider, ChatGPT), then pick it here again. "
                    "/ ChatGPT не выполнен вход на вашем компьютере. Сначала войдите там (/provider, ChatGPT), затем выберите его здесь."
                )
            login(config_path, account_id=account_status(config_path)["active"] or None)
        if save_selection:
            set_provider_secret(LLM_PROVIDER_KEY, "chatgpt", config_path)
        return {}
    secret_prompt = prompt_secret_fn or prompt_secret
    normalized_provider = normalize_provider(provider)
    payload = load_user_config(config_path)
    stored = dict(payload)
    changed_values: dict[str, object] = {}
    if save_selection:
        changed_values[LLM_PROVIDER_KEY] = normalized_provider
    collected: dict[str, str] = {}

    keys_to_resolve = required_keys
    if not keys_to_resolve and normalized_provider == OPENAI_PROVIDER:
        keys_to_resolve = (USER_CONFIG_KEY,)

    for key_name in keys_to_resolve:
        secret = _resolve_secret(payload, key_name)
        if not secret:
            secret = secret_prompt(_SECRET_LABELS.get(key_name, key_name))

        if not secret:
            if normalized_provider == FREEFLOW_PROVIDER:
                raise RuntimeError(
                    f"{_SECRET_LABELS.get(key_name, key_name)} is required for FreeFlow LLM."
                )
            if normalized_provider == OMNIROUTE_PROVIDER:
                raise RuntimeError(
                    f"{_SECRET_LABELS.get(key_name, key_name)} is required for OmniRoute."
                )
            if normalized_provider == OPENROUTER_PROVIDER:
                raise RuntimeError(
                    f"{_SECRET_LABELS.get(key_name, key_name)} is required for OpenRouter."
                )
            if normalized_provider == ANTHROPIC_PROVIDER:
                raise RuntimeError(
                    f"{_SECRET_LABELS.get(key_name, key_name)} is required for Anthropic."
                )
            if normalized_provider == DEEPSEEK_PROVIDER:
                raise RuntimeError(
                    f"{_SECRET_LABELS.get(key_name, key_name)} is required for DeepSeek."
                )
            if normalized_provider in MANUAL_OPENAI_PROVIDERS:
                label = MANUAL_OPENAI_PROVIDERS[normalized_provider]["label"]
                raise RuntimeError(
                    f"{_SECRET_LABELS.get(key_name, key_name)} is required for {label}."
                )
            raise RuntimeError("OpenAI API key is required.")

        secret = secret.strip()
        # Only validate OpenAI keys through the default OpenAI endpoint
        if key_name == USER_CONFIG_KEY and normalized_provider == OPENAI_PROVIDER and not skip_validation:
            validate_api_key(secret, validation_model, language_hint=language_hint)
        payload[key_name] = secret
        changed_values[key_name] = secret
        collected[key_name] = secret

    # Load base URL for OmniRoute and OpenRouter (non-secret)
    if normalized_provider == OMNIROUTE_PROVIDER:
        base_url = _resolve_secret(payload, OMNIROUTE_BASE_URL_KEY)
        if base_url:
            collected[OMNIROUTE_BASE_URL_KEY] = base_url.strip()
            payload[OMNIROUTE_BASE_URL_KEY] = base_url.strip()
            changed_values[OMNIROUTE_BASE_URL_KEY] = base_url.strip()
        # Not saved to the config file: it only travels from the environment (Kvist Cloud) into this run.
        headers = _resolve_secret(payload, OMNIROUTE_HEADERS_KEY)
        if headers:
            collected[OMNIROUTE_HEADERS_KEY] = headers
    elif normalized_provider == OPENROUTER_PROVIDER:
        base_url = _resolve_secret(payload, OPENROUTER_BASE_URL_KEY)
        if base_url:
            collected[OPENROUTER_BASE_URL_KEY] = base_url.strip()
            payload[OPENROUTER_BASE_URL_KEY] = base_url.strip()
            changed_values[OPENROUTER_BASE_URL_KEY] = base_url.strip()
    elif normalized_provider == ANTHROPIC_PROVIDER:
        base_url = _resolve_secret(payload, ANTHROPIC_BASE_URL_KEY)
        if base_url:
            collected[ANTHROPIC_BASE_URL_KEY] = base_url.strip()
            payload[ANTHROPIC_BASE_URL_KEY] = base_url.strip()
            changed_values[ANTHROPIC_BASE_URL_KEY] = base_url.strip()
    elif normalized_provider == DEEPSEEK_PROVIDER:
        base_url = _resolve_secret(payload, DEEPSEEK_BASE_URL_KEY)
        if base_url:
            collected[DEEPSEEK_BASE_URL_KEY] = base_url.strip()
            payload[DEEPSEEK_BASE_URL_KEY] = base_url.strip()
            changed_values[DEEPSEEK_BASE_URL_KEY] = base_url.strip()
    elif normalized_provider in MANUAL_OPENAI_PROVIDERS:
        base_url_key = MANUAL_OPENAI_PROVIDERS[normalized_provider]["base_url_key"]
        base_url = _resolve_secret(payload, base_url_key)
        if base_url:
            collected[base_url_key] = base_url.strip()
            payload[base_url_key] = base_url.strip()
            changed_values[base_url_key] = base_url.strip()

    # Custom providers: credentials are stored in provider config, not as separate keys
    if is_custom_provider(normalized_provider):
        name = extract_custom_provider_name(normalized_provider)
        info = get_custom_provider_by_name(name, config_path)
        if info:
            if info.get("base_url"):
                collected["base_url"] = info["base_url"].strip()
            if info.get("api_key"):
                collected["api_key"] = info["api_key"].strip()

    def save_credentials(current: dict[str, object]) -> dict[str, object]:
        current.update(changed_values)
        return current

    # Every start resolves the same values again; rewriting an unchanged config cost a durable write per start.
    if not _keys_are_lent() and any(stored.get(key) != value for key, value in changed_values.items()):
        _update_user_config(save_credentials, config_path)
    return collected

def get_saved_provider_or_none(config_path: Path | None = None) -> str | None:
    payload = load_user_config(config_path)
    raw_provider = payload.get(LLM_PROVIDER_KEY)
    if not isinstance(raw_provider, str) or not raw_provider.strip():
        return None
    return normalize_provider(raw_provider)


def prompt_provider_choice() -> str:
    fixed_options: list[tuple[str, str, set[str]]] = [
        (OPENAI_PROVIDER, "OpenAI", {"openai", "o"}),
        (ANTHROPIC_PROVIDER, "Anthropic (Claude)", {"anthropic", "claude", "ant", "a"}),
        (DEEPSEEK_PROVIDER, "DeepSeek", {"deepseek", "ds"}),
        (FREEFLOW_PROVIDER, "FreeFlow LLM (Gemini/Groq)", {"freeflow", "free", "f"}),
        (OMNIROUTE_PROVIDER, "OmniRoute", {"omniroute", "omni", "or"}),
        (OPENROUTER_PROVIDER, "OpenRouter", {"openrouter", "openroute", "openrt", "router"}),
    ]
    manual_options = [(slug, config["label"], {slug}) for slug, config in MANUAL_OPENAI_PROVIDERS.items()]
    options = fixed_options + manual_options + [("chatgpt", "ChatGPT Plus/Pro", {"chatgpt"})]

    options.append(("claude-agent", "Claude Agent", {"claude-agent", "claude agent"}))
    print("Select LLM provider:")
    for index, (_slug, label, _aliases) in enumerate(options, start=1):
        print(f"{index}. {label}")

    aliases_by_number = {str(index): slug for index, (slug, _label, _aliases) in enumerate(options, start=1)}
    aliases_by_name: dict[str, str] = {}
    for slug, _label, aliases in options:
        for alias in aliases:
            aliases_by_name[alias] = slug

    while True:
        choice = input("> ").strip().lower()

        if choice in aliases_by_number:
            return aliases_by_number[choice]
        if choice in aliases_by_name:
            return aliases_by_name[choice]

        print(f"Enter 1-{len(options)}, or the provider name.")



def load_available_credentials(
    key_names: tuple[str, ...],
    config_path: Path | None = None,
) -> dict[str, str]:
    payload = load_user_config(config_path)
    resolved: dict[str, str] = {}
    for key_name in key_names:
        secret = _resolve_secret(payload, key_name)
        if secret:
            resolved[key_name] = secret.strip()
    return resolved


def secret_label_for_key(key_name: str) -> str:
    return _SECRET_LABELS.get(key_name, key_name)


def set_provider_secret(
    key_name: str,
    value: str,
    config_path: Path | None = None,
) -> None:
    """Overwrite a single provider secret in the user config, replacing any prior value."""
    trimmed = value.strip()

    def save_secret(payload: dict[str, object]) -> dict[str, object]:
        payload[key_name] = trimmed
        return payload

    _update_user_config(save_secret, config_path)


def prompt_api_key() -> str:
    return prompt_secret("OpenAI API key")


def prompt_secret(label: str) -> str:
    if sys.stdin.isatty():
        return getpass.getpass(f"{label}: ").strip()

    print(f"{label}: ", end="", flush=True)
    data = sys.stdin.buffer.readline()
    if not data:
        return ""
    return data.decode("utf-8", errors="replace").strip()


def validate_api_key(api_key: str, model: str, language_hint: str | None = None) -> None:
    _ = model
    client = OpenAI(api_key=api_key)
    try:
        client.models.list()
    except openai.AuthenticationError as error:
        raise RuntimeError("Invalid OpenAI API key.") from error
    except Exception as error:
        raise RuntimeError("Failed to validate OpenAI API key.") from error


def _resolve_secret(payload: dict[str, object], key_name: str) -> str | None:
    candidate_keys = (key_name,)
    if key_name == USER_CONFIG_KEY:
        candidate_keys = USER_CONFIG_KEYS

    saved = next((value.strip() for value in map(payload.get, candidate_keys)
                  if isinstance(value, str) and value.strip()), None)
    given = next(filter(None, (os.getenv(name, "").strip() for name in _ENV_KEY_ALIASES.get(key_name, ()))), None)
    return (given or saved) if _keys_are_lent() else (saved or given)


def _keys_are_lent() -> bool:
    """In Kvist Cloud each task brings a key of its own in the environment and it dies with the task: one saved by an
    earlier task is refused by the provider."""
    return os.environ.get("KVIST_CLOUD_WORKSPACE") == "1"


# ── Custom provider CRUD ───────────────────────────────────────────────────


def get_custom_providers(config_path: Path | None = None) -> dict[str, dict]:
    """Return all saved custom provider configurations.

    Returns a dict keyed by provider name (without the 'custom:' prefix).
    """
    payload = load_user_config(config_path)
    providers = payload.get(CUSTOM_PROVIDERS_KEY)
    if not isinstance(providers, dict):
        return {}
    # Filter valid entries
    result: dict[str, dict] = {}
    for name, info in providers.items():
        if isinstance(info, dict) and isinstance(info.get("base_url"), str) and info["base_url"].strip():
            result[name] = {
                "label": str(info.get("label", name)).strip(),
                "protocol": str(info.get("protocol", "openai")).strip(),
                "base_url": info["base_url"].strip(),
                "api_key": str(info.get("api_key", "")).strip(),
                "models": _normalize_provider_models(info.get("models")),
                # Missing on providers saved before this field existed — treat as
                # unverified and default to the safe non-streaming path.
                "streaming": bool(info.get("streaming", False)),
            }
            headers = _normalize_provider_headers(info.get("headers"))
            if headers:
                result[name]["headers"] = headers
    return result


def get_custom_provider_by_name(name: str, config_path: Path | None = None) -> dict | None:
    """Return a single custom provider configuration by name, or None."""
    providers = get_custom_providers(config_path)
    return providers.get(name)


def save_custom_provider(name: str, provider_config: dict, config_path: Path | None = None) -> None:
    """Save or update a custom provider configuration.

    ``provider_config`` must have keys: ``label``, ``base_url``, ``api_key``, ``models``.
    ``streaming`` is optional and defaults to ``False``.
    """
    if not name or not name.strip():
        raise ValueError("Custom provider name cannot be empty")
    name = name.strip()
    normalized_config = {
        "label": str(provider_config.get("label", name)).strip(),
        "protocol": str(provider_config.get("protocol", "openai")).strip(),
        "base_url": str(provider_config.get("base_url", "")).strip(),
        "api_key": str(provider_config.get("api_key", "")).strip(),
        "models": _normalize_provider_models(provider_config.get("models")),
        "streaming": bool(provider_config.get("streaming", False)),
    }
    headers = _normalize_provider_headers(provider_config.get("headers"))
    if headers:
        normalized_config["headers"] = headers

    def save_provider(payload: dict[str, object]) -> dict[str, object]:
        existing = payload.get(CUSTOM_PROVIDERS_KEY)
        all_providers = dict(existing) if isinstance(existing, dict) else {}
        all_providers[name] = normalized_config
        payload[CUSTOM_PROVIDERS_KEY] = all_providers
        return payload

    _update_user_config(save_provider, config_path)


def delete_custom_provider(name: str, config_path: Path | None = None) -> bool:
    """Delete a custom provider. Returns True if it was deleted, False if not found."""
    if not name:
        return False
    deleted = False

    def delete_provider(payload: dict[str, object]) -> dict[str, object]:
        nonlocal deleted
        existing = payload.get(CUSTOM_PROVIDERS_KEY)
        if not isinstance(existing, dict) or name not in existing:
            return payload
        all_providers = dict(existing)
        del all_providers[name]
        payload[CUSTOM_PROVIDERS_KEY] = all_providers
        deleted = True
        return payload

    _update_user_config(delete_provider, config_path)
    return deleted


def clear_saved_provider(config_path: Path | None = None) -> None:
    """Unset the saved provider selection.

    Used after deleting the active custom provider: leaving the stale
    ``llm_provider`` value in place would point the next launch at a
    provider whose config no longer exists.
    """

    def clear_provider(payload: dict[str, object]) -> dict[str, object]:
        payload.pop(LLM_PROVIDER_KEY, None)
        return payload

    _update_user_config(clear_provider, config_path)


def reset_user_config(config_path: Path | None = None) -> None:
    """Wipe the entire user config file (API keys, custom providers, all
    saved preferences). Used by ``/full-reset``; irreversible."""
    save_user_config({}, config_path)


def save_style_configuration(style: str, config_path: Path | None = None) -> bool:
    """Save the agent style. Returns True if saved, False if not found."""
    if style not in _STYLE_DESCRIPTIONS:
        return False

    def set_style(config: dict) -> dict:
        config.setdefault(STYLES_KEY, {})["agents"] = style
        return config

    _update_user_config(set_style, config_path)
    return True


def get_saved_image_model(config_path: Path | None = None) -> tuple[str, str] | None:
    """What /image-model chose: ``(provider, model)``, None when nothing was chosen.

    An empty model means the provider's built-in image models; the provider
    ``IMAGE_MODEL_OFF`` means no picture tool at all.
    """
    entry = load_user_config(config_path).get(IMAGE_MODEL_KEY)
    if not isinstance(entry, dict):
        return None
    provider, model = entry.get("provider"), entry.get("model", "")
    if not isinstance(provider, str) or not provider.strip() or not isinstance(model, str):
        return None
    return provider.strip(), model.strip()


def save_image_model(choice: tuple[str, str] | None, config_path: Path | None = None) -> None:
    """Remember the image provider and model; None goes back to the session provider's built-in models."""

    def set_choice(config: dict) -> dict:
        if choice is None:
            config.pop(IMAGE_MODEL_KEY, None)
        else:
            config[IMAGE_MODEL_KEY] = {"provider": choice[0], "model": choice[1]}
        return config

    _update_user_config(set_choice, config_path)


def get_saved_person(config_path: Path | None = None) -> dict[str, str] | None:
    """What /name saved: ``{"name": ..., "form": ...}`` (form may be absent), None when nothing was saved."""
    entry = load_user_config(config_path).get(PERSON_KEY)
    if not isinstance(entry, dict):
        return None
    name, form = entry.get("name"), entry.get("form", "")
    if not isinstance(name, str) or not name.strip():
        return None
    person = {"name": name.strip()}
    if isinstance(form, str) and form:
        person["form"] = form
    return person


def save_person(person: dict[str, str] | None, config_path: Path | None = None) -> None:
    """Remember how to address the person; None forgets it."""

    def set_person(config: dict) -> dict:
        if person is None:
            config.pop(PERSON_KEY, None)
        else:
            config[PERSON_KEY] = dict(person)
        return config

    _update_user_config(set_person, config_path)


def _normalize_provider_headers(headers: object) -> dict[str, str]:
    """Keep only non-empty string name/value pairs of a custom provider's extra HTTP headers."""
    if not isinstance(headers, dict):
        return {}
    return {
        name.strip(): value.strip()
        for name, value in headers.items()
        if isinstance(name, str) and isinstance(value, str) and name.strip() and value.strip()
    }


def _normalize_provider_models(models: object) -> dict[str, str]:
    """Normalize a models dict from config to {role: model_id}."""
    if not isinstance(models, dict):
        return {}
    result: dict[str, str] = {}
    for role in ("fast", "smart"):
        value = models.get(role)
        if isinstance(value, str) and value.strip():
            result[role] = value.strip()
    return result
