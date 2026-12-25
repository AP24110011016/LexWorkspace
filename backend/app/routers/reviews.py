"""Review requests, merge previews, conflict resolution, exact-version approval and atomic merge.

State machine: draft → in_review → (changes_requested → in_review)* → approved → merged
An Approval stores (source head, target head, base, merged-text hash). It is valid only while all
four still match; any change invalidates it (kept in history) and the review returns to in_review.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import docmodel as dm
from .. import vcs
from ..collab import hub, run_on_loop
from ..config import settings
from ..db import get_db
from ..deps import audit, current_user
from ..models import (
    Approval,
    Branch,
    Comment,
    Document,
    MergePreview,
    MergeRecord,
    Revision,
    ReviewEvent,
    ReviewRequest,
    User,
)
from ..permissions import matter_access, require_document, require_matter
from ..services import branch_status, iso, reset_working_copy_tx, revision_json, user_brief

router = APIRouter(prefix="/api", tags=["reviews"])

STATUS_LABEL = {"draft": "Draft", "in_review": "In Review", "changes_requested": "Changes Requested",
                "approved": "Approved", "merged": "Merged", "closed": "Closed"}


def _now():
    return datetime.now(timezone.utc)


def _event(db: Session, review: ReviewRequest, user: User | None, action: str, body: str = "", **data) -> None:
    db.add(ReviewEvent(review_id=review.id, user_id=user.id if user else None, action=action, body=body, data=data))
    review.updated_at = _now()


def _load(db: Session, user: User, review_id: str, capability: str = "read"):
    r = db.get(ReviewRequest, review_id)
    if r is None:
        raise HTTPException(404, "Not found")
    doc, acc = require_document(db, user, r.document_id, capability)
    return r, doc, acc


# ------------------------------------------------------------------ merge computation
def compute_merge(db: Session, doc: Document, source: Branch, target: Branch, resolutions: dict | None = None):
    parents = vcs.parent_map(db, doc.id)
    try:
        base_id = vcs.merge_base_of(parents, target.head_revision_id, source.head_revision_id)
    except vcs.MergeError as e:
        raise HTTPException(409, str(e))
    base = db.get(Revision, base_id)
    src = db.get(Revision, source.head_revision_id)
    tgt = db.get(Revision, target.head_revision_id)
    order_choice = (resolutions or {}).get("order", {}).get("choice", "target")
    m = vcs.three_way_merge(base.content, tgt.content, src.content, order_choice=order_choice)
    return base, src, tgt, m


def finalize(m: dict, resolutions: dict) -> tuple[dict | None, str | None]:
    try:
        content = vcs.apply_resolutions(m, resolutions)
    except vcs.MergeError:
        return None, None
    return content, dm.content_hash(content)


def preview_is_fresh(db: Session, p: MergePreview) -> bool:
    s, t = db.get(Branch, p.source_branch_id), db.get(Branch, p.target_branch_id)
    return p.status == "open" and s.head_revision_id == p.source_rev_id and t.head_revision_id == p.target_rev_id


def refresh_state(db: Session, review: ReviewRequest) -> None:
    """Invalidate approvals/previews that no longer describe the current branches."""
    if review.status in ("merged", "closed"):
        return
    source, target = db.get(Branch, review.source_branch_id), db.get(Branch, review.target_branch_id)
    for a in db.scalars(select(Approval).where(Approval.review_id == review.id, Approval.status == "valid")):
        p = db.get(MergePreview, a.preview_id)
        reason = None
        if source.head_revision_id != a.source_rev_id:
            reason = f"Source branch '{source.name}' changed after approval"
        elif target.head_revision_id != a.target_rev_id:
            reason = f"Target branch '{target.name}' changed after approval"
        elif p is None or p.merged_hash != a.merged_hash:
            reason = "The combined wording changed after approval"
        elif p.status != "open":
            reason = "The approved preview was replaced"
        if reason:
            a.status, a.invalidated_reason = "invalidated", reason
            _event(db, review, None, "approval_invalidated", reason, approval_id=a.id)
            if review.status == "approved":
                review.status = "in_review"


def preview_json(db: Session, p: MergePreview) -> dict:
    base, src, tgt = (db.get(Revision, x) for x in (p.base_rev_id, p.source_rev_id, p.target_rev_id))
    fresh = preview_is_fresh(db, p)
    unresolved = [c["id"] for c in p.result["conflicts"] if c["id"] not in p.resolutions]
    if p.result.get("order_conflict") and "order" not in p.resolutions:
        unresolved.append("order")
    comments_by_block: dict[str, list] = {}
    for c in db.scalars(select(Comment).where(Comment.branch_id.in_([p.source_branch_id, p.target_branch_id]),
                                              Comment.status == "open")):
        comments_by_block.setdefault(c.block_id, []).append({"id": c.id, "body": c.body, "quote": c.quote,
                                                             "author": user_brief(db, c.author_id)})
    conflicts = []
    for c in p.result["conflicts"]:
        conflicts.append({
            "id": c["id"], "block_id": c["block_id"], "kind": c["kind"],
            "base": dm.block_text(c["base"]) if c.get("base") else None,
            "target": dm.block_text(c["target"]) if c.get("target") else None,
            "source": dm.block_text(c["source"]) if c.get("source") else None,
            "resolution": p.resolutions.get(c["id"]),
            "open_comments": comments_by_block.get(c["block_id"], []),
        })
    return {
        "id": p.id, "status": p.status, "fresh": fresh,
        "stale_reason": None if fresh else ("A branch changed after this preview was made — generate a new preview"
                                            if p.status == "open" else f"Preview {p.status}"),
        "base": revision_json(db, base), "source": revision_json(db, src), "target": revision_json(db, tgt),
        "rows": p.result["rows"], "conflicts": conflicts, "order_conflict": p.result.get("order_conflict", False),
        "order_resolution": p.resolutions.get("order"), "unresolved": unresolved,
        "merged_hash": p.merged_hash,
        "merged_blocks": [{"id": b["id"], "type": b["type"], "text": dm.block_text(b)}
                          for b in (p.merged_content or {}).get("blocks", [])],
        "created_by": user_brief(db, p.created_by), "created_at": iso(p.created_at),
    }


def review_json(db: Session, r: ReviewRequest, acc) -> dict:
    source, target = db.get(Branch, r.source_branch_id), db.get(Branch, r.target_branch_id)
    p = db.get(MergePreview, r.current_preview_id) if r.current_preview_id else None
    approvals = db.scalars(select(Approval).where(Approval.review_id == r.id).order_by(Approval.created_at)).all()
    events = db.scalars(select(ReviewEvent).where(ReviewEvent.review_id == r.id).order_by(ReviewEvent.created_at)).all()
    merge = db.scalar(select(MergeRecord).where(MergeRecord.review_id == r.id))
    return {
        "id": r.id, "title": r.title, "description": r.description, "status": r.status,
        "status_label": STATUS_LABEL[r.status], "document_id": r.document_id,
        "source": {"id": source.id, "name": source.name, "head": revision_json(db, db.get(Revision, source.head_revision_id))},
        "target": {"id": target.id, "name": target.name, "protected": target.protected,
                   "head": revision_json(db, db.get(Revision, target.head_revision_id))},
        "reviewers": [user_brief(db, uid) for uid in r.reviewer_ids or []],
        "created_by": user_brief(db, r.created_by), "created_at": iso(r.created_at), "updated_at": iso(r.updated_at),
        "preview": preview_json(db, p) if p else None,
        "approvals": [{"id": a.id, "approver": user_brief(db, a.approver_id), "status": a.status,
                       "invalidated_reason": a.invalidated_reason, "preview_id": a.preview_id,
                       "source_rev": revision_json(db, db.get(Revision, a.source_rev_id)),
                       "target_rev": revision_json(db, db.get(Revision, a.target_rev_id)),
                       "base_rev_id": a.base_rev_id, "merged_hash": a.merged_hash, "created_at": iso(a.created_at)}
                      for a in approvals],
        "events": [{"action": e.action, "body": e.body, "data": e.data, "user": user_brief(db, e.user_id),
                    "at": iso(e.created_at)} for e in events],
        "merge": ({"id": merge.id, "merge_revision": revision_json(db, db.get(Revision, merge.merge_revision_id)),
                   "base_rev_id": merge.base_rev_id, "source_rev_id": merge.source_rev_id,
                   "target_rev_id": merge.target_rev_id, "approval_id": merge.approval_id,
                   "merged_by": user_brief(db, merge.merged_by), "created_at": iso(merge.created_at)} if merge else None),
        "my_role": acc.role,
        "can": {k: acc.can(k) for k in ("review", "approve", "merge", "request_review", "edit")},
    }


# ------------------------------------------------------------------ endpoints
class ReviewIn(BaseModel):
    source_branch_id: str
    target_branch_id: str
    title: str = Field(min_length=1, max_length=300)
    description: str = Field(default="", max_length=5000)
    reviewer_ids: list[str] = Field(default_factory=list)
    submit: bool = True


@router.post("/documents/{document_id}/reviews")
def create_review(document_id: str, body: ReviewIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    doc, acc = require_document(db, user, document_id, "request_review")
    s, t = db.get(Branch, body.source_branch_id), db.get(Branch, body.target_branch_id)
    if s is None or t is None or s.document_id != doc.id or t.document_id != doc.id:
        raise HTTPException(404, "Branch not found")
    if s.id == t.id:
        raise HTTPException(422, "Choose two different branches")
    for uid in body.reviewer_ids:
        u = db.get(User, uid)
        if u is None or matter_access(db, u, doc.matter_id) is None:
            raise HTTPException(422, "Reviewers must be members of this case")
    r = ReviewRequest(document_id=doc.id, source_branch_id=s.id, target_branch_id=t.id, title=body.title,
                      description=body.description, reviewer_ids=body.reviewer_ids,
                      status="in_review" if body.submit else "draft", created_by=user.id)
    db.add(r)
    db.flush()
    _event(db, r, user, "created", body.description, source_rev=s.head_revision_id, target_rev=t.head_revision_id)
    if body.submit:
        _event(db, r, user, "submitted", source_rev=s.head_revision_id)
    audit(db, user, "review.create", matter_id=doc.matter_id, document_id=doc.id, branch_id=s.id, review_id=r.id)
    db.commit()
    return review_json(db, r, acc)


@router.get("/documents/{document_id}/reviews")
def list_reviews(document_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    doc, acc = require_document(db, user, document_id)
    out = []
    for r in db.scalars(select(ReviewRequest).where(ReviewRequest.document_id == doc.id)
                        .order_by(ReviewRequest.updated_at.desc())):
        refresh_state(db, r)
        out.append({"id": r.id, "title": r.title, "status": r.status, "status_label": STATUS_LABEL[r.status],
                    "source_branch_id": r.source_branch_id, "target_branch_id": r.target_branch_id,
                    "updated_at": iso(r.updated_at)})
    db.commit()
    return out


@router.get("/matters/{matter_id}/reviews")
def matter_reviews(matter_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    require_matter(db, user, matter_id)
    out = []
    for r in db.scalars(select(ReviewRequest).join(Document, Document.id == ReviewRequest.document_id)
                        .where(Document.matter_id == matter_id).order_by(ReviewRequest.updated_at.desc())):
        refresh_state(db, r)
        s, t = db.get(Branch, r.source_branch_id), db.get(Branch, r.target_branch_id)
        out.append({"id": r.id, "title": r.title, "status": r.status, "status_label": STATUS_LABEL[r.status],
                    "document_id": r.document_id, "document_name": db.get(Document, r.document_id).name,
                    "source": s.name, "target": t.name, "updated_at": iso(r.updated_at),
                    "created_by": user_brief(db, r.created_by)})
    db.commit()
    return out


@router.get("/reviews/{review_id}")
def get_review(review_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    r, doc, acc = _load(db, user, review_id)
    refresh_state(db, r)
    db.commit()
    out = review_json(db, r, acc)
    tgt = db.get(Branch, r.target_branch_id)
    out["target"]["dirty"] = branch_status(db, tgt)["dirty"] if r.status not in ("merged", "closed") else False
    return out


class NoteIn(BaseModel):
    body: str = Field(default="", max_length=5000)


@router.post("/reviews/{review_id}/submit")
def submit(review_id: str, body: NoteIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    r, doc, acc = _load(db, user, review_id, "request_review")
    if r.status not in ("draft", "changes_requested"):
        raise HTTPException(409, f"Cannot submit a review that is {STATUS_LABEL[r.status]}")
    action = "resubmitted" if r.status == "changes_requested" else "submitted"
    r.status = "in_review"
    _event(db, r, user, action, body.body,
           source_rev=db.get(Branch, r.source_branch_id).head_revision_id)
    audit(db, user, "review.submit", matter_id=doc.matter_id, document_id=doc.id, review_id=r.id)
    db.commit()
    return review_json(db, r, acc)


@router.post("/reviews/{review_id}/comment")
def review_comment(review_id: str, body: NoteIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    r, doc, acc = _load(db, user, review_id, "review")
    if not body.body.strip():
        raise HTTPException(422, "Comment text is required")
    _event(db, r, user, "comment", body.body)
    audit(db, user, "review.comment", matter_id=doc.matter_id, document_id=doc.id, review_id=r.id)
    db.commit()
    return review_json(db, r, acc)


@router.post("/reviews/{review_id}/request-changes")
def request_changes(review_id: str, body: NoteIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    r, doc, acc = _load(db, user, review_id, "review")
    if r.status not in ("in_review", "approved"):
        raise HTTPException(409, f"Cannot request changes on a review that is {STATUS_LABEL[r.status]}")
    for a in db.scalars(select(Approval).where(Approval.review_id == r.id, Approval.status == "valid")):
        a.status, a.invalidated_reason = "invalidated", "Changes were requested"
    r.status = "changes_requested"
    _event(db, r, user, "changes_requested", body.body)
    audit(db, user, "review.request_changes", matter_id=doc.matter_id, document_id=doc.id, review_id=r.id)
    db.commit()
    return review_json(db, r, acc)


@router.post("/reviews/{review_id}/preview")
def make_preview(review_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Compute a fresh three-way merge for the CURRENT heads. Older previews are superseded."""
    r, doc, acc = _load(db, user, review_id, "review")
    if r.status in ("merged", "closed"):
        raise HTTPException(409, f"Review is {STATUS_LABEL[r.status]}")
    s, t = db.get(Branch, r.source_branch_id), db.get(Branch, r.target_branch_id)
    base, src, tgt, m = compute_merge(db, doc, s, t)
    if r.current_preview_id:
        old = db.get(MergePreview, r.current_preview_id)
        if old and old.status == "open":
            old.status = "superseded"
    merged, h = finalize(m, {})
    p = MergePreview(review_id=r.id, document_id=doc.id, source_branch_id=s.id, target_branch_id=t.id,
                     source_rev_id=src.id, target_rev_id=tgt.id, base_rev_id=base.id, result=m, resolutions={},
                     merged_content=merged, merged_hash=h, created_by=user.id)
    db.add(p)
    db.flush()
    r.current_preview_id = p.id
    refresh_state(db, r)
    _event(db, r, user, "preview", f"Preview: base r{base.seq}, {t.name} r{tgt.seq}, {s.name} r{src.seq}, "
                                   f"{len(m['conflicts'])} conflict(s)", preview_id=p.id, base_rev=base.id,
           source_rev=src.id, target_rev=tgt.id)
    audit(db, user, "merge.preview", matter_id=doc.matter_id, document_id=doc.id, review_id=r.id, preview_id=p.id,
          base=base.id, source=src.id, target=tgt.id, conflicts=len(m["conflicts"]))
    db.commit()
    return review_json(db, r, acc)


class ResolveIn(BaseModel):
    conflict_id: str
    choice: str = Field(pattern=r"^(target|source|both|custom|delete)$")
    text: str | None = Field(default=None, max_length=20000)
    reason: str = Field(min_length=3, max_length=2000)


@router.post("/previews/{preview_id}/resolve")
def resolve(preview_id: str, body: ResolveIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    p = db.get(MergePreview, preview_id)
    if p is None:
        raise HTTPException(404, "Not found")
    r, doc, acc = _load(db, user, p.review_id, "edit")
    if not preview_is_fresh(db, p):
        raise HTTPException(409, "This preview is out of date — a branch changed. Generate a new preview.")
    ids = {c["id"] for c in p.result["conflicts"]} | ({"order"} if p.result.get("order_conflict") else set())
    if body.conflict_id not in ids:
        raise HTTPException(404, "Conflict not found")
    if body.conflict_id == "order" and body.choice not in ("target", "source"):
        raise HTTPException(422, "Paragraph order can follow the target or the source branch")
    if body.choice == "custom" and not (body.text or "").strip():
        raise HTTPException(422, "Enter the wording to use")
    res = dict(p.resolutions)
    res[body.conflict_id] = {"choice": body.choice, "text": body.text, "reason": body.reason,
                             "by": user.id, "by_name": user.name, "at": _now().isoformat()}
    m = p.result
    if body.conflict_id == "order":
        _, _, _, m = compute_merge(db, doc, db.get(Branch, p.source_branch_id), db.get(Branch, p.target_branch_id), res)
        p.result = m
    p.resolutions = res
    p.merged_content, p.merged_hash = finalize(m, res)
    refresh_state(db, r)  # a changed combined text invalidates an existing approval
    _event(db, r, user, "conflict_resolved", body.reason, conflict_id=body.conflict_id, choice=body.choice,
           preview_id=p.id)
    audit(db, user, "merge.resolve", matter_id=doc.matter_id, document_id=doc.id, review_id=r.id, preview_id=p.id,
          conflict_id=body.conflict_id, choice=body.choice)
    db.commit()
    return review_json(db, r, acc)


class ApproveIn(BaseModel):
    preview_id: str
    note: str = Field(default="", max_length=2000)


@router.post("/reviews/{review_id}/approve")
def approve(review_id: str, body: ApproveIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Partner approval of EXACTLY: source head, target head, base and the combined-text hash."""
    r, doc, acc = _load(db, user, review_id, "approve")  # only partners with current case access
    refresh_state(db, r)
    existing = db.scalar(select(Approval).where(Approval.review_id == r.id, Approval.preview_id == body.preview_id,
                                                Approval.approver_id == user.id))
    if existing is not None:  # same approval sent twice: no second effect
        if existing.status != "valid":
            raise HTTPException(409, f"This approval is no longer valid: {existing.invalidated_reason}. "
                                     "Generate a new preview and approve again.")
        db.commit()
        return review_json(db, r, acc)
    if r.status not in ("in_review", "approved"):
        raise HTTPException(409, f"Cannot approve a review that is {STATUS_LABEL[r.status]}")
    p = db.get(MergePreview, body.preview_id)
    if p is None or p.review_id != r.id or p.id != r.current_preview_id:
        raise HTTPException(409, "Approve the current merge preview")
    if not preview_is_fresh(db, p):
        raise HTTPException(409, "A branch changed after this preview was made. Generate a new preview first.")
    if p.merged_hash is None:
        raise HTTPException(409, "Resolve all conflicts before approving")
    a = Approval(review_id=r.id, preview_id=p.id, approver_id=user.id, source_rev_id=p.source_rev_id,
                 target_rev_id=p.target_rev_id, base_rev_id=p.base_rev_id, merged_hash=p.merged_hash)
    db.add(a)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        return review_json(db, db.get(ReviewRequest, review_id), acc)
    r.status = "approved"
    _event(db, r, user, "approved", body.note, approval_id=a.id, preview_id=p.id, source_rev=p.source_rev_id,
           target_rev=p.target_rev_id, merged_hash=p.merged_hash)
    audit(db, user, "review.approve", matter_id=doc.matter_id, document_id=doc.id, review_id=r.id, approval_id=a.id,
          source=p.source_rev_id, target=p.target_rev_id, merged_hash=p.merged_hash)
    db.commit()
    return review_json(db, r, acc)


class MergeIn(BaseModel):
    idempotency_key: str | None = Field(default=None, max_length=80)


@router.post("/reviews/{review_id}/merge")
def merge(review_id: str, body: MergeIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    r, doc, acc = _load(db, user, review_id, "merge")
    done = db.scalar(select(MergeRecord).where(MergeRecord.review_id == r.id))
    if done is not None:  # repeated merge request: return the existing result, do nothing twice
        return {"already_merged": True, "review": review_json(db, r, acc)}
    refresh_state(db, r)
    db.commit()
    if r.status != "approved":
        raise HTTPException(409, "This review has no valid approval for the current drafts. "
                                 "Generate a new preview and obtain partner approval.")
    a = db.scalar(select(Approval).where(Approval.review_id == r.id, Approval.status == "valid")
                  .order_by(Approval.created_at.desc()))
    p = db.get(MergePreview, a.preview_id)
    approver = db.get(User, a.approver_id)
    appr_acc = matter_access(db, approver, doc.matter_id)
    if appr_acc is None or not appr_acc.can("approve"):
        raise HTTPException(409, "The approving partner no longer has partner access to this case. Approve again.")
    source, target = db.get(Branch, r.source_branch_id), db.get(Branch, r.target_branch_id)
    # Recompute from the immutable revisions: the bytes we merge must hash to what was approved.
    base, src, tgt, m = compute_merge(db, doc, source, target, p.resolutions)
    content, h = finalize(m, p.resolutions)
    if (base.id, src.id, tgt.id) != (a.base_rev_id, a.source_rev_id, a.target_rev_id) or h != a.merged_hash:
        raise HTTPException(409, "The drafts no longer match what was approved. Generate a new preview.")
    if branch_status(db, target)["dirty"]:
        raise HTTPException(409, f"Branch '{target.name}' has unsaved live edits. Save or discard them before merging.")

    def persist_all(tx: Session):
        # Everything below commits together with the target's live-text update, or not at all.
        tb = tx.scalar(select(Branch).where(Branch.id == target.id).with_for_update())
        if tb.head_revision_id != a.target_rev_id:
            raise HTTPException(409, "Target branch changed during merge")
        rr = tx.scalar(select(ReviewRequest).where(ReviewRequest.id == r.id).with_for_update())
        if tx.scalar(select(MergeRecord.id).where(MergeRecord.review_id == r.id)):
            raise HTTPException(409, "Already merged")
        d = tx.get(Document, doc.id)
        sb = tx.get(Branch, source.id)
        rev = vcs.create_revision(
            tx, doc=d, branch=tb, author=user, content=content, kind="merge",
            message=f"Merge '{sb.name}' r{src.seq} into '{tb.name}' r{tgt.seq} (base r{base.seq}) — {rr.title}",
            parents=[tgt.id, src.id], idempotency_key=body.idempotency_key)
        vcs.advance_head(tx, tb, tgt.id, rev.id)
        tx.add(MergeRecord(review_id=rr.id, preview_id=p.id, approval_id=a.id, merge_revision_id=rev.id,
                           source_rev_id=src.id, target_rev_id=tgt.id, base_rev_id=base.id,
                           resolutions=p.resolutions, merged_by=user.id))
        ta = tx.get(Approval, a.id)
        ta.status = "used"
        tx.get(MergePreview, p.id).status = "used"
        rr.status = "merged"
        rr.updated_at = _now()
        tx.add(ReviewEvent(review_id=rr.id, user_id=user.id, action="merged",
                           body=f"Merged as r{rev.seq}", data={"merge_revision": rev.id, "base_rev": base.id}))
        # Keep open comments: copy them onto the target branch (their block ids survive the merge).
        merged_ids = {b["id"] for b in content["blocks"]}
        for c in tx.scalars(select(Comment).where(Comment.branch_id == sb.id, Comment.status == "open")):
            if not tx.scalar(select(Comment.id).where(Comment.branch_id == tb.id, Comment.origin_comment_id == c.id)):
                tx.add(Comment(document_id=d.id, branch_id=tb.id, revision_id=rev.id, block_id=c.block_id,
                               quote=c.quote if c.block_id in merged_ids else c.quote, body=c.body,
                               author_id=c.author_id, origin_comment_id=c.id))
        audit(tx, user, "merge.commit", matter_id=d.matter_id, document_id=d.id, branch_id=tb.id, revision_id=rev.id,
              review_id=rr.id, approval_id=a.id, base=base.id, source=src.id, target=tgt.id)
        tx.flush()
        if settings.crash_point == "merge_before_commit":
            os._exit(17)  # test hook: simulate the server dying mid-merge (transaction never commits)
        return rev.id

    try:
        reset_working_copy_tx(branch_id=target.id, content=content, actor_id=user.id, persist_extra=persist_all)
    except IntegrityError:
        db.rollback()
        if db.scalar(select(MergeRecord).where(MergeRecord.review_id == r.id)):
            return {"already_merged": True, "review": review_json(db, db.get(ReviewRequest, r.id), acc)}
        raise
    db.expire_all()
    rr = db.get(ReviewRequest, r.id)
    run_on_loop(hub.notify_branch, target.id, {"t": "head", "head_revision_id": db.get(Branch, target.id).head_revision_id})
    return {"already_merged": False, "review": review_json(db, rr, acc)}


@router.post("/reviews/{review_id}/close")
def close_review(review_id: str, body: NoteIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    r, doc, acc = _load(db, user, review_id, "request_review")
    if r.status == "merged":
        raise HTTPException(409, "Already merged")
    r.status = "closed"
    for a in db.scalars(select(Approval).where(Approval.review_id == r.id, Approval.status == "valid")):
        a.status, a.invalidated_reason = "invalidated", "Review closed"
    _event(db, r, user, "closed", body.body)
    audit(db, user, "review.close", matter_id=doc.matter_id, document_id=doc.id, review_id=r.id)
    db.commit()
    return review_json(db, r, acc)
