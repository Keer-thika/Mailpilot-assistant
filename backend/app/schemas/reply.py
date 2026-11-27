from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

# ---- LLM output schemas --------------------------------------------------------------------------


class ReplyBody(BaseModel):
    body: str = Field(max_length=5000, description="The reply text only: no subject line, no markdown")

    @field_validator("body")
    @classmethod
    def _not_empty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("empty reply")
        return v.strip()


class AudienceNote(BaseModel):
    audience: str = Field(max_length=40, description="e.g. manager, colleague, client, friend")
    note: str = Field(max_length=200, description="How the user's tone differs for this audience")


class StyleProfile(BaseModel):
    """HOW the user writes. Preferences only: never names, facts, dates, amounts or quotes from emails."""

    formality: Literal["casual", "neutral", "professional", "formal"]
    tone: str = Field(max_length=120)
    greetings: list[str] = Field(default_factory=list, max_length=4)
    closings: list[str] = Field(default_factory=list, max_length=4)
    signature: str = Field("", max_length=80, description="Sign-off pattern, e.g. 'first name only'")
    length: Literal["very short", "short", "medium", "long"]
    directness: str = Field(max_length=120)
    politeness: str = Field(max_length=120)
    vocabulary: str = Field(max_length=200, description="Vocabulary and sentence structure, in general terms")
    bullets: Literal["never", "sometimes", "often"]
    formatting: str = Field(max_length=200)
    audience_notes: list[AudienceNote] = Field(default_factory=list, max_length=4)

    @field_validator("greetings", "closings")
    @classmethod
    def _short_items(cls, v: list[str]) -> list[str]:
        return [x.strip()[:40] for x in v if x.strip()]


# ---- API schemas ---------------------------------------------------------------------------------

Tone = Literal["friendlier", "more formal", "shorter", "more direct", "warmer", "more concise"]


class GenerateIn(BaseModel):
    message_id: str = Field(max_length=64)
    prompt_id: int | None = None  # None = automatic (default prompt, else learned style, else professional)
    tone: Tone | None = None
    draft_id: int | None = None  # regenerate into this draft


class EditIn(BaseModel):
    subject: str | None = Field(None, max_length=400)
    body: str | None = Field(None, max_length=5000)


class SendIn(BaseModel):
    confirm: Literal[True]  # the explicit approval; absent/false -> 422
    expected_to: str = Field(max_length=400)  # the recipient the user was shown; must match the draft


class ReplyDraftOut(BaseModel):
    id: int
    message_id: str
    thread_id: str
    to_addr: str
    subject: str
    body: str
    guidance_source: str
    prompt_id: int | None
    prompt_name: str | None
    tone: str | None
    generation_count: int
    saved_to_gmail: bool
    status: str
    last_error: str | None
    updated_at: datetime
    sent_at: datetime | None


class PromptIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    instructions: str = Field(min_length=1, max_length=2000)
    active: bool = True


class PromptPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=80)
    instructions: str | None = Field(None, min_length=1, max_length=2000)
    active: bool | None = None
    is_default: bool | None = None


class PromptOut(BaseModel):
    id: int
    name: str
    instructions: str
    is_default: bool
    active: bool


class StyleOut(BaseModel):
    enabled: bool
    status: Literal["none", "ready", "failed"]
    profile: dict | None
    user_edited: bool
    sample_count: int
    analyzed_at: datetime | None
    last_error: str | None


class StylePatch(BaseModel):
    enabled: bool | None = None
    profile: StyleProfile | None = None  # user-edited preferences
