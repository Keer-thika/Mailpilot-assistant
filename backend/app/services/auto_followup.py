"""Automatic follow-up emails (opt-in).

THE ONLY AUTOMATIC SEND TO ANOTHER PERSON IN MAILPILOT, and it is tightly fenced:
  * OFF for everyone until the user switches it on in Settings -> Notifications (and it needs Gmail's send permission);
  * ONE follow-up per conversation, ever: the follow-up row is unique per (user, thread) and the send is claimed with
    an atomic none -> sending update, so a second job, a retry, a duplicate monitor run or a restart cannot send again;
  * the text comes from the user's own TEMPLATE (plain placeholder substitution): no AI writes it, so nothing can be
    invented or steered by the recipient's email;
  * the recipient is the ONE person originally written to, never Cc/Bcc (GmailWriter.check_followup enforces it);
  * checked again right before sending: the recipient has not replied, the user has not already followed up, and the
    follow-up is still open (Done / Dismiss / a reply cancel it for good);
  * marked "sent" only after Gmail has accepted the message; an unknown outcome (timeout, crash) is NEVER retried.

Only follow-ups first seen AFTER the user enabled the feature are eligible, and one that is more than two days overdue
is dropped rather than sent late, so switching the feature on (or a long outage) can never fire a burst of old emails.
Sending runs from the 60-second notification tick (notifications/engine.py) and needs no browser. It does nothing, and
makes no Gmail call at all, unless a follow-up is actually due.
"""
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from email.message import EmailMessage as MimeMessage
from email.utils import parseaddr

from googleapiclient.errors import HttpError
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.timeutil import aware
from app.db.models import FollowUp, NotificationPrefs
from app.gmail import auth
from app.gmail.client import GmailClient
from app.gmail.compose import reply_subject, threading_headers
from app.gmail.writer import GmailWriter
from app.notifications import prefs as P

log = logging.getLogger("mailpilot.autofollowup")

DEFAULT_TEMPLATE = (
    "Hi {name},\n\n"
    "I'm following up on my earlier email about \"{subject}\" ({days} days ago). "
    "Could you let me know when you get a chance?\n\n"
    "Thanks!"
)
PLACEHOLDERS = ("name", "subject", "days", "date")
MAX_TEMPLATE_CHARS = 2000

MAX_ATTEMPTS = 3
BACKOFF_MINUTES = (1, 5, 15)  # wait before retry 1, 2, 3
STALE_DUE = timedelta(hours=48)  # due this long ago and still unsent: too late, do not send
SENDING_TIMEOUT = timedelta(minutes=15)  # a claim older than this means the outcome is unknown (never resent)
MAX_PER_RUN = 5

_AUTOMATED = re.compile(r"(no[-_.]?reply|do[-_.]?not[-_.]?reply|mailer-daemon|notifications?@|noreply|bounce)", re.I)
_TOKEN = re.compile(r"\{(\w*)\}")
_FIRST_NAME = re.compile(r"^[^\W\d_][\w'.-]*$")


class TemplateError(ValueError):
    """The follow-up template cannot be used; the message says why, in words meant for the user."""


# ---------------------------------------------------------------------------------------------- template
def validate_template(text: str | None) -> str | None:
    """Return the cleaned template, or None for 'use the built-in default'. Raises TemplateError otherwise."""
    if text is None or not text.strip():
        return None
    t = text.replace("\r\n", "\n").strip()
    if len(t) > MAX_TEMPLATE_CHARS:
        raise TemplateError(f"The template is too long (maximum {MAX_TEMPLATE_CHARS} characters).")
    bad = sorted({m for m in _TOKEN.findall(t) if m not in PLACEHOLDERS})
    if bad:
        shown = ", ".join("{" + b + "}" for b in bad)
        allowed = ", ".join("{" + p + "}" for p in PLACEHOLDERS)
        raise TemplateError(f"Unknown placeholder {shown}. You can use {allowed}.")
    return t


def effective_template(prefs: NotificationPrefs) -> str:
    return (prefs.auto_followup_template or "").strip() or DEFAULT_TEMPLATE


def render_template(template: str, *, name: str, subject: str, days: int, date: str) -> str:
    """Plain substitution of the known placeholders only (never str.format, so nothing else can be reached)."""
    values = {"name": name, "subject": subject, "days": str(days), "date": date}
    return _TOKEN.sub(lambda m: values.get(m.group(1), m.group(0)), template).strip()


def first_recipient(to_addr: str) -> tuple[str, str]:
    """(display name, address) of the first person in a To header; ('', '') when there is none."""
    name, addr = parseaddr((to_addr or "").split(",")[0])
    return name.strip().strip("\"'"), addr.strip().lower()


def greeting_name(display: str) -> str:
    first = (display or "").split(" ")[0]
    return first if _FIRST_NAME.match(first or "") else "there"


def build_followup_mime(*, to: str, subject: str, body: str, in_reply_to: str, references: str) -> bytes:
    if any(c in v for v in (to, subject, in_reply_to, references) for c in (chr(13), chr(10))):  # header-injection guard
        raise ValueError("Invalid header value")
    m = MimeMessage()
    m["To"] = to
    m["Subject"] = subject
    if in_reply_to:
        m["In-Reply-To"] = in_reply_to
    if references:
        m["References"] = references
    m["X-Mailpilot-Followup"] = "auto"
    m.set_content(body)
    return m.as_bytes()


# ---------------------------------------------------------------------------------------------- eligibility
def automation_on(prefs: NotificationPrefs) -> bool:
    """Both switches: follow-up tracking must be on too, because tracking is what notices the reply."""
    return bool(prefs.auto_followup_enabled and prefs.followups_enabled and prefs.auto_followup_enabled_at)


def is_scheduled(f: FollowUp, prefs: NotificationPrefs, now: datetime) -> bool:
    """True when an automatic send is still going to happen for this follow-up (shown on its card)."""
    if f.status != "open" or f.auto_state != "none" or not automation_on(prefs):
        return False
    if aware(f.created_at) < aware(prefs.auto_followup_enabled_at):
        return False  # tracked before automation was switched on: never sent automatically
    return now - aware(f.due_at) <= STALE_DUE


# ---------------------------------------------------------------------------------------------- state changes
def _status_of(exc: HttpError) -> int:
    return int(getattr(getattr(exc, "resp", None), "status", 0) or 0)


def _set(f: FollowUp, state: str, now: datetime, error: str | None = None) -> None:
    f.auto_state, f.auto_error, f.auto_updated_at, f.auto_next_attempt_at = state, error, now, None


def cancel_unsent(f: FollowUp, now: datetime, reason: str) -> None:
    """Make sure an unsent automatic follow-up can never go out (Done, Dismiss, a reply). No effect once sent."""
    if f.auto_state == "none":
        _set(f, "cancelled", now, reason)


@dataclass
class AutoReport:
    sent: int = 0
    cancelled: int = 0
    retrying: int = 0
    failed: int = 0
    skipped: int = 0


def _default_clients(db: Session, user: str) -> tuple[GmailClient, GmailWriter]:
    creds = auth.load_credentials(db, user)
    return GmailClient.from_credentials(creds), GmailWriter.from_credentials(creds)


def _expire_stuck(db: Session, user: str, now: datetime, rep: AutoReport) -> None:
    """A send claimed long ago and never finished may or may not have reached Gmail: never resend, tell the user."""
    stuck = db.scalars(select(FollowUp).where(FollowUp.user_email == user, FollowUp.auto_state == "sending"))
    for f in stuck:
        if f.auto_updated_at is None or now - aware(f.auto_updated_at) > SENDING_TIMEOUT:
            _set(f, "failed", now, "Mailpilot could not confirm this follow-up was sent. Check your Sent folder in Gmail.")
            rep.failed += 1
    db.commit()


def process(db: Session, user: str, now: datetime, clients_factory=None) -> AutoReport:
    """Send the automatic follow-ups that are due for this user. Safe to call from any number of overlapping jobs."""
    rep = AutoReport()
    _expire_stuck(db, user, now, rep)
    prefs = P.get_prefs(db, user)
    if not automation_on(prefs):
        return rep

    due = list(db.scalars(
        select(FollowUp).where(
            FollowUp.user_email == user, FollowUp.status == "open", FollowUp.auto_state == "none", FollowUp.due_at <= now,
        ).order_by(FollowUp.due_at)
    ))
    ready: list[FollowUp] = []
    for f in due:
        if f.auto_next_attempt_at and aware(f.auto_next_attempt_at) > now:
            continue  # backing off after a Gmail error
        if aware(f.created_at) < aware(prefs.auto_followup_enabled_at):
            continue  # tracked before automation was switched on
        if now - aware(f.due_at) > STALE_DUE:
            cancel_unsent(f, now, "Too late to send automatically (it was due more than 2 days ago).")
            rep.cancelled += 1
            continue
        ready.append(f)
    db.commit()
    if not ready:
        return rep  # nothing due: no Gmail call, no credentials loaded

    if not auth.has_write_scope(db, user):
        for f in ready:
            f.auto_error = "Mailpilot needs permission to send from your Gmail. Sign out and sign in again."
        db.commit()
        return rep
    try:
        gmail, writer = (clients_factory or _default_clients)(db, user)
    except auth.NotAuthenticated:
        return rep

    template = effective_template(prefs)
    for f in ready[:MAX_PER_RUN]:
        try:
            _attempt(db, f, user, template, now, gmail, writer, rep)
        except Exception:  # one follow-up must never stop the others (or the notification tick)
            db.rollback()
            log.exception("automatic follow-up %s failed unexpectedly", f.id)
            rep.failed += 1
    return rep


def _retry_or_fail(db: Session, f: FollowUp, now: datetime, why: str, rep: AutoReport) -> None:
    """The Gmail call definitely did not send (an error before or instead of the send): retry later, a few times."""
    if f.auto_attempts >= MAX_ATTEMPTS:
        _set(f, "failed", now, "Gave up after several tries. Gmail kept refusing or was unavailable.")
        rep.failed += 1
    else:
        _set(f, "none", now, f"{why} Mailpilot will try again shortly.")
        f.auto_next_attempt_at = now + timedelta(minutes=BACKOFF_MINUTES[min(max(f.auto_attempts, 1), len(BACKOFF_MINUTES)) - 1])
        rep.retrying += 1
    db.commit()


def _attempt(db: Session, f: FollowUp, user: str, template: str, now: datetime, gmail, writer, rep: AutoReport) -> None:
    since_ms = int(aware(f.sent_at).timestamp() * 1000)

    # ---- checks, right before sending ------------------------------------------------------------------------
    try:
        if gmail.thread_has_incoming_since(f.thread_id, since_ms):  # the recipient (or anyone) answered
            f.status, f.resolution = "done", "replied"
            _set(f, "cancelled", now, "They replied before a follow-up was needed.")
            db.commit()
            rep.cancelled += 1
            return
        if gmail.thread_has_reply_since(f.thread_id, since_ms):  # you (or an earlier run) already wrote again
            _set(f, "cancelled", now, "There is already a newer message from you in this conversation.")
            db.commit()
            rep.cancelled += 1
            return
        msgs = gmail.get_thread(f.thread_id)
    except HttpError as exc:
        f.auto_attempts += 1  # a read failure counts as an attempt so a broken thread cannot retry forever
        _retry_or_fail(db, f, now, f"Gmail could not be read ({_status_of(exc)}).", rep)
        return

    display, to = first_recipient(f.to_addr)
    if not to or to == user.lower() or _AUTOMATED.search(to):
        _set(f, "cancelled", now, "There is no suitable person to send this follow-up to.")
        db.commit()
        rep.cancelled += 1
        return

    # ---- the message -------------------------------------------------------------------------------------------
    subject = re.sub(r"\s+", " ", f.subject or "").strip() or "(no subject)"
    sent_at = aware(f.sent_at)
    body = render_template(
        template, name=greeting_name(display), subject=subject, days=max(1, (now - sent_at).days),
        date=f"{sent_at.day} {sent_at:%b %Y}",
    )
    in_reply_to, references = threading_headers(msgs)
    try:
        mime = build_followup_mime(to=to, subject=reply_subject(subject), body=body, in_reply_to=in_reply_to, references=references)
        GmailWriter.check_followup(mime, f.thread_id, to)
        if not body:
            raise ValueError("The follow-up text is empty")
    except ValueError as exc:
        _set(f, "failed", now, f"Not sent: {exc}")
        db.commit()
        rep.failed += 1
        return

    # ---- atomic claim: exactly one job can move none -> sending; Done / Dismiss / a reply close this door -----------
    claimed = db.execute(
        update(FollowUp)
        .where(FollowUp.id == f.id, FollowUp.user_email == user, FollowUp.status == "open", FollowUp.auto_state == "none")
        .values(auto_state="sending", auto_attempts=FollowUp.auto_attempts + 1, auto_updated_at=now, auto_next_attempt_at=None)
    ).rowcount
    db.commit()
    if claimed != 1:
        rep.skipped += 1  # someone else has it, or you just closed it
        return
    db.refresh(f)

    # ---- send; "sent" is recorded only after Gmail confirms ------------------------------------------------------
    try:
        message_id = writer.send_followup(mime, f.thread_id, to)
    except HttpError as exc:
        code = _status_of(exc)
        if code in (401, 403):
            _set(f, "failed", now, "Gmail refused to send (permission). Sign out and sign in again, then accept the permission.")
            rep.failed += 1
            db.commit()
        elif code == 429 or code >= 500:
            _retry_or_fail(db, f, now, f"Gmail is busy ({code}).", rep)
        else:
            _set(f, "failed", now, f"Gmail could not send it (error {code}).")
            rep.failed += 1
            db.commit()
        return
    except ValueError as exc:  # the writer's own guard
        _set(f, "failed", now, f"Not sent: {exc}")
        rep.failed += 1
        db.commit()
        return
    except Exception as exc:  # noqa: BLE001  (a timeout etc.: it may have been sent, so NEVER try again by itself)
        log.warning("automatic follow-up %s: unknown outcome (%s)", f.id, type(exc).__name__)
        _set(f, "failed", now, f"Mailpilot could not confirm it was sent ({type(exc).__name__}). Check your Sent folder in Gmail.")
        rep.failed += 1
        db.commit()
        return
    _set(f, "sent", now)
    f.auto_sent_at, f.auto_message_id = now, message_id
    db.commit()
    rep.sent += 1
