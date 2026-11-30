from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


class OAuthToken(Base):
    """Encrypted Google credentials, one row per connected account."""

    __tablename__ = "oauth_tokens"

    user_email: Mapped[str] = mapped_column(String(320), primary_key=True)
    encrypted_credentials: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class AnalysisRecord(Base):
    """Result of analysing one email. Deliberately holds NO email body."""

    __tablename__ = "analyses"

    user_email: Mapped[str] = mapped_column(String(320), primary_key=True)
    message_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    thread_id: Mapped[str] = mapped_column(String(64), index=True)
    sender: Mapped[str] = mapped_column(String(400))
    subject: Mapped[str] = mapped_column(String(400))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    category: Mapped[str] = mapped_column(String(20), index=True)
    intent: Mapped[str] = mapped_column(String(20))
    confidence: Mapped[float] = mapped_column(Float)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    key_points: Mapped[list] = mapped_column(JSON, default=list)
    needs_reply: Mapped[bool] = mapped_column(Boolean, default=False)
    reply_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    reply_by: Mapped[str | None] = mapped_column(String(10), nullable=True)
    reply_handled: Mapped[bool] = mapped_column(Boolean, default=False)
    # Stages that failed during analysis, e.g. {"summary": "Gemini API error 429 ..."}. None/empty = complete.
    errors: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    completion_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    analyzed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Task(Base):
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_email: Mapped[str] = mapped_column(String(320), index=True)
    message_id: Mapped[str] = mapped_column(String(64), index=True)
    kind: Mapped[str] = mapped_column(String(10))  # action | deadline | meeting
    description: Mapped[str] = mapped_column(Text)
    due: Mapped[str | None] = mapped_column(String(32), nullable=True)  # ISO date/datetime
    priority: Mapped[str] = mapped_column(String(10), default="medium")
    status: Mapped[str] = mapped_column(String(10), default="open")  # open | done | dismissed
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    # Reply tasks: the AI explicitly marked this action as "reply / respond to the sender" (never guessed from the text).
    # Only these, linked to their exact Gmail thread, are completed automatically when the user replies in that thread.
    thread_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_reply: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    resolution: Mapped[str | None] = mapped_column(String(20), nullable=True)  # "replied" = completed by Mailpilot on a reply
    # Matching identity (services/task_dedupe.py): re-analysing the same email updates this row instead of adding a copy.
    key: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # Other wordings merged into this task, kept as history: ["Confirm attendance by replying", ...]
    alt_descriptions: Mapped[list | None] = mapped_column(JSON, nullable=True)


class Draft(Base):
    """A reply drafted by the Smart Reply agent. Never sent without human approval."""

    __tablename__ = "drafts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_email: Mapped[str] = mapped_column(String(320), index=True)
    message_id: Mapped[str] = mapped_column(String(64), index=True)
    thread_id: Mapped[str] = mapped_column(String(64))
    run_id: Mapped[str] = mapped_column(String(64))  # LangGraph thread holding the paused run
    to_addr: Mapped[str] = mapped_column(String(400))
    subject: Mapped[str] = mapped_column(String(400))
    body: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="pending_approval")
    # pending_approval | approved | rejected   ("approved" = cleared for sending; see README)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ProcessedMessage(Base):
    """Ledger that guarantees each email is analysed by the monitor at most once (plus bounded retries)."""

    __tablename__ = "processed_messages"

    user_email: Mapped[str] = mapped_column(String(320), primary_key=True)
    message_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(12))  # processing | done | failed | gave_up
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class MonitorState(Base):
    __tablename__ = "monitor_state"

    user_email: Mapped[str] = mapped_column(String(320), primary_key=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_counts: Mapped[dict] = mapped_column(JSON, default=dict)
    watch_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    watch_history_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Set when Gemini reports its DAILY quota is used up; AI work is skipped until then (for that model only).
    ai_paused_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ai_paused_model: Mapped[str | None] = mapped_column(String(80), nullable=True)


class Notification(Base):
    """A reminder raised by the monitor. `key` makes each distinct reminder appear once."""

    __tablename__ = "notifications"
    __table_args__ = (UniqueConstraint("user_email", "key", name="uq_notification_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_email: Mapped[str] = mapped_column(String(320), index=True)
    key: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(30))
    severity: Mapped[str] = mapped_column(String(10))
    text: Mapped[str] = mapped_column(Text)
    message_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    due: Mapped[str | None] = mapped_column(String(32), nullable=True)
    read: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Member(Base):
    """Who may use Mailpilot, with their role and personal settings. Admins manage this list only;
    nothing here gives anyone access to another member's email data."""

    __tablename__ = "members"

    email: Mapped[str] = mapped_column(String(320), primary_key=True)  # lower-case Google account email
    role: Mapped[str] = mapped_column(String(10), default="member", server_default="member")  # admin | member
    # invited: may sign in (becomes active on first sign-in) | active | deactivated: blocked everywhere
    status: Mapped[str] = mapped_column(String(12), default="invited", server_default="invited")
    theme: Mapped[str] = mapped_column(String(10), default="system", server_default="system")  # system | light | dark
    # Stored in the signed session cookie; bumping it invalidates every existing session for this member.
    session_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    invited_by: Mapped[str | None] = mapped_column(String(320), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Prompt(Base):
    """A user-authored reply-writing prompt. Strictly per user; at most one is the default."""

    __tablename__ = "prompts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_email: Mapped[str] = mapped_column(String(320), index=True)
    name: Mapped[str] = mapped_column(String(80))
    instructions: Mapped[str] = mapped_column(Text)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class WritingProfile(Base):
    """What was learned about HOW the user writes (never their emails). One row per user."""

    __tablename__ = "writing_profiles"

    user_email: Mapped[str] = mapped_column(String(320), primary_key=True)
    # Off until the user turns it on: reading their Sent mail needs their explicit consent.
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    status: Mapped[str] = mapped_column(String(12), default="none", server_default="none")  # none | ready | failed
    profile: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # preferences only
    user_edited: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    sample_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    analyzed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)


class ReplyDraft(Base):
    """An editable reply to one email. Created by the AI or the user; only a user click can send it."""

    __tablename__ = "reply_drafts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_email: Mapped[str] = mapped_column(String(320), index=True)
    message_id: Mapped[str] = mapped_column(String(64), index=True)
    thread_id: Mapped[str] = mapped_column(String(64))
    to_addr: Mapped[str] = mapped_column(String(400))  # decided by the server from the thread, shown to the user
    subject: Mapped[str] = mapped_column(String(400))
    body: Mapped[str] = mapped_column(Text)
    in_reply_to: Mapped[str] = mapped_column(String(998), default="")
    references: Mapped[str] = mapped_column(Text, default="")
    guidance_source: Mapped[str] = mapped_column(String(20), default="default")  # prompt|default_prompt|style_profile|default
    prompt_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prompt_name: Mapped[str | None] = mapped_column(String(80), nullable=True)
    tone: Mapped[str | None] = mapped_column(String(40), nullable=True)
    generation_count: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    gmail_draft_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(12), default="draft", server_default="draft")  # draft|sending|sent
    gmail_message_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# ---------------------------------------------------------------------------------------------------------------
# Notification engine (app/notifications/). Everything is keyed by the recipient's email, so users are isolated.
# ---------------------------------------------------------------------------------------------------------------

class NotificationPrefs(Base):
    """One row per user; applied on every device (it lives on the server, not in the browser)."""

    __tablename__ = "notification_prefs"

    user_email: Mapped[str] = mapped_column(String(320), primary_key=True)
    critical_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")  # layer 1
    reminders_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")  # layer 2
    summary_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")  # layer 3
    followups_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    summary_time: Mapped[str] = mapped_column(String(5), default="08:00", server_default="08:00")  # HH:MM, user's time zone
    meeting_lead_minutes: Mapped[list] = mapped_column(JSON, default=lambda: [15])  # e.g. [60, 15]
    quiet_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    quiet_start: Mapped[str] = mapped_column(String(5), default="22:00", server_default="22:00")
    quiet_end: Mapped[str] = mapped_column(String(5), default="07:00", server_default="07:00")
    critical_breaks_quiet: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    followup_days: Mapped[int] = mapped_column(Integer, default=3, server_default="3")  # wait this long for an answer
    show_details: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")  # sender/subject in the push
    timezone: Mapped[str] = mapped_column(String(64), default="UTC", server_default="UTC")  # IANA name
    # Weekly summary email (opt-in): Mailpilot sends ONE email a week from the user's own Gmail to the user only.
    weekly_email_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    weekly_day: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # 0 = Monday ... 6 = Sunday
    weekly_time: Mapped[str] = mapped_column(String(5), default="08:00", server_default="08:00")  # HH:MM, user's time zone
    # Automatic follow-up emails (opt-in, OFF for everyone until they switch it on). Mailpilot then sends ONE follow-up
    # per conversation, written from this template, from the user's own Gmail. See services/auto_followup.py.
    auto_followup_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    auto_followup_template: Mapped[str | None] = mapped_column(Text, nullable=True)  # None/blank = the built-in default
    auto_followup_enabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class PushSubscription(Base):
    """One browser/phone that agreed to receive Web Push for a user."""

    __tablename__ = "push_subscriptions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_email: Mapped[str] = mapped_column(String(320), index=True)
    endpoint: Mapped[str] = mapped_column(String(1000), unique=True)
    p256dh: Mapped[str] = mapped_column(String(200))
    auth: Mapped[str] = mapped_column(String(100))
    user_agent: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class NotificationEvent(Base):
    """Something worth telling the user. `dedupe_key` is unique per recipient, so an event is created once."""

    __tablename__ = "notification_events"
    __table_args__ = (UniqueConstraint("user_email", "dedupe_key", name="uq_event_dedupe"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_email: Mapped[str] = mapped_column(String(320), index=True)  # the recipient
    subject_email: Mapped[str | None] = mapped_column(String(320), nullable=True)  # whose data it is about (teams, later)
    layer: Mapped[str] = mapped_column(String(12))  # critical | reminder | summary
    kind: Mapped[str] = mapped_column(String(30))
    dedupe_key: Mapped[str] = mapped_column(String(160))
    title: Mapped[str] = mapped_column(String(120))  # generic, privacy-conscious
    body: Mapped[str] = mapped_column(String(300))  # generic, privacy-conscious
    detail: Mapped[str | None] = mapped_column(String(300), nullable=True)  # specific text, shown only if the user opts in
    url: Mapped[str] = mapped_column(String(120), default="/")
    # pending | sent | no_device | suppressed | expired | failed
    status: Mapped[str] = mapped_column(String(12), default="pending", server_default="pending", index=True)
    status_reason: Mapped[str | None] = mapped_column(String(80), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DeliveryRecord(Base):
    """One delivery attempt outcome per event and device."""

    __tablename__ = "delivery_records"
    __table_args__ = (UniqueConstraint("event_id", "subscription_id", name="uq_delivery"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[int] = mapped_column(Integer, index=True)
    subscription_id: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(10))  # sent | failed | gone
    attempts: Mapped[int] = mapped_column(Integer, default=1)
    error: Mapped[str | None] = mapped_column(String(200), nullable=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class FollowUp(Base):
    """A sent email still waiting for an answer. Mailpilot only reminds: it never sends a follow-up itself."""

    __tablename__ = "follow_ups"
    __table_args__ = (UniqueConstraint("user_email", "thread_id", name="uq_followup_thread"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_email: Mapped[str] = mapped_column(String(320), index=True)
    thread_id: Mapped[str] = mapped_column(String(64))
    message_id: Mapped[str] = mapped_column(String(64))  # the message the user sent
    to_addr: Mapped[str] = mapped_column(String(400))
    subject: Mapped[str] = mapped_column(String(400))
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # remind at or after this time
    status: Mapped[str] = mapped_column(String(10), default="open", server_default="open")  # open | done | dismissed
    resolution: Mapped[str | None] = mapped_column(String(20), nullable=True)  # replied | user_done | dismissed
    snooze_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    # Automatic follow-up email. One row per (user, thread) + the atomic none -> sending claim = at most ONE send ever.
    #   none      not sent (yet); eligible when the user enabled automation and the follow-up is due
    #   sending   claimed by one job, Gmail call in flight (never retried blindly: the outcome may be unknown)
    #   sent      Gmail confirmed delivery
    #   cancelled never sent on purpose: replied first, Done/Dismiss, you already followed up, or too late
    #   failed    gave up (permission, Gmail error, retries used up, unknown outcome); never retried automatically
    auto_state: Mapped[str] = mapped_column(String(10), default="none", server_default="none")
    auto_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    auto_next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    auto_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    auto_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    auto_message_id: Mapped[str | None] = mapped_column(String(64), nullable=True)  # Gmail id of the sent follow-up
    auto_error: Mapped[str | None] = mapped_column(Text, nullable=True)  # why it was cancelled / failed / is retrying
