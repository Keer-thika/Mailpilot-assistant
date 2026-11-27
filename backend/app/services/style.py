"""The learned personal writing-style profile: preferences only, per user, opt-in."""
from statistics import mean

from sqlalchemy.orm import Session

from app.agents.style_learner import MIN_BODY_CHARS, learn_style, usable_body
from app.core.config import get_settings
from app.core.timeutil import utcnow
from app.notifications.constants import DIGEST_SUBJECT_PREFIX
from app.db.models import WritingProfile
from app.gmail.client import GmailClient
from app.llm.base import LLMClient
from app.schemas.reply import StyleProfile

MIN_SAMPLES = 3
WORD_CAP = 400  # one very long email must not skew the average


class StyleError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def get_row(db: Session, user: str) -> WritingProfile:
    row = db.get(WritingProfile, user)
    if row is None:
        row = WritingProfile(user_email=user, enabled=False, status="none")
        db.add(row)
        db.commit()
    return row


def set_enabled(db: Session, user: str, enabled: bool) -> WritingProfile:
    row = get_row(db, user)
    row.enabled = enabled
    db.commit()
    return row


def update_profile(db: Session, user: str, profile: StyleProfile) -> WritingProfile:
    """The user edits what was learned. avg_words (measured, not asked of the model) is kept."""
    row = get_row(db, user)
    avg = (row.profile or {}).get("avg_words")
    data = profile.model_dump()
    if avg is not None:
        data["avg_words"] = avg
    row.profile = data
    row.status = "ready"
    row.user_edited = True
    db.commit()
    return row


def reset(db: Session, user: str) -> WritingProfile:
    row = get_row(db, user)
    row.profile, row.status, row.user_edited = None, "none", False
    row.sample_count, row.analyzed_at, row.last_error = 0, None, None
    db.commit()
    return row


def analyze(db: Session, llm: LLMClient, gmail: GmailClient, user: str) -> WritingProfile:
    """Learn from the user's own sent mail (one Gemini request). Stores the preferences, never the emails."""
    row = get_row(db, user)
    if not row.enabled:
        raise StyleError(409, "Turn on style learning first: it needs your permission to read your sent emails")
    sent = gmail.list_sent(get_settings().style_sample_size)
    own = [m for m in sent if m.from_me and len(usable_body(m)) >= MIN_BODY_CHARS
           and not (m.subject or "").startswith(DIGEST_SUBJECT_PREFIX)]  # only what the user wrote, not Mailpilot's own summary
    if len(own) < MIN_SAMPLES:
        row.last_error = f"Only {len(own)} usable sent email(s) found; at least {MIN_SAMPLES} are needed."
        if row.status != "ready":
            row.status = "failed"
        db.commit()
        raise StyleError(422, row.last_error)
    try:
        profile = learn_style(llm, own)
    except Exception as exc:  # noqa: BLE001  (kept so the UI can show why; an existing profile is untouched)
        row.last_error = str(exc)[:300]
        if row.status != "ready":
            row.status = "failed"
        db.commit()
        raise
    data = profile.model_dump()
    data["avg_words"] = round(mean(min(len(usable_body(m).split()), WORD_CAP) for m in own))
    row.profile, row.status, row.user_edited = data, "ready", False
    row.sample_count, row.analyzed_at, row.last_error = len(own), utcnow(), None
    db.commit()
    return row


def profile_to_guidance(p: dict) -> str:
    """Turn stored preferences into writing instructions for the Reply Writer."""
    lines = [
        f"Formality: {p.get('formality')}. Tone: {p.get('tone')}.",
        f"Typical length: {p.get('length')}" + (f" (about {p['avg_words']} words)." if p.get("avg_words") else "."),
        f"Directness: {p.get('directness')}. Politeness: {p.get('politeness')}.",
        f"Vocabulary and sentences: {p.get('vocabulary')}.",
        f"Bullet points: {p.get('bullets')}. Formatting: {p.get('formatting')}.",
    ]
    if p.get("greetings"):
        lines.append("Greets with: " + " / ".join(p["greetings"]) + ".")
    if p.get("closings"):
        lines.append("Closes with: " + " / ".join(p["closings"]) + ".")
    if p.get("signature"):
        lines.append(f"Signature: {p['signature']}.")
    for n in p.get("audience_notes") or []:
        lines.append(f"With a {n['audience']}: {n['note']}.")
    return "Imitate the owner's usual writing style. " + " ".join(lines)
