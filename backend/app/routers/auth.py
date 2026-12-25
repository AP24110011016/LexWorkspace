from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..collab import hub, run_on_loop
from ..db import get_db
from ..deps import audit, current_session, current_user, user_from_token
from ..models import AuthSession, Firm, FirmMembership, Invitation, Matter, MatterMembership, User
from ..permissions import CAPABILITIES, accessible_matter_ids, matter_access
from ..security import create_access_token, hash_password, hash_token, session_expiry, verify_password

router = APIRouter(prefix="/api", tags=["auth"])


class LoginIn(BaseModel):
    email: str = Field(max_length=320)
    password: str = Field(max_length=200)


def _issue(db: Session, user: User) -> dict:
    sess = AuthSession(user_id=user.id, expires_at=session_expiry())
    db.add(sess)
    db.flush()
    return {"access_token": create_access_token(user.id, sess.id, sess.expires_at), "token_type": "bearer",
            "expires_at": sess.expires_at.isoformat()}


@router.post("/auth/login")
def login(body: LoginIn, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == body.email.strip().lower()))
    if user is None or not user.is_active or not verify_password(body.password, user.password_hash):
        audit(db, user, "auth.login", outcome="denied")
        db.commit()
        raise HTTPException(401, "Incorrect email or password")
    tok = _issue(db, user)
    audit(db, user, "auth.login")
    db.commit()
    return {**tok, "user": {"id": user.id, "name": user.name, "email": user.email}}


@router.post("/auth/logout")
def logout(ctx=Depends(current_session), db: Session = Depends(get_db)):
    user, sess = ctx
    s = db.get(AuthSession, sess.id)
    s.revoked_at = datetime.now(timezone.utc)
    audit(db, user, "auth.logout")
    db.commit()
    return {"ok": True}


@router.get("/auth/me")
def me(user: User = Depends(current_user), db: Session = Depends(get_db)):
    firms = db.execute(
        select(Firm, FirmMembership.role).join(FirmMembership, FirmMembership.firm_id == Firm.id)
        .where(FirmMembership.user_id == user.id)
    ).all()
    matters = []
    for mid in accessible_matter_ids(db, user):
        acc = matter_access(db, user, mid)
        matters.append({"id": mid, "code": acc.matter.code, "name": acc.matter.name, "role": acc.role})
    return {
        "user": {"id": user.id, "name": user.name, "email": user.email, "code": user.code},
        "firms": [{"id": f.id, "name": f.name, "role": role} for f, role in firms],
        "matters": matters,
        "capabilities": {r: sorted(c) for r, c in CAPABILITIES.items()},
    }


# ------------------------------------------------------------------ invitations (public side)
def _valid_invitation(db: Session, token: str) -> Invitation:
    inv = db.scalar(select(Invitation).where(Invitation.token_hash == hash_token(token)))
    now = datetime.now(timezone.utc)
    if inv is None or inv.revoked_at is not None:
        raise HTTPException(404, "This invitation link is not valid.")
    if inv.used_at is not None:
        raise HTTPException(410, "This invitation link has already been used.")
    if inv.expires_at <= now:
        raise HTTPException(410, "This invitation link has expired. Ask the partner for a new one.")
    return inv


@router.get("/invitations/{token}")
def invitation_info(token: str, db: Session = Depends(get_db)):
    inv = _valid_invitation(db, token)
    matter = db.get(Matter, inv.matter_id)
    firm = db.get(Firm, matter.firm_id)
    existing = db.scalar(select(User.id).where(User.email == inv.email))
    return {"email": inv.email, "role": inv.role, "matter": {"code": matter.code, "name": matter.name},
            "firm": firm.name, "existing_user": bool(existing), "expires_at": inv.expires_at.isoformat()}


class AcceptIn(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    password: str | None = Field(default=None, min_length=10, max_length=200)


@router.post("/invitations/{token}/accept")
def accept_invitation(token: str, body: AcceptIn, request: Request, db: Session = Depends(get_db),
                      authorization: str | None = Header(default=None)):
    # Lock the invitation row so two simultaneous accepts cannot both succeed (single use).
    inv = db.scalar(select(Invitation).where(Invitation.token_hash == hash_token(token)).with_for_update())
    if inv is None:
        raise HTTPException(404, "This invitation link is not valid.")
    _valid_invitation(db, token)
    matter = db.get(Matter, inv.matter_id)
    user = db.scalar(select(User).where(User.email == inv.email))
    if user is not None:
        # Existing account: must be signed in as that account.
        if not authorization or not authorization.lower().startswith("bearer "):
            raise HTTPException(401, "Sign in as the invited account to accept.")
        signed_in, _ = user_from_token(db, authorization.split(" ", 1)[1])
        if signed_in.id != user.id:
            raise HTTPException(403, "This invitation was sent to a different account.")
    else:
        if not body.name or not body.password:
            raise HTTPException(422, "Name and a password of at least 10 characters are required.")
        user = User(email=inv.email, name=body.name.strip(), password_hash=hash_password(body.password))
        db.add(user)
        db.flush()
    if db.scalar(select(FirmMembership).where(FirmMembership.firm_id == matter.firm_id,
                                              FirmMembership.user_id == user.id)) is None:
        db.add(FirmMembership(firm_id=matter.firm_id, user_id=user.id,
                              role="invited_reviewer" if inv.role == "invited_reviewer" else inv.role))
    mm = db.scalar(select(MatterMembership).where(MatterMembership.matter_id == matter.id,
                                                  MatterMembership.user_id == user.id))
    if mm is None:
        db.add(MatterMembership(matter_id=matter.id, user_id=user.id, role=inv.role, added_by=inv.created_by))
    else:
        mm.role = inv.role
    inv.used_at = datetime.now(timezone.utc)
    inv.used_by = user.id
    audit(db, user, "invitation.accept", matter_id=matter.id, invitation_id=inv.id, role=inv.role)
    tok = _issue(db, user)
    db.commit()
    run_on_loop(hub.access_changed, user.id, matter.id, True)
    return {**tok, "user": {"id": user.id, "name": user.name, "email": user.email}, "matter_id": matter.id}
