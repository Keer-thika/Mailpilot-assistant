"""Reminder agent: deterministic (no LLM). Scans stored tasks, replies and drafts."""
from datetime import date, datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.schemas.orchestration import Reminder
from app.services import repo

_ORDER = {"high": 0, "medium": 1, "low": 2}


def _due_date(due: str | None) -> date | None:
    try:
        return date.fromisoformat(due[:10]) if due else None
    except ValueError:
        return None


def task_reminder(due: str | None, today: date, soon_days: int = 2, kind: str | None = None) -> tuple[str, str] | None:
    """('overdue' | 'due_soon', severity) for a dated open task, else None. The one rule behind both the Reminders list and
    the status shown on the task itself, so the two can never disagree. A meeting that already happened is not "overdue":
    there is nothing left to do about it."""
    d = _due_date(due)
    if d is None:
        return None
    if d < today:
        return None if kind == "meeting" else ("overdue", "high")
    if d <= today + timedelta(days=soon_days):
        return "due_soon", "high" if d <= today + timedelta(days=1) else "medium"
    return None


def build_reminders(
    db: Session,
    user_email: str,
    today: date | None = None,
    soon_days: int = 2,
    stale_reply_hours: int = 24,
    now: datetime | None = None,
) -> list[Reminder]:
    today = today or date.today()
    now = now or datetime.now(timezone.utc)
    out: list[Reminder] = []

    open_tasks = repo.list_tasks(db, user_email, status="open")
    # An open reply task already says "reply to this email", so a second "reply needed" entry would repeat it.
    reply_threads = {t.thread_id for t in open_tasks if t.is_reply and t.thread_id}
    reply_messages = {t.message_id for t in open_tasks if t.is_reply}

    for t in open_tasks:
        state = task_reminder(t.due, today, soon_days, t.kind)
        if state is None:
            continue
        d = _due_date(t.due)
        if state[0] == "overdue":
            out.append(Reminder(kind="task_overdue", severity="high", message_id=t.message_id,
                                due=t.due, text=f"Overdue ({d.isoformat()}): {t.description}"))
        else:
            out.append(Reminder(kind="task_due_soon", severity=state[1], message_id=t.message_id,
                                due=t.due, text=f"Due {d.isoformat()}: {t.description}"))

    for r in repo.pending_replies(db, user_email):
        if r.thread_id in reply_threads or r.message_id in reply_messages:
            continue
        analyzed = r.analyzed_at if r.analyzed_at.tzinfo else r.analyzed_at.replace(tzinfo=timezone.utc)
        by = _due_date(r.reply_by)
        overdue = by is not None and by < today
        if overdue or now - analyzed >= timedelta(hours=stale_reply_hours):
            sev = "high" if overdue or r.category == "urgent" else "medium"
            out.append(Reminder(kind="reply_pending", severity=sev, message_id=r.message_id, due=r.reply_by,
                                text=f"Reply needed to {r.sender}: {r.subject}"))

    for d in repo.list_drafts(db, user_email, status="pending_approval"):
        out.append(Reminder(kind="draft_awaiting_approval", severity="low", message_id=d.message_id,
                            text=f"Draft reply to {d.to_addr} awaits your approval"))

    out.sort(key=lambda r: (_ORDER[r.severity], r.due or "9999"))
    return out
