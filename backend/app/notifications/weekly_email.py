"""Weekly summary email (opt-in).

THE ONE AUTOMATIC SEND IN MAILPILOT, and it is tightly fenced:
  * off unless the user turned it on (Settings -> Notifications -> Weekly summary email);
  * the recipient is always the user's OWN address: `GmailWriter.send_to_self` refuses any other recipient, Cc or Bcc;
  * no AI is used: the text is built from data Mailpilot already stores, so it costs nothing and cannot invent facts;
  * it is sent at most once per ISO week (the event's unique key), with bounded retries;
  * the sent message is recorded in the monitor's ledger so Mailpilot never analyses its own summary as new mail.
Replies to other people are still sent only by an explicit click (services/replies.py): that rule is unchanged.

Flow: the producer (producers.weekly_digest) queues an event at the chosen day/time; `process` (called by the
notification tick) builds a FRESH digest, sends it, and records the outcome on the event.
"""
import html
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from email.message import EmailMessage as MimeMessage

from googleapiclient.errors import HttpError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.sanitize import clean_text
from app.core.timeutil import aware
from app.db.models import AnalysisRecord, FollowUp, NotificationEvent, NotificationPrefs, ProcessedMessage, ReplyDraft
from app.gmail import auth
from app.gmail.writer import GmailWriter
from app.notifications import events, producers
from app.notifications import prefs as P
from app.notifications.constants import DIGEST_SUBJECT_PREFIX
from app.services import repo

log = logging.getLogger("mailpilot.weekly")

MAX_ITEMS = 8  # per section; the rest is summarised as "+N more"
EXPIRE_AFTER = timedelta(hours=24)  # a digest that could not be sent for a day is dropped (next week's will come)
BACKOFF_MINUTES = (1, 5, 15)
MAX_ATTEMPTS = 4
MANUAL_BUCKET_SECONDS = 600  # "send me one now" at most once per 10 minutes
REAUTH = "Mailpilot needs permission to send from your Gmail. Sign out and sign in again, and accept the permission."


class WeeklyError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


@dataclass
class Digest:
    subject: str
    text: str
    html: str
    counts: dict


# ---------------------------------------------------------------------------------------------- content
def _short(s: str | None, n: int = 140) -> str:
    return clean_text(s or "", n).replace("\n", " ").strip()


def _days_ago(dt: datetime, now: datetime) -> str:
    d = max(0, (now - aware(dt)).days)
    return "today" if d == 0 else "yesterday" if d == 1 else f"{d} days ago"


def build_digest(db: Session, user: str, prefs: NotificationPrefs, now: datetime) -> Digest:
    zone = P.zone(prefs)
    loc = P.local(prefs, now)
    today = loc.date()
    horizon = today + timedelta(days=7)
    tasks = [t for t in repo.list_tasks(db, user, status="open")]

    overdue, due_week, meetings = [], [], []
    for t in tasks:
        d = producers._due_date(t.due)
        if t.kind == "meeting":
            start = producers._start(t.due, prefs)
            if start is not None and start > now and start.astimezone(zone).date() < horizon:
                meetings.append((start.astimezone(zone), t.description, True))
            elif start is None and d is not None and today <= d < horizon:
                meetings.append((datetime.combine(d, datetime.min.time(), tzinfo=zone), t.description, False))
        elif d is not None and d < today:
            overdue.append((d, t.description))
        elif d is not None and d < horizon:
            due_week.append((d, t.description))
    overdue.sort(key=lambda x: x[0])
    due_week.sort(key=lambda x: x[0])
    meetings.sort(key=lambda x: x[0])

    rank = {"urgent": 0, "important": 1}
    waiting = sorted(repo.pending_replies(db, user), key=lambda r: (rank.get(r.category, 2), r.reply_by or "9999"))
    follow = list(db.scalars(select(FollowUp).where(FollowUp.user_email == user, FollowUp.status == "open").order_by(FollowUp.due_at)))

    since = now - timedelta(days=7)
    recent = [r for r in db.scalars(select(AnalysisRecord).where(AnalysisRecord.user_email == user)) if aware(r.analyzed_at) >= since]
    replies_sent = len(list(db.scalars(select(ReplyDraft.id).where(
        ReplyDraft.user_email == user, ReplyDraft.status == "sent", ReplyDraft.sent_at >= since))))

    counts = {
        "overdue": len(overdue), "due_this_week": len(due_week), "meetings": len(meetings),
        "waiting_on_you": len(waiting), "waiting_on_others": len(follow),
        "analysed_last_week": len(recent), "urgent_last_week": sum(r.category == "urgent" for r in recent),
        "important_last_week": sum(r.category == "important" for r in recent), "replies_sent_last_week": replies_sent,
    }

    # (heading, [line, ...]) in reading order; empty sections are left out
    sections: list[tuple[str, list[str]]] = []
    if overdue:
        sections.append(("Overdue", [f"{_short(desc)} (was due {d:%d %b})" for d, desc in overdue]))
    if meetings:
        sections.append(("Meetings this week", [
            f"{_short(desc)} ({s:%a %d %b, %H:%M})" if timed else f"{_short(desc)} ({s:%a %d %b})" for s, desc, timed in meetings]))
    if due_week:
        sections.append(("Due this week", [f"{_short(desc)} (due {d:%a %d %b})" for d, desc in due_week]))
    if waiting:
        sections.append(("Waiting for your reply", [
            f"{_short(r.sender.split('<')[0].strip() or r.sender, 60)}: {_short(r.subject, 100)}"
            + (f" (reply by {r.reply_by})" if r.reply_by else "") for r in waiting]))
    if follow:
        sections.append(("Waiting for others to answer you", [
            f"To {_short(f.to_addr.split('<')[0].strip() or f.to_addr, 60)}: {_short(f.subject, 100)} (sent {_days_ago(f.sent_at, now)})"
            for f in follow]))

    glance = []
    for key, one, many in [("overdue", "overdue task", "overdue tasks"), ("meetings", "meeting this week", "meetings this week"),
                           ("due_this_week", "task due this week", "tasks due this week"),
                           ("waiting_on_you", "reply waiting for you", "replies waiting for you"),
                           ("waiting_on_others", "follow-up waiting", "follow-ups waiting")]:
        if counts[key]:
            glance.append(f"{counts[key]} {one if counts[key] == 1 else many}")
    headline = " · ".join(glance) if glance else "All clear: nothing is waiting for you this week."
    last_week = (f"Last week: {counts['analysed_last_week']} emails analysed "
                 f"({counts['urgent_last_week']} urgent, {counts['important_last_week']} important), "
                 f"{replies_sent} repl{'y' if replies_sent == 1 else 'ies'} sent from Mailpilot.")
    link = get_settings().frontend_origin
    subject = f"{DIGEST_SUBJECT_PREFIX} · week of {today:%d %b}"
    footer = ("You are receiving this because you turned on the weekly summary in Mailpilot (Settings → Notifications). "
              "Mailpilot sent it from your own Gmail to you only. Turn it off any time in Settings.")

    # ---- plain text
    out = [f"Mailpilot weekly summary: week of {today:%d %b %Y}", "", headline, ""]
    for heading, lines in sections:
        out.append(heading.upper())
        out += [f"- {x}" for x in lines[:MAX_ITEMS]]
        if len(lines) > MAX_ITEMS:
            out.append(f"  (+{len(lines) - MAX_ITEMS} more in Mailpilot)")
        out.append("")
    out += [last_week, "", f"Open Mailpilot: {link}", "", "--", footer]
    text = "\n".join(out)

    # ---- html (everything quoted from email or tasks is escaped)
    esc = html.escape
    h = [
        '<div style="font-family:Segoe UI,Arial,sans-serif;max-width:560px;margin:0 auto;color:#2a1b63">',
        '<div style="background:linear-gradient(180deg,#8b47f2,#6429d6);color:#fff;border-radius:16px 16px 0 0;padding:20px 22px">',
        f'<div style="font-size:13px;opacity:.85">Mailpilot · week of {today:%d %b %Y}</div>',
        '<div style="font-size:21px;font-weight:800;margin-top:4px">Your weekly summary</div></div>',
        '<div style="background:#faf7ff;border:1px solid #e6defa;border-top:0;border-radius:0 0 16px 16px;padding:18px 22px">',
        f'<p style="margin:0 0 14px;font-size:15px;font-weight:700">{esc(headline)}</p>',
    ]
    for heading, lines in sections:
        h.append(f'<h3 style="margin:16px 0 6px;font-size:13px;letter-spacing:.06em;text-transform:uppercase;color:#7a35e6">{esc(heading)}</h3><ul style="margin:0;padding-left:18px;font-size:14px;line-height:1.5">')
        h += [f"<li>{esc(x)}</li>" for x in lines[:MAX_ITEMS]]
        if len(lines) > MAX_ITEMS:
            h.append(f'<li style="color:#7b72a6">+{len(lines) - MAX_ITEMS} more in Mailpilot</li>')
        h.append("</ul>")
    h += [
        f'<p style="margin:18px 0 0;font-size:13px;color:#7b72a6">{esc(last_week)}</p>',
        f'<p style="margin:14px 0 0"><a href="{esc(link, quote=True)}" style="display:inline-block;background:#6429d6;color:#fff;text-decoration:none;font-weight:700;padding:10px 18px;border-radius:999px">Open Mailpilot</a></p>',
        f'<p style="margin:18px 0 0;font-size:12px;color:#7b72a6">{esc(footer)}</p></div></div>',
    ]
    return Digest(subject=subject, text=text, html="".join(h), counts=counts)


def build_mime(user: str, digest: Digest) -> bytes:
    m = MimeMessage()
    m["To"] = user  # the account owner, always
    m["Subject"] = digest.subject
    m["X-Mailpilot-Digest"] = "weekly"
    m.set_content(digest.text)
    m.add_alternative(digest.html, subtype="html")
    return m.as_bytes()


# ---------------------------------------------------------------------------------------------- sending
def send_digest(db: Session, writer: GmailWriter, user: str, digest: Digest, now: datetime) -> str:
    """Send to the user's own address, then record the message so the monitor never analyses it."""
    gmail_id = writer.send_to_self(user, build_mime(user, digest))
    db.merge(ProcessedMessage(user_email=user, message_id=gmail_id, status="done", attempts=0, updated_at=now))
    db.commit()
    return gmail_id


def _default_writer(db: Session, user: str) -> GmailWriter:
    return GmailWriter.from_credentials(auth.load_credentials(db, user))


def _status_of(exc: HttpError) -> int:
    return int(getattr(getattr(exc, "resp", None), "status", 0) or 0)


def process(db: Session, user: str, now: datetime, writer_factory=None) -> int:
    """Send queued weekly digests for this user. Returns how many were sent."""
    queued = list(db.scalars(select(NotificationEvent).where(
        NotificationEvent.user_email == user, NotificationEvent.kind == "weekly_digest",
        NotificationEvent.status == "queued_email").order_by(NotificationEvent.id)))
    if not queued:
        return 0
    prefs = P.get_prefs(db, user)
    sent = 0
    for ev in queued:
        if now - aware(ev.created_at) > EXPIRE_AFTER:
            ev.status, ev.status_reason = "expired", "could not be sent in time"
        elif not prefs.weekly_email_enabled:
            ev.status, ev.status_reason = "suppressed", "weekly summary switched off"
        elif ev.next_attempt_at and aware(ev.next_attempt_at) > now:
            continue
        else:
            sent += _attempt(db, ev, user, prefs, now, writer_factory or _default_writer)
    db.commit()
    return sent


def _attempt(db: Session, ev: NotificationEvent, user: str, prefs: NotificationPrefs, now: datetime, factory) -> int:
    if not auth.has_write_scope(db, user):
        ev.status, ev.status_reason = "suppressed", "needs the Gmail send permission (sign in again)"
        return 0
    try:
        writer = factory(db, user)
    except auth.NotAuthenticated:
        ev.status, ev.status_reason = "suppressed", "Gmail is not connected"
        return 0
    ev.attempts += 1
    try:
        send_digest(db, writer, user, build_digest(db, user, prefs, now), now)
    except HttpError as exc:
        code = _status_of(exc)
        if code in (401, 403):
            ev.status, ev.status_reason = "suppressed", "Gmail refused the send (permission)"
        elif code == 429 or code >= 500:
            if ev.attempts >= MAX_ATTEMPTS:
                ev.status, ev.status_reason = "failed", "gave up after retries"
            else:
                ev.next_attempt_at = now + timedelta(minutes=BACKOFF_MINUTES[min(ev.attempts, len(BACKOFF_MINUTES)) - 1])
                ev.status_reason = "retrying"
        else:
            ev.status, ev.status_reason = "failed", f"Gmail error {code}"
        return 0
    except Exception as exc:  # unknown outcome (e.g. a timeout): do NOT retry blindly, or the user could get two copies
        log.warning("weekly summary for %s: unknown outcome (%s)", user, type(exc).__name__)
        ev.status, ev.status_reason = "failed", f"send outcome unknown ({type(exc).__name__})"
        return 0
    ev.status, ev.sent_at, ev.status_reason = "sent", now, None
    return 1


# ---------------------------------------------------------------------------------------------- user clicks
def preview(db: Session, user: str, now: datetime) -> Digest:
    return build_digest(db, user, P.get_prefs(db, user), now)


def send_now(db: Session, writer: GmailWriter, user: str, now: datetime) -> Digest:
    """'Send me one now': an explicit click, to the user's own address, at most once per 10 minutes."""
    if not auth.has_write_scope(db, user):
        raise WeeklyError(403, REAUTH)
    marker = events.emit(
        db, user, layer="summary", kind="weekly_digest_manual",
        dedupe_key=f"weekly_manual:{int(aware(now).timestamp() // MANUAL_BUCKET_SECONDS)}",
        title="Weekly summary (sent on request)", body="You asked for your weekly summary.", status="sent", at=now,
    )
    if marker is None:
        raise WeeklyError(429, "A summary was just sent. Wait a few minutes before asking for another.")
    digest = build_digest(db, user, P.get_prefs(db, user), now)
    try:
        send_digest(db, writer, user, digest, now)
    except HttpError as exc:
        db.delete(marker)  # nothing was sent: allow a retry straight away
        db.commit()
        code = _status_of(exc)
        raise WeeklyError(403 if code in (401, 403) else 502, REAUTH if code in (401, 403) else f"Gmail could not send it ({code}). Try again in a moment.")
    return digest
