"""Database access for analyses, tasks and drafts. Stores results only, never email bodies."""
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import AnalysisRecord, Draft, Task
from app.schemas.analysis import Classification, ReplyRequirement, Summary, TaskExtraction


def _now() -> datetime:
    return datetime.now(timezone.utc)


STAGES = ("summary", "tasks", "reply")
SKIPPED_CATEGORIES = {"spam", "promotional"}  # these deliberately get no summary / tasks / reply check


def missing_stages(rec: AnalysisRecord) -> list[str]:
    """Stages that should have produced a result but did not.

    Also detects analyses saved before failures were recorded: a non-skipped email with no summary
    (or no reply check) is incomplete no matter why.
    """
    if rec.category in SKIPPED_CATEGORIES:
        return []
    missing = set((rec.errors or {}).keys()) & set(STAGES)
    if rec.summary is None:
        missing.add("summary")
    if rec.reply_reason is None:
        missing.add("reply")
    return [s for s in STAGES if s in missing]


def _replace_open_tasks(db: Session, user_email: str, message_id: str, tasks: TaskExtraction) -> None:
    """Re-analysis replaces still-open tasks for this email; done/dismissed ones are kept."""
    for t in db.scalars(
        select(Task).where(Task.user_email == user_email, Task.message_id == message_id, Task.status == "open")
    ):
        db.delete(t)
    for a in tasks.action_items:
        db.add(Task(user_email=user_email, message_id=message_id, kind="action",
                    description=a.description, due=a.due_date, priority=a.priority))
    for d in tasks.deadlines:
        db.add(Task(user_email=user_email, message_id=message_id, kind="deadline",
                    description=d.description, due=d.date, priority="high"))
    for m in tasks.meetings:
        desc = m.title + (f" @ {m.location}" if m.location else "")
        db.add(Task(user_email=user_email, message_id=message_id, kind="meeting",
                    description=desc, due=m.start, priority="medium"))


def _apply_reply(rec: AnalysisRecord, reply: ReplyRequirement) -> None:
    rec.needs_reply = bool(reply.needs_reply)
    rec.reply_reason = reply.reason
    rec.reply_by = reply.reply_by


def save_analysis(
    db: Session,
    user_email: str,
    meta: dict,
    classification: Classification,
    summary: Summary | None,
    tasks: TaskExtraction | None,
    reply: ReplyRequirement | None,
    errors: dict | None = None,
) -> None:
    rec = db.get(AnalysisRecord, (user_email, meta["message_id"]))
    if rec is None:
        rec = AnalysisRecord(user_email=user_email, message_id=meta["message_id"])
        db.add(rec)
    rec.thread_id = meta["thread_id"]
    rec.sender = meta["sender"][:400]
    rec.subject = meta["subject"][:400]
    rec.received_at = datetime.fromisoformat(meta["timestamp"])
    rec.category = classification.category.value
    rec.intent = classification.intent.value
    rec.confidence = classification.confidence
    rec.summary = summary.summary if summary else None
    rec.key_points = summary.key_points if summary else []
    rec.needs_reply = False
    rec.reply_reason = None
    rec.reply_by = None
    if reply:
        _apply_reply(rec, reply)
    rec.errors = {k: str(v)[:300] for k, v in (errors or {}).items() if k in STAGES}
    rec.completion_attempts = 0
    rec.analyzed_at = _now()
    if tasks is not None:
        _replace_open_tasks(db, user_email, meta["message_id"], tasks)
    else:
        for t in db.scalars(
            select(Task).where(Task.user_email == user_email, Task.message_id == meta["message_id"], Task.status == "open")
        ):
            db.delete(t)
    db.commit()


def apply_stages(
    db: Session,
    user_email: str,
    message_id: str,
    summary: Summary | None,
    tasks: TaskExtraction | None,
    reply: ReplyRequirement | None,
    errors: dict,
) -> bool:
    """Fill in ONLY the stages that were re-run. Everything else (other tasks, reply_handled, ...) is untouched."""
    rec = db.get(AnalysisRecord, (user_email, message_id))
    if rec is None:
        return False
    if summary is not None:
        rec.summary = summary.summary
        rec.key_points = summary.key_points
    if reply is not None:
        _apply_reply(rec, reply)  # reply_handled is deliberately left as is
    if tasks is not None:
        _replace_open_tasks(db, user_email, message_id, tasks)
    remaining = {k: str(v)[:300] for k, v in errors.items() if k in STAGES}
    rec.errors = remaining
    rec.completion_attempts = (rec.completion_attempts or 0) + 1 if remaining else 0
    db.commit()
    return True


def create_draft(db: Session, user_email: str, meta: dict, run_id: str, body: str) -> Draft:
    subject = meta["subject"]
    d = Draft(
        user_email=user_email,
        message_id=meta["message_id"],
        thread_id=meta["thread_id"],
        run_id=run_id,
        to_addr=meta["sender"],
        subject=subject if subject.lower().startswith("re:") else f"Re: {subject}",
        body=body,
    )
    db.add(d)
    db.commit()
    return d


def decide_draft(db: Session, draft_id: int, status: str, body: str | None = None) -> Draft | None:
    """Only a draft still pending approval can be decided (guards double submits)."""
    d = db.get(Draft, draft_id)
    if d is None or d.status != "pending_approval":
        return None
    d.status = status
    if body is not None:
        d.body = body
    d.decided_at = _now()
    db.commit()
    return d


def get_draft(db: Session, user_email: str, draft_id: int) -> Draft | None:
    d = db.get(Draft, draft_id)
    return d if d and d.user_email == user_email else None


def list_drafts(db: Session, user_email: str, status: str | None = None) -> list[Draft]:
    q = select(Draft).where(Draft.user_email == user_email).order_by(Draft.created_at.desc())
    if status:
        q = q.where(Draft.status == status)
    return list(db.scalars(q))


def list_tasks(db: Session, user_email: str, status: str | None = "open") -> list[Task]:
    q = select(Task).where(Task.user_email == user_email).order_by(Task.due.is_(None), Task.due)
    if status:
        q = q.where(Task.status == status)
    return list(db.scalars(q))


def set_task_status(db: Session, user_email: str, task_id: int, status: str) -> Task | None:
    t = db.get(Task, task_id)
    if t is None or t.user_email != user_email:
        return None
    t.status = status
    db.commit()
    return t


def pending_replies(db: Session, user_email: str) -> list[AnalysisRecord]:
    return list(
        db.scalars(
            select(AnalysisRecord).where(
                AnalysisRecord.user_email == user_email,
                AnalysisRecord.needs_reply.is_(True),
                AnalysisRecord.reply_handled.is_(False),
            )
        )
    )


def mark_reply_handled(db: Session, user_email: str, message_id: str) -> bool:
    rec = db.get(AnalysisRecord, (user_email, message_id))
    if rec is None:
        return False
    rec.reply_handled = True
    db.commit()
    return True
