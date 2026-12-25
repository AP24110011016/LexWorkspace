"""Role → capability table and the single place where case access is decided.

Every router calls `require_matter(db, user, matter_id, capability)` (or the document/branch
helpers that wrap it). The check reads firm_memberships AND matter_memberships from the database
on every call, so a removed member is blocked on their very next request or socket message.
Denials raise 404 "Not found" (not 403) so that IDs of other cases do not reveal that a
document exists.
"""
from __future__ import annotations

from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Branch, Document, FirmMembership, Matter, MatterMembership, User

ROLES = ("partner", "editor", "invited_reviewer")

CAPABILITIES: dict[str, set[str]] = {
    "partner": {
        "read", "download", "comment", "edit", "upload", "manage_files", "create_branch",
        "commit", "request_review", "review", "approve", "merge", "manage_members",
        "ai_rewrite", "manage_ai_context", "view_audit", "approve_correction", "correct_finding",
        "protect_branch",
    },
    "editor": {
        "read", "download", "comment", "edit", "upload", "manage_files", "create_branch",
        "commit", "request_review", "review", "merge", "ai_rewrite", "manage_ai_context",
        "view_audit", "correct_finding",
    },
    # An invited outside lawyer: reads, comments and reviews one case. No edits, no approval.
    "invited_reviewer": {"read", "download", "comment", "review"},
}


@dataclass
class Access:
    matter: Matter
    role: str

    def can(self, capability: str) -> bool:
        return capability in CAPABILITIES.get(self.role, set())


NOT_FOUND = HTTPException(status_code=404, detail="Not found")


def matter_access(db: Session, user: User, matter_id: str) -> Access | None:
    """Current access of `user` to `matter_id`, or None. Requires BOTH a firm membership in the
    matter's firm and a matter membership."""
    row = db.execute(
        select(Matter, MatterMembership.role)
        .join(MatterMembership, MatterMembership.matter_id == Matter.id)
        .join(
            FirmMembership,
            (FirmMembership.firm_id == Matter.firm_id) & (FirmMembership.user_id == MatterMembership.user_id),
        )
        .where(Matter.id == matter_id, MatterMembership.user_id == user.id)
    ).first()
    if row is None or not user.is_active:
        return None
    return Access(matter=row[0], role=row[1])


def require_matter(db: Session, user: User, matter_id: str, capability: str = "read") -> Access:
    access = matter_access(db, user, matter_id)
    if access is None:
        raise NOT_FOUND
    if not access.can(capability):
        raise HTTPException(status_code=403, detail=f"Your role ({access.role}) cannot {capability.replace('_', ' ')}")
    return access


def require_document(db: Session, user: User, document_id: str, capability: str = "read") -> tuple[Document, Access]:
    doc = db.get(Document, document_id)
    if doc is None:
        raise NOT_FOUND
    access = require_matter(db, user, doc.matter_id, capability)
    return doc, access


def require_branch(db: Session, user: User, branch_id: str, capability: str = "read") -> tuple[Branch, Document, Access]:
    branch = db.get(Branch, branch_id)
    if branch is None:
        raise NOT_FOUND
    doc, access = require_document(db, user, branch.document_id, capability)
    return branch, doc, access


def accessible_matter_ids(db: Session, user: User) -> list[str]:
    rows = db.execute(
        select(Matter.id)
        .join(MatterMembership, MatterMembership.matter_id == Matter.id)
        .join(
            FirmMembership,
            (FirmMembership.firm_id == Matter.firm_id) & (FirmMembership.user_id == MatterMembership.user_id),
        )
        .where(MatterMembership.user_id == user.id)
    ).all()
    return [r[0] for r in rows] if user.is_active else []
