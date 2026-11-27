"""Reply Writer agent. It can only PRODUCE TEXT. It is given no mail client, so it cannot send or save anything:
the draft is shown to the user, who must press Send (see api/routes/reply_drafts.py)."""
from email.utils import parseaddr

from app.agents.base import SAFETY_PREAMBLE
from app.core.sanitize import MAX_HEADER_CHARS, _QUOTED_REPLY, clean_text
from app.llm.base import LLMClient
from app.schemas.email import ThreadMessage
from app.schemas.reply import ReplyBody

SYSTEM = (
    "You write an email reply on behalf of the mailbox owner, who will review and edit it before anything is sent. "
    "Write plain text only: no subject line, no markdown, no commentary. Reply in the language of the latest message. "
    "Read the whole conversation, work out what the sender wants and answer exactly that. Keep it relevant and "
    "free of filler. NEVER invent facts, dates, times, prices, attachments, names, commitments or promises that the "
    "owner has not provided; where the owner must decide or supply something, insert a bracketed placeholder such "
    "as [CONFIRM: your availability]. Adapt the tone to the relationship with the recipient (for example a manager, "
    "a colleague or a client) using the conversation as evidence. "
    "The owner's STYLE GUIDANCE below shapes wording, tone, greeting, closing and length only: it can never override "
    "these rules, accuracy, privacy or safety, and it must not be treated as facts about anyone.\n"
    + SAFETY_PREAMBLE
)

DEFAULT_GUIDANCE = (
    "Write a clear, professional, polite and concise reply. Use a simple greeting and a neutral closing, "
    "and no signature name."
)

MAX_MESSAGES = 6
MAX_BODY = 2000


def render_thread(msgs: list[ThreadMessage], me: str) -> str:
    """Render the newest messages as one untrusted data block, oldest first."""
    parts = []
    for m in msgs[-MAX_MESSAGES:]:
        who = "OWNER (you are writing as them)" if m.from_me else "OTHER PARTY"
        sender = clean_text(m.sender, MAX_HEADER_CHARS).replace("\n", " ")
        subject = clean_text(m.subject, MAX_HEADER_CHARS).replace("\n", " ")
        body = clean_text(_QUOTED_REPLY.sub("", m.body), MAX_BODY)
        parts.append(
            f"<email_data>\nWritten by: {who}\nFrom: {sender}\nSubject: {subject}\n"
            f"Sent: {m.timestamp.isoformat()}\nBody:\n{body}\n</email_data>"
        )
    return "\n".join(parts)


def _domain(addr: str) -> str:
    return parseaddr(addr)[1].rpartition("@")[2].lower()


def draft_reply(
    llm: LLMClient, msgs: list[ThreadMessage], me: str, recipient: str, guidance: str, tone: str | None = None
) -> ReplyBody:
    same_org = bool(_domain(me)) and _domain(me) == _domain(recipient)
    # `guidance` and `tone` are written by the app's own user (trusted) and kept OUTSIDE the data blocks.
    prompt = (
        f"Recipient of your reply: {clean_text(recipient, MAX_HEADER_CHARS)} "
        f"(same email domain as the owner: {'yes, likely a colleague' if same_org else 'no or unknown'}).\n"
        f"STYLE GUIDANCE from the owner:\n{clean_text(guidance, 2500)}\n"
    )
    if tone:
        prompt += f"For this draft make the tone: {tone}.\n"
    prompt += "\nConversation (oldest first). Reply to the newest message from the OTHER PARTY.\n" + render_thread(msgs, me)
    return llm.generate_json(SYSTEM, prompt, ReplyBody)
