from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.schemas.analysis import EmailAnalysis


class ApprovalDecision(BaseModel):
    decision: Literal["approve", "edit", "reject"]
    body: str | None = Field(None, max_length=5000, description="Replacement text; required for 'edit'")

    @model_validator(mode="after")
    def _edit_needs_body(self):
        if self.decision == "edit" and not (self.body and self.body.strip()):
            raise ValueError("'edit' requires a non-empty body")
        return self


class DraftOut(BaseModel):
    id: int
    message_id: str
    thread_id: str
    to_addr: str
    subject: str
    body: str
    status: str


class Reminder(BaseModel):
    kind: Literal["task_overdue", "task_due_soon", "reply_pending", "draft_awaiting_approval"]
    severity: Literal["low", "medium", "high"]
    text: str
    message_id: str | None = None
    due: str | None = None


class RunResult(BaseModel):
    status: Literal["done", "failed", "awaiting_approval", "approved", "rejected"]
    analysis: EmailAnalysis | None = None
    draft: DraftOut | None = None
    errors: dict[str, str] = {}
    reminders: list[Reminder] = []
    skipped: bool = False  # Mailpilot's own summary email: deliberately not analysed
