# -*- coding: utf-8 -*-
"""A model id read as a name (kernel/llm/model_names.py), and where the core sends it."""
from __future__ import annotations

import pytest

from kernel.llm.catalog import CATALOG
from kernel.llm.llm_clients import get_model_options
from kernel.llm.model_names import model_name, model_names, name_with_id
from kernel.protocol.frontend_protocol import HelloEvent, UsageEvent

# test_config_native.py runs the same ids through the native program.
NAMES = {
    "claude-opus-5.6": "Claude Opus 5.6",
    "claude-opus-5-5": "Claude Opus 5.5",
    "kr/claude-haiku-4-5-20251001": "Claude Haiku 4.5",
    "claude-3-5-sonnet-20241022": "Claude 3.5 Sonnet",
    "us.anthropic.claude-opus-4-5-20251101-v1:0": "Claude Opus 4.5",
    "gpt-6-astra": "GPT-6 Astra",
    "gpt-4o-mini": "GPT-4o Mini",
    "gpt-image-2.6-flare": "GPT Image 2.6 Flare",
    "o3-mini": "o3 Mini",
    "black-forest-labs/FLUX.1-schnell": "FLUX.1 Schnell",
    "chatgpt-4o-latest": "ChatGPT-4o",
    "vendor/gpt-oss-120b": "GPT-OSS 120B",
    "models/gemini-3.1-pro-preview": "Gemini 3.1 Pro Preview",
    # DeepSeek's releases are told apart by their dates.
    "deepseek-v4.1-flash-1017": "DeepSeek V4.1 Flash 1017",
    "deepseek-ai/DeepSeek-V4.1-Flash-1214": "DeepSeek V4.1 Flash 1214",
    "accounts/fireworks/models/deepseek-v4p1-flash-1214": "DeepSeek V4.1 Flash 1214",
    "vendor/deepseek-v4-1-flash-1017:tee": "DeepSeek V4.1 Flash 1017 TEE",
    "deepseek-v4-pro-0813": "DeepSeek V4 Pro 0813",
    "deepseek-r1-0528": "DeepSeek R1 0528",
    "deepseek-v4.1-flash": "DeepSeek V4.1 Flash",
    "deepseek/deepseek-v4.1-flash": "DeepSeek V4.1 Flash",
    "deepseek-v4-pro": "DeepSeek V4 Pro",
    "mistral-large-2411": "Mistral Large",
    "glm-4-5-air": "GLM-4.5 Air",
    "Qwen/Qwen3-Coder-480B-A35B-Instruct": "Qwen3 Coder 480B A35B Instruct",
    "qwen3:8b": "Qwen3 8B",
    "MiniMaxAI/MiniMax-M3": "MiniMax M3",
    "llama-4-maverick-17b-128e-instruct": "Llama 4 Maverick 17B 128E Instruct",
    # The id does not say which model it is: the catalog does.
    "kimi-for-coding": "Kimi K2.8 Preview",
    "gpt-5.4": "GPT-5.4",
    "auto": "Auto",
    "vendor/": "vendor/",
    "модель-1": "Модель 1",
}


@pytest.mark.parametrize(("model_id", "name"), NAMES.items())
def test_an_id_reads_as_its_vendor_names_the_model(model_id, name):
    assert model_name(model_id) == name


def test_an_id_without_a_date_takes_the_release_known_to_answer_it_at_that_provider():
    assert model_name("deepseek-flash", "deepseek") == "DeepSeek V4.1 Flash 1214"
    assert model_name("deepseek-v4.1-flash", "opencode-go") == "DeepSeek V4.1 Flash 1214"
    assert model_name("deepseek-v4.1-flash", "openrouter") == "DeepSeek V4.1 Flash"


def test_no_id_has_no_name():
    assert model_name("") == ""
    assert model_names(["", "gpt-6-sol"]) == {"gpt-6-sol": "GPT-6 Sol"}


def test_every_model_of_the_catalog_has_a_name_without_advice_in_it():
    for options in CATALOG["model_options"].values():
        for option in options:
            assert option["label"].startswith(model_name(option["value"]).split(" ")[0])
            assert "(" not in model_name(option["value"])


def test_the_id_is_added_only_where_it_says_something_else():
    assert name_with_id("claude-opus-5-5") == "Claude Opus 5.5 (claude-opus-5-5)"
    assert name_with_id("o3") == "o3"


def test_a_live_catalog_is_offered_by_name_with_the_id_beside_it():
    assert get_model_options("openrouter", ["x/gpt-6-sol", "o3"]) == [
        {"value": "o3", "label": "o3", "description": ""},
        {"value": "x/gpt-6-sol", "label": "GPT-6 Sol", "description": "x/gpt-6-sol"},
    ]


def test_events_carry_the_name_beside_the_id():
    hello = HelloEvent(provider="deepseek", models={"fast": "deepseek-flash", "smart": "deepseek-v4-pro"}).to_dict()
    assert hello["models"] == {"fast": "deepseek-flash", "smart": "deepseek-v4-pro"}
    assert hello["model_names"] == {"deepseek-flash": "DeepSeek V4.1 Flash 1214", "deepseek-v4-pro": "DeepSeek V4 Pro"}
    usage = UsageEvent(input_tokens=1, output_tokens=1, model="gpt-6-sol", model_name="GPT-6 Sol").to_dict()
    assert (usage["model"], usage["model_name"]) == ("gpt-6-sol", "GPT-6 Sol")
    assert "model_name" not in UsageEvent(input_tokens=1, output_tokens=1).to_dict()
