import re
from typing import Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class LLMError(RuntimeError):
    """Any failure to obtain a valid structured answer from the model."""


class LLMClient(Protocol):
    def generate_json(self, system: str, prompt: str, schema: type[T]) -> T:
        """Return a validated instance of `schema`, or raise LLMError."""
        ...


# ---- quota handling -------------------------------------------------------------------------
QUOTA_MARK = "daily quota exceeded"


def _fmt_wait(seconds: int) -> str:
    h, m = divmod(seconds // 60, 60)
    return f"{h}h {m}m" if h else f"{max(m, 1)} min"


class QuotaExceeded(LLMError):
    """The (daily) quota is used up. Retrying before it resets only wastes time, so callers fail fast."""

    def __init__(self, retry_after_seconds: int | None = None, provider: str = "Gemini"):
        self.retry_after_seconds = retry_after_seconds
        msg = f"{provider} {QUOTA_MARK}"
        if retry_after_seconds:
            msg += f" (resets in about {_fmt_wait(retry_after_seconds)}) [retry_after={retry_after_seconds}s]"
        super().__init__(msg)


def parse_retry_seconds(text: str) -> int | None:
    """'Please retry in 22h37m10.4s' -> 81430. None if the text gives no delay."""
    m = re.search(r"retry in\s+((?:\d+h)?(?:\d+m(?!s))?(?:[\d.]+s)?)", text or "", re.I)
    if not m or not m.group(1):
        return None
    t = m.group(1)
    h = re.search(r"(\d+)h", t)
    mi = re.search(r"(\d+)m", t)
    sec = re.search(r"([\d.]+)s", t)
    total = (int(h.group(1)) * 3600 if h else 0) + (int(mi.group(1)) * 60 if mi else 0) + (float(sec.group(1)) if sec else 0)
    return int(total) or None


def quota_from_error(text: str) -> "QuotaExceeded | None":
    """A 429 is a quota problem worth giving up on if it is a per-day limit or the wait is long."""
    secs = parse_retry_seconds(text)
    if re.search(r"per[\s_-]?day|daily", text or "", re.I) or (secs is not None and secs > 120):
        return QuotaExceeded(secs)
    return None  # a short per-minute limit: ordinary backoff-and-retry is right


def is_quota_error(text: str | None) -> bool:
    return QUOTA_MARK in (text or "").lower()


def quota_retry_seconds(text: str | None) -> int | None:
    m = re.search(r"\[retry_after=(\d+)s\]", text or "")
    return int(m.group(1)) if m else None
