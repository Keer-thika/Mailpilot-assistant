"""Custom reply prompts. Every query is scoped to the caller's own email, so one user can never see or change
another user's prompts (a foreign id behaves exactly like a missing one)."""
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import Prompt


class PromptError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def list_prompts(db: Session, user: str) -> list[Prompt]:
    return list(db.scalars(select(Prompt).where(Prompt.user_email == user).order_by(Prompt.created_at, Prompt.id)))


def get_prompt(db: Session, user: str, prompt_id: int) -> Prompt:
    p = db.get(Prompt, prompt_id)
    if p is None or p.user_email != user:
        raise PromptError(404, "Prompt not found")
    return p


def _name_taken(db: Session, user: str, name: str, ignore_id: int | None = None) -> bool:
    q = select(Prompt.id).where(Prompt.user_email == user, func.lower(Prompt.name) == name.strip().lower())
    if ignore_id is not None:
        q = q.where(Prompt.id != ignore_id)
    return db.scalar(q) is not None


def create_prompt(db: Session, user: str, name: str, instructions: str, active: bool = True) -> Prompt:
    name, instructions = name.strip(), instructions.strip()
    if not name or not instructions:
        raise PromptError(422, "A prompt needs a name and instructions")
    if db.scalar(select(func.count(Prompt.id)).where(Prompt.user_email == user)) >= get_settings().max_prompts_per_user:
        raise PromptError(409, f"You can save up to {get_settings().max_prompts_per_user} prompts. Delete one first.")
    if _name_taken(db, user, name):
        raise PromptError(409, "You already have a prompt with that name")
    p = Prompt(user_email=user, name=name, instructions=instructions, active=active)
    db.add(p)
    db.commit()
    return p


def update_prompt(db: Session, user: str, prompt_id: int, *, name=None, instructions=None, active=None, is_default=None) -> Prompt:
    p = get_prompt(db, user, prompt_id)
    if name is not None:
        if not name.strip():
            raise PromptError(422, "A prompt needs a name")
        if _name_taken(db, user, name, ignore_id=p.id):
            raise PromptError(409, "You already have a prompt with that name")
        p.name = name.strip()
    if instructions is not None:
        if not instructions.strip():
            raise PromptError(422, "A prompt needs instructions")
        p.instructions = instructions.strip()
    if active is not None:
        p.active = active
        if not active:
            p.is_default = False  # an inactive prompt can never be the default
    if is_default is True:
        if not p.active:
            raise PromptError(409, "Activate this prompt before making it the default")
        db.execute(update(Prompt).where(Prompt.user_email == user).values(is_default=False))
        p.is_default = True
    elif is_default is False:
        p.is_default = False
    db.commit()
    return p


def delete_prompt(db: Session, user: str, prompt_id: int) -> None:
    db.delete(get_prompt(db, user, prompt_id))
    db.commit()


def default_prompt(db: Session, user: str) -> Prompt | None:
    return db.scalar(select(Prompt).where(Prompt.user_email == user, Prompt.is_default.is_(True), Prompt.active.is_(True)))
