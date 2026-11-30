from fastapi import APIRouter, Depends, HTTPException, Query
from googleapiclient.errors import HttpError
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import current_user, get_checkpointer, gmail_client, orchestrator_deps
from app.core.config import get_settings
from app.core.timeutil import utcnow
from app.db.session import get_db
from app.llm.base import is_quota_error
from app.monitor.service import pause_ai, quota_pause_seconds
from app.orchestrator.runner import CompleteResult, run_analysis, run_complete, run_draft
from app.services import dashboard
from app.schemas.orchestration import RunResult
from app.gmail.client import GmailClient
from app.schemas.email import EmailMessage

router = APIRouter(prefix="/emails", tags=["emails"])


@router.get("", response_model=list[EmailMessage])
def list_emails(
    max_results: int = Query(10, ge=1, le=50),
    q: str | None = Query(None, description="Gmail search query, e.g. is:unread"),
    client: GmailClient = Depends(gmail_client),
):
    return client.fetch_emails(max_results=max_results, query=q)


@router.post("/{message_id}/analyze", response_model=RunResult)
def analyze(
    message_id: str,
    draft: bool = Query(False, description="Also draft a reply (if one is needed) and pause for approval"),
    instructions: str | None = Query(None, max_length=500),
    user_email: str = Depends(current_user),
    deps=Depends(orchestrator_deps),
    checkpointer=Depends(get_checkpointer),
):
    """Run the multi-agent pipeline on one email. Results are stored without the email body."""
    result = run_analysis(deps, checkpointer, user_email, message_id, draft, instructions)
    if result.status == "failed":
        detail = "; ".join(f"{k}: {v}" for k, v in result.errors.items())
        code = 404 if "not found" in detail.lower() else 502
        raise HTTPException(code, detail)
    return result


@router.post("/{message_id}/draft", response_model=RunResult)
def draft_only(
    message_id: str,
    instructions: str | None = Query(None, max_length=500),
    user_email: str = Depends(current_user),
    deps=Depends(orchestrator_deps),
    checkpointer=Depends(get_checkpointer),
):
    """Draft a reply (1 LLM call) and pause for human approval via /drafts/{id}/decision."""
    result = run_draft(deps, checkpointer, user_email, message_id, instructions)
    if result.draft is None:
        detail = "; ".join(f"{k}: {v}" for k, v in result.errors.items()) or "No draft produced"
        raise HTTPException(404 if "not found" in detail.lower() else 502, detail)
    return result


@router.post("/{message_id}/complete", response_model=CompleteResult)
def complete_analysis(
    message_id: str,
    user_email: str = Depends(current_user),
    deps=Depends(orchestrator_deps),
    checkpointer=Depends(get_checkpointer),
):
    """Retry only the stages (summary / tasks / reply check) that failed for an already-analysed email."""
    result = run_complete(deps, checkpointer, user_email, message_id)
    if result is None:
        raise HTTPException(404, "This email has not been analysed yet")
    return result


class SyncResult(BaseModel):
    analyzed: int
    already_analyzed: int
    failed: int
    errors: list[str] = []


@router.post("/sync", response_model=SyncResult)
def sync_recent(
    max_results: int = Query(5, ge=1, le=10),
    user_email: str = Depends(current_user),
    deps=Depends(orchestrator_deps),
    checkpointer=Depends(get_checkpointer),
    db: Session = Depends(get_db),
):
    """Analyse the newest inbox emails that have not been analysed yet.

    Sequential and capped at 10 because each email costs up to 4 free-tier Gemini calls.
    Stops after 2 consecutive failures (usually a rate limit) instead of burning quota.
    """
    try:
        ids = deps.gmail.list_message_ids(max_results, label_ids=["INBOX"])
    except HttpError as exc:
        raise HTTPException(502, f"Gmail error ({exc.resp.status})")
    done = dashboard.analyzed_ids(db, user_email, ids)
    out = SyncResult(analyzed=0, already_analyzed=len(done), failed=0)
    streak = 0
    for mid in (i for i in ids if i not in done):
        r = run_analysis(deps, checkpointer, user_email, mid)
        if r.skipped:  # Mailpilot's own summary email: not analysed, not counted
            out.already_analyzed += 1
            continue
        if r.status == "failed" or r.errors:
            out.failed += 1
            streak += 1
            out.errors.append(f"{mid}: " + "; ".join(f"{k}: {v}" for k, v in r.errors.items()))
            if any(is_quota_error(v) for v in r.errors.values()):
                # Daily quota: further requests are pointless, and the monitor should not retry until it resets.
                pause_ai(db, user_email, utcnow(), get_settings().gemini_model, quota_pause_seconds(list(r.errors.values())))
                break
            if streak >= 2:
                break
        else:
            out.analyzed += 1
            streak = 0
    return out
