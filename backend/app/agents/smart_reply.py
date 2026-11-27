"""Smart Reply agent. Produces a DRAFT only; sending is gated by human approval elsewhere."""
from app.agents.base import SAFETY_PREAMBLE
from app.core.sanitize import clean_text, render_email
from app.llm.base import LLMClient
from app.schemas.analysis import ReplyDraft
from app.schemas.email import EmailMessage

SYSTEM = (
    "You draft a reply, on behalf of the recipient, to the email. Write a short, polite, "
    "professional plain-text body (no subject line, no markdown) in the email's language. "
    "Answer what was asked. Do NOT invent commitments, dates, prices, attachments or facts the "
    "recipient has not provided; where the recipient must decide or supply something, insert a "
    "bracketed placeholder like [CONFIRM: your availability]. Sign off with a neutral closing "
    "and no name. The draft will be reviewed by the recipient before anything is sent.\n"
    + SAFETY_PREAMBLE
)


def draft_reply(llm: LLMClient, email: EmailMessage, instructions: str | None = None) -> ReplyDraft:
    prompt = "Draft a reply to this email.\n"
    if instructions:
        # Written by the app's user (trusted), kept outside the untrusted data block.
        prompt += f"Recipient's guidance for the reply: {clean_text(instructions, 500)}\n"
    prompt += "\n" + render_email(email)
    return llm.generate_json(SYSTEM, prompt, ReplyDraft)
