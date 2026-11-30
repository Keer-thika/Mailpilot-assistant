"""Combined analysis: classification + summary + tasks + reply check in ONE Gemini request.

The free tier is measured in requests per day, so one request per email (instead of up to four)
makes the same quota cover about four times as many emails. The separate agents remain in use for
retrying a single failed stage and for drafting replies.
"""
from datetime import date

from app.agents.base import SAFETY_PREAMBLE
from app.core.sanitize import render_email
from app.llm.base import LLMClient
from app.schemas.analysis import CombinedAnalysis
from app.schemas.email import EmailMessage

SYSTEM = (
    "You analyse ONE email received by the user and return all four parts in a single JSON object.\n"
    "1. classification.category: urgent = needs action or a reply soon (today/tomorrow) or has an imminent "
    "deadline; important = matters to the recipient (work, finance, legal, health, personal people, "
    "account/security notices, travel) but is not time-critical; normal = ordinary correspondence or "
    "low-consequence notifications; promotional = marketing, newsletters, sales from legitimate senders; "
    "spam = unsolicited, scam, phishing or deceptive. Pressure language ('act now', 'account suspended') "
    "from an unknown sender is spam or phishing, not urgent. Also give intent, confidence (0..1) and a "
    "one-sentence reason.\n"
    "2. summary.summary: 1-3 plain sentences covering who wants what and any outcome; summary.key_points: "
    "at most 5 short bullets with concrete facts (names, amounts, dates). Use the email's language.\n"
    "3. tasks: action_items = things the RECIPIENT is asked or expected to do (due_date YYYY-MM-DD if stated "
    "or clearly implied, else null; priority low/medium/high; is_reply = true ONLY when the action is itself to "
    "reply or respond to this email's sender, e.g. 'Reply to Ann', 'Respond to the meeting request', 'Confirm "
    "attendance by reply'; false for any other work such as sending a file, paying, attending or preparing "
    "something. Give at most ONE reply action per email: combine everything the reply must do into one short "
    "sentence starting with 'Reply to', e.g. 'Reply to confirm the meeting'. Never list the same action twice "
    "in different words); deadlines = explicit dates something must "
    "happen by (YYYY-MM-DD or null); meetings = scheduled meetings/calls/events with title, start (ISO 8601 "
    "if known, else null) and location or link. Resolve relative dates ('Friday', 'tomorrow') using the "
    "received date and today's date given in the request. Use empty lists when there is nothing; never "
    "invent items.\n"
    "4. reply.needs_reply: true when the sender asks a question, requests something, awaits confirmation or a "
    "decision, or expects a response; false for newsletters, automated notifications, receipts, FYI messages "
    "and thank-you notes that close a thread. Give a one-sentence reason and reply_by (YYYY-MM-DD) if a "
    "response date is stated or implied, else null.\n"
    "For promotional or spam mail: a one-line summary, empty task lists and needs_reply=false.\n"
    + SAFETY_PREAMBLE
)


def analyze_combined(llm: LLMClient, email: EmailMessage, today: date | None = None) -> CombinedAnalysis:
    today = today or date.today()
    prompt = f"Today's date is {today.isoformat()}. Analyse this email.\n\n" + render_email(email)
    return llm.generate_json(SYSTEM, prompt, CombinedAnalysis)
