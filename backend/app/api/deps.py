from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.db.models import Member
from app.db.session import get_db
from app.gmail import auth
from app.gmail.client import GmailClient
from app.gmail.writer import GmailWriter
from app.services import members


def valid_session_member(request: Request, db: Session) -> Member | None:
    """The active member this session cookie belongs to; None if signed out, deactivated, removed or revoked."""
    return members.session_member(db, request.session.get("user_email"), request.session.get("sv", 0))


def current_member(request: Request, db: Session = Depends(get_db)) -> Member:
    m = valid_session_member(request, db)
    if m is None:
        had_session = bool(request.session.get("user_email"))
        request.session.clear()
        raise HTTPException(
            401,
            "Your access to Mailpilot has ended. Ask your Mailpilot admin for access."
            if had_session
            else "Not authenticated",
        )
    return m


def current_user(member: Member = Depends(current_member)) -> str:
    return member.email


def require_admin(member: Member = Depends(current_member)) -> Member:
    """Backend enforcement for every admin action; hiding the UI is only a convenience."""
    if member.role != "admin":
        raise HTTPException(403, "Admin access required")
    return member


def gmail_client(email: str = Depends(current_user), db: Session = Depends(get_db)) -> GmailClient:
    try:
        creds = auth.load_credentials(db, email)
    except auth.NotAuthenticated:
        raise HTTPException(401, "Gmail authorization missing or expired; log in again")
    return GmailClient.from_credentials(creds)


def gmail_writer(email: str = Depends(current_user), db: Session = Depends(get_db)) -> GmailWriter:
    """Write access (drafts, send). Only the explicit-action reply routes use this; never an agent or the monitor."""
    try:
        creds = auth.load_credentials(db, email)
    except auth.NotAuthenticated:
        raise HTTPException(401, "Gmail authorization missing or expired; log in again")
    return GmailWriter.from_credentials(creds)


def get_llm():
    from app.llm.base import LLMError
    from app.llm.gemini import GeminiClient

    try:
        return GeminiClient()
    except LLMError as exc:
        raise HTTPException(503, str(exc))


def get_session_factory_dep():
    from app.db.session import get_session_factory

    return get_session_factory()


def get_checkpointer():
    from app.orchestrator.runner import default_checkpointer

    return default_checkpointer()


def orchestrator_deps(
    client=Depends(gmail_client), llm=Depends(get_llm), sf=Depends(get_session_factory_dep)
):
    from app.orchestrator.graph import Deps

    return Deps(session_factory=sf, llm=llm, gmail=client)


def light_deps(sf=Depends(get_session_factory_dep)):
    """Deps for flows that need neither Gmail nor the LLM (approval, reminders)."""
    from app.orchestrator.graph import Deps

    return Deps(session_factory=sf)
