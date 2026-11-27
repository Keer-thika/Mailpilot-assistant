from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.agents.reminder import build_reminders
from app.api.deps import current_user
from app.db.session import get_db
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


class TaskUpdate(BaseModel):
    status: Literal["open", "done", "dismissed"]


@router.get("/tasks", response_model=list[TaskOut])
def get_tasks(status: str | None = "open", user: str = Depends(current_user), db: Session = Depends(get_db)):
    return [TaskOut.model_validate(t, from_attributes=True) for t in repo.list_tasks(db, user, status)]


@router.patch("/tasks/{task_id}", response_model=TaskOut)
def update_task(task_id: int, body: TaskUpdate, user: str = Depends(current_user), db: Session = Depends(get_db)):
    t = repo.set_task_status(db, user, task_id, body.status)
    if t is None:
        raise HTTPException(404, "Task not found")
    return TaskOut.model_validate(t, from_attributes=True)


@router.post("/replies/{message_id}/handled")
def reply_handled(message_id: str, user: str = Depends(current_user), db: Session = Depends(get_db)):
    if not repo.mark_reply_handled(db, user, message_id):
        raise HTTPException(404, "Email not analysed yet")
    return {"ok": True}


@router.get("/reminders", response_model=list[Reminder])
def reminders(user: str = Depends(current_user), db: Session = Depends(get_db)):
    return build_reminders(db, user)
