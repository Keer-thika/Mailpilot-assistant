"""Reply generation and the human-approved send. See app/services/replies.py for the sending guarantees."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import current_user, get_llm, gmail_client, gmail_writer
from app.db.models import ReplyDraft
from app.db.session import get_db
from app.gmail.client import GmailClient
from app.gmail.writer import GmailWriter
from app.llm.base import LLMError, QuotaExceeded
from app.monitor import notify
from app.schemas.reply import EditIn, GenerateIn, ReplyDraftOut, SendIn
from app.services import replies
from app.services.replies import ReplyError

router = APIRouter(prefix="/reply-drafts", tags=["reply-drafts"])


def _out(d: ReplyDraft) -> ReplyDraftOut:
    return ReplyDraftOut(
        id=d.id, message_id=d.message_id, thread_id=d.thread_id, to_addr=d.to_addr, subject=d.subject, body=d.body,
        guidance_source=d.guidance_source, prompt_id=d.prompt_id, prompt_name=d.prompt_name, tone=d.tone,
        generation_count=d.generation_count, saved_to_gmail=bool(d.gmail_draft_id), status=d.status,
        last_error=d.last_error, updated_at=d.updated_at, sent_at=d.sent_at,
    )


def _guard(fn):
    try:
        return fn()
    except ReplyError as exc:
        raise HTTPException(exc.status, str(exc))
    except QuotaExceeded as exc:
        raise HTTPException(429, str(exc))
    except LLMError as exc:
        raise HTTPException(502, f"The AI could not write a reply: {exc}")


@router.get("", response_model=list[ReplyDraftOut])
def list_open(message_id: str | None = None, user: str = Depends(current_user), db: Session = Depends(get_db)):
    return [_out(d) for d in replies.list_drafts(db, user, message_id)]


@router.post("/generate", response_model=ReplyDraftOut)
def generate(
    body: GenerateIn,
    user: str = Depends(current_user),
    db: Session = Depends(get_db),
    gmail: GmailClient = Depends(gmail_client),
    llm=Depends(get_llm),
):
    """AI writes a suggested reply. It is NOT saved to Gmail and NOT sent."""
    return _out(
        _guard(lambda: replies.generate(db, llm, gmail, user, body.message_id, body.prompt_id, body.tone, body.draft_id))
    )


@router.patch("/{draft_id}", response_model=ReplyDraftOut)
def edit(draft_id: int, body: EditIn, user: str = Depends(current_user), db: Session = Depends(get_db)):
    return _out(_guard(lambda: replies.edit(db, user, draft_id, body.subject, body.body)))


@router.post("/{draft_id}/save-to-gmail", response_model=ReplyDraftOut)
def save_to_gmail(
    draft_id: int, user: str = Depends(current_user), db: Session = Depends(get_db), writer: GmailWriter = Depends(gmail_writer)
):
    """Put the current text in the user's Gmail Drafts folder. Does not send."""
    return _out(_guard(lambda: replies.save_to_gmail(db, writer, user, draft_id)))


@router.post("/{draft_id}/send", response_model=ReplyDraftOut)
def send(
    draft_id: int, body: SendIn, user: str = Depends(current_user), db: Session = Depends(get_db),
    writer: GmailWriter = Depends(gmail_writer),
):
    """The ONLY way mail leaves Mailpilot. Needs the user's session and an explicit confirmation."""
    sent = _guard(lambda: replies.send_reply(db, writer, user, draft_id, body.expected_to))
    notify.refresh_reminders(db, user)  # the reply (and any reply task it completed) leaves Reminders immediately
    return _out(sent)


@router.delete("/{draft_id}")
def discard(
    draft_id: int, user: str = Depends(current_user), db: Session = Depends(get_db), writer: GmailWriter = Depends(gmail_writer)
):
    _guard(lambda: replies.discard(db, writer, user, draft_id))
    return {"ok": True}
