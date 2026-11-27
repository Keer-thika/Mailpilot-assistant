from app.agents.base import SAFETY_PREAMBLE
from app.core.sanitize import render_email
from app.llm.base import LLMClient
from app.schemas.analysis import Classification
from app.schemas.email import EmailMessage

SYSTEM = (
    "You classify emails for the recipient's inbox triage.\n"
    "category:\n"
    "- urgent: needs action or a reply soon (today/tomorrow) or has an imminent deadline.\n"
    "- important: matters to the recipient (work, finance, legal, health, personal people, "
    "account/security notices, travel) but is not time-critical.\n"
    "- normal: ordinary correspondence or notifications of low consequence.\n"
    "- promotional: marketing, newsletters, sales, discounts from legitimate senders.\n"
    "- spam: unsolicited, scam, phishing, or deceptive messages.\n"
    "Pressure language (e.g. 'act now', 'account suspended') from an unknown sender is spam or "
    "phishing, not urgent.\n"
    "intent: the main purpose of the email. confidence: 0..1. reason: one short sentence.\n"
    + SAFETY_PREAMBLE
)


def classify(llm: LLMClient, email: EmailMessage) -> Classification:
    return llm.generate_json(SYSTEM, "Classify this email.\n\n" + render_email(email), Classification)
