"""Creating notification events. The unique (recipient, dedupe_key) makes duplicate events impossible."""
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import DeliveryRecord, NotificationEvent

RETENTION_DAYS = 30


def emit(
    db: Session, user: str, *, layer: str, kind: str, dedupe_key: str, title: str, body: str,
    detail: str | None = None, url: str = "/", subject_email: str | None = None, status: str = "pending",
    reason: str | None = None, at: datetime | None = None,
) -> NotificationEvent | None:
    """Create the event, or return None if one with this key already exists for this user."""
    ev = NotificationEvent(
        user_email=user, subject_email=subject_email, layer=layer, kind=kind, dedupe_key=dedupe_key[:160],
        title=title[:120], body=body[:300], detail=(detail or None) and detail[:300], url=url, status=status,
        status_reason=reason,
    )
    if at is not None:
        ev.created_at = at  # the engine's own clock (keeps expiry and retries consistent)
    db.add(ev)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return None
    return ev


def exists(db: Session, user: str, dedupe_key: str) -> bool:
    return db.scalar(select(NotificationEvent.id).where(
        NotificationEvent.user_email == user, NotificationEvent.dedupe_key == dedupe_key)) is not None


def recent(db: Session, user: str, limit: int = 30) -> list[NotificationEvent]:
    return list(
        db.scalars(
            select(NotificationEvent).where(NotificationEvent.user_email == user)
            .order_by(NotificationEvent.created_at.desc(), NotificationEvent.id.desc()).limit(limit)
        )
    )


def prune(db: Session, now: datetime) -> int:
    """Delete old events and their delivery records."""
    cutoff = now - timedelta(days=RETENTION_DAYS)
    old = list(db.scalars(select(NotificationEvent.id).where(NotificationEvent.created_at < cutoff)))
    if not old:
        return 0
    db.execute(delete(DeliveryRecord).where(DeliveryRecord.event_id.in_(old)))
    db.execute(delete(NotificationEvent).where(NotificationEvent.id.in_(old)))
    db.commit()
    return len(old)
