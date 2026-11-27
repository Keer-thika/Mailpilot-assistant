"""Per-user orchestration of a monitoring run: locking, credentials, LLM, Gmail watch."""
import logging
import threading

from sqlalchemy import select

from app.core import security
from app.core.config import get_settings
from app.db.models import Member, OAuthToken
from app.db.session import get_session_factory
from app.gmail import auth
from app.gmail.client import GmailClient
from app.llm.base import LLMError
from app.monitor.push import ensure_watch
from app.monitor.service import CycleReport, MonitorConfig, run_cycle

log = logging.getLogger("mailpilot.monitor")

_guard = threading.Lock()
_user_locks: dict[str, threading.Lock] = {}


def _lock_for(user_email: str) -> threading.Lock:
    with _guard:
        return _user_locks.setdefault(user_email, threading.Lock())


def _default_llm():
    from app.llm.gemini import GeminiClient

    return GeminiClient()


def run_for_user(
    user_email: str, session_factory=None, gmail=None, llm=None, use_default_llm: bool = True,
    cfg: MonitorConfig | None = None,
) -> CycleReport | None:
    """Run one cycle for a user. Returns None if a cycle for this user is already running
    (overlapping scheduler ticks and duplicate push notifications are simply skipped)."""
    lock = _lock_for(user_email)
    if not lock.acquire(blocking=False):
        return None
    try:
        sf = session_factory or get_session_factory()
        settings = get_settings()
        cfg = cfg or MonitorConfig(max_per_cycle=settings.monitor_max_per_cycle)

        gmail_error = None
        if gmail is None:
            try:
                with sf() as db:
                    gmail = GmailClient.from_credentials(auth.load_credentials(db, user_email))
            except auth.NotAuthenticated:
                gmail = None  # run_cycle reports it and still does local maintenance
            except security.TokenCryptoError as exc:
                # Misconfiguration (missing/wrong TOKEN_ENCRYPTION_KEY), not an expired login.
                gmail, gmail_error = None, f"Stored Gmail credentials cannot be read: {exc}"
        if llm is None and use_default_llm:
            try:
                llm = _default_llm()
            except LLMError:
                llm = None
        return run_cycle(user_email, sf, gmail, llm, cfg=cfg, gmail_error=gmail_error)
    finally:
        lock.release()


def connected_users(sf=None) -> list[str]:
    with (sf or get_session_factory())() as db:
        # Only active members are monitored: a deactivated member's Gmail is no longer read.
        return list(
            db.scalars(
                select(OAuthToken.user_email)
                .join(Member, Member.email == OAuthToken.user_email)
                .where(Member.status == "active")
            )
        )


def poll_all_users() -> None:
    """Scheduler job (and the polling fallback when push is off or silent)."""
    for email in connected_users():
        try:
            run_for_user(email)
        except Exception:  # one user's failure must not stop the others or kill the job
            log.exception("monitor run failed for %s", email)


def renew_watches() -> None:
    s = get_settings()
    if not s.push_enabled:
        return
    sf = get_session_factory()
    for email in connected_users(sf):
        try:
            with sf() as db:
                gmail = GmailClient.from_credentials(auth.load_credentials(db, email))
                ensure_watch(db, email, gmail, s.gmail_push_topic)
        except Exception:
            log.exception("could not start/renew Gmail watch for %s (polling continues)", email)
