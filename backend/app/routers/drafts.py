"""Drafts: branches, saving versions, history, compare, restore, export, comments, references."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import docmodel as dm
from .. import storage, vcs
from ..collab import conflict_json, hub, run_on_loop
from ..db import get_db
from ..deps import audit, current_user
from ..models import (
    Branch,
    Citation,
    CollabConflict,
    Comment,
    CommentEvent,
    Document,
    FileVersion,
    Revision,
    User,
)
from ..permissions import require_branch, require_document, require_matter
from ..services import (
    branch_status,
    commit_branch,
    create_branch,
    create_draft,
    edit_block_tx,
    iso,
    notify_head,
    reset_working_copy_tx,
    revision_json,
    user_brief,
    working_blocks,
)

router = APIRouter(prefix="/api", tags=["drafts"])


class NewDraftIn(BaseModel):
    name: str = Field(min_length=1, max_length=300)
    folder_id: str | None = None


@router.post("/matters/{matter_id}/drafts")
def new_draft(matter_id: str, body: NewDraftIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    require_matter(db, user, matter_id, "edit")
    doc = create_draft(db, matter_id=matter_id, name=body.name, content={"blocks": [dm.text_block("")]}, user=user,
                       folder_id=body.folder_id)
    audit(db, user, "draft.create", matter_id=matter_id, document_id=doc.id)
    db.commit()
    return {"id": doc.id, "name": doc.name}


def branch_json(db: Session, b: Branch, include_status: bool = False) -> dict:
    head = db.get(Revision, b.head_revision_id)
    out = {"id": b.id, "name": b.name, "document_id": b.document_id, "protected": b.protected,
           "head": {"id": head.id, "seq": head.seq, "label": f"r{head.seq}", "message": head.message,
                    "created_at": iso(head.created_at), "author": user_brief(db, head.author_id)},
           "created_from_revision_id": b.created_from_revision_id, "created_by": user_brief(db, b.created_by),
           "created_at": iso(b.created_at)}
    if include_status:
        st = branch_status(db, b)
        out["dirty"] = st["dirty"]
    return out


@router.get("/documents/{document_id}/branches")
def list_branches(document_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    doc, _ = require_document(db, user, document_id)
    return [branch_json(db, b) for b in db.scalars(select(Branch).where(Branch.document_id == doc.id)
                                                   .order_by(Branch.created_at))]


class BranchIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    from_revision_id: str


@router.post("/documents/{document_id}/branches")
def new_branch(document_id: str, body: BranchIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    doc, _ = require_document(db, user, document_id, "create_branch")
    rev = db.get(Revision, body.from_revision_id)
    if rev is None or rev.document_id != doc.id:
        raise HTTPException(404, "Saved version not found")
    b = create_branch(db, doc=doc, from_rev=rev, name=body.name, user=user)
    audit(db, user, "branch.create", matter_id=doc.matter_id, document_id=doc.id, branch_id=b.id, revision_id=rev.id)
    db.commit()
    return branch_json(db, b)


@router.get("/branches/{branch_id}")
def get_branch(branch_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    b, doc, acc = require_branch(db, user, branch_id)
    out = branch_json(db, b, include_status=True)
    out["document"] = {"id": doc.id, "name": doc.name, "matter_id": doc.matter_id,
                       "imported_from_version_id": doc.imported_from_version_id}
    out["role"] = acc.role
    out["can_edit"] = acc.can("edit") and not b.protected
    out["capabilities"] = sorted(c for c in ("edit", "commit", "comment", "create_branch", "request_review",
                                             "approve", "merge", "ai_rewrite", "protect_branch") if acc.can(c))
    return out


class ProtectIn(BaseModel):
    protected: bool


@router.patch("/branches/{branch_id}")
def set_protection(branch_id: str, body: ProtectIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    b, doc, _ = require_branch(db, user, branch_id, "protect_branch")
    b.protected = body.protected
    audit(db, user, "branch.protect" if body.protected else "branch.unprotect", matter_id=doc.matter_id,
          document_id=doc.id, branch_id=b.id)
    db.commit()
    run_on_loop(hub.notify_branch, b.id, {"t": "reload", "reason": "Branch protection changed"})
    return branch_json(db, b)


@router.get("/branches/{branch_id}/working")
def get_working(branch_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    b, doc, _ = require_branch(db, user, branch_id)
    st = branch_status(db, b)
    return {"content": st["working"], "dirty": st["dirty"], "head_revision_id": b.head_revision_id}


class CommitIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    idempotency_key: str | None = Field(default=None, max_length=80)


@router.post("/branches/{branch_id}/commit")
def commit(branch_id: str, body: CommitIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Save the live text as an immutable version. Retrying with the same idempotency key
    returns the same revision instead of creating a second one."""
    b, doc, _ = require_branch(db, user, branch_id, "commit")
    rev, created = commit_branch(db, branch=b, doc=doc, user=user, message=body.message,
                                 idempotency_key=body.idempotency_key)
    db.commit()
    if created:
        notify_head(b.id, rev)
    return {"created": created, "revision": revision_json(db, rev)}


class DiscardIn(BaseModel):
    confirm: bool = True


@router.post("/branches/{branch_id}/discard")
def discard(branch_id: str, body: DiscardIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Throw away unsaved collaborative changes: live text returns to the last saved version."""
    b, doc, _ = require_branch(db, user, branch_id, "edit")
    head = db.get(Revision, b.head_revision_id)

    def extra(tx):
        audit(tx, user, "branch.discard_unsaved", matter_id=doc.matter_id, document_id=doc.id, branch_id=b.id,
              revision_id=head.id)

    reset_working_copy_tx(branch_id=b.id, content=head.content, actor_id=user.id, persist_extra=extra)
    return {"ok": True}


class RestoreIn(BaseModel):
    revision_id: str
    message: str | None = Field(default=None, max_length=2000)
    idempotency_key: str | None = Field(default=None, max_length=80)


@router.post("/branches/{branch_id}/restore")
def restore(branch_id: str, body: RestoreIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Restoring old text creates a NEW version after the current head; old versions never change."""
    b, doc, _ = require_branch(db, user, branch_id, "commit")
    if b.protected:
        raise HTTPException(403, "This branch is protected: it changes only through an approved merge.")
    if body.idempotency_key:
        existing = db.scalar(select(Revision).where(Revision.idempotency_key == body.idempotency_key))
        if existing is not None:
            return {"created": False, "revision": revision_json(db, existing)}
    old = db.get(Revision, body.revision_id)
    if old is None or old.document_id != doc.id:
        raise HTTPException(404, "Saved version not found")
    st = branch_status(db, b)
    if st["dirty"]:
        raise HTTPException(409, "This branch has unsaved changes. Save a version (or discard) before restoring.")
    head_id = b.head_revision_id

    def extra(tx):
        br = tx.get(Branch, b.id)
        d = tx.get(Document, doc.id)
        rev = vcs.create_revision(tx, doc=d, branch=br, author=user, content=old.content,
                                  message=body.message or f"Restore text of r{old.seq}", kind="restore",
                                  parents=[head_id], idempotency_key=body.idempotency_key, restored_from_id=old.id)
        vcs.advance_head(tx, br, head_id, rev.id)
        audit(tx, user, "revision.restore", matter_id=doc.matter_id, document_id=doc.id, branch_id=b.id,
              revision_id=rev.id, restored_from=old.id)
        return rev.id

    rev_id = reset_working_copy_tx(branch_id=b.id, content=old.content, actor_id=user.id, persist_extra=extra)
    rev = db.get(Revision, rev_id)
    notify_head(b.id, rev)
    return {"created": True, "revision": revision_json(db, rev)}


@router.get("/documents/{document_id}/revisions")
def list_revisions(document_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    doc, _ = require_document(db, user, document_id)
    revs = db.scalars(select(Revision).where(Revision.document_id == doc.id).order_by(Revision.seq.desc())).all()
    heads = {b.head_revision_id: b.name for b in db.scalars(select(Branch).where(Branch.document_id == doc.id))}
    out = []
    for r in revs:
        j = revision_json(db, r)
        j["head_of"] = [name for rid, name in heads.items() if rid == r.id]
        out.append(j)
    return out


@router.get("/revisions/{revision_id}")
def get_revision(revision_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    r = db.get(Revision, revision_id)
    if r is None:
        raise HTTPException(404, "Not found")
    require_document(db, user, r.document_id)
    return revision_json(db, r, with_content=True)


@router.get("/documents/{document_id}/compare")
def compare(document_id: str, from_: str = Query(alias="from"), to: str = Query(...),
            user: User = Depends(current_user), db: Session = Depends(get_db)):
    """`from`/`to` are revision ids, or `working:<branch_id>` for unsaved live text."""
    doc, _ = require_document(db, user, document_id)

    def load(ref: str):
        if ref.startswith("working:"):
            b = db.get(Branch, ref.split(":", 1)[1])
            if b is None or b.document_id != doc.id:
                raise HTTPException(404, "Not found")
            return working_blocks(b.id), {"label": f"{b.name} (unsaved)"}
        r = db.get(Revision, ref)
        if r is None or r.document_id != doc.id:
            raise HTTPException(404, "Not found")
        return r.content, revision_json(db, r)

    a, ameta = load(from_)
    b, bmeta = load(to)
    rows = vcs.diff_contents(a, b)
    return {"from": ameta, "to": bmeta, "rows": rows,
            "summary": {op: sum(1 for r in rows if r["op"] == op) for op in
                        ("added", "removed", "modified", "moved", "moved_modified", "unchanged")}}


def _docx_response(content: dict, filename: str) -> Response:
    return Response(dm.export_docx(content), media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Cache-Control": "no-store", "Content-Disposition": f'attachment; filename="{filename}"'})


@router.get("/revisions/{revision_id}/export.docx")
def export_revision(revision_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    r = db.get(Revision, revision_id)
    if r is None:
        raise HTTPException(404, "Not found")
    doc, _ = require_document(db, user, r.document_id, "download")
    audit(db, user, "revision.export", matter_id=doc.matter_id, document_id=doc.id, revision_id=r.id)
    db.commit()
    safe = "".join(ch if ch.isalnum() or ch in " -_" else "_" for ch in doc.name)[:80]
    return _docx_response(r.content, f"{safe} r{r.seq}.docx")


# ------------------------------------------------------------------ comments
def anchor_status(comment: Comment, content: dict, original: dict | None) -> dict:
    """Where is the comment now? Never re-attach to different text."""
    blocks = content["blocks"]
    idx = next((i for i, b in enumerate(blocks) if b["id"] == comment.block_id), None)
    if idx is None:
        return {"state": "unresolved", "label": "Location unresolved — the commented paragraph was deleted"}
    text = dm.block_text(blocks[idx])
    moved = False
    if original is not None:
        oidx = next((i for i, b in enumerate(original["blocks"]) if b["id"] == comment.block_id), None)
        if oidx is not None:
            def neighbours(bl, i):
                return (bl[i - 1]["id"] if i > 0 else None, bl[i + 1]["id"] if i + 1 < len(bl) else None)
            moved = neighbours(original["blocks"], oidx) != neighbours(blocks, idx) and \
                not (set(neighbours(original["blocks"], oidx)) & set(neighbours(blocks, idx)))
    if comment.quote and comment.quote not in text:
        return {"state": "needs_review", "label": "Text changed — the quoted passage is no longer in this paragraph",
                "block_index": idx}
    if moved:
        return {"state": "moved", "label": "Moved with its paragraph", "block_index": idx}
    return {"state": "anchored", "label": "Anchored", "block_index": idx}


def comment_json(db: Session, c: Comment, content: dict | None, original_cache: dict) -> dict:
    events = db.scalars(select(CommentEvent).where(CommentEvent.comment_id == c.id).order_by(CommentEvent.created_at))
    if c.revision_id not in original_cache:
        r = db.get(Revision, c.revision_id)
        original_cache[c.revision_id] = r.content if r else None
    out = {"id": c.id, "branch_id": c.branch_id, "revision_id": c.revision_id, "block_id": c.block_id,
           "quote": c.quote, "body": c.body, "author": user_brief(db, c.author_id), "status": c.status,
           "created_at": iso(c.created_at), "resolved_by": user_brief(db, c.resolved_by),
           "resolved_at": iso(c.resolved_at), "origin_comment_id": c.origin_comment_id,
           "events": [{"action": e.action, "body": e.body, "user": user_brief(db, e.user_id), "at": iso(e.created_at)}
                      for e in events]}
    if content is not None:
        out["anchor"] = anchor_status(c, content, original_cache[c.revision_id])
    return out


@router.get("/branches/{branch_id}/comments")
def list_comments(branch_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    b, _, _ = require_branch(db, user, branch_id)
    content = working_blocks(b.id)
    cache: dict = {}
    return [comment_json(db, c, content, cache) for c in
            db.scalars(select(Comment).where(Comment.branch_id == b.id).order_by(Comment.created_at))]


class CommentIn(BaseModel):
    block_id: str = Field(min_length=1, max_length=64)
    quote: str = Field(default="", max_length=5000)
    body: str = Field(min_length=1, max_length=5000)


@router.post("/branches/{branch_id}/comments")
def add_comment(branch_id: str, body: CommentIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    b, doc, _ = require_branch(db, user, branch_id, "comment")
    content = working_blocks(b.id)
    blk = dm.block_map(content).get(body.block_id)
    if blk is None:
        raise HTTPException(409, "That paragraph is not in the current draft")
    if body.quote and body.quote not in dm.block_text(blk):
        raise HTTPException(409, "The selected text is not in that paragraph any more")
    c = Comment(document_id=doc.id, branch_id=b.id, revision_id=b.head_revision_id, block_id=body.block_id,
                quote=body.quote, body=body.body, author_id=user.id)
    db.add(c)
    db.flush()
    audit(db, user, "comment.create", matter_id=doc.matter_id, document_id=doc.id, branch_id=b.id,
          revision_id=b.head_revision_id, comment_id=c.id, block_id=body.block_id)
    db.commit()
    run_on_loop(hub.notify_branch, b.id, {"t": "comments"})
    return comment_json(db, c, content, {})


class CommentActionIn(BaseModel):
    body: str = Field(default="", max_length=5000)


def _comment_action(db: Session, user: User, comment_id: str, action: str, body: str) -> dict:
    c = db.get(Comment, comment_id)
    if c is None:
        raise HTTPException(404, "Not found")
    b, doc, _ = require_branch(db, user, c.branch_id, "comment")
    if action == "reply" and not body.strip():
        raise HTTPException(422, "Reply text is required")
    if action == "resolve":
        c.status, c.resolved_by, c.resolved_at = "resolved", user.id, datetime.now(timezone.utc)
    elif action == "reopen":
        c.status, c.resolved_by, c.resolved_at = "open", None, None
    db.add(CommentEvent(comment_id=c.id, user_id=user.id, action=action, body=body))
    audit(db, user, f"comment.{action}", matter_id=doc.matter_id, document_id=doc.id, branch_id=b.id, comment_id=c.id)
    db.commit()
    run_on_loop(hub.notify_branch, b.id, {"t": "comments"})
    return comment_json(db, c, working_blocks(b.id), {})


@router.post("/comments/{comment_id}/reply")
def reply_comment(comment_id: str, body: CommentActionIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return _comment_action(db, user, comment_id, "reply", body.body)


@router.post("/comments/{comment_id}/resolve")
def resolve_comment(comment_id: str, body: CommentActionIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return _comment_action(db, user, comment_id, "resolve", body.body)


@router.post("/comments/{comment_id}/reopen")
def reopen_comment(comment_id: str, body: CommentActionIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return _comment_action(db, user, comment_id, "reopen", body.body)


# ------------------------------------------------------------------ references (citations + comments)
def source_label(db: Session, fv: FileVersion | None) -> dict:
    if fv is None:
        return {"state": "unavailable", "label": "Source unavailable"}
    if not storage.blob_exists(fv):
        return {"state": "unavailable", "label": "Source unavailable"}
    if fv.status == "older":
        return {"state": "older", "label": f"Older version (v{fv.version_no}) — a later version exists"}
    return {"state": "current", "label": f"Current source version (v{fv.version_no})"}


@router.get("/branches/{branch_id}/references")
def references(branch_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """For every citation and comment: does it still point at the same text, and is its source
    the latest version? Never silently re-points to a newer source."""
    b, doc, _ = require_branch(db, user, branch_id)
    content = working_blocks(b.id)
    bm = dm.block_map(content)
    cits = []
    for c in db.scalars(select(Citation).where(Citation.document_id == doc.id)):
        fv = db.get(FileVersion, c.file_version_id)
        src = source_label(db, fv)
        blk = bm.get(c.block_id)
        if blk is None:
            draft_state = {"state": "unresolved", "label": "Draft paragraph deleted"}
        elif dm.block_text(blk) == c.quote:
            draft_state = {"state": "same", "label": "Draft text still matches the source"}
        else:
            draft_state = {"state": "edited", "label": "Draft paragraph edited since import — check against source"}
        later = None
        if fv is not None and fv.status == "older":
            newest = db.scalar(select(FileVersion).where(FileVersion.document_id == fv.document_id,
                                                         FileVersion.status == "current"))
            if newest is not None:
                try:
                    texts = [p["text"] for p in storage.read_paragraphs(newest)]
                    later = {"version_id": newest.id, "version_no": newest.version_no,
                             "state": "unchanged" if c.quote in texts else "changed",
                             "label": ("Same text in the later version" if c.quote in texts
                                       else "Not found in the later version — needs another review")}
                except storage.SourceUnavailable:
                    later = {"state": "unavailable", "label": "Later version unavailable"}
        needs_review = draft_state["state"] != "same" or src["state"] != "current" or (later or {}).get("state") == "changed"
        cits.append({"id": c.id, "block_id": c.block_id, "quote": c.quote, "file_version_id": c.file_version_id,
                     "paragraph_index": c.paragraph_index, "source": src, "draft": draft_state, "later_version": later,
                     "needs_review": needs_review,
                     "source_document": {"id": fv.document_id, "filename": fv.original_filename} if fv else None})
    cache: dict = {}
    comments = [comment_json(db, c, content, cache) for c in
                db.scalars(select(Comment).where(Comment.branch_id == b.id).order_by(Comment.created_at))]
    return {"citations": cits, "comments": comments,
            "summary": {"citations_needing_review": sum(1 for c in cits if c["needs_review"]),
                        "comments_unresolved_location": sum(1 for c in comments if c["anchor"]["state"] == "unresolved"),
                        "comments_needing_review": sum(1 for c in comments if c["anchor"]["state"] == "needs_review")}}


# ------------------------------------------------------------------ collaboration conflicts
@router.get("/branches/{branch_id}/conflicts")
def list_conflicts(branch_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    b, _, _ = require_branch(db, user, branch_id)
    return [conflict_json(c) for c in db.scalars(select(CollabConflict).where(CollabConflict.branch_id == b.id)
                                                 .order_by(CollabConflict.created_at.desc()))]


class ResolveConflictIn(BaseModel):
    text: str = Field(max_length=20000)
    choice: str = Field(default="custom", max_length=40)


@router.post("/conflicts/{conflict_id}/resolve")
def resolve_conflict(conflict_id: str, body: ResolveConflictIn, user: User = Depends(current_user),
                     db: Session = Depends(get_db)):
    c = db.get(CollabConflict, conflict_id)
    if c is None:
        raise HTTPException(404, "Not found")
    b, doc, _ = require_branch(db, user, c.branch_id, "edit")
    if b.protected:
        raise HTTPException(403, "Protected branch")
    if c.status != "open":
        return conflict_json(c)

    def extra(tx):
        cc = tx.get(CollabConflict, c.id)
        cc.status, cc.resolution, cc.resolved_by = "resolved", f"{body.choice}: {body.text}", user.id
        cc.resolved_at = datetime.now(timezone.utc)
        audit(tx, user, "collab.conflict_resolved", matter_id=doc.matter_id, document_id=doc.id, branch_id=b.id,
              conflict_id=c.id, choice=body.choice)

    edit_block_tx(branch_id=b.id, block_id=c.block_id, runs=[{"text": body.text, "marks": []}], actor_id=user.id,
                  persist_extra=extra)
    db.refresh(c)
    run_on_loop(hub.notify_branch, b.id, {"t": "conflict_resolved", "conflict": conflict_json(c)})
    return conflict_json(c)
