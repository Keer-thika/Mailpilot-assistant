"""Read-side queries for the dashboard (stats, summary feed). No LLM calls."""
from datetime import date, datetime, timedelta, timezone

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import AnalysisRecord, ProcessedMessage, ReplyDraft
from app.services import repo


class Stats(BaseModel):
    total_analyzed: int
    important: int
    urgent: int
    pending_replies: int
    upcoming_deadlines: int  # open dated tasks due within the next 7 days (incl. today)
    overdue: int
    by_category: dict[str, int]


class AnalysisOut(BaseModel):
    message_id: str
    thread_id: str
    sender: str
    subject: str
    received_at: datetime
    category: str
    intent: str
    confidence: float
    summary: str | None
    key_points: list[str]
    needs_reply: bool
    reply_reason: str | None
    reply_by: str | None
    reply_handled: bool
    errors: dict[str, str] = {}
    missing: list[str] = []  # stages that failed or never ran; the UI offers a retry
    reply_sent: bool = False  # a reply to this email was sent from Mailpilot


def to_out(rec: AnalysisRecord, reply_sent: bool = False) -> AnalysisOut:
    # Explicit construction: rows saved before failures were recorded have errors = NULL.
    data = {n: getattr(rec, n) for n in AnalysisOut.model_fields if n not in ("errors", "missing", "reply_sent")}
    return AnalysisOut(**data, errors=rec.errors or {}, missing=repo.missing_stages(rec), reply_sent=reply_sent)


def sent_reply_ids(db: Session, user_email: str, ids: list[str]) -> set[str]:
    if not ids:
        return set()
    return set(
        db.scalars(
            select(ReplyDraft.message_id).where(
                ReplyDraft.user_email == user_email, ReplyDraft.status == "sent", ReplyDraft.message_id.in_(ids)
            )
        )
    )


def _due(due: str | None) -> date | None:
    try:
        return date.fromisoformat(due[:10]) if due else None
    except ValueError:
        return None


def get_stats(db: Session, user_email: str, today: date | None = None, window_days: int = 7) -> Stats:
    today = today or date.today()
    rows = db.execute(
        select(AnalysisRecord.category, func.count())
        .where(AnalysisRecord.user_email == user_email)
        .group_by(AnalysisRecord.category)
    ).all()
    by_cat = {c: n for c, n in rows}
    upcoming = overdue = 0
    for t in repo.list_tasks(db, user_email, status="open"):
        d = _due(t.due)
        if d is None:
            continue
        if d < today:
            overdue += 1
        elif d <= today + timedelta(days=window_days):
            upcoming += 1
    return Stats(
        total_analyzed=sum(by_cat.values()),
        important=by_cat.get("important", 0),
        urgent=by_cat.get("urgent", 0),
        pending_replies=len(repo.pending_replies(db, user_email)),
        upcoming_deadlines=upcoming,
        overdue=overdue,
        by_category=by_cat,
    )


def list_analyses(
    db: Session, user_email: str, category: str | None = None, limit: int = 50
) -> list[AnalysisRecord]:
    q = (
        select(AnalysisRecord)
        .where(AnalysisRecord.user_email == user_email)
        .order_by(AnalysisRecord.received_at.desc())
        .limit(limit)
    )
    if category:
        q = q.where(AnalysisRecord.category == category)
    return list(db.scalars(q))


def analyzed_ids(db: Session, user_email: str, ids: list[str]) -> set[str]:
    if not ids:
        return set()
    analysed = set(
        db.scalars(
            select(AnalysisRecord.message_id).where(
                AnalysisRecord.user_email == user_email, AnalysisRecord.message_id.in_(ids)
            )
        )
    )
    processed = set(  # also handled: e.g. Mailpilot's own summary email, which is recorded but never analysed
        db.scalars(
            select(ProcessedMessage.message_id).where(
                ProcessedMessage.user_email == user_email, ProcessedMessage.message_id.in_(ids),
                ProcessedMessage.status == "done",
            )
        )
    )
    return analysed | processed
