from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import current_user, get_checkpointer, light_deps
from app.db.session import get_db
from app.orchestrator.runner import NoPendingApproval, resume_with_decision
from app.schemas.orchestration import ApprovalDecision, DraftOut
from app.services import repo

router = APIRouter(prefix="/drafts", tags=["drafts"])


def _out(d) -> DraftOut:
    return DraftOut(id=d.id, message_id=d.message_id, thread_id=d.thread_id, to_addr=d.to_addr,
                    subject=d.subject, body=d.body, status=d.status)


@router.get("", response_model=list[DraftOut])
def list_drafts(status: str | None = None, user: str = Depends(current_user), db: Session = Depends(get_db)):
    return [_out(d) for d in repo.list_drafts(db, user, status)]


@router.post("/{draft_id}/decision", response_model=DraftOut)
def decide(
    draft_id: int,
    decision: ApprovalDecision,
    user: str = Depends(current_user),
    db: Session = Depends(get_db),
    deps=Depends(light_deps),
    checkpointer=Depends(get_checkpointer),
):
    """Human approval gate. approve | edit (with replacement body) | reject.

    Approval only marks the draft as cleared; this app holds read-only Gmail access and sends nothing.
    """
    draft = repo.get_draft(db, user, draft_id)
    if draft is None:
        raise HTTPException(404, "Draft not found")
    if draft.status != "pending_approval":
        raise HTTPException(409, f"Draft already {draft.status}")
    try:
        resume_with_decision(deps, checkpointer, draft.run_id, decision)
    except NoPendingApproval:
        raise HTTPException(409, "No paused run for this draft (it may have been lost); re-run the analysis")
    db.expire_all()
    return _out(repo.get_draft(db, user, draft_id))
