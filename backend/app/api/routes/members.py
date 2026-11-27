from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_member, get_checkpointer, require_admin
from app.db.models import Member, OAuthToken
from app.db.session import get_db
from app.gmail import auth
from app.services import members as svc

router = APIRouter(tags=["members"])

Theme = Literal["system", "light", "dark"]
Role = Literal["admin", "member"]


# ---- personal settings (any active member; always the caller's own) ----------------------------------

class SettingsOut(BaseModel):
    email: str
    role: Role
    theme: Theme
    gmail_connected: bool
    can_send: bool = False  # Gmail permission to create drafts / send was granted at sign-in


class SettingsPatch(BaseModel):
    theme: Theme


def _settings(db: Session, m: Member) -> SettingsOut:
    return SettingsOut(
        email=m.email, role=m.role, theme=m.theme, gmail_connected=db.get(OAuthToken, m.email) is not None,
        can_send=auth.has_write_scope(db, m.email),
    )


@router.get("/settings", response_model=SettingsOut)
def get_settings_route(m: Member = Depends(current_member), db: Session = Depends(get_db)):
    return _settings(db, m)


@router.patch("/settings", response_model=SettingsOut)
def update_settings(body: SettingsPatch, m: Member = Depends(current_member), db: Session = Depends(get_db)):
    m.theme = body.theme
    db.commit()
    return _settings(db, m)


# ---- admin: member management (no access to anyone's email data) -------------------------------------

class MemberOut(BaseModel):
    email: str
    role: Role
    status: Literal["invited", "active", "deactivated"]
    invited_by: str | None
    created_at: datetime
    last_login_at: datetime | None
    is_you: bool = False


class InviteBody(BaseModel):
    email: str
    role: Role = "member"


def _out(m: Member, me: Member) -> MemberOut:
    return MemberOut(
        email=m.email, role=m.role, status=m.status, invited_by=m.invited_by,
        created_at=m.created_at, last_login_at=m.last_login_at, is_you=m.email == me.email,
    )


def _target(db: Session, admin: Member, email: str, action: str) -> Member:
    m = db.get(Member, svc.normalize(email))
    if m is None:
        raise HTTPException(404, "Member not found")
    if m.email == admin.email and action in ("deactivate", "remove", "change the role of"):
        raise HTTPException(400, "You cannot change your own role." if action == "change the role of" else f"You cannot {action} your own account.")
    return m


@router.get("/admin/members", response_model=list[MemberOut])
def list_members(admin: Member = Depends(require_admin), db: Session = Depends(get_db)):
    rows = db.scalars(select(Member).order_by(Member.created_at, Member.email))
    return [_out(m, admin) for m in rows]


@router.post("/admin/members", response_model=MemberOut, status_code=201)
def invite_member(body: InviteBody, admin: Member = Depends(require_admin), db: Session = Depends(get_db)):
    try:
        email = svc.check_invite_email(body.email)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    existing = db.get(Member, email)
    if existing:
        hint = " Reactivate them instead." if existing.status == "deactivated" else ""
        raise HTTPException(409, f"{email} is already a member.{hint}")
    m = Member(email=email, role=body.role, status="invited", invited_by=admin.email)
    db.add(m)
    db.commit()
    return _out(m, admin)


class RoleBody(BaseModel):
    role: Role


@router.patch("/admin/members/{email}/role", response_model=MemberOut)
def change_role(email: str, body: RoleBody, admin: Member = Depends(require_admin), db: Session = Depends(get_db)):
    """Admin-only. Role is read from the database on every request, so it applies immediately."""
    m = _target(db, admin, email, "change the role of")
    m.role = body.role
    db.commit()
    return _out(m, admin)


@router.post("/admin/members/{email}/deactivate", response_model=MemberOut)
def deactivate_member(email: str, admin: Member = Depends(require_admin), db: Session = Depends(get_db)):
    m = _target(db, admin, email, "deactivate")
    m.status = "deactivated"
    m.session_version += 1  # every existing session cookie for this member stops working immediately
    db.commit()
    return _out(m, admin)


@router.post("/admin/members/{email}/reactivate", response_model=MemberOut)
def reactivate_member(email: str, admin: Member = Depends(require_admin), db: Session = Depends(get_db)):
    m = _target(db, admin, email, "reactivate")
    if m.status == "deactivated":
        m.status = "active" if m.last_login_at else "invited"
        db.commit()
    return _out(m, admin)


@router.delete("/admin/members/{email}")
def remove_member(
    email: str,
    admin: Member = Depends(require_admin),
    db: Session = Depends(get_db),
    checkpointer=Depends(get_checkpointer),
):
    """Removes the member, their stored Gmail authorization and ALL of their Mailpilot data."""
    m = _target(db, admin, email, "remove")
    run_ids = svc.purge_user_data(db, m.email)
    db.delete(m)
    db.commit()
    for run_id in run_ids:  # drop the paused reply-drafting runs too (they hold email text)
        try:
            checkpointer.delete_thread(run_id)
        except Exception:  # noqa: BLE001  (best effort; the member and data are already gone)
            pass
    return {"ok": True}
