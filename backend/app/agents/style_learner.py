"""Style Learner agent: turns the user's OWN sent emails into a reusable description of how they write.

Privacy: only emails written by the connected user are passed in; the model is told to describe style in
general terms and never to repeat names, facts, dates, amounts or quotes; and the caller stores only the
returned preferences, never the emails themselves."""
from app.agents.base import SAFETY_PREAMBLE
from app.core.sanitize import MAX_HEADER_CHARS, _QUOTED_REPLY, clean_text
from app.llm.base import LLMClient
from app.schemas.email import ThreadMessage
from app.schemas.reply import StyleProfile

SYSTEM = (
    "You study emails that one person (the owner) wrote and describe HOW they write, so an assistant can imitate "
    "their style. Base every field on evidence in the samples; if a pattern is not clear, choose the most neutral "
    "value rather than guessing. Describe style in general terms only. Never include names, email addresses, "
    "companies, projects, dates, amounts, quotes or any other content from the emails, and nothing confidential. "
    "Greetings and closings must be the generic phrases the owner uses (for example 'Hi', 'Best regards'). "
    "Add an audience note only when the samples show the tone clearly differs between kinds of recipients "
    "(for example a manager versus a colleague or a client); otherwise leave audience_notes empty.\n" + SAFETY_PREAMBLE
)

PER_SAMPLE = 800
MIN_BODY_CHARS = 20


def usable_body(m: ThreadMessage) -> str:
    return clean_text(_QUOTED_REPLY.sub("", m.body), 100_000)


def learn_style(llm: LLMClient, samples: list[ThreadMessage]) -> StyleProfile:
    blocks = []
    for m in samples:
        to = clean_text(m.to, MAX_HEADER_CHARS).replace("\n", " ")
        body = clean_text(usable_body(m), PER_SAMPLE)
        blocks.append(f"<email_data>\nTo: {to}\nBody written by the owner:\n{body}\n</email_data>")
    prompt = f"Here are {len(samples)} emails written by the owner. Describe their writing style.\n" + "\n".join(blocks)
    return llm.generate_json(SYSTEM, prompt, StyleProfile)
