"""Producers look at a user's stored data and create notification events. Each one is idempotent: the event's
dedupe key makes a second run create nothing. A producer only runs when its preference switch is on.

Layer 1  critical  : genuinely urgent emails, high-priority tasks due today.
Layer 2  reminder  : mail awaiting a reply, reply deadlines, tasks due today / overdue, meetings, follow-ups.
Layer 3  summary   : one daily digest at the user's chosen local time.

Titles and bodies are generic on purpose (no sender, subject or message text). The specific text goes in `detail`,
which is only pushed to the phone if the user turned on "show details".
"""
from datetime import date, datetime, timedelta
from typing import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timeutil import aware
from app.db.models import AnalysisRecord, FollowUp, NotificationPrefs, Task
from app.notifications import events, prefs as P
from app.services import repo

Producer = Callable[[Session, str, NotificationPrefs, datetime], int]
_REGISTRY: list[tuple[str, str | None, Producer]] = []

CRITICAL_WINDOW = timedelta(hours=24)  # only mail analysed recently is "breaking"; an old backlog never alerts
SUMMARY_WINDOW = timedelta(hours=6)  # a missed morning digest is not sent in the evening


def register(layer: str, flag: str | None = None):
    """Register a producer for a layer. `flag` overrides which preference switch controls it."""

    def deco(fn: Producer) -> Producer:
        _REGISTRY.append((layer, flag, fn))
        return fn

    return deco


def run_all(db: Session, user: str, prefs: NotificationPrefs, now: datetime) -> int:
    n = 0
    for layer, flag, fn in _REGISTRY:
        if getattr(prefs, flag or P.LAYER_FLAG[layer]):
            n += fn(db, user, prefs, now)
    return n


# ---------------------------------------------------------------------------------------------- helpers
def _due_date(due: str | None) -> date | None:
    try:
        return date.fromisoformat(due[:10]) if due else None
    except ValueError:
        return None


def _start(due: str | None, prefs: NotificationPrefs) -> datetime | None:
    """A meeting's start as an aware datetime; None if the task has a date but no time. Naive = user's time zone."""
    if not due or "T" not in due:
        return None
    try:
        dt = datetime.fromisoformat(due.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=P.zone(prefs))


def _who(sender: str) -> str:
    return (sender or "").replace('"', "").split("<")[0].strip() or "Someone"


# ---------------------------------------------------------------------------------------------- layer 1
@register("critical")
def critical(db: Session, user: str, prefs: NotificationPrefs, now: datetime) -> int:
    n, today = 0, P.local(prefs, now).date()
    for r in db.scalars(
        select(AnalysisRecord).where(
            AnalysisRecord.user_email == user, AnalysisRecord.category == "urgent",
            AnalysisRecord.reply_handled.is_(False),
        )
    ):
        if aware(r.analyzed_at) < now - CRITICAL_WINDOW:
            continue
        ev = events.emit(
            db, user, layer="critical", kind="urgent_email", dedupe_key=f"urgent_email:{r.message_id}",
            title="Urgent email", body="A new urgent email needs your attention.",
            detail=f"{_who(r.sender)}: {r.subject}", url="/#emails",
        )
        n += ev is not None
    for t in repo.list_tasks(db, user, status="open"):
        if t.kind == "meeting" or t.priority != "high" or _due_date(t.due) != today:
            continue
        ev = events.emit(
            db, user, layer="critical", kind="critical_task", dedupe_key=f"critical_task:{t.id}",
            title="Task due today", body="A high-priority task is due today.", detail=t.description, url="/#tasks",
        )
        n += ev is not None
    return n


# ---------------------------------------------------------------------------------------------- layer 2
@register("reminder")
def reminders(db: Session, user: str, prefs: NotificationPrefs, now: datetime) -> int:
    n, today = 0, P.local(prefs, now).date()

    for r in repo.pending_replies(db, user):
        by = _due_date(r.reply_by)
        if by is not None and by <= today + timedelta(days=1):
            late = by < today
            ev = events.emit(
                db, user, layer="reminder", kind="reply_deadline",
                dedupe_key=f"reply_deadline:{r.message_id}:{'late' if late else 'soon'}",
                title="Reply overdue" if late else "Reply due soon",
                body="A reply you owe is overdue." if late else "A reply you owe is due within a day.",
                detail=f"{_who(r.sender)}: {r.subject}", url="/#emails",
            )
            n += ev is not None
        elif r.category in ("urgent", "important") and now - aware(r.analyzed_at) >= timedelta(hours=24):
            ev = events.emit(
                db, user, layer="reminder", kind="reply_waiting", dedupe_key=f"reply_waiting:{r.message_id}",
                title="Reply waiting", body="An important email is still waiting for your reply.",
                detail=f"{_who(r.sender)}: {r.subject}", url="/#emails",
            )
            n += ev is not None

    for t in repo.list_tasks(db, user, status="open"):
        if t.kind == "meeting":
            continue
        d = _due_date(t.due)
        if d == today and events.exists(db, user, f"critical_task:{t.id}"):
            continue  # already raised as a critical alert: one notification per thing, not two
        if d == today:
            ev = events.emit(
                db, user, layer="reminder", kind="task_today", dedupe_key=f"task_today:{t.id}:{today}",
                title="Task due today", body="You have a task due today.", detail=t.description, url="/#tasks",
            )
            n += ev is not None
        elif d is not None and d < today:
            ev = events.emit(
                db, user, layer="reminder", kind="task_overdue", dedupe_key=f"task_overdue:{t.id}",
                title="Task overdue", body="A task is past its due date.", detail=t.description, url="/#tasks",
            )
            n += ev is not None

    n += _meetings(db, user, prefs, now)
    return n


def _meetings(db: Session, user: str, prefs: NotificationPrefs, now: datetime) -> int:
    n = 0
    leads = sorted({int(x) for x in (prefs.meeting_lead_minutes or []) if int(x) > 0})
    if not leads:
        return 0
    for t in repo.list_tasks(db, user, status="open"):
        start = _start(t.due, prefs) if t.kind == "meeting" else None
        if start is None or start <= now:
            continue
        due_leads = [m for m in leads if start - timedelta(minutes=m) <= now]
        for m in due_leads:
            closest = m == min(due_leads)  # if the tick was late, only the nearest reminder is worth showing
            ev = events.emit(
                db, user, layer="reminder", kind="meeting",
                dedupe_key=f"meeting:{t.id}:{int(start.timestamp())}:{m}",
                title="Upcoming meeting", body=f"A meeting starts in {_human(m)}.", detail=t.description, url="/#tasks",
                status="pending" if closest else "suppressed", reason=None if closest else "superseded",
            )
            n += ev is not None and closest
    return n


def _human(minutes: int) -> str:
    if minutes % 1440 == 0:
        d = minutes // 1440
        return f"{d} day" + ("s" if d != 1 else "")
    if minutes % 60 == 0:
        h = minutes // 60
        return f"{h} hour" + ("s" if h != 1 else "")
    return f"{minutes} minutes"


@register("reminder", flag="followups_enabled")
def followups(db: Session, user: str, prefs: NotificationPrefs, now: datetime) -> int:
    n = 0
    for f in db.scalars(select(FollowUp).where(FollowUp.user_email == user, FollowUp.status == "open")):
        if aware(f.due_at) > now:
            continue
        ev = events.emit(
            db, user, layer="reminder", kind="followup_due",
            dedupe_key=f"followup_due:{f.id}:{int(aware(f.due_at).timestamp())}",  # a snooze changes due_at -> new key
            title="Follow-up reminder", body="A sent email is still waiting for an answer.",
            detail=f"To {f.to_addr.split('<')[0].strip() or f.to_addr}: {f.subject}", url="/#followups",
        )
        n += ev is not None
    return n


# ---------------------------------------------------------------------------------------------- layer 3
def summary_counts(db: Session, user: str, prefs: NotificationPrefs, now: datetime) -> dict:
    today = P.local(prefs, now).date()
    since = now - timedelta(hours=24)
    rows = list(db.scalars(select(AnalysisRecord).where(AnalysisRecord.user_email == user)))
    recent = [r for r in rows if aware(r.analyzed_at) >= since]
    open_tasks = repo.list_tasks(db, user, status="open")
    meetings = 0
    for t in open_tasks:
        s = _start(t.due, prefs) if t.kind == "meeting" else None
        if s is not None and s > now and s.astimezone(P.zone(prefs)).date() == today:
            meetings += 1
    followups_due = sum(
        1 for f in db.scalars(select(FollowUp).where(FollowUp.user_email == user, FollowUp.status == "open"))
        if aware(f.due_at) <= now
    )
    return {
        "urgent": sum(r.category == "urgent" for r in recent),
        "important": sum(r.category == "important" for r in recent),
        "pending_replies": len(repo.pending_replies(db, user)),
        "overdue_tasks": sum(1 for t in open_tasks if t.kind != "meeting" and (_due_date(t.due) or today) < today),
        "due_today": sum(1 for t in open_tasks if t.kind != "meeting" and _due_date(t.due) == today),
        "meetings_today": meetings,
        "followups_due": followups_due,
    }


_LABELS = [
    ("urgent", "urgent"), ("important", "important"), ("pending_replies", "awaiting reply"),
    ("overdue_tasks", "overdue"), ("due_today", "due today"), ("meetings_today", "meeting{s} today"),
    ("followups_due", "follow-up{s}"),
]


def summary_text(c: dict) -> str:
    parts = [f"{c[k]} {label.format(s='' if c[k] == 1 else 's')}" for k, label in _LABELS if c.get(k)]
    return " · ".join(parts) if parts else "Nothing needs your attention today."


@register("summary")
def daily_summary(db: Session, user: str, prefs: NotificationPrefs, now: datetime) -> int:
    loc = P.local(prefs, now)
    at = loc.replace(hour=P.parse_hhmm(prefs.summary_time).hour, minute=P.parse_hhmm(prefs.summary_time).minute,
                     second=0, microsecond=0)
    if not (at <= loc < at + SUMMARY_WINDOW):
        return 0
    text = summary_text(summary_counts(db, user, prefs, now))
    ev = events.emit(
        db, user, layer="summary", kind="daily_summary", dedupe_key=f"daily_summary:{loc.date()}",
        title="Your daily summary", body=text, detail=text, url="/",  # counts only: nothing sensitive
    )
    return int(ev is not None)


# ---------------------------------------------------------------------------------------------- weekly email
WEEKLY_WINDOW = timedelta(hours=6)  # a Monday-morning email is not sent on Monday night


@register("summary", flag="weekly_email_enabled")
def weekly_digest(db: Session, user: str, prefs: NotificationPrefs, now: datetime) -> int:
    """Queue (not send) this week's summary email at the user's chosen weekday and time. Sending: weekly_email.process."""
    loc = P.local(prefs, now)
    if loc.weekday() != prefs.weekly_day:
        return 0
    t = P.parse_hhmm(prefs.weekly_time)
    at = loc.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)
    if not (at <= loc < at + WEEKLY_WINDOW):
        return 0
    iso = loc.isocalendar()
    ev = events.emit(  # one per ISO week: changing the day mid-week cannot cause a second email
        db, user, layer="summary", kind="weekly_digest", dedupe_key=f"weekly_digest:{iso.year}-W{iso.week:02d}",
        title="Your weekly summary", body="Your weekly summary email is on its way to your inbox.", url="/",
        status="queued_email", at=now,
    )
    return int(ev is not None)
