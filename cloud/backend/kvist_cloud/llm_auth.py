# -*- coding: utf-8 -*-
"""Who is calling the model gateway: a task's own token or a person's kvk_ API key."""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import secrets
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import ledger, plans, vendor_keys
from .auth import ban_active
from .config import Settings
from .db import utcnow
from .llm_catalog import catalog
from .models import ApiKey, Machine, MachineStatus, Task, TaskStatus, User
from .validation import MAX_ROW_NUMBER

KEY_PREFIX = "kvk_"
MACHINE_KEY_NAME = "Remote machine"
LAST_USED_EVERY = timedelta(minutes=1)


@dataclass(frozen=True, slots=True)
class Caller:
    user_id: int
    task_id: int | None
    api_key_id: int | None
    models: frozenset[str]
    # Set for the service's own key of a Remote machine: the caller is Kvist at work there, not the person's own tool.
    machine_id: int | None = None

    @property
    def is_sdk(self) -> bool:
        return self.task_id is None


def task_token(settings: Settings, task_id: int, machine_id: int) -> str:
    """The token a task's Kvist presents to the gateway: `<task>.<machine>.<hmac>`."""
    message = f"kvist-llm:{task_id}:{machine_id}".encode()
    return f"{task_id}.{machine_id}.{hmac.new(settings.session_secret.encode(), message, hashlib.sha256).hexdigest()}"


def key_hash(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode()).hexdigest()


def plan_allows_sdk(plan_id: str) -> bool:
    """Personal keys are for paid metered plans: the trial would be a free API, remote has no hours to spend."""
    return any(plan.id == plan_id for plan in plans.PAID_PLANS)


def account_allows_sdk(db: Session, user_id: int) -> bool:
    subscription = ledger.current_subscription(db, user_id)
    return subscription is not None and plan_allows_sdk(subscription.plan)


def remote_balance_open(db: Session, user_id: int) -> bool:
    """A Remote subscription (the person's own machine, no hours of its own) holding bought hours."""
    subscription = ledger.current_subscription(db, user_id)
    if subscription is None or not plans.get_plan(subscription.plan).own_machine:
        return False
    return ledger.balance_seconds(db, user_id, subscription.current_period_start) > 0


def machine_key_allowed(db: Session, key: ApiKey) -> bool:
    """A Remote machine's key works while the machine is the person's live one, no admin has stopped it, and their
    Remote plan runs."""
    machine = db.get(Machine, key.machine_id) if key.machine_id is not None else None
    if machine is None or machine.user_id != key.user_id or machine.status == MachineStatus.DELETED:
        return False
    if machine.suspended:
        return False
    subscription = ledger.current_subscription(db, key.user_id)
    return subscription is not None and plans.get_plan(subscription.plan).own_machine


def _machine_key_raw(settings: Settings, key_id: int) -> str:
    """Derived, not stored: only the hash is kept, yet each task start can hand the same key to the machine."""
    digest = hmac.new(settings.session_secret.encode(), f"kvist-machine-key:{key_id}".encode(), hashlib.sha256)
    return KEY_PREFIX + digest.hexdigest()


def issue_machine_key(db: Session, settings: Settings, machine: Machine) -> str:
    """The service-managed personal key of a Remote machine (one per machine); made on first use."""
    key = db.scalar(select(ApiKey).where(ApiKey.machine_id == machine.id, ApiKey.user_id == machine.user_id,
                                         ApiKey.revoked_at.is_(None)))
    if key is None:
        key = ApiKey(user_id=machine.user_id, machine_id=machine.id, name=MACHINE_KEY_NAME, prefix="",
                     key_hash=key_hash(f"pending:{secrets.token_hex(16)}"))
        db.add(key)
        db.flush()
        raw = _machine_key_raw(settings, key.id)
        key.prefix, key.key_hash = raw[:12], key_hash(raw)
        return raw
    return _machine_key_raw(settings, key.id)


def revoke_machine_keys(db: Session, machine_id: int) -> None:
    for key in db.scalars(select(ApiKey).where(ApiKey.machine_id == machine_id, ApiKey.revoked_at.is_(None))):
        key.revoked_at = utcnow()


def account_open(db: Session, user_id: int) -> bool:
    """False for a banned account and for one being deleted: a ban stops the model spend at once, whatever key holds."""
    user = db.get(User, user_id)
    if user is None or user.deleted_at is not None or user.delete_requested_at is not None:
        return False
    return not ban_active(user)


def resolve(db: Session, settings: Settings, raw_token: str, peer_ip: str) -> Caller | None:
    """The caller behind a token, or None; malformed input never raises."""
    if raw_token.startswith(KEY_PREFIX):
        return _sdk_caller(db, settings, raw_token)
    return _task_caller(db, settings, raw_token, peer_ip)


def sdk_models(db: Session, settings: Settings) -> frozenset[str]:
    """Models open to personal keys: the operator opens a vendor by pasting its key; until then none of its models."""
    return frozenset(spec.id for spec in catalog().models.values()
                     if spec.sdk and spec.enabled and vendor_keys.has_key(db, settings, spec.vendor))


def _sdk_caller(db: Session, settings: Settings, raw_key: str) -> Caller | None:
    key = db.scalar(select(ApiKey).where(ApiKey.key_hash == key_hash(raw_key)))
    now = utcnow()
    if key is None or key.revoked_at is not None:
        return None
    # A frozen key still resolves: abuse.admit answers it 403 "key_frozen", a 401 would read as a bad key.
    if not account_open(db, key.user_id):
        return None
    # A Remote machine's key rides the same path as an SDK key, but its plan is not one of the PAID_PLANS.
    allowed = machine_key_allowed(db, key) if key.machine_id is not None else account_allows_sdk(db, key.user_id)
    if not allowed:
        return None
    # Once a minute: a busy key would otherwise write a row on every call.
    if key.last_used_at is None or now - key.last_used_at >= LAST_USED_EVERY:
        key.last_used_at = now
        db.commit()
    return Caller(user_id=key.user_id, task_id=None, api_key_id=key.id, models=sdk_models(db, settings),
                  machine_id=key.machine_id)


def _task_caller(db: Session, settings: Settings, raw_token: str, peer_ip: str) -> Caller | None:
    parts = raw_token.split(".")
    # isascii: "²" is a digit to isdigit() and a ValueError to int().
    if len(parts) != 3 or not all(part.isascii() and part.isdigit() for part in parts[:2]) or not parts[2]:
        return None
    task_id, machine_id = int(parts[0]), int(parts[1])
    # The database's integers end at 2**63: a longer number would crash the query instead of failing the lookup.
    if max(task_id, machine_id) > MAX_ROW_NUMBER:
        return None
    task = db.get(Task, task_id)
    if task is None or task.machine_id != machine_id:
        return None
    expected = task_token(settings, task.id, task.machine_id)
    if not hmac.compare_digest(expected.encode(), raw_token.encode()):
        return None
    # A frozen task still resolves, for the same reason as a frozen key.
    if task.status not in {TaskStatus.STARTING, TaskStatus.RUNNING} or not account_open(db, task.user_id):
        return None
    if not task.model_id or catalog().model(task.model_id) is None:
        return None
    if not peer_in_task_networks(settings, peer_ip):
        return None
    return Caller(user_id=task.user_id, task_id=task.id, api_key_id=None, models=catalog().task_models(task.model_id))


def peer_in_task_networks(settings: Settings, peer_ip: str) -> bool:
    try:
        peer = ipaddress.ip_address(peer_ip)
    except ValueError:
        return False
    if isinstance(peer, ipaddress.IPv6Address) and peer.ipv4_mapped is not None:
        peer = peer.ipv4_mapped
    return any(peer in ipaddress.ip_network(net, strict=False) for net in settings.llm_task_networks)
