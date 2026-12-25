from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..collab import hub, run_on_loop
from ..config import settings
from ..db import get_db
from ..deps import audit, current_user
from ..models import (
    AuditLog,
    Branch,
    Client,
    Document,
    Firm,
    FirmMembership,
    Invitation,
    Matter,
    MatterMembership,
    ReviewRequest,
    User,
)
from ..permissions import CAPABILITIES, ROLES, accessible_matter_ids, require_matter
from ..security import new_secret_token
from ..services import iso, user_brief

router = APIRouter(prefix="/api", tags=["workspace"])


def matter_json(db: Session, m: Matter, role: str | None = None) -> dict:
    firm = db.get(Firm, m.firm_id)
    client = db.get(Client, m.client_id)
    return {"id": m.id, "code": m.code, "name": m.name, "description": m.description,
            "firm": {"id": firm.id, "name": firm.name}, "client": {"id": client.id, "name": client.name},
            "role": role, "capabilities": sorted(CAPABILITIES.get(role, set())) if role else [],
            "ai_allowed_providers": m.ai_allowed_providers}


@router.get("/matters")
def list_matters(user: User = Depends(current_user), db: Session = Depends(get_db)):
    out = []
    for mid in accessible_matter_ids(db, user):
        acc = require_matter(db, user, mid)
        mj = matter_json(db, acc.matter, acc.role)
        mj["document_count"] = len(db.scalars(select(Document.id).where(Document.matter_id == mid,
                                                                         Document.archived.is_(False))).all())
        mj["open_reviews"] = len(db.scalars(select(ReviewRequest.id).join(Document, Document.id == ReviewRequest.document_id)
                                            .where(Document.matter_id == mid,
                                                   ReviewRequest.status.in_(["in_review", "changes_requested", "approved"]))).all())
        out.append(mj)
    return out


@router.get("/firms")
def list_firms(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.execute(select(Firm, FirmMembership.role).join(FirmMembership, FirmMembership.firm_id == Firm.id)
                      .where(FirmMembership.user_id == user.id)).all()
    out = []
    for f, role in rows:
        clients = []
        if role == "partner":  # firm partners see the firm's client list (not case contents)
            clients = [{"id": c.id, "name": c.name} for c in db.scalars(select(Client).where(Client.firm_id == f.id))]
        out.append({"id": f.id, "name": f.name, "role": role, "clients": clients})
    return out


class ClientIn(BaseModel):
    name: str = Field(min_length=2, max_length=200)


def _firm_partner(db: Session, user: User, firm_id: str) -> Firm:
    fm = db.scalar(select(FirmMembership).where(FirmMembership.firm_id == firm_id, FirmMembership.user_id == user.id))
    if fm is None:
        raise HTTPException(404, "Not found")
    if fm.role != "partner":
        raise HTTPException(403, "Only a firm partner can do this")
    return db.get(Firm, firm_id)


@router.post("/firms/{firm_id}/clients")
def create_client(firm_id: str, body: ClientIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    firm = _firm_partner(db, user, firm_id)
    c = Client(firm_id=firm.id, name=body.name.strip(), code=f"CLIENT-{uuid.uuid4().hex[:8].upper()}")
    db.add(c)
    db.flush()
    audit(db, user, "client.create", client_id=c.id)
    db.commit()
    return {"id": c.id, "name": c.name}


class MatterIn(BaseModel):
    client_id: str
    code: str = Field(min_length=2, max_length=64, pattern=r"^[A-Za-z0-9\-_.]+$")
    name: str = Field(min_length=2, max_length=200)
    description: str = Field(default="", max_length=2000)


@router.post("/firms/{firm_id}/matters")
def create_matter(firm_id: str, body: MatterIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    firm = _firm_partner(db, user, firm_id)
    client = db.get(Client, body.client_id)
    if client is None or client.firm_id != firm.id:
        raise HTTPException(404, "Not found")
    if db.scalar(select(Matter.id).where(Matter.code == body.code)):
        raise HTTPException(409, "Matter code already in use")
    m = Matter(firm_id=firm.id, client_id=client.id, code=body.code, name=body.name, description=body.description)
    db.add(m)
    db.flush()
    db.add(MatterMembership(matter_id=m.id, user_id=user.id, role="partner", added_by=user.id))
    audit(db, user, "matter.create", matter_id=m.id)
    db.commit()
    return matter_json(db, m, "partner")


@router.get("/matters/{matter_id}")
def get_matter(matter_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    acc = require_matter(db, user, matter_id)
    out = matter_json(db, acc.matter, acc.role)
    out["members"] = members_list(db, matter_id)
    docs = db.scalars(select(Document).where(Document.matter_id == matter_id, Document.kind == "draft")).all()
    out["branches"] = []
    for d in docs:
        for b in db.scalars(select(Branch).where(Branch.document_id == d.id)):
            out["branches"].append({"id": b.id, "name": b.name, "document_id": d.id, "document_name": d.name,
                                    "protected": b.protected})
    reviews = db.scalars(select(ReviewRequest).join(Document, Document.id == ReviewRequest.document_id)
                         .where(Document.matter_id == matter_id).order_by(ReviewRequest.updated_at.desc())).all()
    out["reviews"] = [{"id": r.id, "title": r.title, "status": r.status, "document_id": r.document_id,
                       "updated_at": iso(r.updated_at)} for r in reviews]
    out["activity"] = activity(db, matter_id, limit=15)
    return out


def members_list(db: Session, matter_id: str) -> list[dict]:
    rows = db.execute(select(MatterMembership, User).join(User, User.id == MatterMembership.user_id)
                      .where(MatterMembership.matter_id == matter_id).order_by(User.name)).all()
    return [{"user_id": u.id, "name": u.name, "email": u.email, "role": mm.role, "since": iso(mm.created_at)}
            for mm, u in rows]


def activity(db: Session, matter_id: str, limit: int = 100) -> list[dict]:
    rows = db.scalars(select(AuditLog).where(AuditLog.matter_id == matter_id)
                      .order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(limit)).all()
    return [{"id": a.id, "at": iso(a.created_at), "actor": user_brief(db, a.actor_id), "action": a.action,
             "outcome": a.outcome, "document_id": a.document_id, "branch_id": a.branch_id,
             "revision_id": a.revision_id, "details": a.details} for a in rows]


@router.get("/matters/{matter_id}/activity")
def matter_activity(matter_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    require_matter(db, user, matter_id, "view_audit")
    return activity(db, matter_id, limit=300)


@router.get("/matters/{matter_id}/members")
def get_members(matter_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    require_matter(db, user, matter_id)
    return members_list(db, matter_id)


class RoleIn(BaseModel):
    role: str


@router.patch("/matters/{matter_id}/members/{user_id}")
def change_role(matter_id: str, user_id: str, body: RoleIn, user: User = Depends(current_user),
                db: Session = Depends(get_db)):
    require_matter(db, user, matter_id, "manage_members")
    if body.role not in ROLES:
        raise HTTPException(422, "Unknown role")
    mm = db.scalar(select(MatterMembership).where(MatterMembership.matter_id == matter_id,
                                                  MatterMembership.user_id == user_id))
    if mm is None:
        raise HTTPException(404, "Not found")
    if user_id == user.id and body.role != "partner":
        raise HTTPException(409, "You cannot demote yourself")
    target = db.get(User, user_id)
    fm = db.scalar(select(FirmMembership).where(FirmMembership.user_id == user_id,
                                                FirmMembership.firm_id == db.get(Matter, matter_id).firm_id))
    if body.role in ("partner", "editor") and (fm is None or fm.role == "invited_reviewer"):
        raise HTTPException(409, "An invited outside reviewer cannot be made partner or editor of a case")
    old = mm.role
    mm.role = body.role
    audit(db, user, "member.role_change", matter_id=matter_id, target_user=target.id, old=old, new=body.role)
    db.commit()
    run_on_loop(hub.access_changed, user_id, matter_id, True)
    return members_list(db, matter_id)


@router.delete("/matters/{matter_id}/members/{user_id}")
def remove_member(matter_id: str, user_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    require_matter(db, user, matter_id, "manage_members")
    if user_id == user.id:
        raise HTTPException(409, "You cannot remove yourself")
    mm = db.scalar(select(MatterMembership).where(MatterMembership.matter_id == matter_id,
                                                  MatterMembership.user_id == user_id))
    if mm is None:
        raise HTTPException(404, "Not found")
    db.delete(mm)
    audit(db, user, "member.remove", matter_id=matter_id, target_user=user_id, old_role=mm.role)
    db.commit()
    # Immediately close this user's live editing sessions for the case and tell their open tabs.
    run_on_loop(hub.access_changed, user_id, matter_id, False)
    return members_list(db, matter_id)


class InviteIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    role: str = "invited_reviewer"


@router.post("/matters/{matter_id}/invitations")
def create_invitation(matter_id: str, body: InviteIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    require_matter(db, user, matter_id, "manage_members")
    if body.role not in ROLES:
        raise HTTPException(422, "Unknown role")
    token, token_hash = new_secret_token()
    inv = Invitation(matter_id=matter_id, email=body.email.strip().lower(), role=body.role, token_hash=token_hash,
                     created_by=user.id,
                     expires_at=datetime.now(timezone.utc) + timedelta(hours=settings.invitation_hours))
    db.add(inv)
    db.flush()
    audit(db, user, "invitation.create", matter_id=matter_id, invitation_id=inv.id, role=body.role)
    db.commit()
    # The raw token is shown exactly once (only its hash is stored).
    return {"id": inv.id, "email": inv.email, "role": inv.role, "expires_at": iso(inv.expires_at),
            "token": token, "link": f"/invite/{token}"}


@router.get("/matters/{matter_id}/invitations")
def list_invitations(matter_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    require_matter(db, user, matter_id, "manage_members")
    now = datetime.now(timezone.utc)
    rows = db.scalars(select(Invitation).where(Invitation.matter_id == matter_id).order_by(Invitation.created_at.desc()))
    out = []
    for i in rows:
        state = ("revoked" if i.revoked_at else "used" if i.used_at else "expired" if i.expires_at <= now else "pending")
        out.append({"id": i.id, "email": i.email, "role": i.role, "state": state, "created_at": iso(i.created_at),
                    "expires_at": iso(i.expires_at), "used_at": iso(i.used_at)})
    return out


@router.delete("/invitations/{invitation_id}")
def revoke_invitation(invitation_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    inv = db.get(Invitation, invitation_id)
    if inv is None:
        raise HTTPException(404, "Not found")
    require_matter(db, user, inv.matter_id, "manage_members")
    inv.revoked_at = datetime.now(timezone.utc)
    audit(db, user, "invitation.revoke", matter_id=inv.matter_id, invitation_id=inv.id)
    db.commit()
    return {"ok": True}
