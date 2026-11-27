from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.db.session import get_db
from app.schemas.reply import PromptIn, PromptOut, PromptPatch
from app.services import prompts
from app.services.prompts import PromptError

router = APIRouter(prefix="/prompts", tags=["prompts"])


def _out(p) -> PromptOut:
    return PromptOut(id=p.id, name=p.name, instructions=p.instructions, is_default=p.is_default, active=p.active)


def _guard(fn):
    try:
        return fn()
    except PromptError as exc:
        raise HTTPException(exc.status, str(exc))


@router.get("", response_model=list[PromptOut])
def list_prompts(user: str = Depends(current_user), db: Session = Depends(get_db)):
    return [_out(p) for p in prompts.list_prompts(db, user)]


@router.post("", response_model=PromptOut, status_code=201)
def create(body: PromptIn, user: str = Depends(current_user), db: Session = Depends(get_db)):
    return _out(_guard(lambda: prompts.create_prompt(db, user, body.name, body.instructions, body.active)))


@router.patch("/{prompt_id}", response_model=PromptOut)
def update(prompt_id: int, body: PromptPatch, user: str = Depends(current_user), db: Session = Depends(get_db)):
    return _out(
        _guard(
            lambda: prompts.update_prompt(
                db, user, prompt_id, name=body.name, instructions=body.instructions,
                active=body.active, is_default=body.is_default,
            )
        )
    )


@router.delete("/{prompt_id}")
def delete(prompt_id: int, user: str = Depends(current_user), db: Session = Depends(get_db)):
    _guard(lambda: prompts.delete_prompt(db, user, prompt_id))
    return {"ok": True}
