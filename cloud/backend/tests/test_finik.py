# -*- coding: utf-8 -*-
"""Offline contracts for Finik QR payments."""
from __future__ import annotations

import base64
import json
import time

import httpx
import pytest
from conftest import dev_login
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from platega_fake import PLATEGA
from sqlalchemy import select

from kvist_cloud import finik
from kvist_cloud.config import ConfigError, load_settings
from kvist_cloud.db import session_scope
from kvist_cloud.models import BillingCheckout, CheckoutStatus

URL = "/api/finik/checkout"
KEY = rsa.generate_private_key(65537, 2048)
FINIK = {**PLATEGA, "FINIK_ENABLED": "true", "FINIK_ACCOUNT_ID": "account", "FINIK_API_KEY": "test-api-secret",
         "FINIK_PRIVATE_PEM": KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()).decode(),
         "FINIK_PRICE_START": "1200", "FINIK_PRICE_PRO": "2050.50", "FINIK_PRICE_MAX": "7500",
         "FINIK_PRICE_HOURS": "400"}


def test_config(env):
    assert load_settings(env).finik is None
    for key in ("FINIK_API_KEY", "FINIK_PRIVATE_PEM", "FINIK_ACCOUNT_ID", "FINIK_PRICE_PRO"):
        with pytest.raises(ConfigError, match=key):
            load_settings({**env, **FINIK, key: ""})
    assert "test-api-secret" not in repr(load_settings({**env, **FINIK}))


@pytest.fixture
def payment(client_factory, monkeypatch):
    calls = []

    def handle(request):
        assert str(request.url) == "https://api.acquiring.averspay.kg/v1/payment"
        body = json.loads(request.content)
        calls.append(body)
        assert body["Amount"] == 2050.5 and body["Currency"] == "KGS"
        assert body["Data"]["webhookUrl"].endswith(finik.CALLBACK)
        data = ("post\n/v1/payment\nhost:api.acquiring.averspay.kg&x-api-key:test-api-secret&x-api-timestamp:"
                + request.headers["x-api-timestamp"] + "\n"
                + json.dumps(dict(sorted(body.items())), separators=(",", ":")))
        KEY.public_key().verify(base64.b64decode(request.headers["signature"]), data.encode(),
                                padding.PKCS1v15(), hashes.SHA256())
        return httpx.Response(302, headers={"location": "https://qr.finik/example"})

    client = client_factory(handle, **FINIK)
    dev_login(client)
    monkeypatch.setattr(finik, "PROD_KEY", KEY.public_key())
    config = client.get("/api/billing/config").json()
    assert config["finik"]["prices"]["pro"] == "2050.50"
    assert "test-api-secret" not in str(config)
    assert client.post(URL, json={"plan": "pro", "amount": 1}).status_code == 422
    for _ in range(2):
        assert client.post(URL, json={"plan": "pro"}).json() == {"redirect": "https://qr.finik/example"}
    assert len(calls) == 1
    return client, {"transactionId": "tx-1", "status": "SUCCEEDED", "amount": 2050.5,
                    "fields": {"paymentId": calls[0]["PaymentId"]}, "data": {"accountId": "account"}}


def send(client, body, offset=0):
    headers = {"x-api-timestamp": str(int(time.time() * 1000) + offset)}
    message = finik.canonical(finik.CALLBACK, "127.0.0.1:8740", headers, body)
    headers["signature"] = base64.b64encode(KEY.sign(message, padding.PKCS1v15(), hashes.SHA256())).decode()
    return client.post(finik.CALLBACK, json=body, headers=headers)


def test_only_fresh_signed_matching_payment_grants_once(payment):
    client, body = payment
    assert client.post(finik.CALLBACK, json=body).status_code == 401
    assert send(client, body, -600000).status_code == 401
    assert send(client, {**body, "data": {"accountId": "other"}}).status_code == 400
    assert send(client, {**body, "status": "failed"}).status_code == 200
    assert client.get("/api/billing/subscription").json()["status"] == "none"
    for _ in range(2):
        assert send(client, body).status_code == 200
    assert client.get("/api/billing/subscription").json()["plan"] == "pro"
    with session_scope(client.app.state.session_factory) as db:
        assert db.scalar(select(BillingCheckout)).status == CheckoutStatus.PAID


@pytest.mark.parametrize("change", [{"amount": 2}, {"currency": "USD"}])
def test_mismatch(payment, change):
    client, body = payment
    assert send(client, {**body, **change}).status_code == 200
    with session_scope(client.app.state.session_factory) as db:
        assert db.scalar(select(BillingCheckout)).status == CheckoutStatus.MISMATCH
    assert client.get("/api/billing/subscription").json()["status"] == "none"
