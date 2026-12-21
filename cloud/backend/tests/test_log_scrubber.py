# -*- coding: utf-8 -*-
"""The log scrubber knows every configured secret, keeps them for the life of the process, and catches key shapes."""
from __future__ import annotations

import dataclasses
import logging

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from kvist_cloud import secrets as vaultmod
from kvist_cloud.config import AppleSettings, FreedomPaySettings, Settings, WalletSettings, load_settings
from kvist_cloud.main import create_app

STRIPE_KEY = "sk_" + "live_0123456789abcdefghijklmnop"
WEBHOOK = "whsec_" + "0123456789abcdefghijklmnop"
FREEDOM_SECRET = "freedom-synthetic-secret-0123456789"
PLATEGA_SECRET = "platega-synthetic-secret-0123456789"
PLATEGA_MERCHANT = "12345678-1234-1234-1234-123456789012"
EXA_KEY = "exa-synthetic-key-0123456789"
GITHUB_SECRET = "github-synthetic-secret-0123456789"
PEM = ec.generate_private_key(ec.SECP256R1()).private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
).decode()


@pytest.fixture
def full_settings(env, tmp_path):
    key_file = tmp_path / "AuthKey.p8"
    key_file.write_text(PEM)
    return load_settings({
        **env,
        "GITHUB_CLIENT_ID": "id", "GITHUB_CLIENT_SECRET": GITHUB_SECRET,
        "EXA_API_KEY": EXA_KEY,
        "WALLET_ENABLED": "true", "STRIPE_SECRET_KEY": STRIPE_KEY, "STRIPE_PUBLISHABLE_KEY": "pk_live_0123456789",
        "STRIPE_WEBHOOK_SECRET": WEBHOOK,
        "FREEDOMPAY_ENABLED": "true", "FREEDOMPAY_MERCHANT_ID": "123456", "FREEDOMPAY_SECRET": FREEDOM_SECRET,
        "FREEDOMPAY_PRICE_START": "1300.00", "FREEDOMPAY_PRICE_PRO": "3400.00", "FREEDOMPAY_PRICE_MAX": "8600.00",
        "FREEDOMPAY_PRICE_HOURS": "430.00",
        "APPLE_SIGNIN_ENABLED": "true", "APPLE_TEAM_ID": "ABCDE12345", "APPLE_KEY_ID": "ZYXWV98765",
        "APPLE_PRIVATE_KEY_FILE": str(key_file),
        "PLATEGA_MERCHANT_ID": PLATEGA_MERCHANT, "PLATEGA_SECRET": PLATEGA_SECRET,
        "GOOGLE_CLIENT_SECRET": "google-synthetic-secret-0123456789",
        "TELEGRAM_BOT_TOKEN": "bot-synthetic-token-0123456789",
        "TELEGRAM_WEBHOOK_SECRET": "hook-synthetic-secret-0123456789",
        "KVIST_CLOUD_ANTHROPIC_KEY": "anthropic-synthetic-key-0123456789",
        "KVIST_CLOUD_DEEPSEEK_KEY": "deepseek-synthetic-key-0123456789",
    })


def _secret_field_names(cls) -> set[str]:
    return {f.name for f in dataclasses.fields(cls) if not f.repr}


def test_every_repr_false_field_is_collected(full_settings):
    collected = set(full_settings.secret_values())
    for owner, cls in ((full_settings, Settings), (full_settings.wallet, WalletSettings),
                       (full_settings.freedompay, FreedomPaySettings), (full_settings.apple, AppleSettings)):
        for name in _secret_field_names(cls):
            assert getattr(owner, name) in collected, f"{cls.__name__}.{name} is not scrubbed"


def test_the_payment_secrets_are_redacted_from_a_log_record(full_settings, caplog, monkeypatch):
    monkeypatch.setattr(vaultmod, "_static", set(), raising=False)
    monkeypatch.setattr(vaultmod, "_live", vaultmod.OrderedDict())
    create_app(full_settings)
    logger = logging.getLogger("kvist.scrubber.test")
    with caplog.at_level(logging.INFO, logger=logger.name):
        for secret in (STRIPE_KEY, WEBHOOK, FREEDOM_SECRET, PLATEGA_SECRET, EXA_KEY, GITHUB_SECRET):
            logger.info("leak %s end", secret)
        logger.info("pem %s end", PEM)
        logger.info("escaped %s end", PEM.replace("\n", "\\n"))
    for record in caplog.records:
        message = record.getMessage()
        assert "leak [redacted] end" == message or message.startswith(("pem ", "escaped "))
        assert "PRIVATE KEY" not in message
        for line in PEM.splitlines()[1:-1]:
            assert line not in message


def test_static_secrets_survive_the_live_cache_overflow(monkeypatch):
    monkeypatch.setattr(vaultmod, "_static", set(), raising=False)
    monkeypatch.setattr(vaultmod, "_live", vaultmod.OrderedDict())
    vaultmod.install_log_scrubber(["static-synthetic-secret-value"])
    for number in range(5000):
        vaultmod.remember(f"per-user-synthetic-key-{number:06d}")
    assert vaultmod.redact("x static-synthetic-secret-value y") == "x [redacted] y"
    assert len(vaultmod._live) <= vaultmod._LIVE_LIMIT


@pytest.mark.parametrize("text", [
    "sk_" + "live_0123456789abcdefghijklmn",
    "sk_" + "test_0123456789abcdefghijklmn",
    "rk_" + "live_0123456789abcdefghijklmn",
    "rk_" + "test_0123456789abcdefghijklmn",
    "whsec_" + "0123456789abcdefghijklmn",
])
def test_stripe_shapes_are_redacted_unregistered(text, monkeypatch):
    monkeypatch.setattr(vaultmod, "_static", set(), raising=False)
    monkeypatch.setattr(vaultmod, "_live", vaultmod.OrderedDict())
    assert vaultmod.redact(f"key={text}!") == "key=[redacted]!"


def test_a_pem_private_key_is_redacted_unregistered(monkeypatch):
    monkeypatch.setattr(vaultmod, "_static", set(), raising=False)
    monkeypatch.setattr(vaultmod, "_live", vaultmod.OrderedDict())
    assert vaultmod.redact(f"before\n{PEM}after") == "before\n[redacted]\nafter"
    assert vaultmod.redact("k=" + PEM.replace("\n", "\\n") + " tail") == "k=[redacted]\\n tail"
