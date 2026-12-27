# -*- coding: utf-8 -*-
"""Tables. ledger_entries is append-only: the ORM refuses UPDATE and DELETE on it."""
from __future__ import annotations

import secrets
from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
    false,
    true,
)
from sqlalchemy.orm import Mapped, ORMExecuteState, Session, mapped_column, relationship

from .db import Base, LedgerAppendOnlyError, UTCDateTime, utcnow


class TaskStatus:
    QUEUED = "queued"
    STARTING = "starting"
    RUNNING = "running"
    WAITING_FOR_USER = "waiting_for_user"
    PAUSED = "paused"
    DONE = "done"
    CANCELLED = "cancelled"
    FAILED = "failed"

    # Hold a parallel-task slot on the machine.
    ACTIVE = frozenset({STARTING, RUNNING, WAITING_FOR_USER})
    FINISHED = frozenset({DONE, CANCELLED, FAILED})


class MachineStatus:
    CREATING = "creating"
    ASLEEP = "asleep"
    WAKING = "waking"
    AWAKE = "awake"
    SLEEPING = "sleeping"
    ERROR = "error"
    DELETED = "deleted"


class SubscriptionStatus:
    TRIALING = "trialing"
    ACTIVE = "active"
    PAST_DUE = "past_due"
    CANCELLED = "cancelled"

    USABLE = frozenset({TRIALING, ACTIVE})


class LedgerKind:
    GRANT = "grant"
    PURCHASE = "purchase"
    REFUND = "refund"
    USAGE = "usage"
    REVERSAL = "reversal"
    # An operator's correction, signed: the one kind that may be negative without being usage.
    ADJUSTMENT = "adjustment"
    # A task's vendor cost above its allowance, converted to base seconds (ledger.py).
    MODEL_OVERAGE = "model_overage"
    # A call made with a personal API key, not from a task (llm_billing.py).
    SDK = "sdk"


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # None once the account is deleted (account.py): the same GitHub account may then sign up anew.
    github_id: Mapped[int | None] = mapped_column(BigInteger, unique=True, nullable=True)
    github_login: Mapped[str] = mapped_column(String(100))
    # Sign in with Apple (apple.py): Apple's stable user id, and the refresh token sealed with the client it was issued
    # to, kept only so deleting the account can revoke it.
    google_sub: Mapped[str | None] = mapped_column(String(255), unique=True)
    preview_hash: Mapped[str | None] = mapped_column(String(64), index=True)
    preview_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    gmail_token_enc: Mapped[str] = mapped_column(Text, default="", server_default="")
    gmail_address: Mapped[str] = mapped_column(String(320), default="", server_default="")
    gmail_read: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    telegram_connection: Mapped[str | None] = mapped_column(String(255), unique=True)
    telegram_chats: Mapped[str] = mapped_column(Text, default="", server_default="")
    # Their own private chat with Kvist's bot (telegram_chat.py), the task it goes on with, and the last update taken.
    telegram_chat_id: Mapped[int | None] = mapped_column(BigInteger, unique=True, index=True, nullable=True)
    telegram_task_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    telegram_update: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    # Whether Kvist may read their words for what to remember: "on", "off", or "" while they have not been asked.
    memory: Mapped[str] = mapped_column(String(3), default="", server_default="")
    apple_sub: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    apple_token_enc: Mapped[str] = mapped_column(Text, default="", server_default="")
    name: Mapped[str] = mapped_column(String(200), default="")
    avatar_url: Mapped[str] = mapped_column(String(500), default="")
    email: Mapped[str] = mapped_column(String(320), default="")
    github_token_enc: Mapped[str] = mapped_column(Text, default="")
    github_created_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    trial_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # A deleted account that had used its trial keeps the GitHub id here, so signing up again gives no second trial.
    trial_github_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)
    # Deletion asked for (account.py): signing in again within the grace period cancels it; after it, the sweep
    # erases the account and sets deleted_at.
    delete_requested_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # Raised to sign out every cookie at once.
    session_version: Mapped[int] = mapped_column(Integer, default=1)
    model_provider: Mapped[str] = mapped_column(String(40), default="")
    model_key_enc: Mapped[str] = mapped_column(Text, default="")
    model_key_last4: Mapped[str] = mapped_column(String(4), default="")
    # "other" provider only: the endpoint and the model, neither of them secret.
    model_base_url: Mapped[str] = mapped_column(String(500), default="")
    model_name: Mapped[str] = mapped_column(String(200), default="")
    # "other" provider only: extra HTTP headers a gateway asks for. The values may be secrets, so they are one
    # encrypted JSON object; the names alone (comma-separated) are kept readable so the page can list them.
    model_headers_enc: Mapped[str] = mapped_column(Text, default="", server_default="")
    model_header_names: Mapped[str] = mapped_column(String(600), default="", server_default="")
    # "Other" only: ask the gateway to stream its answers, which is what shows a file being written live.
    model_stream: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    # How hard the model thinks (Kvist's /effort scale); empty means the core's own default.
    effort: Mapped[str] = mapped_column(String(16), default="", server_default="")
    # The built-in model was given by the service, not picked by the person: the interface keeps the choice away.
    builtin_default: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    locale: Mapped[str] = mapped_column(String(5), default="en")
    # Admin rights given from the panel; the owners in ADMIN_GITHUB_LOGINS need no row.
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # The ADMIN_GITHUB_LOGINS name this account holds as owner (auth.is_owner): kept through a GitHub rename, so a
    # stranger who registers the freed name is not the owner.
    owner_login: Mapped[str | None] = mapped_column(String(100), unique=True, nullable=True)
    # A ban lasts until ban_until, or for good when ban_permanent; both empty = not banned.
    ban_until: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    ban_permanent: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    ban_reason: Mapped[str] = mapped_column(String(300), default="", server_default="")
    # "Sign in with ChatGPT": the tokens are one encrypted JSON blob (they must be sent back to OpenAI, so a hash
    # would be useless). "" = never connected, "connected", or "needs_login" once OpenAI refused the renewal.
    chatgpt_enc: Mapped[str] = mapped_column(Text, default="")
    chatgpt_state: Mapped[str] = mapped_column(String(12), default="")
    chatgpt_email: Mapped[str] = mapped_column(String(320), default="")
    chatgpt_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # When the person ticked both boxes (terms of service and privacy policy) after the first sign-in.
    terms_accepted_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # The person's own IANA time zone, as their browser or phone reports it (auth.remember_timezone); "" = not yet seen.
    timezone: Mapped[str] = mapped_column(String(64), default="", server_default="")
    # Bought web searches left (search.py), spent only once the free quota is used up.
    search_credits: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # An operator's own limit of parallel tasks for this person; None = the plan's.
    max_parallel_override: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    # Navigation only, not a schema change: the link is machines.user_id.
    machines: Mapped[list[Machine]] = relationship(back_populates="user")
    saved_keys: Mapped[list[ModelKey]] = relationship(cascade="all, delete-orphan", order_by="ModelKey.id")


class ModelKey(Base):
    """A provider's key and settings, kept when the account switches away (keys.py).

    The ``model_*`` columns of the user are the copy in use, which is all a task's start reads.
    """

    __tablename__ = "model_keys"
    __table_args__ = (UniqueConstraint("user_id", "provider"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    provider: Mapped[str] = mapped_column(String(40))
    key_enc: Mapped[str] = mapped_column(Text)
    last4: Mapped[str] = mapped_column(String(4), default="")
    base_url: Mapped[str] = mapped_column(String(500), default="")
    model: Mapped[str] = mapped_column(String(200), default="")
    headers_enc: Mapped[str] = mapped_column(Text, default="")
    header_names: Mapped[str] = mapped_column(String(600), default="")
    stream: Mapped[bool] = mapped_column(Boolean, default=True)


class VendorKey(Base):
    """A model vendor's API key as the operator pasted it in the admin panel (vendor_keys.py), sealed with the Vault."""

    __tablename__ = "vendor_keys"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    vendor: Mapped[str] = mapped_column(String(40), unique=True)
    key_enc: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    last_check_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_check_ok: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    last_check_message: Mapped[str] = mapped_column(String(120), default="")


class ChatGPTLogin(Base):
    """One open "Sign in with ChatGPT": minutes long, used once, kept only until it ends."""

    __tablename__ = "chatgpt_logins"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    # The browser brings the state back; only its hash is kept here.
    state_hash: Mapped[str] = mapped_column(String(64), unique=True)
    verifier_enc: Mapped[str] = mapped_column(Text)
    nonce: Mapped[str] = mapped_column(String(64))
    redirect_to: Mapped[str] = mapped_column(String(200), default="/onboarding")
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)


class TelegramPair(Base):
    __tablename__ = "telegram_pairs"

    connection: Mapped[str] = mapped_column(String(255), primary_key=True)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)


class TelegramLink(Base):
    """A one-time code in the link the person opens to join their Telegram to the account."""

    __tablename__ = "telegram_links"

    code_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)


class TelegramNote(Base):
    """Which task a message of the bot's was about, so that a reply to it goes there."""

    __tablename__ = "telegram_notes"

    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    message_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    task_id: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Subscription(Base):
    __tablename__ = "subscriptions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    plan: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20))
    current_period_start: Mapped[datetime] = mapped_column(UTCDateTime)
    current_period_end: Mapped[datetime] = mapped_column(UTCDateTime)
    trial_ends_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    cancel_at_period_end: Mapped[bool] = mapped_column(Boolean, default=False)
    trial_reminder_sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class Machine(Base):
    __tablename__ = "machines"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    provider: Mapped[str] = mapped_column(String(40))
    provider_ref: Mapped[str] = mapped_column(String(200), default="")
    migration_ref: Mapped[str] = mapped_column(String(200), default="", server_default="")
    migration_uuid: Mapped[str] = mapped_column(String(36), default="", server_default="")
    status: Mapped[str] = mapped_column(String(20), default=MachineStatus.CREATING)
    status_detail: Mapped[str] = mapped_column(String(300), default="")
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    vcpu: Mapped[int] = mapped_column(Integer)
    memory_gb: Mapped[int] = mapped_column(Integer)
    disk_gb: Mapped[int] = mapped_column(Integer)
    connected: Mapped[bool] = mapped_column(Boolean, default=False)
    # Stopped by an admin: it does not wake and starts nothing until the admin lets it. Our machines only.
    suspended: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # The previous heartbeat: its whole second (server clock) and the tasks it named.
    last_beat_second: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_beat_running: Mapped[list] = mapped_column(JSON, default=list)
    last_active_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    # The release of Kvist and the runner it reported last (updates.py); empty for what the disk image came with.
    runner_release: Mapped[str] = mapped_column(String(32), default="", server_default="")
    # The sites the person is signed in to on it: [{"service", "country"}], as its runner says (services.py).
    connections: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    user: Mapped[User] = relationship(back_populates="machines")


class Project(Base):
    """A named folder on the person's machine. Tasks (sessions) work in it, so what one leaves the next finds."""

    __tablename__ = "projects"
    __table_args__ = (UniqueConstraint("user_id", "folder_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    # What the person typed, and the folder it becomes on the machine (spaces become hyphens).
    name: Mapped[str] = mapped_column(String(60))
    folder: Mapped[str] = mapped_column(String(60))
    # The folder compared without regard to case: "Notes" and "notes" are the same folder, so the same project.
    folder_key: Mapped[str] = mapped_column(String(60))
    # Set when the project is a clone of one of the person's repositories.
    repo_url: Mapped[str] = mapped_column(String(500), default="", server_default="")
    # The person's everyday folder ("My files"): a task started without a project works here, so it finds what the
    # earlier ones left and the files the person uploaded.
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Upload(Base):
    """A file the person put on their machine through the cloud; a task message may name only its own uploads."""

    __tablename__ = "uploads"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    project_id: Mapped[int] = mapped_column(Integer, index=True)
    # Where it landed, relative to the project folder (already made safe).
    path: Mapped[str] = mapped_column(String(500))
    size: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


def new_public_id() -> str:
    """72 random bits, url-safe: a session's address. The row number would be guessable; this is not."""
    return secrets.token_urlsafe(9)


class Task(Base):
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    delivery: Mapped[str] = mapped_column(Text, default="", server_default="")
    delivery_status: Mapped[str] = mapped_column(String(20), default="", server_default="")
    mail_read: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # The chat an errand reports into (errands.py).
    errand: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # Written to from the person's Telegram: its answers go there too.
    telegram: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # The public id opens the session only for its owner.
    public_id: Mapped[str] = mapped_column(String(24), unique=True, index=True, default=new_public_id)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    machine_id: Mapped[int] = mapped_column(ForeignKey("machines.id"), index=True)
    # None for the tasks from before projects existed: each had a folder of its own.
    project_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    goal: Mapped[str] = mapped_column(Text)
    # Generated or named by the person; empty means the page shows the first line of the goal.
    title: Mapped[str] = mapped_column(String(120), default="", server_default="")
    title_manual: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    repo_url: Mapped[str] = mapped_column(String(500), default="")
    status: Mapped[str] = mapped_column(String(20), default=TaskStatus.QUEUED, index=True)
    # Why it is paused or failed: hours_exhausted, provider_unavailable, invalid_key, ...
    status_reason: Mapped[str] = mapped_column(String(60), default="")
    outcome: Mapped[str] = mapped_column(String(20), default="")
    final_message: Mapped[str] = mapped_column(Text, default="")
    resume_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    # A task is a session: what the person wrote after the first goal waits here until the machine has it
    # (it may be asleep, or the plan may have no free slot yet). Cleared when the machine's Kvist says hello.
    pending_text: Mapped[str] = mapped_column(Text, default="", server_default="")
    # The first message when it carries photos (rewritten, see images.py): sent to the machine instead of the
    # goal, which then stays the few words that name the task. Cleared when Kvist on the machine has it.
    start_envelope: Mapped[str] = mapped_column(Text, default="", server_default="")
    # The pending text is a slash command for Kvist (`/memory`), run in the task's session, not a message.
    pending_command: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # Written while the agent was still starting: [{"text", "command"}], oldest first (tasks.send_held).
    held_messages: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    next_seq: Mapped[int] = mapped_column(Integer, default=1)
    # The built-in model the task runs on ("" = the person's own key or ChatGPT) and the coefficient it was
    # started with: base seconds charged per second of running.
    model_id: Mapped[str] = mapped_column(String(60), default="", server_default="")
    model_coef: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    # What the task's calls really cost the vendor, and the part of it above the allowance already charged.
    llm_cost_micros: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    llm_overage_seconds: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    llm_frozen: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # When the task last went into a pause: a pause for hours that ran out resumes by itself after a payment soon after.
    paused_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # The person's own guess of how long the work would have taken them (10m | 1h | 4h | unknown); "" = not asked.
    human_estimate: Mapped[str] = mapped_column(String(8), default="", server_default="")
    # Files the task created or changed, as of its last turn.
    files_made: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class Errand(Base):
    """Work done on a schedule (errands.py). Its reports live in a chat of its own, made by the first run."""

    __tablename__ = "errands"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    project_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    task_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    instruction: Mapped[str] = mapped_column(Text)
    # When it repeats: {"time", "weekdays" | "every_days" + "anchor"} or {"every_minutes"}; {} = once.
    repeat: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    # None: a one-time errand whose time has passed.
    next_run: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True, index=True)
    # The occurrence the current (or last) run is for.
    due_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # A run was started and has not ended; one paused for lack of hours is still this.
    active: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    paused: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    runs: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Failed runs in a row.
    failures: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_run: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # done | failed | stopped | skipped, and the code of the reason for the last two kinds of trouble.
    last_status: Mapped[str] = mapped_column(String(20), default="", server_default="")
    last_reason: Mapped[str] = mapped_column(String(60), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class TaskEvent(Base):
    __tablename__ = "task_events"
    __table_args__ = (UniqueConstraint("task_id", "seq"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    type: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class LedgerEntry(Base):
    __tablename__ = "ledger_entries"
    __table_args__ = (Index("ix_ledger_user_period", "user_id", "period_start"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    period_start: Mapped[datetime] = mapped_column(UTCDateTime)
    kind: Mapped[str] = mapped_column(String(20))
    # Signed: grants, purchases and refunds are positive, usage negative.
    seconds: Mapped[int] = mapped_column(BigInteger)
    machine_id: Mapped[int | None] = mapped_column(ForeignKey("machines.id"), nullable=True)
    task_id: Mapped[int | None] = mapped_column(ForeignKey("tasks.id"), nullable=True, index=True)
    interval_start: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    interval_end: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    reason: Mapped[str] = mapped_column(String(300), default="")
    refers_to: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Dispute(Base):
    __tablename__ = "disputes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    task_id: Mapped[int | None] = mapped_column(ForeignKey("tasks.id"), nullable=True)
    message: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="open")
    resolution: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Export(Base):
    __tablename__ = "exports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    machine_id: Mapped[int] = mapped_column(ForeignKey("machines.id"))
    task_id: Mapped[int | None] = mapped_column(ForeignKey("tasks.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    upload_token_hash: Mapped[str] = mapped_column(String(64), default="")
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    error: Mapped[str] = mapped_column(String(300), default="")
    # JSON list for downloads, {"slides": path} for a preview, empty for the whole folder.
    paths: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class FunnelEvent(Base):
    __tablename__ = "funnel_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    step: Mapped[str] = mapped_column(String(40), index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    # A random id from a first-party cookie, so steps before sign-in join the ones after it.
    visitor_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    # A short qualifier of the step (which starter line, which payment method), never personal data.
    detail: Mapped[str] = mapped_column(String(40), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class CheckoutStatus:
    PENDING = "pending"
    PAID = "paid"
    REVOKED = "revoked"
    # Given up on the payment page. Should the money come after all, it is applied.
    CANCELLED = "cancelled"
    # Platega confirmed a payment that is not what we asked for, or money arrived that cannot be applied.
    # Nothing is credited; an operator looks at the log line with the checkout id.
    MISMATCH = "mismatch"
    NEEDS_REVIEW = "needs_review"


class BillingCheckout(Base):
    """A purchase created by our server. Only a row like this can ever be turned into hours or a plan."""

    __tablename__ = "billing_checkouts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    # A paid plan id, or "hours".
    kind: Mapped[str] = mapped_column(String(20))
    # What we asked Platega to charge; a confirmation must match it exactly.
    amount: Mapped[str] = mapped_column(String(20))
    currency: Mapped[str] = mapped_column(String(8))
    # Platega's payment method id the person picked from the server's list.
    payment_method: Mapped[int] = mapped_column(Integer, default=0)
    # Sent to Platega as the payload and checked on the way back.
    token: Mapped[str] = mapped_column(String(64), unique=True)
    transaction_id: Mapped[str | None] = mapped_column(String(36), unique=True, nullable=True)
    pay_url: Mapped[str] = mapped_column(String(500), default="")
    status: Mapped[str] = mapped_column(String(20), default=CheckoutStatus.PENDING)
    # What a confirmed payment created, so a chargeback can take it back.
    subscription_row_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ledger_entry_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    paid_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)



class Outbox(Base):
    """Emails waiting for a mail provider; the MVP only queues them."""

    __tablename__ = "outbox"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(40))
    subject: Mapped[str] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class Notification(Base):
    """A line for the person's bell. Kind and parameters, not text: the page words it in the reader's language."""

    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(40))
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    read_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class AdminAction(Base):
    """Who did what to whose account from the panel; the answer to "why does this person have 20 hours"."""

    __tablename__ = "admin_actions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    admin_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    action: Mapped[str] = mapped_column(String(40))
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class SearchUse(Base):
    """One web search made with the cloud's shared key; the rows inside the windows are the account's quota."""

    __tablename__ = "search_uses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    # Paid with a bought search: it does not count against the free quota.
    paid: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())


class ModelCall(Base):
    """One call to a built-in model through the cloud's gateway, with what it really cost."""

    __tablename__ = "model_calls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    task_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    api_key_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    model_id: Mapped[str] = mapped_column(String(60))
    vendor: Mapped[str] = mapped_column(String(40))
    # Whom we paid for it: the vendor itself or "openrouter" (llm_routes.py). The monthly caps are counted by it.
    payee: Mapped[str] = mapped_column(String(40), default="", server_default="")
    input_tokens: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    cache_read_tokens: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    cache_write_tokens: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    output_tokens: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    cost_micros: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    # Base seconds taken from the wallet for this call; SDK calls only, a task's time is charged by the clock.
    charged_seconds: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # ok | cut | upstream_error | refused
    status: Mapped[str] = mapped_column(String(20), default="ok", server_default="ok")
    prefix_hash: Mapped[str] = mapped_column(String(16), default="", server_default="")
    client_ip: Mapped[str] = mapped_column(String(45), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class LlmReservation(Base):
    """Worst-case cost held before an upstream call; rows older than 15 minutes are dead."""

    __tablename__ = "llm_reservations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    task_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    api_key_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    seconds: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class ApiKey(Base):
    """A personal key (kvk_...) for the cloud's models from the person's own tools; only its hash is kept."""

    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    # Set for the key the service gives a Remote machine: that machine belongs to the person, so its built-in model
    # calls go the personal-key way (charged by what they cost, never by the machine's own clock).
    machine_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(60), default="", server_default="")
    # The start of the key, shown to the person so they can tell their keys apart.
    prefix: Mapped[str] = mapped_column(String(12))
    # sha256 hex of the whole key.
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    frozen_until: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    frozen_reason: Mapped[str] = mapped_column(String(200), default="", server_default="")


class RegionSignal(Base):
    """A hint of where a person is: the country of a sign-in address or of a payment."""

    __tablename__ = "region_signals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    # ip | payment
    kind: Mapped[str] = mapped_column(String(10))
    # ISO 3166-1 alpha-2, upper case
    country: Mapped[str] = mapped_column(String(2))
    # login, platega, finik, stripe, ...
    source: Mapped[str] = mapped_column(String(40), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)


@event.listens_for(LedgerEntry, "before_update")
def _refuse_ledger_update(_mapper, _connection, _target) -> None:
    raise LedgerAppendOnlyError("ledger_entries is append-only: write a refund row instead")


@event.listens_for(LedgerEntry, "before_delete")
def _refuse_ledger_delete(_mapper, _connection, _target) -> None:
    raise LedgerAppendOnlyError("ledger_entries is append-only: write a refund row instead")


@event.listens_for(Session, "do_orm_execute")
def _refuse_ledger_bulk_writes(state: ORMExecuteState) -> None:
    if not (state.is_update or state.is_delete):
        return
    mapper = state.bind_mapper
    if mapper is not None and mapper.class_ is LedgerEntry:
        raise LedgerAppendOnlyError("ledger_entries is append-only: write a refund row instead")
