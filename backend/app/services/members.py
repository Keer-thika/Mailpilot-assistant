"""Membership rules: who may sign in, bootstrap/legacy accounts, and removal of a member's data."""
import logging
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.timeutil import utcnow
from app.db.models import (
    AnalysisRecord, Draft, Member, MonitorState, Notification, OAuthToken, ProcessedMessage, Task,
)

log = logging.getLogger(__name__)

ROLES = ("admin", "member")
THEMES = ("system", "light", "dark")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# Everything Mailpilot stores per user. Removal deletes all of it (see docs).
_USER_TABLES = (AnalysisRecord, Task, Draft, ProcessedMessage, MonitorState, Notification, OAuthToken)

DENIED_MESSAGE = "Ask your Mailpilot admin for access."


class AccessDenied(Exception):
    """Signed in with Google, but this account may not use Mailpilot. `code` is shown to the user."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code  # not_invited | deactivated | domain


def normalize(email: str) -> str:
    return (email or "").strip().lower()


def domain_allowed(email: str, s: Settings | None = None) -> bool:
    domains = (s or get_settings()).allowed_domains
    return not domains or email.rsplit("@", 1)[-1] in domains


def check_invite_email(email: str, s: Settings | None = None) -> str:
    """Normalised email, or ValueError with a message safe to show the admin."""
    email = normalize(email)
    if len(email) > 320 or not _EMAIL_RE.match(email):
        raise ValueError("Enter a valid Google account email address.")
    if not domain_allowed(email, s):
        raise ValueError(f"Only these email domains can be invited: {', '.join((s or get_settings()).allowed_domains)}.")
    return email


def authorize_signin(db: Session, email: str) -> Member:
    """Gate for Google sign-in: only an invited (or active) member may proceed. Marks the member active."""
    email = normalize(email)
    m = db.get(Member, email)
    if m is None:
        raise AccessDenied("not_invited")
    if m.status == "deactivated":
        raise AccessDenied("deactivated")
    if not domain_allowed(email):
        raise AccessDenied("domain")
    m.status = "active"
    m.last_login_at = utcnow()
    db.commit()
    return m


def session_member(db: Session, email: str | None, version: int) -> Member | None:
    """The member a session cookie belongs to, or None if it is no longer valid."""
    if not email:
        return None
    m = db.get(Member, normalize(email))
    if m is None or m.status != "active" or m.session_version != version:
        return None
    return m


def is_active(db: Session, email: str) -> bool:
    m = db.get(Member, normalize(email))
    return bool(m and m.status == "active")


def active_emails(db: Session) -> set[str]:
    return set(db.scalars(select(Member.email).where(Member.status == "active")))


def sync_members(db: Session, s: Settings | None = None) -> None:
    """Run at startup. Additive only; never removes anyone.

    1. Accounts that already signed in before memberships existed keep access as active members.
    2. The bootstrap admin is created (or restored) so the first admin can sign in. It is only
       *restored* when no active admin exists, so an admin's deliberate deactivation of another admin stands.
    """
    s = s or get_settings()
    known = set(db.scalars(select(Member.email)))
    for email in db.scalars(select(OAuthToken.user_email)):
        if normalize(email) not in known:
            db.add(Member(email=normalize(email), role="member", status="active"))
            known.add(normalize(email))
            log.info("Existing account %s kept access as a member", email)

    boot = normalize(s.bootstrap_admin_email)
    if boot:
        m = db.get(Member, boot)
        if m is None:
            db.add(Member(email=boot, role="admin", status="invited"))
        else:
            db.flush()
            has_admin = db.scalar(select(Member.email).where(Member.role == "admin", Member.status != "deactivated"))
            if not has_admin:
                m.role, m.status = "admin", "active"
                m.session_version += 1
    elif not db.scalar(select(Member.email).where(Member.role == "admin", Member.status != "deactivated")):
        log.warning("No admin exists. Set BOOTSTRAP_ADMIN_EMAIL to the Google account that should administer Mailpilot.")
    db.commit()


def purge_user_data(db: Session, email: str) -> list[str]:
    """Delete everything stored for `email` (including the stored Gmail authorization).
    Returns the LangGraph run ids of their drafts so the caller can drop those checkpoints."""
    run_ids = list(db.scalars(select(Draft.run_id).where(Draft.user_email == email)))
    for model in _USER_TABLES:
        db.query(model).filter(model.user_email == email).delete(synchronize_session=False)
    return run_ids
