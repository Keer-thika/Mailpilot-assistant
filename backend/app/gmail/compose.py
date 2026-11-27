"""Build a reply as an RFC 5322 message that stays inside the original Gmail thread."""
import re
from email.message import EmailMessage as MimeMessage
from email.utils import getaddresses, parseaddr

from app.schemas.email import ThreadMessage


def reply_subject(subject: str) -> str:
    s = (subject or "").strip() or "(no subject)"
    return s if re.match(r"re:", s, re.I) else f"Re: {s}"


def reply_recipient(msgs: list[ThreadMessage], me: str) -> str:
    """Who the reply goes to: the Reply-To (else From) of the newest message not written by the user.
    If the user wrote every message (a follow-up), reply to the original To."""
    me = me.lower()
    for m in reversed(msgs):
        if m.from_me or parseaddr(m.sender)[1].lower() == me:
            continue
        return m.reply_to or m.sender
    last = msgs[-1] if msgs else None
    first_to = getaddresses([last.to])[0] if last and last.to else ("", "")
    return first_to[1] or (last.sender if last else "")


def threading_headers(msgs: list[ThreadMessage]) -> tuple[str, str]:
    """(In-Reply-To, References) so mail clients keep the conversation together."""
    target = next((m for m in reversed(msgs) if not m.from_me and m.rfc_message_id), None) or (
        msgs[-1] if msgs else None
    )
    if target is None or not target.rfc_message_id:
        return "", ""
    refs = " ".join(x for x in (target.references, target.rfc_message_id) if x).strip()
    return target.rfc_message_id, refs


def build_reply_mime(*, to: str, subject: str, body: str, in_reply_to: str, references: str) -> bytes:
    if any(c in v for v in (to, subject) for c in (chr(13), chr(10))):  # header-injection guard
        raise ValueError("Invalid header value")
    m = MimeMessage()
    m["To"] = to
    m["Subject"] = subject
    if in_reply_to:
        m["In-Reply-To"] = in_reply_to
    if references:
        m["References"] = references
    m.set_content(body)
    return m.as_bytes()
