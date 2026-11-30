from datetime import date
from enum import Enum

from pydantic import BaseModel, Field, field_validator


def _iso_date_or_none(v):
    """LLM dates are strings; keep only valid YYYY-MM-DD, otherwise None."""
    if not v:
        return None
    try:
        return date.fromisoformat(str(v).strip()[:10]).isoformat()
    except ValueError:
        return None


class Category(str, Enum):
    important = "important"
    urgent = "urgent"
    normal = "normal"
    promotional = "promotional"
    spam = "spam"


class Intent(str, Enum):
    request = "request"
    question = "question"
    meeting = "meeting"
    information = "information"
    notification = "notification"
    transaction = "transaction"
    social = "social"
    other = "other"


class Classification(BaseModel):
    category: Category
    intent: Intent
    confidence: float = Field(ge=0, le=1)
    reason: str = Field(max_length=300)


class Summary(BaseModel):
    summary: str = Field(max_length=600, description="1-3 sentence summary")
    key_points: list[str] = Field(max_length=5)


class ActionItem(BaseModel):
    description: str = Field(max_length=300)
    due_date: str | None = Field(None, description="YYYY-MM-DD or null")
    priority: str = Field("medium", description="low, medium or high")
    is_reply: bool = Field(
        False,
        description="true ONLY when the action is itself to reply or respond to this email's sender; false for any other work",
    )

    _d = field_validator("due_date", mode="before")(_iso_date_or_none)

    @field_validator("priority", mode="before")
    @classmethod
    def _prio(cls, v):
        v = str(v or "medium").lower()
        return v if v in ("low", "medium", "high") else "medium"


class Deadline(BaseModel):
    description: str = Field(max_length=300)
    date: str | None = Field(None, description="YYYY-MM-DD or null")

    _d = field_validator("date", mode="before")(_iso_date_or_none)


class Meeting(BaseModel):
    title: str = Field(max_length=200)
    start: str | None = Field(None, description="ISO 8601 date or datetime, or null")
    location: str | None = None


class TaskExtraction(BaseModel):
    action_items: list[ActionItem] = Field(max_length=10)
    deadlines: list[Deadline] = Field(max_length=10)
    meetings: list[Meeting] = Field(max_length=5)


class ReplyRequirement(BaseModel):
    needs_reply: bool
    reason: str = Field(max_length=300)
    reply_by: str | None = Field(None, description="YYYY-MM-DD or null")

    _d = field_validator("reply_by", mode="before")(_iso_date_or_none)


class ReplyDraft(BaseModel):
    body: str = Field(max_length=3000, description="Plain-text reply body, no subject line")


class CombinedAnalysis(BaseModel):
    """All four analysis parts from a single model request."""

    classification: Classification
    summary: Summary
    tasks: TaskExtraction
    reply: ReplyRequirement


class EmailAnalysis(BaseModel):
    message_id: str
    thread_id: str
    classification: Classification
    summary: Summary | None = None
    tasks: TaskExtraction | None = None
    reply: ReplyRequirement | None = None
    skipped: list[str] = []  # stages deliberately not run (e.g. spam)
    errors: dict[str, str] = {}  # stages that failed
