from __future__ import annotations

import pytest

from kernel.config import config_info
from kernel.config import user_config
from kernel.llm.llm_clients import MANUAL_OPENAI_PROVIDERS

_CREDENTIAL_ENVS = (
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "GROQ_API_KEY",
    "OMNIROUTE_API_KEY",
    "OPENROUTER_API_KEY",
    "AGENT_FAST_MODEL",
    "AGENT_SMART_MODEL",
    "AGENT_PLANNER_MODEL",
)


@pytest.fixture
def isolated_config(tmp_path, monkeypatch):
    # HOME/USERPROFILE are already redirected to tmp_path by the autouse
    # fixture in conftest.py.
    for env in _CREDENTIAL_ENVS:
        monkeypatch.delenv(env, raising=False)
    (tmp_path / ".kvist").mkdir()
    return tmp_path


def test_build_config_info_reports_saved_defaults_and_credentials(isolated_config):
    user_config.save_user_config(
        {
            "llm_provider": "openai",
            "openai_api_key": "fixture-not-a-real-key",
            "role_selection": "coder",
        }
    )

    info = config_info.build_config_info()

    assert info["ok"] is True
    assert info["saved_provider"] == "openai"
    assert info["saved_role"] == "coder"

    by_id = {provider["id"]: provider for provider in info["providers"]}
    assert set(by_id) == {
        "openai", "anthropic", "deepseek", "openrouter", "omniroute", "freeflow", "chatgpt", "claude-agent",
    } | set(MANUAL_OPENAI_PROVIDERS)
    assert [p["id"] for p in info["providers"]][:3] == ["openai", "anthropic", "deepseek"]

    provider_ids = [provider["id"] for provider in info["providers"]]
    assert provider_ids.index("codex-relay") == provider_ids.index("deepseek") + 1
    relay = by_id["codex-relay"]
    assert relay["label"] == "Codex Relay"
    assert relay["icon"] == "relay"
    assert relay["requires_manual_models"] is True
    assert relay["options"] == []
    assert relay["has_credentials"] is False

    qwen = by_id["qwen"]
    assert qwen["requires_manual_models"] is True
    assert qwen["options"] == []

    openai = by_id["openai"]
    assert openai["has_credentials"] is True
    assert openai["missing_keys"] == []
    assert openai["defaults"]["fast"]  # a real default model, not a placeholder
    assert openai["options"]  # selectable suggestions are exposed

    anthropic = by_id["anthropic"]
    assert anthropic["has_credentials"] is False
    assert anthropic["missing_keys"] == ["Anthropic API key"]


def test_build_config_info_defaults_to_auto_role(isolated_config):
    info = config_info.build_config_info()
    assert info["saved_role"] == "auto"
    assert info["custom_providers"] == []


def test_build_config_info_includes_custom_providers(isolated_config):
    user_config.save_user_config(
        {
            "llm_provider": "custom:deepseek",
            "custom_providers": {
                "deepseek": {
                    "base_url": "https://api.deepseek.com/v1",
                    "api_key": "fixture-key",
                    "models": {
                        "fast": "deepseek-v4-pro",
                        "smart": "deepseek-v4-pro",
                    },
                },
                "keyless": {
                    "base_url": "https://api.example.com/v1",
                    "models": {"fast": "m", "smart": "m"},
                },
            },
        }
    )

    info = config_info.build_config_info()

    assert info["saved_provider"] == "custom:deepseek"
    by_id = {entry["id"]: entry for entry in info["custom_providers"]}
    assert set(by_id) == {"custom:deepseek", "custom:keyless"}

    deepseek = by_id["custom:deepseek"]
    assert deepseek["custom"] is True
    assert deepseek["requires_manual_models"] is True
    assert deepseek["base_url"] == "https://api.deepseek.com/v1"
    assert deepseek["has_credentials"] is True
    assert deepseek["defaults"]["smart"] == "deepseek-v4-pro"

    keyless = by_id["custom:keyless"]
    assert keyless["has_credentials"] is False
    assert keyless["missing_keys"] == ["API key"]


def test_a_custom_provider_has_no_brand(isolated_config):
    user_config.save_user_config(
        {
            "custom_providers": {
                "my-gateway": {
                    "base_url": "https://example.invalid/v1",
                    "api_key": "fixture-not-a-real-key",
                    "models": {"fast": "claude-haiku-4-5", "smart": "claude-opus-5"},
                }
            }
        }
    )
    info = config_info.build_config_info()
    custom = next(entry for entry in info["custom_providers"] if entry["id"] == "custom:my-gateway")
    assert custom["icon"] == ""
    # The gateway has no brand of its own, but the models behind it do.
    assert custom["model_icons"] == {"claude-haiku-4-5": "anthropic", "claude-opus-5": "anthropic"}
