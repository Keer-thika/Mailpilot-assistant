from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import current_user, get_llm, gmail_client
from app.db.session import get_db
from app.gmail.client import GmailClient
from app.llm.base import LLMError, QuotaExceeded
from app.schemas.reply import StyleOut, StylePatch
from app.services import style
from app.services.style import StyleError

router = APIRouter(prefix="/style", tags=["writing-style"])


def _out(r) -> StyleOut:
    return StyleOut(
        enabled=r.enabled, status=r.status, profile=r.profile, user_edited=r.user_edited,
        sample_count=r.sample_count, analyzed_at=r.analyzed_at, last_error=r.last_error,
    )


@router.get("", response_model=StyleOut)
def get(user: str = Depends(current_user), db: Session = Depends(get_db)):
    return _out(style.get_row(db, user))


@router.patch("", response_model=StyleOut)
def patch(body: StylePatch, user: str = Depends(current_user), db: Session = Depends(get_db)):
    row = style.get_row(db, user)
    if body.enabled is not None:
        row = style.set_enabled(db, user, body.enabled)
    if body.profile is not None:
        row = style.update_profile(db, user, body.profile)
    return _out(row)


@router.post("/analyze", response_model=StyleOut)
def analyze(
    user: str = Depends(current_user),
    db: Session = Depends(get_db),
    gmail: GmailClient = Depends(gmail_client),
    llm=Depends(get_llm),
):
    """Read the user's own sent mail (after they enabled learning); keep only the learned preferences."""
    try:
        return _out(style.analyze(db, llm, gmail, user))
    except StyleError as exc:
        raise HTTPException(exc.status, str(exc))
    except QuotaExceeded as exc:
        raise HTTPException(429, str(exc))
    except LLMError as exc:
        raise HTTPException(502, f"The AI could not analyse your writing: {exc}")


@router.delete("", response_model=StyleOut)
def reset(user: str = Depends(current_user), db: Session = Depends(get_db)):
    return _out(style.reset(db, user))
