# -*- coding: utf-8 -*-
"""Where a person is, as far as the cloud can tell: a vendor's models are closed to people it does not serve.

A vendor that finds its models used from a country outside its list may ban the whole key, so every account carries
the countries of its recent signals: sign-in addresses (GeoIP, local database, no network call) and payments (the
bank's or card's country). A VPN hides only the address, so one signal outside a vendor's list within 90 days locks
that vendor's models; 90 clean days lift the lock by themselves.

``regions.json`` lists, per vendor, the countries it serves (``null`` = no known restriction). Anthropic's list is
https://platform.claude.com/docs/en/api/supported-regions, as of 2026-12-21; OpenAI's is
https://developers.openai.com/api/docs/supported-countries and Google's
https://aistudio.google.com/docs/available-regions, both as of 2026-12-28. A vendor that is not in the file gets
Anthropic's, the shortest one: OpenRouter's terms (5.7) make us answer for a closed model shown in the wrong country.
Open weights have no vendor to ask ("" here). Country level cannot tell Crimea, Donetsk and Luhansk (excluded by
Anthropic) from the rest of Ukraine, so the whole of UA stays allowed.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import re
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import utcnow
from .models import RegionSignal

log = logging.getLogger("kvist_cloud.regions")

REGIONS_PATH = Path(__file__).with_name("regions.json")
STRICTEST = "anthropic"
LOCK_WINDOW = timedelta(days=90)
IP_DEDUPE_WINDOW = timedelta(hours=24)
ISO2 = re.compile(r"[A-Z]{2}")
# Platega's PaymentMethodInt (config.PLATEGA_METHODS): SBP and Sberpay are Russian banks, ERIP is Belarusian.
# Card acquiring, international and crypto say nothing about where the person is.
PLATEGA_COUNTRIES = {2: "RU", 14: "RU", 3: "BY"}
FINIK_COUNTRY = "KG"


@lru_cache(maxsize=1)
def _allowed_lists() -> dict[str, frozenset[str] | None]:
    vendors = json.loads(REGIONS_PATH.read_text(encoding="utf-8"))["vendors"]
    return {vendor: None if entry["allowed"] is None else frozenset(entry["allowed"])
            for vendor, entry in vendors.items()}


def _allowed(vendor: str) -> frozenset[str] | None:
    lists = _allowed_lists()
    return lists.get(vendor, lists[STRICTEST]) if vendor else None


def locked(db: Session, user_id: int, vendor: str, now: datetime) -> bool:
    """Whether this vendor's models are closed to this person: a signal of the last 90 days outside its list."""
    allowed = _allowed(vendor)
    if allowed is None:
        return False
    found = db.scalar(select(RegionSignal.id).where(
        RegionSignal.user_id == user_id, RegionSignal.created_at >= now - LOCK_WINDOW,
        RegionSignal.country.not_in(allowed)).limit(1))
    return found is not None


def locking_country(db: Session, user_id: int, vendor: str, now: datetime) -> str:
    """The country of the latest signal that closed this vendor to the person ("" when none did)."""
    allowed = _allowed(vendor)
    if allowed is None:
        return ""
    return db.scalar(select(RegionSignal.country).where(
        RegionSignal.user_id == user_id, RegionSignal.created_at >= now - LOCK_WINDOW,
        RegionSignal.country.not_in(allowed)).order_by(RegionSignal.created_at.desc(), RegionSignal.id.desc())
        .limit(1)) or ""


# The countries a person is likely to be named after: the vendors' lists leave out Russia, Belarus, China, Iran and
# the like, and a payment or a sign-in places people mostly in their neighbourhood. Anything else shows its code.
COUNTRY_NAMES = {
    "RU": ("Россия", "Russia"), "BY": ("Беларусь", "Belarus"), "KG": ("Киргизия", "Kyrgyzstan"),
    "KZ": ("Казахстан", "Kazakhstan"), "UZ": ("Узбекистан", "Uzbekistan"), "TJ": ("Таджикистан", "Tajikistan"),
    "TM": ("Туркменистан", "Turkmenistan"), "AM": ("Армения", "Armenia"), "AZ": ("Азербайджан", "Azerbaijan"),
    "GE": ("Грузия", "Georgia"), "MD": ("Молдова", "Moldova"), "UA": ("Украина", "Ukraine"),
    "CN": ("Китай", "China"), "HK": ("Гонконг", "Hong Kong"), "MO": ("Макао", "Macao"), "IR": ("Иран", "Iran"),
    "KP": ("КНДР", "North Korea"), "SY": ("Сирия", "Syria"), "CU": ("Куба", "Cuba"),
    "AF": ("Афганистан", "Afghanistan"),
    "MM": ("Мьянма", "Myanmar"), "VE": ("Венесуэла", "Venezuela"), "SD": ("Судан", "Sudan"),
    "TR": ("Турция", "Turkey"), "AE": ("ОАЭ", "United Arab Emirates"), "IN": ("Индия", "India"),
    "US": ("США", "United States"), "GB": ("Великобритания", "United Kingdom"), "DE": ("Германия", "Germany"),
    "FR": ("Франция", "France"), "IT": ("Италия", "Italy"), "ES": ("Испания", "Spain"), "PL": ("Польша", "Poland"),
    "LV": ("Латвия", "Latvia"), "LT": ("Литва", "Lithuania"), "EE": ("Эстония", "Estonia"),
    "FI": ("Финляндия", "Finland"), "SE": ("Швеция", "Sweden"), "NO": ("Норвегия", "Norway"),
    "NL": ("Нидерланды", "Netherlands"), "CH": ("Швейцария", "Switzerland"), "CY": ("Кипр", "Cyprus"),
    "RS": ("Сербия", "Serbia"), "IL": ("Израиль", "Israel"), "JP": ("Япония", "Japan"),
    "KR": ("Южная Корея", "South Korea"), "VN": ("Вьетнам", "Vietnam"), "TH": ("Таиланд", "Thailand"),
    "CA": ("Канада", "Canada"), "BR": ("Бразилия", "Brazil"), "EG": ("Египет", "Egypt"),
}


def country_name(code: str, locale: str) -> str:
    """The name of a country in the person's language (Russian or English); the code itself when not listed."""
    names = COUNTRY_NAMES.get(code)
    if names is None:
        return code
    return names[0] if locale.lower().startswith("ru") else names[1]


# -- GeoIP ------------------------------------------------------------------------------------------


def geoip_lookup(app_state: object):
    """The country lookup of this app (address -> ISO code or None), built once; None without a usable database."""
    if hasattr(app_state, "geoip"):
        return app_state.geoip
    app_state.geoip = _open_geoip(getattr(getattr(app_state, "settings", None), "geoip_db_path", ""))
    return app_state.geoip


def _open_geoip(path: str):
    if not path:
        log.warning("regions: no GeoIP database configured, sign-in addresses are not placed")
        return None
    try:
        import maxminddb
    except ImportError:
        log.warning("regions: the maxminddb package is not installed, sign-in addresses are not placed")
        return None
    try:
        reader = maxminddb.open_database(path)
    except (OSError, ValueError) as error:
        log.warning("regions: cannot open the GeoIP database (%s), sign-in addresses are not placed",
                    type(error).__name__)
        return None

    def country_of(address: str) -> str | None:
        record = reader.get(address)
        iso = ((record or {}).get("country") or {}).get("iso_code")
        return iso if isinstance(iso, str) else None

    return country_of


def country_of_ip(app_state: object, ip: str) -> str | None:
    """The country of a public address; private, malformed and unknown addresses are nowhere."""
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return None
    lookup = geoip_lookup(app_state)
    if lookup is None or not address.is_global:
        return None
    country = lookup(str(address))
    return country.upper() if country and ISO2.fullmatch(country.upper()) else None


# -- signals ----------------------------------------------------------------------------------------


def record_ip(db: Session, app_state: object, user_id: int, ip: str, source: str, now: datetime) -> None:
    """Remember the country of a sign-in address, once a day per country and source."""
    country = country_of_ip(app_state, ip)
    if country is None:
        return
    seen = db.scalar(select(RegionSignal.id).where(
        RegionSignal.user_id == user_id, RegionSignal.kind == "ip", RegionSignal.country == country,
        RegionSignal.source == source, RegionSignal.created_at >= now - IP_DEDUPE_WINDOW).limit(1))
    if seen is None:
        db.add(RegionSignal(user_id=user_id, kind="ip", country=country, source=source, created_at=now))


def record_login(db: Session, request: Request, user_id: int) -> None:
    """The one call every successful sign-in path makes (the socket peer, never a forwarding header)."""
    record_ip(db, request.app.state, user_id, request.client.host if request.client else "", "login", utcnow())


def record_payment(db: Session, user_id: int, country: str, source: str, now: datetime) -> None:
    """Remember the country of a payment (a bank or a card)."""
    code = country.strip().upper() if isinstance(country, str) else ""
    if not ISO2.fullmatch(code):
        log.warning("regions: a payment from %s carried no valid country", source)
        return
    db.add(RegionSignal(user_id=user_id, kind="payment", country=code, source=source, created_at=now))


def platega_country(method: int) -> str | None:
    """The country a Platega method places the payer in, or None when the method says nothing."""
    return PLATEGA_COUNTRIES.get(method)


def card_country(intent: dict) -> str | None:
    """The card's country in a Stripe PaymentIntent, when the payload carries its charge."""
    charge = intent.get("latest_charge")
    details = (charge if isinstance(charge, dict) else intent).get("payment_method_details")
    card = details.get("card") if isinstance(details, dict) else None
    country = card.get("country") if isinstance(card, dict) else None
    return country if isinstance(country, str) else None
