# -*- coding: utf-8 -*-
"""Where a person is, as far as the cloud can tell: some vendors' models are locked for some regions."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Session


def locked(db: Session, user_id: int, vendor: str, now: datetime) -> bool:
    """Whether this vendor's models are closed to this person (placeholder: never)."""
    # Target: recent region_signals (ip and payment) place the person where the vendor does not serve (regions.json).
    return False


def record_ip(db: Session, app_state: object, user_id: int, ip: str, source: str, now: datetime) -> None:
    """Remember the country of a sign-in address (placeholder: nothing)."""
    # Target: look the address up in the GeoIP database (settings.geoip_db_path) and add an `ip` region_signal.


def record_payment(db: Session, user_id: int, country: str, source: str, now: datetime) -> None:
    """Remember the country of a payment (placeholder: nothing)."""
    # Target: add a `payment` region_signal with the upper-cased ISO country.
