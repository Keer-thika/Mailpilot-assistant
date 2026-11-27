"""Convert raw Gmail API message resources into EmailMessage objects."""
import base64
import re
from datetime import datetime, timezone
from html import unescape
from html.parser import HTMLParser

from app.schemas.email import EmailMessage, ThreadMessage


def _b64(data: str) -> str:
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in ("br", "p", "div", "tr", "li"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    p = _TextExtractor()
    p.feed(html)
    text = unescape("".join(p.parts))
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def _walk(payload: dict):
    yield payload
    for part in payload.get("parts", []) or []:
        yield from _walk(part)


def extract_body(payload: dict) -> str:
    """Prefer text/plain; fall back to text/html converted to text."""
    plain, html = [], []
    for part in _walk(payload):
        data = (part.get("body") or {}).get("data")
        if not data or part.get("filename"):
            continue
        mime = part.get("mimeType", "")
        if mime == "text/plain":
            plain.append(_b64(data))
        elif mime == "text/html":
            html.append(_b64(data))
    if plain:
        return "\n".join(plain).strip()
    if html:
        return html_to_text("\n".join(html))
    return ""


def parse_message(raw: dict) -> EmailMessage:
    payload = raw.get("payload", {})
    headers = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}
    # internalDate = epoch millis set by Gmail (more reliable than the Date header)
    ts = datetime.fromtimestamp(int(raw["internalDate"]) / 1000, tz=timezone.utc)
    return EmailMessage(
        message_id=raw["id"],
        thread_id=raw["threadId"],
        sender=headers.get("from", ""),
        subject=headers.get("subject", "(no subject)"),
        body=extract_body(payload),
        timestamp=ts,
        labels=raw.get("labelIds", []),
    )


def parse_thread_message(raw: dict) -> ThreadMessage:
    payload = raw.get("payload", {})
    h = {x["name"].lower(): x["value"] for x in payload.get("headers", [])}
    return ThreadMessage(
        message_id=raw["id"],
        thread_id=raw["threadId"],
        sender=h.get("from", ""),
        to=h.get("to", ""),
        cc=h.get("cc", ""),
        reply_to=h.get("reply-to", ""),
        subject=h.get("subject", ""),
        rfc_message_id=h.get("message-id", ""),
        references=h.get("references", ""),
        body=extract_body(payload),
        timestamp=datetime.fromtimestamp(int(raw["internalDate"]) / 1000, tz=timezone.utc),
        from_me="SENT" in raw.get("labelIds", []),
    )
