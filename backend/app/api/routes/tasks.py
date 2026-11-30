from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.reminder import build_reminders, task_reminder
from app.api.deps import current_user
from app.db.models import AnalysisRecord
from app.db.session import get_db
from app.monitor import notify
from app.schemas.orchestration import Reminder
from app.services import repo

router = APIRouter(tags=["tasks"])


class TaskOut(BaseModel):
    id: int
    message_id: str
    kind: str
    description: str
    due: str | None
    priority: str
    status: str
    # Grouping: tasks of one conversation (else one email) share a group id and are shown under one parent card.
    group_id: str = ""
    thread_id: str | None = None
    subject: str | None = None  # the source email, for the parent card
    sender: str | None = None
    received_at: datetime | None = None
    is_reply: bool = False
    alt_descriptions: list[str] = []  # other wordings merged into this task (history)
    # Reminder status, shown on the task itself instead of as a separate reminder entry.
    reminder: Literal["overdue", "due_soon"] | None = None
    reminder_severity: str | None = None


def _out(db: Session, user: str, rows) -> list[TaskOut]:
    recs = {}
    ids = {t.message_id for t in rows}
    if ids:
        recs = {r.message_id: r for r in db.scalars(
            select(AnalysisRecord).where(AnalysisRecord.user_email == user, AnalysisRecord.message_id.in_(ids)))}
    today = date.today()
    out = []
    for t in rows:
        rec = recs.get(t.message_id)
        state = task_reminder(t.due, today, kind=t.kind) if t.status == "open" else None
        out.append(TaskOut(
            id=t.id, message_id=t.message_id, kind=t.kind, description=t.description, due=t.due, priority=t.priority,
            status=t.status, group_id=t.thread_id or t.message_id, thread_id=t.thread_id,
            subject=rec.subject if rec else None, sender=rec.sender if rec else None,
            received_at=rec.received_at if rec else None, is_reply=bool(t.is_reply),
            alt_descriptions=list(t.alt_descriptions or []),
            reminder=state[0] if state else None, reminder_severity=state[1] if state else None,
        ))
    return out


class TaskUpdate(BaseModel):
    status: Literal["open", "done", "dismissed"]


@router.get("/tasks", response_model=list[TaskOut])
def get_tasks(status: str | None = "open", user: str = Depends(current_user), db: Session = Depends(get_db)):
    return _out(db, user, repo.list_tasks(db, user, status))


@router.patch("/tasks/{task_id}", response_model=TaskOut)
def update_task(task_id: int, body: TaskUpdate, user: str = Depends(current_user), db: Session = Depends(get_db)):
    t = repo.set_task_status(db, user, task_id, body.status)
    if t is None:
        raise HTTPException(404, "Task not found")
    notify.refresh_reminders(db, user)  # the task's reminder is updated or cleared now, not at the next monitor cycle
    return _out(db, user, [t])[0]


@router.post("/replies/{message_id}/handled")
def reply_handled(message_id: str, user: str = Depends(current_user), db: Session = Depends(get_db)):
    done = repo.handle_reply(db, user, message_id)
    if done is None:
        raise HTTPException(404, "Email not analysed yet")
    notify.refresh_reminders(db, user)
    return {"ok": True, "tasks_completed": done}


@router.get("/reminders", response_model=list[Reminder])
def reminders(user: str = Depends(current_user), db: Session = Depends(get_db)):
    return build_reminders(db, user)
