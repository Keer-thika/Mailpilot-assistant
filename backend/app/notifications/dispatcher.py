"""Delivers pending notification events.

For every pending event, in order:
  expired (undelivered for too long) -> dropped          category switched off -> suppressed
  inside quiet hours                 -> kept for later   no registered device  -> 'no_device' (still visible in-app)
  otherwise                          -> sent to each device, with retries (backoff) and cleanup of dead devices.
A burst of events (for example after quiet hours) is collapsed into ONE digest push instead of a flood.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timeutil import aware
from app.db.models import DeliveryRecord, NotificationEvent, PushSubscription
from app.notifications import prefs as P
from app.notifications.channels import Channel, PushFailed, PushGone, build_payload

MAX_ATTEMPTS = 4
BACKOFF_MINUTES = (1, 5, 15)  # wait before retry 1, 2, 3
EXPIRE_AFTER = timedelta(hours=12)
BATCH_ABOVE = 4  # more than this many sendable events at once -> one digest push


@dataclass
class DispatchReport:
    sent: int = 0
    deferred: int = 0
    suppressed: int = 0
    no_device: int = 0
    failed: int = 0
    expired: int = 0
    devices_removed: int = 0


def _record(db: Session, event_id: int, sub_id: int, status: str, error: str | None, now: datetime) -> None:
    rec = db.scalar(select(DeliveryRecord).where(DeliveryRecord.event_id == event_id, DeliveryRecord.subscription_id == sub_id))
    if rec is None:
        db.add(DeliveryRecord(event_id=event_id, subscription_id=sub_id, status=status, error=error, at=now))
    else:
        rec.status, rec.error, rec.at, rec.attempts = status, error, now, rec.attempts + 1


def deliver(db: Session, channel: Channel, subs: list[PushSubscription], event_id: int, payload: dict, urgent: bool,
            now: datetime, report: DispatchReport) -> tuple[int, int]:
    """Send to every device that has not already received this event. Returns (delivered, failed)."""
    got = set(db.scalars(select(DeliveryRecord.subscription_id).where(
        DeliveryRecord.event_id == event_id, DeliveryRecord.status == "sent")))
    ok = bad = 0
    for sub in subs:
        if sub.id in got:
            ok += 1
            continue
        try:
            channel.send(sub, payload, urgent)
        except PushGone:
            _record(db, event_id, sub.id, "gone", "subscription expired", now)
            db.delete(sub)  # expired subscription: stop trying
            report.devices_removed += 1
        except PushFailed as exc:
            _record(db, event_id, sub.id, "failed", str(exc)[:200], now)
            bad += 1
        except Exception as exc:  # a channel bug must never break the scheduler
            _record(db, event_id, sub.id, "failed", type(exc).__name__, now)
            bad += 1
        else:
            _record(db, event_id, sub.id, "sent", None, now)
            sub.last_success_at = now
            ok += 1
    db.commit()
    return ok, bad


def dispatch_user(db: Session, user: str, channel: Channel | None, now: datetime) -> DispatchReport:
    rep = DispatchReport()
    prefs = P.get_prefs(db, user)
    pending = list(db.scalars(
        select(NotificationEvent).where(NotificationEvent.user_email == user, NotificationEvent.status == "pending")
        .order_by(NotificationEvent.created_at, NotificationEvent.id)
    ))
    quiet = P.in_quiet_hours(prefs, now)
    sendable: list[NotificationEvent] = []
    for ev in pending:
        if now - aware(ev.created_at) > EXPIRE_AFTER:
            ev.status, ev.status_reason = "expired", "not delivered in time"
            rep.expired += 1
        elif not P.is_enabled(prefs, ev.layer, ev.kind):
            ev.status, ev.status_reason = "suppressed", "category switched off"
            rep.suppressed += 1
        elif quiet and not (ev.layer == "critical" and prefs.critical_breaks_quiet):
            rep.deferred += 1  # stays pending; delivered when quiet hours end (or expires)
        elif ev.next_attempt_at and aware(ev.next_attempt_at) > now:
            rep.deferred += 1  # backing off after a failure
        else:
            sendable.append(ev)
    db.commit()
    if not sendable:
        return rep

    subs = list(db.scalars(select(PushSubscription).where(PushSubscription.user_email == user)))
    if channel is None or not subs:
        for ev in sendable:
            ev.status, ev.status_reason = "no_device", "no device registered" if channel else "push not configured"
            rep.no_device += 1
        db.commit()
        return rep

    groups: list[tuple[list[NotificationEvent], dict, bool]] = []
    if len(sendable) > BATCH_ABOVE:
        digest = {"title": "Mailpilot", "body": f"{len(sendable)} updates need your attention.", "url": "/",
                  "tag": "digest", "kind": "digest", "id": sendable[-1].id}
        groups.append((sendable, digest, any(e.layer == "critical" for e in sendable)))
    else:
        groups = [([e], build_payload(e, prefs.show_details), e.layer == "critical") for e in sendable]

    for evs, payload, urgent in groups:
        lead = evs[0]
        ok, bad = deliver(db, channel, subs, lead.id, payload, urgent, now, rep)
        subs = [s for s in subs if db.get(PushSubscription, s.id) is not None]  # drop devices removed as gone
        for ev in evs:
            ev.attempts += 1
            if ok:
                ev.status, ev.sent_at = "sent", now
                ev.status_reason = "batched" if len(evs) > 1 else None
                rep.sent += 1
            elif bad and ev.attempts < MAX_ATTEMPTS:
                ev.next_attempt_at = now + timedelta(minutes=BACKOFF_MINUTES[min(ev.attempts, len(BACKOFF_MINUTES)) - 1])
                ev.status_reason = "retrying"
                rep.deferred += 1
            elif bad:
                ev.status, ev.status_reason = "failed", "gave up after retries"
                rep.failed += 1
            else:  # every device had disappeared
                ev.status, ev.status_reason = "no_device", "all devices expired"
                rep.no_device += 1
    db.commit()
    return rep
