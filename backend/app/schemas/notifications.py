import re
from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from app.notifications.prefs import ALLOWED_LEADS, valid_tz

_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _hhmm(v: str) -> str:
    if not _HHMM.match(v):
        raise ValueError("Use the 24-hour format HH:MM")
    return v


class PrefsOut(BaseModel):
    critical_enabled: bool
    reminders_enabled: bool
    summary_enabled: bool
    followups_enabled: bool
    summary_time: str
    meeting_lead_minutes: list[int]
    quiet_enabled: bool
    quiet_start: str
    quiet_end: str
    critical_breaks_quiet: bool
    followup_days: int
    show_details: bool
    timezone: str
    weekly_email_enabled: bool
    weekly_day: int
    weekly_time: str
    can_send: bool  # Gmail permission to send was granted (needed for the weekly email); read-only
    auto_followup_enabled: bool  # opt-in: Mailpilot sends ONE follow-up per conversation by itself
    auto_followup_template: str  # the text it sends (the built-in default until the user edits it)
    auto_followup_default_template: str


class PrefsIn(BaseModel):
    """Every field optional: send only what changed."""

    critical_enabled: bool | None = None
    reminders_enabled: bool | None = None
    summary_enabled: bool | None = None
    followups_enabled: bool | None = None
    summary_time: str | None = None
    meeting_lead_minutes: list[int] | None = Field(None, max_length=len(ALLOWED_LEADS))
    quiet_enabled: bool | None = None
    quiet_start: str | None = None
    quiet_end: str | None = None
    critical_breaks_quiet: bool | None = None
    followup_days: int | None = Field(None, ge=1, le=30)
    show_details: bool | None = None
    timezone: str | None = Field(None, max_length=64)
    weekly_email_enabled: bool | None = None
    weekly_day: int | None = Field(None, ge=0, le=6)  # 0 = Monday
    weekly_time: str | None = None
    auto_followup_enabled: bool | None = None
    auto_followup_template: str | None = Field(None, max_length=5000)  # blank = back to the default

    @field_validator("summary_time", "quiet_start", "quiet_end", "weekly_time")
    @classmethod
    def _time(cls, v):
        return None if v is None else _hhmm(v)

    @field_validator("meeting_lead_minutes")
    @classmethod
    def _leads(cls, v):
        if v is None:
            return v
        bad = [x for x in v if x not in ALLOWED_LEADS]
        if bad:
            raise ValueError(f"Choose from {list(ALLOWED_LEADS)} minutes")
        return sorted(set(v))

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v):
        if v is not None and not valid_tz(v):
            raise ValueError("Unknown time zone")
        return v


class PushKeys(BaseModel):
    p256dh: str = Field(min_length=20, max_length=200)
    auth: str = Field(min_length=8, max_length=100)


class SubscribeIn(BaseModel):
    endpoint: str = Field(min_length=20, max_length=1000, pattern=r"^https://")  # push services are always HTTPS
    keys: PushKeys


class UnsubscribeIn(BaseModel):
    endpoint: str = Field(max_length=1000)


class PushConfig(BaseModel):
    enabled: bool
    public_key: str | None


class DeviceOut(BaseModel):
    id: int
    user_agent: str | None
    created_at: datetime
    last_success_at: datetime | None


class EventOut(BaseModel):
    id: int
    layer: str
    kind: str
    title: str
    body: str
    status: str
    created_at: datetime
    sent_at: datetime | None


class FollowUpOut(BaseModel):
    id: int
    to_addr: str
    subject: str
    sent_at: datetime
    due_at: datetime
    due: bool  # the reminder time has arrived
    snooze_count: int
    message_id: str  # the original message you sent: the card links to this conversation in Gmail
    thread_id: str
    auto_state: str = "none"  # none | sending | sent | cancelled | failed (automatic follow-up)
    auto_scheduled: bool = False  # Mailpilot will still send the automatic follow-up when it is due
    auto_sent_at: datetime | None = None
    auto_note: str | None = None  # why it was cancelled / failed / is being retried


class SnoozeIn(BaseModel):
    days: int = Field(0, ge=0, le=30)
    hours: int = Field(0, ge=0, le=24 * 30)


class WeeklyPreview(BaseModel):
    subject: str
    text: str
    counts: dict


class WeeklySent(BaseModel):
    ok: bool
    sent_to: str
    subject: str
