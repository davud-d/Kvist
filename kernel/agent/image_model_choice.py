# -*- coding: utf-8 -*-
"""``/image-model``: which provider and model the generate_image tool draws with.

Two questions: the provider (any configured one on the OpenAI images endpoint,
the session provider's built-in models, or off), then the model (its built-in
pair, the image models its catalog lists, or an id typed by hand). The choice is
saved and taken by the running session from its next request.
"""
from __future__ import annotations

import re
from typing import Any

from kernel.agent.image_generation import ImageSetup, builtin_models, setup_for
from kernel.config.user_config import (
    IMAGE_MODEL_OFF,
    ensure_provider_credentials,
    get_custom_providers,
    load_available_credentials,
    save_image_model,
)
from kernel.llm.llm_clients import (
    DEEPSEEK_PROVIDER,
    OMNIROUTE_PROVIDER,
    OPENAI_PROVIDER,
    OPENROUTER_PROVIDER,
    fetch_available_models,
    provider_label,
    required_secret_keys_for_provider,
)
from kernel.llm.model_names import model_name
from kernel.llm.provider_registry import MANUAL_OPENAI_PROVIDERS

_AUTO = "auto"
_OTHER = "__other__"
_BUILTIN = "__builtin__"
# Ids that name a picture model in a provider's catalog; the rest are chat models.
_IMAGE_MODEL_RE = re.compile(
    r"image|imagen|dall-?e|flux|stable-diffusion|sdxl|sd3|seedream|recraft|ideogram|kolors|hidream|cogview|"
    r"kandinsky|playground|wanx|midjourney",
    re.IGNORECASE,
)
# ChatGPT is left out on purpose: its sign-in token is refused by the images endpoint
# (401 rejected_by_hardened_oauth_boundary, checked Dec 2026).
_OPENAI_COMPATIBLE = (OPENAI_PROVIDER, OMNIROUTE_PROVIDER, OPENROUTER_PROVIDER, DEEPSEEK_PROVIDER, *MANUAL_OPENAI_PROVIDERS)


def run(agent: Any, ui: Any) -> tuple[bool, str]:
    """Ask, save and apply; ``(ok, message)`` for the person. Cancelling changes nothing."""
    provider = _ask_provider(ui, agent.config.provider)
    if provider is None:
        return False, "Image model unchanged. / Модель картинок не изменена."
    if provider == _AUTO:
        choice = None
    elif provider == IMAGE_MODEL_OFF:
        choice = (IMAGE_MODEL_OFF, "")
    else:
        model = _ask_model(ui, provider)
        if model is None:
            return False, "Image model unchanged. / Модель картинок не изменена."
        choice = (provider, model)
    save_image_model(choice)
    agent.images.choose(choice)
    return True, _describe(setup_for(agent.config.provider, choice))


def drawing_providers(session_provider: str) -> list[str]:
    """Configured providers that may serve the images endpoint: the session's first, then those with built-in models."""
    keys = {provider: required_secret_keys_for_provider(provider, []) for provider in _OPENAI_COMPATIBLE}
    present = load_available_credentials(tuple({key for needed in keys.values() for key in needed}))
    found = [provider for provider, needed in keys.items() if needed and all(key in present for key in needed)]
    found += [
        f"custom:{name}" for name, info in get_custom_providers().items()
        if info.get("protocol", "openai") != "anthropic"
    ]
    return sorted(found, key=lambda provider: (provider != session_provider, builtin_models(provider) is None,
                                               provider_label(provider).casefold()))


def _ask_provider(ui: Any, session_provider: str) -> str | None:
    session_builtin = builtin_models(session_provider)
    options = [{
        "value": _AUTO,
        "label": "Built-in for the session provider / Встроенные у провайдера сессии",
        "description": (f"{provider_label(session_provider)}: {_pair(session_builtin)}" if session_builtin
                        else f"{provider_label(session_provider)} has none: no picture tool / "
                             "встроенных нет: инструмента не будет"),
    }]
    for provider in drawing_providers(session_provider):
        builtin = builtin_models(provider)
        options.append({
            "value": provider,
            "label": provider_label(provider),
            "description": f"built-in / встроенные: {_pair(builtin)}" if builtin else "choose the model / выбрать модель",
        })
    options.append({"value": IMAGE_MODEL_OFF, "label": "Off / Выключить",
                    "description": "The agent cannot draw pictures / Агент не рисует картинки"})
    return ui.choose_option(
        title="Image generation: provider / Генерация картинок: провайдер",
        options=options,
        current_value=_saved_provider(),
        help_text="ChatGPT sign-in cannot draw pictures (OpenAI refuses it) / Вход через ChatGPT картинки не рисует",
    )


def _ask_model(ui: Any, provider: str) -> str | None:
    """The model id; an empty string means the provider's built-in models."""
    builtin = builtin_models(provider)
    options: list[dict[str, str]] = []
    if builtin is not None:
        options.append({"value": _BUILTIN, "label": f"Built-in / Встроенные: {_pair(builtin)}",
                        "description": "Kvist picks standard or high quality per picture / Kvist выбирает качество сам"})
    listed = {model.model for model in (builtin.standard, builtin.high_quality) if model} if builtin else set()
    for model in _catalog_image_models(provider):
        if model not in listed:
            options.append({"value": model, "label": model_name(model, provider),
                            "description": f"{model}, from the provider's catalog / {model}, из каталога провайдера"})
    if not options:
        return _ask_model_id(ui, provider)
    options.append({"value": _OTHER, "label": "Other… / Другая…", "description": "Type a model id / Ввести id модели"})
    picked = ui.choose_option(title=f"Image model: {provider_label(provider)} / Модель картинок", options=options)
    if picked == _BUILTIN:
        return ""
    if picked == _OTHER:
        return _ask_model_id(ui, provider)
    return picked


def _ask_model_id(ui: Any, provider: str) -> str | None:
    typed = ui.prompt_text(
        title=f"Image model id at {provider_label(provider)} / id модели картинок",
        help_text="As the provider names it, e.g. gpt-image-2.6-flare / Как его называет провайдер",
    )
    if typed is None or not typed.strip():
        return None
    return typed.strip()


def _catalog_image_models(provider: str) -> list[str]:
    try:
        credentials = ensure_provider_credentials(
            provider=provider, validation_model="", required_keys=required_secret_keys_for_provider(provider, []),
            skip_validation=True, prompt_secret_fn=lambda _label: "",
        )
    except RuntimeError:
        return []
    # An unreachable catalog only means the list is shorter; the id can still be typed.
    models, _error = fetch_available_models(provider, credentials)
    return [model for model in models if _IMAGE_MODEL_RE.search(model)]


def _saved_provider() -> str:
    from kernel.config.user_config import get_saved_image_model

    saved = get_saved_image_model()
    return saved[0] if saved else _AUTO


def _pair(setup: ImageSetup) -> str:
    text = model_name(setup.standard.model, setup.provider)
    if setup.high_quality is not None:
        text += f", high quality / высокое качество: {model_name(setup.high_quality.model, setup.provider)}"
    return text


def _describe(setup: ImageSetup | None) -> str:
    if setup is None:
        return "The agent will not draw pictures. / Агент не будет рисовать картинки."
    animated = " Animated GIFs too. / Умеет и анимированные GIF." if setup.animates else ""
    return (f"Pictures: {_pair(setup)} via {provider_label(setup.provider)}, from the next request. / "
            f"Картинки: {_pair(setup)} через {provider_label(setup.provider)}, со следующего запроса.{animated}")

