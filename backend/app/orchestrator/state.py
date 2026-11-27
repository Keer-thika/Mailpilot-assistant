"""Shared state passed between agents.

Everything here is JSON-serialisable (plain dicts) because LangGraph checkpoints it.
Email bodies are intentionally NOT part of the state; they live in an in-memory cache
(see graph.Deps.email_cache) so they never reach the checkpoint database.
"""
from typing import Literal, TypedDict


class AgentState(TypedDict, total=False):
    mode: Literal["analyze", "draft", "remind", "complete"]
    user_email: str
    message_id: str
    run_id: str
    want_draft: bool
    missing: list[str]  # complete mode: stages to re-run
    reply_instructions: str | None

    email_meta: dict  # message_id, thread_id, sender, subject, timestamp, labels (no body)
    classification: dict
    summary: dict
    tasks: dict
    reply: dict
    draft: dict  # {id, body, ...}
    approval: dict
    reminders: list[dict]

    skipped: list[str]
    errors: dict[str, str]
    status: Literal["running", "failed", "done", "approved", "rejected"]
