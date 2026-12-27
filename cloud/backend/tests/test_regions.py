# -*- coding: utf-8 -*-
"""Region locks: what each signal records, what locks a vendor, and that the payment and sign-in hooks fire."""
from __future__ import annotations

import json
import logging
from datetime import timedelta
from types import SimpleNamespace

import pytest
from conftest import dev_login, make_user
from platega_fake import callback, open_checkout, paid_client, pay_and_notify
from sqlalchemy import select
from stripe_fake import open_checkout as wallet_checkout
from stripe_fake import pay, wallet_client
from test_appauth import NONCE, code_from
from test_apple import apple_env, native  # noqa: F401,F811
from test_finik import payment, send  # noqa: F401,F811
from test_google_delivery import cloud  # noqa: F401,F811

from kvist_cloud import regions
from kvist_cloud.db import session_scope, utcnow
from kvist_cloud.models import RegionSignal

# The countries on https://platform.claude.com/docs/en/api/supported-regions (2026-12-21).
ANTHROPIC_COUNT = 175
ALLOWED = ("KG", "KZ", "UZ", "TJ", "TM", "AM", "GE", "AZ", "UA", "US", "DE", "TR", "AE")
BLOCKED = ("RU", "BY", "CN", "HK", "IR", "KP")


def signals(db, user_id: int = 1) -> list[RegionSignal]:
    return list(db.scalars(select(RegionSignal).where(RegionSignal.user_id == user_id).order_by(RegionSignal.id)))


def state_with(country_by_ip: dict[str, str]) -> SimpleNamespace:
    """An app state whose GeoIP is already built (a plain table), as geoip_lookup caches it."""
    return SimpleNamespace(geoip=lambda ip: country_by_ip.get(ip))


# -- the table --------------------------------------------------------------------------------------


def test_anthropic_allowlist(db):
    allowed = json.loads(regions.REGIONS_PATH.read_text(encoding="utf-8"))["vendors"]["anthropic"]["allowed"]
    assert len(allowed) == len(set(allowed)) == ANTHROPIC_COUNT
    assert all(len(code) == 2 and code.isupper() for code in allowed)
    user = make_user(db)
    now = utcnow()
    for code in ALLOWED:
        assert code in allowed, code
    for code in BLOCKED:
        assert code not in allowed, code
    for code in BLOCKED:
        db.add(RegionSignal(user_id=user.id, kind="payment", country=code, source="t", created_at=now))
        db.flush()
        assert regions.locked(db, user.id, "anthropic", now)
        db.query(RegionSignal).delete()
    for code in ALLOWED:
        db.add(RegionSignal(user_id=user.id, kind="payment", country=code, source="t", created_at=now))
    db.flush()
    assert not regions.locked(db, user.id, "anthropic", now)


def test_a_vendor_without_a_list_is_closed_where_anthropic_is_and_open_weights_nowhere(db):
    user = make_user(db)
    now = utcnow()
    db.add(RegionSignal(user_id=user.id, kind="payment", country="RU", source="platega", created_at=now))
    db.flush()
    assert not regions.locked(db, user.id, "deepseek", now)
    assert not regions.locked(db, user.id, "", now)
    for vendor in ("somebody-new", "openai", "google"):
        assert regions.locked(db, user.id, vendor, now)
        assert regions.locking_country(db, user.id, vendor, now) == "RU"
    assert regions.locked(db, user.id, "anthropic", now)


def test_no_signals_means_not_locked(db):
    assert not regions.locked(db, make_user(db).id, "anthropic", utcnow())


# -- the lock over time -----------------------------------------------------------------------------


def test_a_vpn_does_not_lift_the_lock(db):
    user, now = make_user(db), utcnow()
    regions.record_payment(db, user.id, "RU", "platega", now - timedelta(days=20))
    regions.record_ip(db, state_with({"8.8.8.8": "NL"}), user.id, "8.8.8.8", "login", now)
    assert [s.country for s in signals(db)] == ["RU", "NL"]
    assert regions.locked(db, user.id, "anthropic", now)


def test_ninety_clean_days_unlock(db):
    user, now = make_user(db), utcnow()
    regions.record_payment(db, user.id, "RU", "platega", now - timedelta(days=91))
    regions.record_payment(db, user.id, "KG", "finik", now - timedelta(days=1))
    assert not regions.locked(db, user.id, "anthropic", now)
    regions.record_payment(db, user.id, "BY", "platega", now - timedelta(days=89))
    assert regions.locked(db, user.id, "anthropic", now)
    assert not regions.locked(db, user.id, "anthropic", now + timedelta(days=2))


def test_another_persons_signal_does_not_lock(db):
    first, second = make_user(db), make_user(db, "other", 2)
    regions.record_payment(db, first.id, "RU", "platega", utcnow())
    assert not regions.locked(db, second.id, "anthropic", utcnow())


# -- recording --------------------------------------------------------------------------------------


def test_ip_signals_are_deduplicated_per_day_country_and_source(db):
    user, now = make_user(db), utcnow()
    state = state_with({"8.8.8.8": "KG", "1.1.1.1": "RU"})
    for _ in range(3):
        regions.record_ip(db, state, user.id, "8.8.8.8", "login", now)
        db.flush()
    assert len(signals(db)) == 1
    regions.record_ip(db, state, user.id, "1.1.1.1", "login", now)
    regions.record_ip(db, state, user.id, "8.8.8.8", "work", now)
    db.flush()
    assert [(s.country, s.source) for s in signals(db)] == [("KG", "login"), ("RU", "login"), ("KG", "work")]
    regions.record_ip(db, state, user.id, "8.8.8.8", "login", now + timedelta(hours=25))
    db.flush()
    assert len(signals(db)) == 4


@pytest.mark.parametrize("ip", ["10.0.0.5", "192.168.1.1", "127.0.0.1", "::1", "fe80::1", "testclient", "",
                                "999.1.1.1"])
def test_private_and_malformed_addresses_are_ignored(db, ip):
    user = make_user(db)
    state = state_with({ip: "RU"})
    regions.record_ip(db, state, user.id, ip, "login", utcnow())
    db.flush()
    assert signals(db) == []


@pytest.mark.parametrize("bad", ["", "R", "RUS", "r1", "12", "R U", None, 7])
def test_bad_payment_countries_are_refused_and_logged(db, caplog, bad):
    user = make_user(db)
    with caplog.at_level(logging.WARNING, logger="kvist_cloud.regions"):
        regions.record_payment(db, user.id, bad, "stripe", utcnow())
    db.flush()
    assert signals(db) == []
    assert "no valid country" in caplog.text


def test_payment_country_is_upper_cased(db):
    user = make_user(db)
    regions.record_payment(db, user.id, " ru ", "platega", utcnow())
    db.flush()
    assert [(s.kind, s.country) for s in signals(db)] == [("payment", "RU")]


def test_an_address_the_database_does_not_know_records_nothing(db):
    user = make_user(db)
    regions.record_ip(db, state_with({}), user.id, "8.8.8.8", "login", utcnow())
    db.flush()
    assert signals(db) == []


# -- the GeoIP database -----------------------------------------------------------------------------


def test_missing_geoip_database_is_logged_once_and_places_nobody(db, caplog):
    state = SimpleNamespace(settings=SimpleNamespace(geoip_db_path=""))
    user = make_user(db)
    with caplog.at_level(logging.WARNING, logger="kvist_cloud.regions"):
        for _ in range(3):
            regions.record_ip(db, state, user.id, "8.8.8.8", "login", utcnow())
    db.flush()
    assert signals(db) == []
    assert caplog.text.count("no GeoIP database configured") == 1
    assert regions.geoip_lookup(state) is None


def test_an_unreadable_geoip_file_or_missing_package_does_not_break_sign_in(db, tmp_path, caplog):
    broken = tmp_path / "broken.mmdb"
    broken.write_bytes(b"not a database")
    state = SimpleNamespace(settings=SimpleNamespace(geoip_db_path=str(broken)))
    with caplog.at_level(logging.WARNING, logger="kvist_cloud.regions"):
        regions.record_ip(db, state, make_user(db).id, "8.8.8.8", "login", utcnow())
    assert signals(db) == []
    assert "sign-in addresses are not placed" in caplog.text


def test_geoip_reader_maps_the_record_to_an_iso_code(tmp_path, monkeypatch):
    class Reader:
        def get(self, address):
            return {"8.8.8.8": {"country": {"iso_code": "kg"}}, "1.1.1.1": {"registered_country": {}}}.get(address)

    module = SimpleNamespace(open_database=lambda path: Reader())
    monkeypatch.setitem(__import__("sys").modules, "maxminddb", module)
    state = SimpleNamespace(settings=SimpleNamespace(geoip_db_path=str(tmp_path / "x.mmdb")))
    assert regions.country_of_ip(state, "8.8.8.8") == "KG"
    assert regions.country_of_ip(state, "1.1.1.1") is None
    assert regions.country_of_ip(state, "9.9.9.9") is None


# -- the hooks --------------------------------------------------------------------------------------


def paid_signals(client) -> list[tuple[str, str, str]]:
    with session_scope(client.app.state.session_factory) as db:
        return [(s.kind, s.country, s.source) for s in signals(db)]


def test_sign_in_records_the_address_country(client_factory, monkeypatch):
    seen = []
    monkeypatch.setattr(regions, "country_of_ip", lambda state, ip: seen.append(ip) or "KZ")
    client = client_factory(lambda request: None, AUTH_DEV_LOGIN="true")
    dev_login(client)
    assert seen and paid_signals(client) == [("ip", "KZ", "login")]


def _any_country(monkeypatch, country="KZ"):
    monkeypatch.setattr(regions, "country_of_ip", lambda state, ip: country)


def test_google_sign_in_records_the_address_country(cloud, monkeypatch):  # noqa: F811
    # The fixture's consent() is the Google sign-in: dev_login (GitHub) was never used.
    _any_country(monkeypatch)
    client, _ = cloud
    client.cookies.clear()
    from test_google_delivery import consent

    consent(client)
    assert ("ip", "KZ", "login") in paid_signals(client)


def test_apple_app_sheet_sign_in_records_the_address_country(client_factory, apple_env, monkeypatch):  # noqa: F811
    from apple_fake import FakeApple

    _any_country(monkeypatch)
    client = client_factory(FakeApple(), **apple_env)
    assert native(client).status_code == 200
    assert paid_signals(client) == [("ip", "KZ", "login")]


def test_apple_web_sign_in_records_the_address_country(client_factory, apple_env, monkeypatch):  # noqa: F811
    from urllib.parse import parse_qs, urlparse

    from apple_fake import SERVICES, FakeApple, id_token

    from kvist_cloud import apple

    _any_country(monkeypatch)
    client = client_factory(FakeApple(), **apple_env)
    start = client.get("/auth/apple/login?next=/m/", follow_redirects=False)
    query = parse_qs(urlparse(start.headers["location"]).query)
    form = {"state": query["state"][0], "code": "c.web", "id_token": id_token(SERVICES, query["nonce"][0])}
    cookies = {apple.STATE_COOKIE: start.cookies[apple.STATE_COOKIE]}
    done = client.post("/auth/apple/callback", data=form, cookies=cookies, follow_redirects=False)
    assert done.status_code == 303
    assert paid_signals(client) == [("ip", "KZ", "login")]


def test_the_apps_code_exchange_records_the_address_country(client_factory, monkeypatch):
    browser = client_factory(AUTH_DEV_LOGIN="true")
    dev_login(browser)
    code = code_from(browser.get(f"/auth/app/start?nonce={NONCE}", follow_redirects=False))
    _any_country(monkeypatch, "UZ")
    web_view = client_factory(AUTH_DEV_LOGIN="true")
    web_view.get(f"/auth/app/exchange?code={code}&nonce={NONCE}", follow_redirects=False)
    assert ("ip", "UZ", "login") in paid_signals(web_view)


def test_platega_sbp_places_the_payer_in_russia_crypto_nowhere(client_factory):
    client, platega = paid_client(client_factory)
    pay_and_notify(client, platega, "start")
    assert paid_signals(client) == [("payment", "RU", "platega")]


def test_platega_crypto_and_unpaid_checkouts_leave_no_signal(client_factory):
    client, platega = paid_client(client_factory)
    transaction = open_checkout(client, "start")
    platega.pay(transaction, "CANCELED")
    assert callback(client, transaction, status="CANCELED").status_code == 200
    assert paid_signals(client) == []
    assert regions.platega_country(13) is None and regions.platega_country(12) is None
    assert regions.platega_country(2) == "RU" and regions.platega_country(14) == "RU"
    assert regions.platega_country(3) == "BY"


def test_finik_payment_places_the_payer_in_kyrgyzstan(payment):  # noqa: F811
    client, body = payment
    assert send(client, {**body, "status": "failed"}).status_code == 200
    assert paid_signals(client) == []
    assert send(client, body).status_code == 200
    assert send(client, body).status_code == 200
    assert paid_signals(client) == [("payment", "KG", "finik")]


def test_stripe_card_country_is_recorded_when_the_payload_carries_it(client_factory):
    client, stripe = wallet_client(client_factory)
    stripe.tamper = {"latest_charge": {"payment_method_details": {"card": {"country": "de"}}}}
    assert pay(client, wallet_checkout(client)).status_code == 200
    assert paid_signals(client) == [("payment", "DE", "stripe")]


def test_stripe_is_asked_for_the_charge_so_the_card_country_arrives(client_factory):
    client, stripe = wallet_client(client_factory)
    stripe.card_country = "KZ"
    assert pay(client, wallet_checkout(client)).status_code == 200
    assert paid_signals(client) == [("payment", "KZ", "stripe")]
    created = stripe.paid()[0]
    assert "expand%5B%5D=latest_charge" in created.content.decode()


def test_stripe_without_a_card_country_records_nothing(client_factory):
    client, stripe = wallet_client(client_factory)
    assert pay(client, wallet_checkout(client)).status_code == 200
    assert paid_signals(client) == []
    assert regions.card_country({"latest_charge": "ch_1"}) is None
    assert regions.card_country({"latest_charge": {"payment_method_details": {"card": {"country": 5}}}}) is None
