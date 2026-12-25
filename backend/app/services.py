"""Draft/branch operations shared by routers, seed and tests."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import docmodel as dm
from . import vcs, ydoc
from .collab import hub, persist_server_update, run_on_loop
from .db import SessionLocal
from .deps import audit
from .models import (
    Branch,
    Citation,
    Document,
    FileVersion,
    Revision,
    User,
    WorkingCopy,
)


def iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def user_brief(db: Session, user_id: str | None) -> dict | None:
    if not user_id:
        return None
    u = db.get(User, user_id)
    return {"id": u.id, "name": u.name, "email": u.email} if u else None


def revision_json(db: Session, r: Revision, with_content: bool = False) -> dict:
    from .models import RevisionParent

    parents = db.scalars(
        select(RevisionParent.parent_id).where(RevisionParent.revision_id == r.id).order_by(RevisionParent.position)
    ).all()
    branch = db.get(Branch, r.branch_id) if r.branch_id else None
    out = {
        "id": r.id, "seq": r.seq, "label": f"r{r.seq}", "document_id": r.document_id,
        "branch_id": r.branch_id, "branch_name": branch.name if branch else None,
        "author": user_brief(db, r.author_id), "message": r.message, "kind": r.kind,
        "content_hash": r.content_hash, "parents": list(parents), "created_at": iso(r.created_at),
        "restored_from_id": r.restored_from_id,
    }
    if with_content:
        out["content"] = r.content
    return out


def init_working_copy(db: Session, branch: Branch, content: dict) -> None:
    wc = WorkingCopy(branch_id=branch.id, snapshot=ydoc.doc_from_blocks(content).get_update(), upto_update_id=0)
    db.add(wc)


def create_draft(
    db: Session,
    *,
    matter_id: str,
    name: str,
    content: dict,
    user: User | None,
    folder_id: str | None = None,
    imported_from: FileVersion | None = None,
    source_paragraphs: list[dict] | None = None,
) -> Document:
    """New editable draft: r1 (import) on a protected `main` branch. If created from an uploaded
    Word file, each paragraph gets a citation back to the exact file version + paragraph."""
    doc = Document(matter_id=matter_id, kind="draft", name=name, folder_id=folder_id,
                   created_by=user.id if user else None,
                   imported_from_version_id=imported_from.id if imported_from else None)
    db.add(doc)
    db.flush()
    rev = vcs.create_revision(db, doc=doc, branch=None, author=user, content=content,
                              message=f"Imported from {imported_from.original_filename}" if imported_from else "Created draft",
                              kind="import", parents=[])
    main = Branch(document_id=doc.id, name="main", head_revision_id=rev.id, created_from_revision_id=None,
                  protected=True, created_by=user.id if user else None)
    db.add(main)
    db.flush()
    # Record which branch r1 was created on (revision rows are immutable after this statement:
    # the immutability trigger allows setting branch_id only while it is NULL).
    rev.branch_id = main.id
    db.flush()
    init_working_copy(db, main, rev.content)
    if imported_from is not None and source_paragraphs is not None:
        for i, b in enumerate(rev.content["blocks"]):
            if i < len(source_paragraphs):
                db.add(Citation(document_id=doc.id, block_id=b["id"], file_version_id=imported_from.id,
                                paragraph_index=source_paragraphs[i]["index"], quote=dm.block_text(b),
                                created_by=user.id if user else None))
    return doc


def create_branch(db: Session, *, doc: Document, from_rev: Revision, name: str, user: User) -> Branch:
    name = name.strip()
    if not name or len(name) > 120:
        raise HTTPException(422, "Branch name is required (max 120 characters)")
    if db.scalar(select(Branch.id).where(Branch.document_id == doc.id, Branch.name == name)):
        raise HTTPException(409, "A branch with this name already exists")
    b = Branch(document_id=doc.id, name=name, head_revision_id=from_rev.id, created_from_revision_id=from_rev.id,
               protected=False, created_by=user.id)
    db.add(b)
    db.flush()
    init_working_copy(db, b, from_rev.content)
    return b


def working_blocks(branch_id: str) -> dict:
    """Current collaborative text of a branch (from the live room)."""
    return run_on_loop(hub.get_blocks, branch_id)


def branch_status(db: Session, branch: Branch) -> dict:
    head = db.get(Revision, branch.head_revision_id)
    work = working_blocks(branch.id)
    return {"head": head, "working": work, "dirty": dm.content_hash(work) != head.content_hash}


def commit_branch(db: Session, *, branch: Branch, doc: Document, user: User, message: str,
                  idempotency_key: str | None) -> tuple[Revision, bool]:
    """Save the working copy as an immutable revision. Returns (revision, created)."""
    if idempotency_key:
        existing = db.scalar(select(Revision).where(Revision.idempotency_key == idempotency_key))
        if existing is not None:
            if existing.document_id != doc.id:
                raise HTTPException(409, "Idempotency key already used")
            return existing, False
    if branch.protected:
        raise HTTPException(403, "This branch is protected: it changes only through an approved merge.")
    head = db.get(Revision, branch.head_revision_id)
    content = working_blocks(branch.id)
    if dm.content_hash(content) == head.content_hash:
        return head, False
    rev = vcs.create_revision(db, doc=doc, branch=branch, author=user, content=content, message=message,
                              kind="commit", parents=[head.id], idempotency_key=idempotency_key)
    vcs.advance_head(db, branch, head.id, rev.id)
    audit(db, user, "revision.commit", matter_id=doc.matter_id, document_id=doc.id, branch_id=branch.id,
          revision_id=rev.id, seq=rev.seq)
    return rev, True


def reset_working_copy_tx(
    *, branch_id: str, content: dict, actor_id: str | None, persist_extra
):
    """Replace a branch's live text with `content`, atomically with `persist_extra(db)` (which
    writes revision/merge/approval records). Everything commits in one transaction or not at all."""

    def mutate(d):
        ydoc.write_blocks(d, content)

    def persist(update: bytes):
        with SessionLocal() as db:
            try:
                result = persist_extra(db)
                persist_server_update(db, branch_id, update, f"server-{uuid.uuid4()}", actor_id)
                db.commit()
                return result
            except Exception:
                db.rollback()
                raise

    return run_on_loop(hub.run_edit, branch_id, mutate, persist)


def edit_block_tx(*, branch_id: str, block_id: str, runs: list[dict], actor_id: str | None, persist_extra):
    """Surgically replace one paragraph's text in the live doc + records, atomically."""

    def mutate(d):
        if not ydoc.set_block_runs(d, block_id, runs):
            raise HTTPException(409, "The paragraph no longer exists in the current draft.")

    def persist(update: bytes):
        with SessionLocal() as db:
            try:
                result = persist_extra(db)
                persist_server_update(db, branch_id, update, f"server-{uuid.uuid4()}", actor_id)
                db.commit()
                return result
            except Exception:
                db.rollback()
                raise

    return run_on_loop(hub.run_edit, branch_id, mutate, persist)


def notify_head(branch_id: str, rev: Revision) -> None:
    run_on_loop(hub.notify_branch, branch_id, {"t": "head", "head_revision_id": rev.id, "seq": rev.seq})


def now() -> datetime:
    return datetime.now(timezone.utc)

