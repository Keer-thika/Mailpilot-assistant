"""Follow-up intelligence: find emails the user SENT that are still waiting for an answer.

This module only reads Gmail and writes reminders to the local database. It never imports the Gmail writer and
never sends anything. (The optional, opt-in automatic follow-up lives in services/auto_followup.py; this module only
makes sure Done, Dismiss and a reply cancel it before it is sent.)

How a follow-up is decided (no AI quota is used):
  * the newest message of a conversation was written by the user, so nobody has answered yet;
  * it looks like it expects an answer (a question, or a request such as "please", "let me know", "confirm");
  * it was not sent to an automated address or to the user's own address;
  * the reminder is due `followup_days` after the message was sent (the user's own setting).
When the other person replies, the follow-up resolves itself. The user can also mark it done, snooze or dismiss it.
"""
import logging
import re
from datetime import datetime, timedelta
from email.utils import getaddresses

from googleapiclient.errors import HttpError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timeutil import aware, utcnow
from app.db.models import FollowUp, NotificationPrefs
from app.gmail.client import GmailClient

log = logging.getLogger("mailpilot.followups")

LOOKBACK_DAYS = 14
NEW_PER_CYCLE = 10
CHECK_OPEN_PER_CYCLE = 30
MAX_OPEN = 100

_AUTOMATED = re.compile(r"(no[-_.]?reply|do[-_.]?not[-_.]?reply|mailer-daemon|notifications?@|noreply|bounce)", re.I)
_ASKS = re.compile(
    r"(\?|please\b|kindly\b|let me know|could you|can you|would you|do you|are you|confirm|waiting for|looking forward|"
    r"get back to me|your thoughts|any update|share (the|your)|send me|by (monday|tuesday|wednesday|thursday|friday|"
    r"saturday|sunday|tomorrow|eod|end of))",
    re.I,
)


def expects_answer(body: str) -> bool:
    """A cheap, deterministic guess. Short sign-offs such as "Thanks!" do not need a follow-up."""
    text = (body or "").strip()
    return len(text) >= 25 and bool(_ASKS.search(text))


def _first_recipient(to: str) -> str:
    pairs = getaddresses([to or ""])
    return pairs[0][1].lower() if pairs and pairs[0][1] else ""


def scan(db: Session, gmail: GmailClient, user: str, prefs: NotificationPrefs, now: datetime) -> dict:
    """Resolve answered follow-ups and discover new ones. Called from the monitor cycle (read-only on Gmail)."""
    out = {"resolved": 0, "created": 0}
    open_rows = list(db.scalars(select(FollowUp).where(FollowUp.user_email == user, FollowUp.status == "open")
                                .order_by(FollowUp.sent_at.desc())))

    # 1. someone answered -> done
    for f in open_rows[:CHECK_OPEN_PER_CYCLE]:
        try:
            if gmail.thread_has_incoming_since(f.thread_id, int(aware(f.sent_at).timestamp() * 1000)):
                f.status, f.resolution = "done", "replied"
                if f.auto_state == "none":  # an automatic follow-up not yet sent is cancelled for good
                    f.auto_state, f.auto_error, f.auto_updated_at = "cancelled", "They replied before a follow-up was needed.", utcnow()
                out["resolved"] += 1
        except HttpError as exc:
            log.warning("follow-up check failed for a thread (%s)", getattr(exc.resp, "status", "?"))
    db.commit()

    # 2. new sent mail that is waiting for an answer
    if len(open_rows) - out["resolved"] >= MAX_OPEN:
        return out
    tracked = set(db.scalars(select(FollowUp.thread_id).where(FollowUp.user_email == user)))
    try:
        thread_ids = gmail.list_sent_thread_ids(NEW_PER_CYCLE * 2, query=f"newer_than:{LOOKBACK_DAYS}d")
    except HttpError as exc:
        log.warning("could not list sent threads (%s)", getattr(exc.resp, "status", "?"))
        return out
    for tid in [t for t in thread_ids if t not in tracked][:NEW_PER_CYCLE]:
        try:
            msgs = gmail.get_thread(tid)
        except HttpError:
            continue
        if not msgs or not msgs[-1].from_me:
            continue  # the other side already answered, or it is not a conversation we wrote in
        last = msgs[-1]
        to = _first_recipient(last.to)
        if not to or to == user.lower() or _AUTOMATED.search(last.to or "") or not expects_answer(last.body):
            continue
        sent_at = aware(last.timestamp)
        db.add(FollowUp(
            user_email=user, thread_id=tid, message_id=last.message_id, to_addr=last.to[:400],
            subject=(last.subject or "(no subject)")[:400], sent_at=sent_at,
            due_at=sent_at + timedelta(days=prefs.followup_days),
        ))
        try:
            db.commit()
            out["created"] += 1
        except Exception:  # unique (user, thread): another run created it first
            db.rollback()
    return out


# ---------------------------------------------------------------------------------------------- user actions
class FollowUpError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def get(db: Session, user: str, follow_id: int) -> FollowUp:
    f = db.get(FollowUp, follow_id)
    if f is None or f.user_email != user:  # someone else's id behaves exactly like a missing one
        raise FollowUpError(404, "Follow-up not found")
    return f


def list_open(db: Session, user: str) -> list[FollowUp]:
    return list(db.scalars(select(FollowUp).where(FollowUp.user_email == user, FollowUp.status == "open")
                           .order_by(FollowUp.due_at)))


def _cancel_auto(f: FollowUp) -> None:
    """Done and Dismiss: an automatic follow-up that has not gone out yet never will. (One already sent stays sent.)"""
    if f.auto_state == "none":
        f.auto_state, f.auto_error, f.auto_updated_at = "cancelled", "You closed it before it was sent.", utcnow()
        f.auto_next_attempt_at = None


def mark_done(db: Session, user: str, follow_id: int) -> FollowUp:
    f = get(db, user, follow_id)
    f.status, f.resolution = "done", "user_done"
    _cancel_auto(f)
    db.commit()
    return f


def dismiss(db: Session, user: str, follow_id: int) -> FollowUp:
    f = get(db, user, follow_id)
    f.status, f.resolution = "dismissed", "dismissed"
    _cancel_auto(f)
    db.commit()
    return f


def snooze(db: Session, user: str, follow_id: int, now: datetime, days: int = 0, hours: int = 0) -> FollowUp:
    f = get(db, user, follow_id)
    delta = timedelta(days=days, hours=hours)
    if delta <= timedelta(0) or delta > timedelta(days=30):
        raise FollowUpError(422, "Snooze between 1 hour and 30 days")
    f.due_at = now + delta
    f.snooze_count += 1
    f.status = "open"
    if f.auto_state == "none":
        f.auto_next_attempt_at = None  # an automatic send waits for the NEW time (it is still at most one send)
    db.commit()
    return f
