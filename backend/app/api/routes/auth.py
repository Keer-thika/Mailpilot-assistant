from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.api.deps import current_user, valid_session_member
from app.core.config import get_settings
from app.db.session import get_db
from app.db.models import Member
from app.gmail import auth
from app.services import members

router = APIRouter(prefix="/auth", tags=["auth"])


@router.get("/login")
def login(request: Request):
    try:
        url, state, verifier = auth.start_login()
    except RuntimeError as exc:
        raise HTTPException(500, str(exc))
    request.session["oauth_state"] = state
    request.session["code_verifier"] = verifier
    return RedirectResponse(url)


@router.get("/callback")
def callback(request: Request, db: Session = Depends(get_db)):
    if request.query_params.get("error"):
        raise HTTPException(400, f"Authorization denied: {request.query_params['error']}")
    state = request.session.pop("oauth_state", None)
    verifier = request.session.pop("code_verifier", None)
    if not state or state != request.query_params.get("state"):
        raise HTTPException(400, "Invalid OAuth state")
    try:
        email = auth.finish_login(
            db, str(request.url), state, verifier, authorize=lambda e: members.authorize_signin(db, e)
        )
    except members.AccessDenied as exc:
        request.session.clear()
        return RedirectResponse(f"{get_settings().frontend_origin}/?auth_error={exc.code}")
    request.session.clear()  # fresh session: nothing from before sign-in survives
    request.session["user_email"] = email
    request.session["sv"] = db.get(Member, email).session_version
    return RedirectResponse(get_settings().frontend_origin)


@router.get("/status")
def status(request: Request, db: Session = Depends(get_db)):
    m = valid_session_member(request, db)
    if m is None:
        request.session.clear()
        return {"authenticated": False, "email": None, "role": None, "theme": None}
    return {"authenticated": True, "email": m.email, "role": m.role, "theme": m.theme}


@router.post("/logout")
def logout(request: Request, email: str = Depends(current_user), db: Session = Depends(get_db)):
    auth.revoke_local(db, email)
    request.session.clear()
    return {"ok": True}
