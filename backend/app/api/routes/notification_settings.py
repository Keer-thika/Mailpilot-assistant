"""Notification preferences, device registration, notification history and follow-ups. Every route is scoped to the
signed-in user: another user's device, event or follow-up id behaves exactly like a missing one."""
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.api.deps import current_user, gmail_writer
from app.core.config import get_settings
from app.core.timeutil import aware, utcnow
from app.db.models import PushSubscription
from app.gmail import auth
from app.gmail.writer import GmailWriter
from app.db.session import get_db
from app.notifications import events, followups, weekly_email
from app.notifications import prefs as P
from app.notifications.channels import Channel, PushFailed, PushGone, get_channel
from app.notifications.followups import FollowUpError
from app.services import auto_followup
from app.schemas.notifications import (
    DeviceOut, EventOut, FollowUpOut, PrefsIn, PrefsOut, PushConfig, SnoozeIn, SubscribeIn, UnsubscribeIn, WeeklyPreview,
    WeeklySent,
)

router = APIRouter(tags=["notification-settings"])
MAX_DEVICES = 10


def get_push_channel() -> Channel | None:  # a dependency so tests can supply a fake channel
    return get_channel()


# ---- preferences ---------------------------------------------------------------------------------------------
def _prefs_out(p, can_send: bool = False) -> PrefsOut:
    return PrefsOut(
        weekly_email_enabled=p.weekly_email_enabled, weekly_day=p.weekly_day, weekly_time=p.weekly_time, can_send=can_send,
        critical_enabled=p.critical_enabled, reminders_enabled=p.reminders_enabled, summary_enabled=p.summary_enabled,
        followups_enabled=p.followups_enabled, summary_time=p.summary_time,
        meeting_lead_minutes=sorted(int(x) for x in (p.meeting_lead_minutes or [])),
        quiet_enabled=p.quiet_enabled, quiet_start=p.quiet_start, quiet_end=p.quiet_end,
        critical_breaks_quiet=p.critical_breaks_quiet, followup_days=p.followup_days, show_details=p.show_details,
        timezone=p.timezone, auto_followup_enabled=bool(p.auto_followup_enabled),
        auto_followup_template=auto_followup.effective_template(p), auto_followup_default_template=auto_followup.DEFAULT_TEMPLATE,
    )


@router.get("/notification-prefs", response_model=PrefsOut)
def get_prefs(user: str = Depends(current_user), db: Session = Depends(get_db)):
    return _prefs_out(P.get_prefs(db, user), auth.has_write_scope(db, user))


@router.patch("/notification-prefs", response_model=PrefsOut)
def update_prefs(body: PrefsIn, user: str = Depends(current_user), db: Session = Depends(get_db)):
    p = P.get_prefs(db, user)
    data = body.model_dump(exclude_unset=True)

    # Automatic follow-ups: validate EVERYTHING before changing anything, so a refusal leaves the settings untouched.
    template_given = "auto_followup_template" in data
    template = data.pop("auto_followup_template", None)
    want_auto = data.pop("auto_followup_enabled", None)
    if template_given:
        try:
            template = auto_followup.validate_template(template)
        except auto_followup.TemplateError as exc:
            raise HTTPException(422, str(exc))
    reminders_on = data.get("followups_enabled", p.followups_enabled)
    turning_on = want_auto is True and not p.auto_followup_enabled
    if turning_on:
        if not reminders_on:
            raise HTTPException(422, "Turn on follow-up reminders first: Mailpilot needs them to notice when someone replies.")
        if not auth.has_write_scope(db, user):
            raise HTTPException(403, weekly_email.REAUTH)

    for field, value in data.items():
        if value is not None:
            setattr(p, field, value)
    if template_given:
        p.auto_followup_template = template
    if turning_on:
        p.auto_followup_enabled, p.auto_followup_enabled_at = True, utcnow()  # only follow-ups seen from now on qualify
    elif want_auto is False or not reminders_on:  # switching it off, or follow-up tracking itself was switched off
        p.auto_followup_enabled, p.auto_followup_enabled_at = False, None
    db.commit()
    return _prefs_out(p, auth.has_write_scope(db, user))


# ---- devices (Web Push) --------------------------------------------------------------------------------------
@router.get("/push/config", response_model=PushConfig)
def push_config(user: str = Depends(current_user)):
    s = get_settings()
    return PushConfig(enabled=s.webpush_enabled, public_key=s.vapid_public_key or None)


@router.post("/push/subscribe", response_model=DeviceOut)
def subscribe(body: SubscribeIn, request: Request, user: str = Depends(current_user), db: Session = Depends(get_db)):
    if not get_settings().webpush_enabled:
        raise HTTPException(503, "Device notifications are not set up on this server yet.")
    ua = (request.headers.get("user-agent") or "")[:200] or None
    sub = db.scalar(select(PushSubscription).where(PushSubscription.endpoint == body.endpoint))
    if sub is None:
        if len(list(db.scalars(select(PushSubscription.id).where(PushSubscription.user_email == user)))) >= MAX_DEVICES:
            raise HTTPException(409, f"You can register up to {MAX_DEVICES} devices. Remove one first.")
        sub = PushSubscription(user_email=user, endpoint=body.endpoint, p256dh=body.keys.p256dh, auth=body.keys.auth)
        db.add(sub)
    sub.user_email, sub.p256dh, sub.auth, sub.user_agent = user, body.keys.p256dh, body.keys.auth, ua  # same browser, new login
    db.commit()
    return DeviceOut.model_validate(sub, from_attributes=True)


@router.post("/push/unsubscribe")
def unsubscribe(body: UnsubscribeIn, user: str = Depends(current_user), db: Session = Depends(get_db)):
    db.execute(delete(PushSubscription).where(PushSubscription.endpoint == body.endpoint, PushSubscription.user_email == user))
    db.commit()
    return {"ok": True}


@router.get("/push/devices", response_model=list[DeviceOut])
def devices(user: str = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.scalars(select(PushSubscription).where(PushSubscription.user_email == user).order_by(PushSubscription.id))
    return [DeviceOut.model_validate(r, from_attributes=True) for r in rows]


@router.delete("/push/devices/{device_id}")
def remove_device(device_id: int, user: str = Depends(current_user), db: Session = Depends(get_db)):
    sub = db.get(PushSubscription, device_id)
    if sub is None or sub.user_email != user:
        raise HTTPException(404, "Device not found")
    db.delete(sub)
    db.commit()
    return {"ok": True}


@router.post("/push/test")
def push_test(user: str = Depends(current_user), db: Session = Depends(get_db), channel: Channel | None = Depends(get_push_channel)):
    """Send a test notification to the caller's devices right now (ignores categories and quiet hours)."""
    if channel is None:
        raise HTTPException(503, "Device notifications are not set up on this server yet.")
    subs = list(db.scalars(select(PushSubscription).where(PushSubscription.user_email == user)))
    if not subs:
        raise HTTPException(409, "No device is registered yet. Turn on notifications on this device first.")
    sent = failed = 0
    payload = {"title": "Mailpilot", "body": "Notifications are working on this device.", "url": "/", "tag": "test", "kind": "test", "id": 0}
    for sub in subs:
        try:
            channel.send(sub, payload, False)
            sub.last_success_at = utcnow()
            sent += 1
        except PushGone:
            db.delete(sub)
        except (PushFailed, Exception):
            failed += 1
    db.commit()
    return {"sent": sent, "failed": failed}


# ---- history ---------------------------------------------------------------------------------------------------
@router.get("/notification-events", response_model=list[EventOut])
def notification_events(limit: int = 30, user: str = Depends(current_user), db: Session = Depends(get_db)):
    return [EventOut.model_validate(e, from_attributes=True) for e in events.recent(db, user, min(max(limit, 1), 100))]


# ---- follow-ups --------------------------------------------------------------------------------------------------
def _f(f, prefs) -> FollowUpOut:
    now = utcnow()
    return FollowUpOut(id=f.id, to_addr=f.to_addr, subject=f.subject, sent_at=f.sent_at, due_at=f.due_at,
                       due=aware(f.due_at) <= now, snooze_count=f.snooze_count, message_id=f.message_id,
                       thread_id=f.thread_id, auto_state=f.auto_state, auto_scheduled=auto_followup.is_scheduled(f, prefs, now),
                       auto_sent_at=f.auto_sent_at, auto_note=f.auto_error)


def _guard(fn):
    try:
        return fn()
    except FollowUpError as exc:
        raise HTTPException(exc.status, str(exc))


@router.get("/followups", response_model=list[FollowUpOut])
def list_followups(user: str = Depends(current_user), db: Session = Depends(get_db)):
    prefs = P.get_prefs(db, user)
    return [_f(f, prefs) for f in followups.list_open(db, user)]


@router.post("/followups/{follow_id}/done", response_model=FollowUpOut)
def followup_done(follow_id: int, user: str = Depends(current_user), db: Session = Depends(get_db)):
    return _f(_guard(lambda: followups.mark_done(db, user, follow_id)), P.get_prefs(db, user))


@router.post("/followups/{follow_id}/dismiss", response_model=FollowUpOut)
def followup_dismiss(follow_id: int, user: str = Depends(current_user), db: Session = Depends(get_db)):
    return _f(_guard(lambda: followups.dismiss(db, user, follow_id)), P.get_prefs(db, user))


@router.post("/followups/{follow_id}/snooze", response_model=FollowUpOut)
def followup_snooze(follow_id: int, body: SnoozeIn, user: str = Depends(current_user), db: Session = Depends(get_db)):
    return _f(_guard(lambda: followups.snooze(db, user, follow_id, utcnow(), body.days, body.hours)), P.get_prefs(db, user))


# ---- weekly summary email (opt-in; to the user's own address only) --------------------------------------------------
@router.get("/weekly-summary/preview", response_model=WeeklyPreview)
def weekly_preview(user: str = Depends(current_user), db: Session = Depends(get_db)):
    """What the weekly email would say right now. Nothing is sent."""
    d = weekly_email.preview(db, user, utcnow())
    return WeeklyPreview(subject=d.subject, text=d.text, counts=d.counts)


@router.post("/weekly-summary/send-now", response_model=WeeklySent)
def weekly_send_now(user: str = Depends(current_user), db: Session = Depends(get_db), writer: GmailWriter = Depends(gmail_writer)):
    """The user clicked 'Send me one now'. Sends to the user's own address only; at most once per 10 minutes."""
    try:
        d = weekly_email.send_now(db, writer, user, utcnow())
    except weekly_email.WeeklyError as exc:
        raise HTTPException(exc.status, str(exc))
    return WeeklySent(ok=True, sent_to=user, subject=d.subject)
