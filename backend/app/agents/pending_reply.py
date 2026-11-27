"""Decides whether an email requires a reply from the user."""
import re
from datetime import date

from app.agents.base import SAFETY_PREAMBLE
from app.core.sanitize import render_email
from app.llm.base import LLMClient
from app.schemas.analysis import ReplyRequirement
from app.schemas.email import EmailMessage

SYSTEM = (
    "You decide whether the recipient of an email needs to send a reply. needs_reply is true when "
    "the sender asks a question, requests something, awaits confirmation or a decision, or "
    "expects a response. False for newsletters, automated notifications, receipts, FYI messages "
    "and thank-you notes that close a thread. reason: one short sentence. reply_by: YYYY-MM-DD if "
    "a response date is stated or implied, else null. Resolve relative dates using today's date "
    "given in the request.\n" + SAFETY_PREAMBLE
)

_NOREPLY = re.compile(r"(no[-_.]?reply|do[-_.]?not[-_.]?reply|mailer-daemon)@", re.IGNORECASE)


def _address(sender: str) -> str:
    m = re.search(r"<([^>]+)>", sender)
    return (m.group(1) if m else sender).strip().lower()


def deterministic_reply(email: EmailMessage, user_email: str) -> ReplyRequirement | None:
    """Cases decided in code, with no model involved. None means the model must decide."""
    if _address(email.sender) == user_email.strip().lower() or "SENT" in email.labels:
        return ReplyRequirement(needs_reply=False, reason="Sent by the user")
    if _NOREPLY.search(email.sender):
        return ReplyRequirement(needs_reply=False, reason="Automated no-reply sender")
    return None


def check_reply_needed(
    llm: LLMClient, email: EmailMessage, user_email: str, today: date | None = None
) -> ReplyRequirement:
    decided = deterministic_reply(email, user_email)
    if decided is not None:
        return decided
    today = today or date.today()
    prompt = f"Today's date is {today.isoformat()}. Does the recipient need to reply?\n\n" + render_email(email)
    return llm.generate_json(SYSTEM, prompt, ReplyRequirement)
