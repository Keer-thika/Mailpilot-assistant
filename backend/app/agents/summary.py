from app.agents.base import SAFETY_PREAMBLE
from app.core.sanitize import render_email
from app.llm.base import LLMClient
from app.schemas.analysis import Summary
from app.schemas.email import EmailMessage

SYSTEM = (
    "You summarize emails concisely for a busy reader. 'summary' is 1-3 plain sentences "
    "covering who wants what and any outcome. 'key_points' has at most 5 short bullets "
    "with concrete facts (names, amounts, dates). Use the email's language.\n" + SAFETY_PREAMBLE
)


def summarize(llm: LLMClient, email: EmailMessage) -> Summary:
    return llm.generate_json(SYSTEM, "Summarize this email.\n\n" + render_email(email), Summary)
