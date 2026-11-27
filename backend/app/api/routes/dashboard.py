from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import current_user, get_llm
from app.db.session import get_db
from app.llm.base import LLMError
from app.schemas.analysis import Category
from app.services import chat, dashboard

router = APIRouter(tags=["dashboard"])


@router.get("/dashboard/stats", response_model=dashboard.Stats)
def stats(user: str = Depends(current_user), db: Session = Depends(get_db)):
    return dashboard.get_stats(db, user)


@router.get("/dashboard/emails", response_model=list[dashboard.AnalysisOut])
def analysed_emails(
    category: Category | None = None,
    limit: int = Query(50, ge=1, le=200),
    user: str = Depends(current_user),
    db: Session = Depends(get_db),
):
    rows = dashboard.list_analyses(db, user, category.value if category else None, limit)
    sent = dashboard.sent_reply_ids(db, user, [r.message_id for r in rows])
    return [dashboard.to_out(r, r.message_id in sent) for r in rows]


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=500)


@router.post("/chat", response_model=chat.ChatAnswer)
def chat_with_inbox(
    body: ChatRequest,
    user: str = Depends(current_user),
    db: Session = Depends(get_db),
    llm=Depends(get_llm),
):
    try:
        return chat.ask_inbox(llm, db, user, body.question)
    except LLMError as exc:
        raise HTTPException(502, f"Chat failed: {exc}")
