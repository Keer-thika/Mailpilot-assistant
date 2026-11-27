from datetime import date

from app.agents.base import SAFETY_PREAMBLE
from app.core.sanitize import render_email
from app.llm.base import LLMClient
from app.schemas.analysis import TaskExtraction
from app.schemas.email import EmailMessage

SYSTEM = (
    "You extract tasks from an email received by the user.\n"
    "- action_items: things the RECIPIENT is asked or expected to do. due_date as YYYY-MM-DD if "
    "stated or clearly implied, else null. priority low/medium/high.\n"
    "- deadlines: explicit dates by which something must happen (YYYY-MM-DD, or null if the "
    "date is unclear).\n"
    "- meetings: scheduled meetings/calls/events with title, start (ISO 8601 if known, else null) "
    "and location or link if given.\n"
    "Resolve relative dates ('Friday', 'tomorrow') using the received date and today's date given "
    "in the request. Return empty lists when there is nothing. Do not invent items.\n"
    + SAFETY_PREAMBLE
)


def extract_tasks(llm: LLMClient, email: EmailMessage, today: date | None = None) -> TaskExtraction:
    today = today or date.today()
    prompt = f"Today's date is {today.isoformat()}. Extract tasks from this email.\n\n" + render_email(email)
    return llm.generate_json(SYSTEM, prompt, TaskExtraction)
