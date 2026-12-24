# -*- coding: utf-8 -*-
"""Vault, scrubbing and the one-request key check, with every provider mocked."""
from __future__ import annotations

import asyncio
import gzip
import zlib

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from kvist_cloud import keys, outbound
from kvist_cloud import secrets as vaultmod
from kvist_cloud.keys import PROVIDERS, check_key, clean_headers, endpoint_problem, kvist_environment
from kvist_cloud.models import User

KEY = "sk-test-0123456789abcdef"


def test_vault_round_trip_and_rotation():
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    token = vaultmod.Vault(old).encrypt(KEY)
    assert KEY not in token
    assert vaultmod.Vault(f"{new},{old}").decrypt(token) == KEY
    with pytest.raises(vaultmod.SecretError):
        vaultmod.Vault(new).decrypt(token)


def test_bad_master_key_is_a_clear_error():
    with pytest.raises(vaultmod.SecretError):
        vaultmod.Vault("not-a-fernet-key")


def test_log_records_without_secrets_keep_their_arguments(caplog):
    import logging

    vaultmod.install_log_scrubber()
    logger = logging.getLogger("uvicorn.access.test")
    with caplog.at_level(logging.INFO, logger="uvicorn.access.test"):
        logger.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:1", "GET", "/", "1.1", 200)
        logger.info("key %s", KEY)
    clean, dirty = caplog.records[-2:]
    assert clean.args == ("127.0.0.1:1", "GET", "/", "1.1", 200)
    assert dirty.getMessage() == "key [redacted]"


def test_redact_known_and_unregistered_shapes():
    assert vaultmod.redact(f"key={KEY}!") == "key=[redacted]!"
    assert vaultmod.redact("custom-secret-value here", ["custom-secret-value"]) == "[redacted] here"
    assert vaultmod.redact("Authorization: Bearer abcdefghijklmnopqrstuv") == "Authorization: [redacted]"
    assert vaultmod.redact_obj({"a": [f"x {KEY}"], "n": 3}) == {"a": ["x [redacted]"], "n": 3}
    assert vaultmod.last4(KEY) == "cdef"


async def run_check(handler, provider, **kw):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await check_key(client, provider, KEY, **kw)


@pytest.mark.parametrize(
    ("provider", "status", "body", "code"),
    [
        ("openai", 200, {"data": []}, ""),
        ("openai", 401, {"error": {"code": "invalid_api_key"}}, "invalid_key"),
        ("openai", 429, {"error": {"code": "insufficient_quota"}}, "no_funds"),
        ("openai", 429, {"error": {"code": "rate_limit_exceeded"}}, "rate_limited"),
        ("anthropic", 401, {"type": "error"}, "invalid_key"),
        ("anthropic", 400, {"error": {"message": "Your credit balance is too low"}}, "no_funds"),
        ("anthropic", 503, {}, "provider_down"),
        ("deepseek", 200, {"is_available": False, "balance_infos": []}, "no_funds"),
        ("deepseek", 200, {"is_available": True, "balance_infos": []}, ""),
        ("deepseek", 402, {}, "no_funds"),
    ],
)
async def test_provider_answers_become_plain_codes(provider, status, body, code):
    result = await run_check(lambda request: httpx.Response(status, json=body), provider)
    assert (result.ok, result.code) == (code == "", code)


async def test_other_provider_checks_the_model():
    def handler(request):
        assert str(request.url) == "https://models.example/v1/models"
        return httpx.Response(200, json={"data": [{"id": "good-model"}]})

    assert (await run_check(handler, "other", base_url="https://models.example/v1", model="good-model")).ok
    result = await run_check(handler, "other", base_url="https://models.example/v1", model="nope")
    assert result.code == "model_not_found"


async def test_unreachable_provider():
    def down(_request):
        raise httpx.ConnectError("refused")

    assert (await run_check(down, "openai")).code == "provider_down"


@pytest.mark.parametrize(
    ("url", "allow_local", "problem"),
    [
        ("https://models.example/v1", False, ""),
        ("http://models.example/v1", False, "bad_endpoint"),
        ("https://127.0.0.1/v1", False, "bad_endpoint"),
        ("https://10.0.0.5/v1", False, "bad_endpoint"),
        ("https://localhost/v1", False, "bad_endpoint"),
        ("http://127.0.0.1:9999/v1", True, ""),
        ("ftp://x/v1", True, "bad_endpoint"),
    ],
)
def test_endpoint_rules(url, allow_local, problem):
    assert endpoint_problem(url, allow_local) == problem


def test_kvist_environment_per_provider():
    user = User(model_provider="deepseek")
    assert kvist_environment(user, KEY) == {"AGENT_LLM_PROVIDER": "deepseek", "DEEPSEEK_API_KEY": KEY}
    other = User(model_provider="other", model_base_url="https://m.example/v1", model_name="m1")
    env = kvist_environment(other, KEY)
    assert env["AGENT_LLM_PROVIDER"] == "omniroute"
    assert env["OMNIROUTE_API_KEY"] == KEY
    assert (env["OMNIROUTE_BASE_URL"], env["AGENT_SMART_MODEL"]) == (other.model_base_url, "m1")


def test_the_core_providers_are_all_offered_none_of_them_first_by_favour():
    from kernel.llm.provider_registry import MANUAL_OPENAI_PROVIDERS

    ids = list(PROVIDERS)
    assert ids[0] == "deepseek"
    assert 0 < ids.index("anymodel") < len(ids) - 2
    assert set(MANUAL_OPENAI_PROVIDERS) | {"deepseek", "openai", "anthropic", "chatgpt", "other"} == set(ids)
    assert len(ids) == len(MANUAL_OPENAI_PROVIDERS) + 5  # plus four vendors and "other"


def test_registry_provider_environment_uses_the_names_the_core_reads():
    env = kvist_environment(User(model_provider="qwen", model_name="qwen-max"), KEY)
    assert env == {"AGENT_LLM_PROVIDER": "qwen", "QWEN_API_KEY": KEY,
                   "AGENT_FAST_MODEL": "qwen-max", "AGENT_SMART_MODEL": "qwen-max"}
    # No fixed address (a workspace of the customer's own): the address is passed too.
    workspace = User(model_provider="databricks", model_name="m", model_base_url="https://w.example/v1")
    own = kvist_environment(workspace, KEY)
    assert own["DATABRICKS_BASE_URL"] == "https://w.example/v1"


async def test_registry_provider_is_checked_at_its_own_address_and_a_missing_model_list_is_accepted():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, json={"data": [{"id": "models/gemini-x"}]})

    base = PROVIDERS["gemini"].default_base_url
    assert (await run_check(handler, "gemini", base_url=base, model="gemini-x")).ok
    assert seen == [base.rstrip("/") + "/models"]
    vendor = "https://x.example/v1"
    assert (await run_check(lambda r: httpx.Response(404, json={}), "perplexity", base_url=vendor)).ok
    refused = await run_check(lambda r: httpx.Response(401, json={}), "perplexity", base_url=vendor)
    assert refused.code == "invalid_key"


class Chunks(httpx.AsyncByteStream):
    """A long answer, handed out in pieces and counted."""

    def __init__(self, pieces: list[bytes], pause: float = 0.0):
        self.pieces, self.pause, self.read = pieces, pause, 0

    async def __aiter__(self):
        for piece in self.pieces:
            await asyncio.sleep(self.pause)
            self.read += 1
            yield piece


LONG_LIST = [b'{"data": [{"id": "m"}], "pad": "', *[b"x" * 65536] * 100, b'"}']


async def test_an_endpoint_answer_is_read_only_up_to_a_limit():
    answer = Chunks(LONG_LIST)
    result = await run_check(lambda r: httpx.Response(200, stream=answer), "other",
                             base_url="https://x.example/v1", model="m")
    assert result.code == "bad_endpoint"
    assert answer.read <= outbound.MAX_ENDPOINT_ANSWER // 65536 + 2


async def test_an_endpoint_that_trickles_its_answer_is_given_up_on(monkeypatch):
    monkeypatch.setattr(outbound, "ENDPOINT_SECONDS", 0.1, raising=False)
    answer = Chunks([b" "] * 100, pause=0.02)
    result = await run_check(lambda r: httpx.Response(200, stream=answer), "other", base_url="https://x.example/v1")
    assert result.code == "provider_down"
    assert answer.read < 100


async def test_a_compressed_answer_is_read_only_when_its_unpacking_can_be_bounded():
    body = gzip.compress(b'{"data": [{"id": "m"}]}')

    def answer(encoding):
        return lambda r: httpx.Response(200, headers={"content-encoding": encoding}, stream=Chunks([body]))

    seen = []

    def plain(request):
        seen.append(request.headers["accept-encoding"])
        return httpx.Response(200, json={"data": [{"id": "m"}]})

    assert (await run_check(plain, "other", base_url="https://x.example/v1", model="m")).ok
    assert seen == ["identity"]
    assert (await run_check(answer("gzip"), "other", base_url="https://x.example/v1", model="m")).ok
    refused = await run_check(answer("br"), "other", base_url="https://x.example/v1", model="m")
    assert refused.code == "bad_endpoint"


def packed(encoding, *pieces):
    answer = Chunks(list(pieces))
    return answer, lambda r: httpx.Response(200, headers={"content-encoding": encoding}, stream=answer)


def raw_deflate(data: bytes) -> bytes:
    packer = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    return packer.compress(data) + packer.flush()


PACKINGS = [("gzip", gzip.compress), ("deflate", zlib.compress), ("deflate", raw_deflate)]


@pytest.mark.parametrize("encoding,pack", PACKINGS)
async def test_a_small_packed_answer_is_not_unpacked_past_the_limit(monkeypatch, encoding, pack):
    bomb = pack(b'{"data": [], "pad": "' + b"x" * (32 * 1024 * 1024) + b'"}')
    assert len(bomb) < 65536
    produced = []
    real = zlib.decompressobj

    class Counting:
        def __init__(self, *args, **kwargs):
            self.real = real(*args, **kwargs)

        def decompress(self, *args):
            out = self.real.decompress(*args)
            produced.append(len(out))
            return out

        def __getattr__(self, name):
            return getattr(self.real, name)

    monkeypatch.setattr(zlib, "decompressobj", Counting)
    _, handler = packed(encoding, bomb)
    result = await run_check(handler, "other", base_url="https://x.example/v1")
    assert result.code == "bad_endpoint"
    assert sum(produced) <= outbound.MAX_ENDPOINT_ANSWER + 1


@pytest.mark.parametrize("encoding,pack", PACKINGS)
async def test_a_packed_answer_within_the_limit_is_read(encoding, pack):
    body = pack(b'{"data": [{"id": "m"}]}')
    _, handler = packed(encoding, body[:7], body[7:])
    assert (await run_check(handler, "other", base_url="https://x.example/v1", model="m")).ok


async def test_a_damaged_packed_answer_is_unreadable_and_what_follows_a_whole_one_is_not_read():
    _, handler = packed("gzip", b"not gzip at all")
    assert (await run_check(handler, "other", base_url="https://x.example/v1")).code == "bad_endpoint"
    tail, handler = packed("gzip", gzip.compress(b'{"data": []}'), *[b"x" * 65536] * 100)
    assert (await run_check(handler, "other", base_url="https://x.example/v1")).ok
    assert tail.read <= 2


def test_a_model_list_too_long_to_read_is_empty(client_factory):
    from conftest import dev_login

    client = client_factory(lambda request: httpx.Response(200, stream=Chunks(LONG_LIST)), AUTH_DEV_LOGIN="true")
    dev_login(client)
    body = {"provider": "other", "key": KEY, "base_url": "https://x.example/v1"}
    assert client.post("/api/model-catalog", json=body).json() == {"models": []}


def test_registry_provider_needs_a_model_and_keeps_no_foreign_address(client_factory):
    from conftest import dev_login

    client = client_factory(lambda request: httpx.Response(200, json={"data": []}), AUTH_DEV_LOGIN="true")
    dev_login(client)
    body = {"provider": "qwen", "key": KEY, "base_url": "https://evil.example/v1"}
    assert client.post("/api/model-key", json=body).json() == {"ok": False, "code": "model_missing"}
    assert client.post("/api/model-key", json={**body, "model": "qwen-max"}).json()["ok"] is True
    assert client.get("/api/model-key").json()["base_url"] == ""


def test_saved_key_is_encrypted_and_shown_by_last4(client_factory, engine):
    from conftest import dev_login

    client = client_factory(lambda request: httpx.Response(200, json={"is_available": True}), AUTH_DEV_LOGIN="true")
    dev_login(client)
    response = client.post("/api/model-key", json={"provider": "deepseek", "key": KEY})
    assert response.json()["ok"] is True
    assert client.get("/api/model-key").json() == {
        "provider": "deepseek", "label": "DeepSeek", "builtin": False, "model_id": "", "builtin_default": False,
        "last4": "cdef", "base_url": "", "model": "", "headers": [],
        "stream": True, "effort": "", "set": True, "chatgpt_state": "", "chatgpt_email": "",
        "saved": [{"provider": "deepseek", "label": "DeepSeek", "last4": "cdef", "model": "", "base_url": "",
                   "stream": True}],
    }
    from kvist_cloud.db import make_session_factory

    with make_session_factory(engine)() as session:
        stored = session.scalars(select(User)).one().model_key_enc
    assert stored and KEY not in stored


def _subscribe(client) -> None:
    """The built-in default only goes to an account on a metered plan."""
    from conftest import make_subscription

    from kvist_cloud.db import session_scope

    with session_scope(client.app.state.session_factory) as db:
        make_subscription(db, db.get(User, 1))


def test_invalid_key_is_not_saved(client_factory):
    from conftest import dev_login

    client = client_factory(lambda request: httpx.Response(401, json={}), AUTH_DEV_LOGIN="true")
    dev_login(client)
    _subscribe(client)
    assert client.post("/api/model-key", json={"provider": "openai", "key": KEY}).json() == {
        "ok": False, "code": "invalid_key",
    }
    # Nothing was saved, so the account stays on the built-in default.
    assert client.get("/api/model-key").json()["provider"] == "kvist"


# -- extra headers for the customer's own gateway ------------------------------------------------------------

GATEWAY = "https://gw.example/v1"


def gateway_needing_a_session(seen: list):
    """Like OpenCode Go: refuses a request that carries no session header."""
    def handler(request):
        seen.append(dict(request.headers))
        if "x-opencode-session" not in request.headers:
            return httpx.Response(400, json={"error": "Request is missing x-opencode-session"})
        return httpx.Response(200, json={"data": [{"id": "m1"}]})

    return handler


async def test_a_gateway_that_wants_a_session_header_is_checked_with_it():
    seen: list = []
    refused = await run_check(gateway_needing_a_session(seen), "other", base_url=GATEWAY, model="m1")
    assert not refused.ok
    accepted = await run_check(gateway_needing_a_session(seen), "other", base_url=GATEWAY, model="m1",
                               headers={"x-opencode-session": "{session}"})
    assert accepted.ok
    sent = seen[-1]
    # {session} became a real id for this call, and the key's own header is not the customer's to change.
    assert sent["x-opencode-session"] not in ("", "{session}") and len(sent["x-opencode-session"]) == 36
    assert sent["authorization"] == f"Bearer {KEY}"


@pytest.mark.parametrize("headers", [
    {"Authorization": "Bearer x"}, {"host": "evil.example"}, {"Content-Length": "5"}, {"cookie": "a=b"},
    {"proxy-authorization": "x"}, {"bad name": "x"}, {"x:y": "x"}, {"x-ok": ""}, {"x-ok": "line\nbreak"},
    {"x-ok": "é"}, {"x-ok": "v" * 501}, {"x-a": "1", "X-A": "2"}, {f"x-{i}": "v" for i in range(9)}, {"": "v"},
])
def test_header_rules(headers):
    from kvist_cloud.errors import ApiError

    with pytest.raises(ApiError) as refused:
        clean_headers(headers)
    assert refused.value.code == "bad_headers"


def test_effort_is_kept_per_account_and_handed_to_kvist(client_factory, engine):
    from conftest import dev_login

    from kvist_cloud.db import make_session_factory

    client = client_factory(lambda request: httpx.Response(200, json={"is_available": True}), AUTH_DEV_LOGIN="true")
    dev_login(client)
    client.post("/api/model-key", json={"provider": "deepseek", "key": KEY})
    assert client.get("/api/model-key").json()["effort"] == ""
    assert client.put("/api/effort", json={"level": " High "}).json()["effort"] == "high"
    assert client.get("/api/model-key").json()["effort"] == "high"
    with make_session_factory(engine)() as session:
        user = session.scalars(select(User)).one()
        assert kvist_environment(user, KEY)["KVIST_REASONING_EFFORT"] == "high"
    assert client.put("/api/effort", json={"level": "persistent"}).json()["effort"] == "persistent"
    assert User.__table__.c.effort.type.length >= max(map(len, keys.EFFORT_LEVELS)), "PostgreSQL enforces the length"
    client.put("/api/effort", json={"level": "high"})
    assert client.put("/api/effort", json={"level": "extreme"}).status_code == 400
    assert client.get("/api/model-key").json()["effort"] == "high"
    assert client.put("/api/effort", json={"level": ""}).json()["effort"] == ""
    with make_session_factory(engine)() as session:
        assert "KVIST_REASONING_EFFORT" not in kvist_environment(session.scalars(select(User)).one(), KEY)


def test_effort_survives_removing_the_key(client_factory):
    from conftest import dev_login

    client = client_factory(lambda request: httpx.Response(200, json={"is_available": True}), AUTH_DEV_LOGIN="true")
    dev_login(client)
    client.put("/api/effort", json={"level": "low"})
    client.delete("/api/model-key")
    assert client.get("/api/model-key").json()["effort"] == "low"


def test_streaming_is_on_for_other_unless_switched_off_and_never_asked_of_the_rest(client_factory, engine):
    from conftest import dev_login

    from kvist_cloud.db import make_session_factory

    client = client_factory(
        lambda request: httpx.Response(200, json={"data": [{"id": "m1"}]}), AUTH_DEV_LOGIN="true"
    )
    dev_login(client)
    other = {"provider": "other", "key": KEY, "base_url": GATEWAY, "model": "m1"}

    def environment() -> dict:
        with make_session_factory(engine)() as session:
            return kvist_environment(session.scalars(select(User)).one(), KEY)

    assert client.post("/api/model-key", json=other).json()["key"]["stream"] is True
    assert environment()["OMNIROUTE_STREAM"] == "1"
    assert client.post("/api/model-key", json={**other, "stream": False}).json()["key"]["stream"] is False
    assert "OMNIROUTE_STREAM" not in environment()
    # A provider with a fixed address streams by itself; the switch is not offered, so it is not kept.
    client.post("/api/model-key", json={"provider": "deepseek", "key": KEY, "stream": False})
    assert client.get("/api/model-key").json()["stream"] is True
    assert "OMNIROUTE_STREAM" not in environment()


def test_good_headers_are_kept_as_given():
    assert clean_headers({" x-opencode-session ": " {session} ", "X-Team": "kvist-1"}) == {
        "x-opencode-session": "{session}", "X-Team": "kvist-1"}


def test_headers_are_saved_encrypted_listed_by_name_only_and_handed_to_kvist(client_factory, engine):
    from conftest import dev_login

    from kvist_cloud.db import make_session_factory

    seen: list = []
    client = client_factory(gateway_needing_a_session(seen), AUTH_DEV_LOGIN="true")
    dev_login(client)
    body = {"provider": "other", "key": KEY, "base_url": GATEWAY, "model": "m1"}
    assert client.post("/api/model-key", json=body).json() == {"ok": False, "code": "bad_endpoint"}
    secret_value = "team-secret-value-123"
    answer = client.post("/api/model-key", json={
        **body, "headers": {"x-opencode-session": "{session}", "x-team-token": secret_value}}).json()
    assert answer["ok"] is True and answer["key"]["headers"] == ["x-opencode-session", "x-team-token"]
    assert secret_value not in client.get("/api/model-key").text

    with make_session_factory(engine)() as session:
        user = session.scalars(select(User)).one()
        assert user.model_headers_enc and secret_value not in user.model_headers_enc
        assert user.model_header_names == "x-opencode-session,x-team-token"
        import json as jsonmod

        headers = jsonmod.loads(client.app.state.vault.decrypt(user.model_headers_enc))
    env = kvist_environment(user, KEY, headers)
    import json

    assert json.loads(env["OMNIROUTE_HEADERS"]) == {"x-opencode-session": "{session}", "x-team-token": secret_value}
    # Without headers nothing extra is handed over.
    assert "OMNIROUTE_HEADERS" not in kvist_environment(user, KEY)


def test_other_providers_take_no_headers_and_deleting_the_key_drops_them(client_factory, engine):
    from conftest import dev_login

    from kvist_cloud.db import make_session_factory

    client = client_factory(lambda request: httpx.Response(200, json={"is_available": True, "data": [{"id": "m1"}]}),
                            AUTH_DEV_LOGIN="true")
    dev_login(client)
    assert client.post("/api/model-key", json={"provider": "deepseek", "key": KEY,
                                               "headers": {"x-a": "1"}}).json()["key"]["headers"] == []
    client.post("/api/model-key", json={"provider": "other", "key": KEY, "base_url": GATEWAY, "model": "m1",
                                        "headers": {"x-a": "1"}})
    assert client.get("/api/model-key").json()["headers"] == ["x-a"]
    client.delete("/api/model-key")
    assert client.get("/api/model-key").json()["headers"] == []
    with make_session_factory(engine)() as session:
        user = session.scalars(select(User)).one()
        assert (user.model_headers_enc, user.model_header_names) == ("", "")


def test_bad_headers_are_refused_before_anything_is_called(client_factory):
    from conftest import dev_login

    called: list = []
    client = client_factory(lambda request: called.append(1) or httpx.Response(200, json={"data": []}),
                            AUTH_DEV_LOGIN="true")
    dev_login(client)
    answer = client.post("/api/model-key", json={"provider": "other", "key": KEY, "base_url": GATEWAY, "model": "m1",
                                                 "headers": {"Authorization": "Bearer stolen"}})
    assert answer.status_code == 400 and answer.json()["error"]["code"] == "bad_headers"
    assert called == []


# -- switching the model of the saved key -------------------------------------------------------------------

def test_the_saved_key_lists_its_models_and_switches_between_them_with_a_check(client_factory):
    from conftest import dev_login

    seen: list = []

    def gateway(request):
        seen.append(request.headers.get("authorization"))
        return httpx.Response(200, json={"data": [{"id": "m1"}, {"id": "models/m2"}]})

    client = client_factory(gateway, AUTH_DEV_LOGIN="true")
    dev_login(client)
    _subscribe(client)
    client.post("/api/model-key", json={"provider": "other", "key": KEY, "base_url": GATEWAY, "model": "m1"})
    assert client.get("/api/model-catalog/saved").json() == {"models": ["m1", "m2"]}
    switched = client.put("/api/model", json={"model": "m2"}).json()
    assert switched["ok"] is True and switched["key"]["model"] == "m2"
    assert client.put("/api/model", json={"model": "nope"}).json() == {"ok": False, "code": "model_not_found"}
    assert client.get("/api/model-key").json()["model"] == "m2", "a refused model is not kept"
    assert set(seen) == {f"Bearer {KEY}"}, "the saved key is the one used, and it never comes back to the page"


def test_a_provider_that_picks_by_itself_still_lets_the_person_pick(client_factory):
    from conftest import dev_login

    def deepseek(request):
        if request.url.path == "/user/balance":
            return httpx.Response(200, json={"is_available": True})
        return httpx.Response(200, json={"data": [{"id": "deepseek-flash"}, {"id": "deepseek-v4-pro"}]})

    client = client_factory(deepseek, AUTH_DEV_LOGIN="true")
    dev_login(client)
    assert client.get("/api/model-catalog/saved").json() == {"models": []}
    client.post("/api/model-key", json={"provider": "deepseek", "key": KEY})
    assert client.get("/api/model-catalog/saved").json() == {"models": ["deepseek-flash", "deepseek-v4-pro"]}
    assert client.put("/api/model", json={"model": "deepseek-v4-pro"}).json()["key"]["model"] == "deepseek-v4-pro"
    assert client.put("/api/model", json={"model": "nope"}).json() == {"ok": False, "code": "model_not_found"}
    assert client.put("/api/model", json={"model": ""}).json()["key"]["model"] == "", "back to Kvist's choice"


def test_a_picked_model_reaches_kvist_and_auto_sets_none():
    picked = kvist_environment(User(model_provider="deepseek", model_name="deepseek-v4-pro"), KEY)
    assert picked["AGENT_FAST_MODEL"] == picked["AGENT_SMART_MODEL"] == "deepseek-v4-pro"
    assert "AGENT_FAST_MODEL" not in kvist_environment(User(model_provider="deepseek", model_name=""), KEY)


def test_openai_lists_only_its_chat_models(client_factory):
    from conftest import dev_login

    ids = ["gpt-6-astra", "o4-mini", "gpt-4o-realtime-preview", "text-embedding-3-large", "tts-1", "gpt-image-1"]
    client = client_factory(lambda request: httpx.Response(200, json={"data": [{"id": i} for i in ids]}),
                            AUTH_DEV_LOGIN="true")
    dev_login(client)
    client.post("/api/model-key", json={"provider": "openai", "key": KEY})
    assert client.get("/api/model-catalog/saved").json() == {"models": ["gpt-6-astra", "o4-mini"]}



def test_switching_providers_reuses_the_saved_keys(client_factory, engine):
    from conftest import dev_login

    from kvist_cloud.db import make_session_factory

    used: list = []

    def vendors(request):
        used.append((request.url.host, request.headers.get("authorization")))
        if request.url.path == "/user/balance":
            return httpx.Response(200, json={"is_available": True})
        return httpx.Response(200, json={"data": [{"id": "m1"}, {"id": "m2"}]})

    client = client_factory(vendors, AUTH_DEV_LOGIN="true")
    dev_login(client)
    _subscribe(client)
    client.post("/api/model-key", json={"provider": "other", "key": KEY, "base_url": GATEWAY, "model": "m1"})
    other_key = "sk-deepseek-key-9999"
    client.post("/api/model-key", json={"provider": "deepseek", "key": other_key})
    used.clear()
    assert client.get("/api/model-catalog/saved?provider=other").json() == {"models": ["m1", "m2"]}
    assert client.get("/api/model-key").json()["provider"] == "deepseek", "listing does not switch"

    switched = client.put("/api/model", json={"provider": "other", "model": "m2"}).json()["key"]
    assert (switched["provider"], switched["model"], switched["last4"], switched["base_url"]) == (
        "other", "m2", "cdef", GATEWAY)
    assert set(used) == {("gw.example", f"Bearer {KEY}")}, "each provider is asked with its own key"
    with make_session_factory(engine)() as session:
        user = session.scalars(select(User)).one()
        env = kvist_environment(user, client.app.state.vault.decrypt(user.model_key_enc))
    assert env["OMNIROUTE_API_KEY"] == KEY and env["AGENT_SMART_MODEL"] == "m2"

    client.put("/api/model", json={"provider": "deepseek", "model": ""})
    saved = {entry["provider"]: entry["model"] for entry in client.get("/api/model-key").json()["saved"]}
    assert saved == {"other": "m2", "deepseek": ""}, "the model picked there is remembered"
    assert client.put("/api/model", json={"provider": "qwen", "model": "m1"}).json() == {
        "ok": False, "code": "model_fixed"}

    removed = client.delete("/api/model-key").json()
    assert removed["provider"] == "kvist"
    assert [entry["provider"] for entry in removed["saved"]] == ["other"], "only the key in use is forgotten"


def test_the_key_in_use_becomes_a_saved_key_on_upgrade(tmp_path):
    from alembic import command
    from sqlalchemy import create_engine, text

    from kvist_cloud.db import alembic_config

    url = f"sqlite:///{tmp_path / 'old.db'}"
    command.upgrade(alembic_config(url), "0024")
    engine = create_engine(url)
    with engine.begin() as db:
        columns = [row[1] for row in db.execute(text("PRAGMA table_info(users)"))
                   if row[3] and row[4] is None and row[1] != "id"]
        values = {name: "" for name in columns}
        values.update(github_login="a", model_provider="deepseek", model_key_enc="sealed", model_key_last4="1234",
                      model_name="m", session_version=1, created_at="2026-01-01 00:00:00")
        places = ", ".join(f":{name}" for name in values)
        db.execute(text(f"INSERT INTO users ({', '.join(values)}) VALUES ({places})"), values)
    command.upgrade(alembic_config(url), "head")
    with engine.connect() as db:
        rows = db.execute(text("SELECT provider, key_enc, last4, model FROM model_keys")).all()
    engine.dispose()
    assert rows == [("deepseek", "sealed", "1234", "m")]
