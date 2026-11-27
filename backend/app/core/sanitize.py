"""Handling of untrusted email content before it reaches an LLM prompt."""
import re

from app.schemas.email import EmailMessage

MAX_BODY_CHARS = 6000
MAX_HEADER_CHARS = 300

# Control characters (except \t \n \r), zero-width and bidi-override characters.
# Built from code points so the source contains no invisible characters.
_STRIP = [
    *range(0x00, 0x09), 0x0B, 0x0C, *range(0x0E, 0x20), 0x7F,
    *range(0x200B, 0x2010), *range(0x202A, 0x202F), 0x2060, 0xFEFF,
]
_CONTROL = re.compile("[" + "".join(re.escape(chr(c)) for c in _STRIP) + "]")
_TAG = re.compile(r"<\s*/?\s*(?:email_data|inbox_data)", re.IGNORECASE)
_QUOTED_REPLY = re.compile(r"\n>.*", re.MULTILINE)


def clean_text(text: str, limit: int) -> str:
    text = _CONTROL.sub("", text or "")
    text = _TAG.sub("[tag removed]", text)  # prevent breaking out of the data block
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) > limit:
        text = text[:limit] + "\n[truncated]"
    return text


def render_email(email: EmailMessage) -> str:
    """Render an email as a delimited data block. Everything inside is untrusted."""
    sender = clean_text(email.sender, MAX_HEADER_CHARS).replace("\n", " ")
    subject = clean_text(email.subject, MAX_HEADER_CHARS).replace("\n", " ")
    body = clean_text(_QUOTED_REPLY.sub("", email.body), MAX_BODY_CHARS)
    return (
        "<email_data>\n"
        f"From: {sender}\n"
        f"Subject: {subject}\n"
        f"Received: {email.timestamp.isoformat()}\n"
        f"Body:\n{body}\n"
        "</email_data>"
    )
