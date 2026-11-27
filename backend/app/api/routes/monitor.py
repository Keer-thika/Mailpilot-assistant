from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.core.timeutil import aware, utcnow
from app.core.config import get_settings
from app.db.models import MonitorState, OAuthToken
from app.db.session import get_db
from app.monitor import notify, push, runner
from app.services import members
from app.scheduler.jobs import poll_interval_minutes

router = APIRouter(tags=["monitor"])


class MonitorStatus(BaseModel):
    enabled: bool
    mode: str  # "push + polling fallback" | "polling"
    poll_minutes: int
    last_run_at: datetime | None
    last_ok_at: datetime | None
    last_error: str | None
    last_counts: dict
    watch_expires_at: datetime | None
    ai_paused_until: datetime | None = None  # Gemini daily quota exhausted: AI work resumes then


class NotificationOut(BaseModel):
    id: int
    kind: str
    severity: str
    text: str
    message_id: str | None
    due: str | None
    read: bool
    created_at: datetime


@router.get("/monitor/status", response_model=MonitorStatus)
def monitor_status(user: str = Depends(current_user), db: Session = Depends(get_db)):
    s = get_settings()
    st = db.get(MonitorState, user)
    return MonitorStatus(
        enabled=s.monitor_enabled,
        mode="push + polling fallback" if s.push_enabled else "polling",
        poll_minutes=poll_interval_minutes(s),
        last_run_at=st.last_run_at if st else None,
        last_ok_at=st.last_ok_at if st else None,
        last_error=st.last_error if st else None,
        last_counts=st.last_counts if st else {},
        watch_expires_at=st.watch_expires_at if st else None,
        ai_paused_until=(
            aware(st.ai_paused_until)
            if st and st.ai_paused_until and st.ai_paused_model == s.gemini_model and aware(st.ai_paused_until) > utcnow()
            else None
        ),
    )


@router.post("/monitor/run")
def run_now(user: str = Depends(current_user)):
    """Run one monitoring cycle immediately (same code as the scheduled job)."""
    report = runner.run_for_user(user)
    if report is None:
        raise HTTPException(409, "A monitoring run is already in progress")
    return report


@router.get("/notifications", response_model=list[NotificationOut])
def get_notifications(include_read: bool = False, user: str = Depends(current_user), db: Session = Depends(get_db)):
    return [NotificationOut.model_validate(n, from_attributes=True) for n in notify.list_notifications(db, user, include_read)]


@router.post("/notifications/{notification_id}/read")
def read_notification(notification_id: int, user: str = Depends(current_user), db: Session = Depends(get_db)):
    if not notify.mark_read(db, user, notification_id):
        raise HTTPException(404, "Notification not found")
    return {"ok": True}


@router.post("/gmail/push", status_code=204)
async def gmail_push(
    request: Request,
    background: BackgroundTasks,
    authorization: str | None = Header(None),
    db: Session = Depends(get_db),
):
    """Pub/Sub push endpoint. Authenticated by Google's signed token; only triggers a monitor run."""
    s = get_settings()
    if not s.push_enabled:
        raise HTTPException(404, "Push notifications are not configured")
    if not push.verify_push_token(authorization, s.pubsub_audience, s.pubsub_service_account):
        raise HTTPException(401, "Invalid push token")
    try:
        parsed = push.parse_push_body(await request.json())
    except ValueError:
        parsed = None
    if parsed is None:
        return  # malformed: acknowledge so Pub/Sub does not retry forever
    email, _history_id = parsed
    if db.get(OAuthToken, email) is None or not members.is_active(db, email):
        return  # not one of our connected, active accounts: ignore silently
    background.add_task(runner.run_for_user, email)
