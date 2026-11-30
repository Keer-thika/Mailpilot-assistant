from datetime import date

from app.agents.base import SAFETY_PREAMBLE
from app.core.sanitize import render_email
from app.llm.base import LLMClient
from app.schemas.analysis import TaskExtraction
from app.schemas.email import EmailMessage

SYSTEM = (
    "You extract tasks from an email received by the user.\n"
    "- action_items: things the RECIPIENT is asked or expected to do. due_date as YYYY-MM-DD if "
    "stated or clearly implied, else null. priority low/medium/high. is_reply = true ONLY when the action is "
    "itself to reply or respond to this email's sender (e.g. 'Reply to Ann', 'Respond to the meeting request'); "
    "false for any other work such as sending a file, paying, attending or preparing something. Give at most ONE "
    "reply action per email, combining everything the reply must do into one short sentence starting with "
    "'Reply to' (e.g. 'Reply to confirm the meeting'), and never list the same action twice in different words.\n"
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
