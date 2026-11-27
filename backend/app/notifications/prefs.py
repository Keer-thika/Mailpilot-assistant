"""Per-user notification preferences (stored on the server, so they apply on every device)."""
from datetime import datetime, time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.orm import Session

from app.core.timeutil import aware
from app.db.models import NotificationPrefs

ALLOWED_LEADS = (5, 10, 15, 30, 60, 120, 1440)  # meeting reminder choices, in minutes before the start

# Which preference switches a given event on. A kind missing here falls back to its layer's switch.
LAYER_FLAG = {"critical": "critical_enabled", "reminder": "reminders_enabled", "summary": "summary_enabled"}
KIND_FLAG = {"followup_due": "followups_enabled", "weekly_digest": "weekly_email_enabled"}


def get_prefs(db: Session, user: str) -> NotificationPrefs:
    p = db.get(NotificationPrefs, user)
    if p is None:
        p = NotificationPrefs(user_email=user, meeting_lead_minutes=[15])
        db.add(p)
        db.commit()
    return p


def valid_tz(name: str) -> bool:
    try:
        ZoneInfo(name)
        return True
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return False


def zone(p: NotificationPrefs) -> ZoneInfo:
    try:
        return ZoneInfo(p.timezone or "UTC")
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return ZoneInfo("UTC")


def local(p: NotificationPrefs, now: datetime) -> datetime:
    return aware(now).astimezone(zone(p))


def parse_hhmm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


def in_quiet_hours(p: NotificationPrefs, now: datetime) -> bool:
    """True inside the user's quiet window (handles a window that crosses midnight, e.g. 22:00 to 07:00)."""
    if not p.quiet_enabled:
        return False
    cur = local(p, now).time().replace(second=0, microsecond=0)
    start, end = parse_hhmm(p.quiet_start), parse_hhmm(p.quiet_end)
    if start == end:
        return False
    return start <= cur < end if start < end else (cur >= start or cur < end)


def is_enabled(p: NotificationPrefs, layer: str, kind: str) -> bool:
    return bool(getattr(p, KIND_FLAG.get(kind) or LAYER_FLAG[layer]))
