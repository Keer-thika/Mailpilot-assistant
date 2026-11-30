"""Mailpilot's own weekly summary email must never be analysed: its lines would come back as tasks and reminders."""
from email.utils import parseaddr

from app.notifications.constants import DIGEST_SUBJECT_PREFIX


def is_own_digest(subject: str | None, sender: str | None, user_email: str | None) -> bool:
    """True only for a message that starts with the summary subject AND was sent by the user's own address.
    The sender check matters: anyone could copy the subject line, and their mail must still be analysed."""
    return (subject or "").startswith(DIGEST_SUBJECT_PREFIX) and parseaddr(sender or "")[1].lower() == (user_email or "").strip().lower()
