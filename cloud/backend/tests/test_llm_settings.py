# -*- coding: utf-8 -*-
"""Settings of the built-in models: the task networks and the vendors' monthly caps."""
from __future__ import annotations

import pytest

from kvist_cloud.config import DEFAULT_LLM_TASK_NETWORKS, ConfigError, load_settings


def test_defaults(env):
    settings = load_settings(env)
    assert settings.llm_task_networks == DEFAULT_LLM_TASK_NETWORKS
    assert settings.llm_vendor_monthly_caps_usd == {}


def test_vendor_caps_are_read(env):
    env["KVIST_CLOUD_LLM_VENDOR_MONTHLY_CAPS"] = "anthropic=450, deepseek=200.5"
    assert load_settings(env).llm_vendor_monthly_caps_usd == {"anthropic": 450.0, "deepseek": 200.5}


@pytest.mark.parametrize("raw", ["anthropic", "anthropic=lots", "=450", "anthropic=0", "anthropic=-5"])
def test_a_malformed_cap_is_an_error_not_a_missing_cap(env, raw):
    env["KVIST_CLOUD_LLM_VENDOR_MONTHLY_CAPS"] = raw
    with pytest.raises(ConfigError):
        load_settings(env)


def test_a_bad_network_is_an_error_not_a_skipped_block(env):
    env["KVIST_CLOUD_LLM_TASK_NETWORKS"] = "10.0.0.0/8,not-a-network"
    with pytest.raises(ConfigError):
        load_settings(env)


def test_vendor_keys_are_scrubbed_from_logs(env):
    env["KVIST_CLOUD_ANTHROPIC_KEY"] = "sk-ant-test-secret"
    env["KVIST_CLOUD_DEEPSEEK_KEY"] = "sk-deepseek-test-secret"
    secrets = load_settings(env).secret_values()
    assert "sk-ant-test-secret" in secrets
    assert "sk-deepseek-test-secret" in secrets
