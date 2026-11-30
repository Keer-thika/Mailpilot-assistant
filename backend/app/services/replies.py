"""Reply drafts: generate (AI), edit and save (user), send (user only).

SENDING RULES (enforced here, on the server, not just in the UI):
  * `send_reply` is the ONLY code that calls Gmail's send. No agent, LLM tool or background job calls it.
  * It runs only from POST /reply-drafts/{id}/send, which needs the signed-in user's session AND an explicit
    {"confirm": true, "expected_to": <the recipient the user was shown>} in the request body.
  * The draft is claimed with an atomic draft -> sending update, so a double click, a retry or two tabs can
    never send the same draft twice.
"""
from googleapiclient.errors import HttpError
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.agents.reply_writer import DEFAULT_GUIDANCE, draft_reply
from app.core.timeutil import utcnow
from app.db.models import AnalysisRecord, ReplyDraft, WritingProfile
from app.gmail import auth
from app.gmail.client import GmailClient
from app.gmail.writer import GmailWriter
from app.gmail.compose import build_reply_mime, reply_recipient, reply_subject, threading_headers
from app.llm.base import LLMClient
from app.services import prompts, repo, style
from app.services.prompts import PromptError


class ReplyError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


REAUTH = "Gmail permission to create drafts and send is missing. Sign out and sign in again, and accept the new permission."


class Guidance:
    def __init__(self, source: str, text: str, prompt_id: int | None = None, prompt_name: str | None = None):
        self.source, self.text, self.prompt_id, self.prompt_name = source, text, prompt_id, prompt_name


def resolve_guidance(db: Session, user: str, prompt_id: int | None) -> Guidance:
    """Priority: 1 chosen prompt, 2 default prompt, 3 learned style, 4 professional default."""
    if prompt_id is not None:
        try:
            p = prompts.get_prompt(db, user, prompt_id)
        except PromptError:
            raise ReplyError(404, "Prompt not found")
        if not p.active:
            raise ReplyError(409, "That prompt is switched off. Turn it on or choose another.")
        return Guidance("prompt", p.instructions, p.id, p.name)
    d = prompts.default_prompt(db, user)
    if d is not None:
        return Guidance("default_prompt", d.instructions, d.id, d.name)
    wp = db.get(WritingProfile, user)
    if wp is not None and wp.enabled and wp.status == "ready" and wp.profile:
        return Guidance("style_profile", style.profile_to_guidance(wp.profile))
    return Guidance("default", DEFAULT_GUIDANCE)


def get_draft(db: Session, user: str, draft_id: int) -> ReplyDraft:
    d = db.get(ReplyDraft, draft_id)
    if d is None or d.user_email != user:
        raise ReplyError(404, "Draft not found")
    return d


def list_drafts(db: Session, user: str, message_id: str | None = None) -> list[ReplyDraft]:
    q = select(ReplyDraft).where(ReplyDraft.user_email == user, ReplyDraft.status != "sent")
    if message_id:
        q = q.where(ReplyDraft.message_id == message_id)
    return list(db.scalars(q.order_by(ReplyDraft.updated_at.desc())))


def _gmail_error(exc: HttpError) -> ReplyError:
    code = getattr(exc.resp, "status", 0)
    if code in (401, 403):
        return ReplyError(403, REAUTH)
    if code == 404:
        return ReplyError(404, "Gmail could not find that message")
    return ReplyError(502, f"Gmail is not available right now ({code}). Try again in a moment.")


def generate(
    db: Session, llm: LLMClient, gmail: GmailClient, user: str, message_id: str,
    prompt_id: int | None = None, tone: str | None = None, draft_id: int | None = None,
) -> ReplyDraft:
    """Create (or regenerate) the AI's suggested reply. Nothing is saved to Gmail and nothing is sent."""
    existing = None
    if draft_id is not None:
        existing = get_draft(db, user, draft_id)
        if existing.message_id != message_id:
            raise ReplyError(409, "That draft belongs to a different email")
    else:  # one open draft per email: "Generate" again refreshes it instead of piling up copies
        existing = next(iter(list_drafts(db, user, message_id)), None)
    if existing is not None and existing.status != "draft":
        raise ReplyError(409, "This reply is already being sent or has been sent")

    guidance = resolve_guidance(db, user, prompt_id)
    try:
        thread_id = gmail.get_message(message_id).thread_id
        msgs = gmail.get_thread(thread_id)
    except HttpError as exc:
        raise _gmail_error(exc)
    if not msgs:
        raise ReplyError(404, "Conversation not found")

    to = reply_recipient(msgs, user)
    result = draft_reply(llm, msgs, user, to, guidance.text, tone)  # may raise LLMError / QuotaExceeded
    in_reply_to, refs = threading_headers(msgs)
    subject = reply_subject(next((m.subject for m in reversed(msgs) if m.subject), ""))

    if existing is None:
        existing = ReplyDraft(user_email=user, message_id=message_id, thread_id=thread_id, generation_count=0)
        db.add(existing)
    else:
        existing.generation_count += 1
    existing.body = result.body
    existing.last_error = None
    existing.guidance_source, existing.prompt_id, existing.prompt_name = guidance.source, guidance.prompt_id, guidance.prompt_name
    existing.tone = tone
    if draft_id is None or not existing.subject:  # keep a subject/recipient the user has already seen and edited
        existing.subject = subject
    existing.to_addr = to
    existing.in_reply_to, existing.references = in_reply_to, refs
    if existing.generation_count == 0:
        existing.generation_count = 1
    db.commit()
    return existing


def edit(db: Session, user: str, draft_id: int, subject: str | None, body: str | None) -> ReplyDraft:
    d = get_draft(db, user, draft_id)
    if d.status != "draft":
        raise ReplyError(409, "This reply is already being sent or has been sent")
    if subject is not None:
        if any(c in subject for c in (chr(13), chr(10))):
            raise ReplyError(422, "The subject must be a single line")
        d.subject = subject.strip() or d.subject
    if body is not None:
        d.body = body
    db.commit()
    return d


def _mime(d: ReplyDraft) -> bytes:
    try:
        return build_reply_mime(to=d.to_addr, subject=d.subject, body=d.body, in_reply_to=d.in_reply_to, references=d.references)
    except ValueError as exc:
        raise ReplyError(422, str(exc))


def save_to_gmail(db: Session, writer: GmailWriter, user: str, draft_id: int) -> ReplyDraft:
    """Save the user's current text as a draft in their own Gmail Drafts folder (not sent)."""
    d = get_draft(db, user, draft_id)
    if d.status != "draft":
        raise ReplyError(409, "This reply is already being sent or has been sent")
    if not d.body.strip():
        raise ReplyError(422, "The reply is empty")
    if not auth.has_write_scope(db, user):
        raise ReplyError(403, REAUTH)
    mime = _mime(d)
    try:
        if d.gmail_draft_id:
            try:
                d.gmail_draft_id = writer.update_draft(d.gmail_draft_id, mime, d.thread_id)
            except HttpError as exc:
                if getattr(exc.resp, "status", 0) != 404:  # deleted in Gmail meanwhile: create a fresh one
                    raise
                d.gmail_draft_id = writer.create_draft(mime, d.thread_id)
        else:
            d.gmail_draft_id = writer.create_draft(mime, d.thread_id)
    except HttpError as exc:
        d.last_error = f"Could not save the draft to Gmail ({getattr(exc.resp, 'status', '?')})"
        db.commit()
        raise _gmail_error(exc)
    d.last_error = None
    db.commit()
    return d


def send_reply(db: Session, writer: GmailWriter, user: str, draft_id: int, expected_to: str) -> ReplyDraft:
    """Send the user's approved reply. See the module docstring for the guarantees."""
    d = get_draft(db, user, draft_id)
    if d.status == "sent":
        raise ReplyError(409, "This reply was already sent")
    if d.status == "sending":
        raise ReplyError(409, "This reply is already being sent. Check your Sent folder before trying again.")
    if expected_to.strip() != d.to_addr.strip():
        raise ReplyError(409, "The recipient changed. Review the reply and its recipient, then send again.")
    if not d.body.strip():
        raise ReplyError(422, "The reply is empty")
    if not auth.has_write_scope(db, user):
        raise ReplyError(403, REAUTH)
    mime = _mime(d)  # validate before claiming

    # Atomic claim: exactly one request can move draft -> sending.
    claimed = db.execute(
        update(ReplyDraft)
        .where(ReplyDraft.id == d.id, ReplyDraft.user_email == user, ReplyDraft.status == "draft")
        .values(status="sending")
    ).rowcount
    db.commit()
    if claimed != 1:
        raise ReplyError(409, "This reply is already being sent or has been sent")
    db.refresh(d)
    try:
        sent_id = writer.send_message(mime, d.thread_id)
    except HttpError as exc:
        d.status, d.last_error = "draft", f"Gmail did not send it ({getattr(exc.resp, 'status', '?')})"
        db.commit()
        raise _gmail_error(exc)
    except Exception as exc:  # noqa: BLE001  (outcome unknown, e.g. a timeout: never auto-retry into a double send)
        d.last_error = f"Sending may not have completed ({type(exc).__name__}). Check your Sent folder before retrying."
        db.commit()
        raise ReplyError(502, d.last_error)
    d.status, d.gmail_message_id, d.sent_at, d.last_error = "sent", sent_id, utcnow(), None
    # Replying clears the "reply needed" flag and completes the reply tasks this reply answers (same thread only).
    repo.handle_reply(db, user, d.message_id, utcnow())
    if d.gmail_draft_id:  # the saved Gmail draft is now stale; remove it (best effort)
        try:
            writer.delete_draft(d.gmail_draft_id)
        except Exception:  # noqa: BLE001
            pass
    return d


def discard(db: Session, writer: GmailWriter, user: str, draft_id: int) -> None:
    """Throw away an unsent reply (also frees one stuck in 'sending' after an unknown outcome)."""
    d = get_draft(db, user, draft_id)
    if d.status == "sent":
        raise ReplyError(409, "A sent reply cannot be discarded")
    if d.gmail_draft_id:
        try:
            writer.delete_draft(d.gmail_draft_id)
        except Exception:  # noqa: BLE001  (already gone, or no permission: the local draft is removed anyway)
            pass
    db.delete(d)
    db.commit()
