"""Turns the Reminder agent's output into stored notifications, each raised once."""
import hashlib
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.reminder import build_reminders
from app.db.models import Notification
from app.schemas.orchestration import Reminder


def _key(r: Reminder) -> str:
    digest = hashlib.sha1(r.text.encode()).hexdigest()[:10]
    return f"{r.kind}:{r.message_id or '-'}:{r.due or '-'}:{digest}"


def generate_notifications(db: Session, user_email: str, today: date | None = None) -> int:
    """Create notifications for new reminders; resolve unread ones that no longer apply.

    Returns the number of notifications created. Dismissed (read) notifications are kept, so a
    reminder never reappears after you dismiss it. Moving from 'due soon' to 'overdue' is a new
    kind and therefore a new notification.
    """
    current = {_key(r): r for r in build_reminders(db, user_email, today=today)}
    existing = {n.key: n for n in db.scalars(select(Notification).where(Notification.user_email == user_email))}

    created = 0
    for key, r in current.items():
        if key not in existing:
            db.add(Notification(user_email=user_email, key=key, kind=r.kind, severity=r.severity,
                                text=r.text, message_id=r.message_id, due=r.due))
            created += 1
    for key, n in existing.items():
        if key not in current and not n.read:
            n.read = True  # task done / reply handled / draft decided: nothing left to remind about
    db.commit()
    return created


def refresh_reminders(db: Session, user_email: str) -> None:
    """Regenerate the stored reminders now, so one that just became obsolete (a reply task completed, a reply sent)
    disappears at once instead of at the next monitor cycle. Best effort: never fails the request that called it."""
    try:
        generate_notifications(db, user_email)
    except Exception:  # noqa: BLE001
        db.rollback()


def list_notifications(db: Session, user_email: str, include_read: bool = False) -> list[Notification]:
    q = select(Notification).where(Notification.user_email == user_email).order_by(Notification.created_at.desc())
    if not include_read:
        q = q.where(Notification.read.is_(False))
    return list(db.scalars(q))


def mark_read(db: Session, user_email: str, notification_id: int) -> bool:
    n = db.get(Notification, notification_id)
    if n is None or n.user_email != user_email:
        return False
    n.read = True
    db.commit()
    return True
