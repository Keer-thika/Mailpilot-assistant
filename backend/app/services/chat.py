"""Chat with the inbox: answers questions from stored analyses (never raw email bodies)."""
from datetime import date

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.agents.base import SAFETY_PREAMBLE
from app.core.sanitize import clean_text
from app.llm.base import LLMClient
from app.services import dashboard, repo

MAX_EMAILS = 40
MAX_TASKS = 30

SYSTEM = (
    "You answer the user's questions about their inbox using ONLY the data inside <inbox_data>. "
    "That data lists analysed emails (id, sender, subject, category, summary, reply status) and open "
    "tasks. If the answer is not in the data, say you don't have that information; never guess or "
    "invent emails, senders, dates or amounts. Be concise. In 'message_ids' list the ids of the "
    "emails your answer relies on (at most 5).\n"
    + SAFETY_PREAMBLE.replace("<email_data>", "<inbox_data>")
)


class ChatAnswer(BaseModel):
    answer: str = Field(max_length=1500)
    message_ids: list[str] = Field(default_factory=list, max_length=5)


def _line(s: str | None, n: int) -> str:
    return clean_text(s or "", n).replace("\n", " ")


def build_context(db: Session, user_email: str) -> tuple[str, set[str]]:
    emails = dashboard.list_analyses(db, user_email, limit=MAX_EMAILS)
    tasks = repo.list_tasks(db, user_email, status="open")[:MAX_TASKS]
    lines = ["EMAILS:"]
    for e in emails:
        reply = "needs reply" if e.needs_reply and not e.reply_handled else "no reply needed"
        lines.append(
            f"- id={e.message_id} | {e.received_at:%Y-%m-%d} | from {_line(e.sender, 120)} | "
            f"subject: {_line(e.subject, 150)} | {e.category} | {reply} | {_line(e.summary, 300)}"
        )
    lines.append("OPEN TASKS:")
    for t in tasks:
        lines.append(f"- [{t.kind}] due {t.due or 'n/a'} ({t.priority}) {_line(t.description, 200)} (email {t.message_id})")
    return "<inbox_data>\n" + "\n".join(lines) + "\n</inbox_data>", {e.message_id for e in emails}


def ask_inbox(llm: LLMClient, db: Session, user_email: str, question: str, today: date | None = None) -> ChatAnswer:
    context, known_ids = build_context(db, user_email)
    today = today or date.today()
    prompt = f"Today's date is {today.isoformat()}.\nUser question: {clean_text(question, 500)}\n\n{context}"
    ans = llm.generate_json(SYSTEM, prompt, ChatAnswer)
    ans.message_ids = [m for m in ans.message_ids if m in known_ids]  # drop hallucinated ids
    return ans
