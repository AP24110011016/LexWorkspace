"""AI rewrite endpoints and case context (instructions) management."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import docmodel as dm
from .. import vcs
from ..ai import service
from ..ai.providers import PROVIDERS, SCENARIOS
from ..db import get_db
from ..deps import audit, current_user
from ..models import AIAttempt, AIContextItem, AIDuplicateEvent, AIReplyEvent, AIRequest, Branch, Document, Revision, User
from ..permissions import require_branch, require_matter
from ..services import edit_block_tx, iso, notify_head, revision_json, user_brief, working_blocks

router = APIRouter(prefix="/api", tags=["ai"])


def _now():
    return datetime.now(timezone.utc)


def request_json(db: Session, r: AIRequest) -> dict:
    attempts = db.scalars(select(AIAttempt).where(AIAttempt.request_id == r.id).order_by(AIAttempt.attempt_no))
    replies = db.scalars(select(AIReplyEvent).where(AIReplyEvent.request_id == r.id).order_by(AIReplyEvent.created_at))
    dups = db.scalars(select(AIDuplicateEvent).where(AIDuplicateEvent.request_id == r.id))
    branch = db.get(Branch, r.branch_id)
    inp = db.get(Revision, r.input_revision_id)
    ctx_now, ctx_hash = service.context_fingerprint(service.context_items(db, r.matter_id))
    return {
        "id": r.id, "status": r.status, "outcome": r.outcome, "status_reason": r.status_reason, "progress": r.progress,
        "scenario": r.scenario, "provider": r.provider, "instruction": r.instruction,
        "branch": {"id": branch.id, "name": branch.name}, "input_revision": {"id": inp.id, "label": f"r{inp.seq}"},
        "block_id": r.block_id, "selection": r.selection_text, "selection_offset": r.selection_offset,
        "paragraph": r.block_text, "proposal": r.proposal_text, "proposal_attempt_no": r.proposal_attempt_no,
        "current_attempt_no": r.current_attempt_no,
        "context_used": r.context_snapshot, "context_changed_now": ctx_hash != r.context_hash, "context_now": ctx_now,
        "attempts": [{"no": a.attempt_no, "status": a.status, "error": a.error, "started_at": iso(a.started_at),
                      "finished_at": iso(a.finished_at)} for a in attempts],
        "replies": [{"attempt_no": e.attempt_no, "reply_id": e.provider_reply_id, "decision": e.decision,
                     "at": iso(e.created_at)} for e in replies],
        "duplicates_ignored": len(list(dups)),
        "result_revision_id": r.result_revision_id, "undo_revision_id": r.undo_revision_id,
        "feedback": {"rating": r.feedback_rating, "note": r.feedback_note},
        "requester": user_brief(db, r.requester_id), "created_at": iso(r.created_at), "updated_at": iso(r.updated_at),
    }


@router.get("/ai/scenarios")
def scenarios(user: User = Depends(current_user)):
    return {"scenarios": SCENARIOS, "providers": [{"name": p.name, "sends_data_off_device": p.sends_data_off_device}
                                                 for p in PROVIDERS.values()]}


class RewriteIn(BaseModel):
    block_id: str = Field(min_length=1, max_length=64)
    selection: str = Field(min_length=1, max_length=5000)
    offset: int = Field(ge=0)
    instruction: str = Field(min_length=1, max_length=2000)
    scenario: str = "NORMAL"
    provider: str = "demo"


@router.post("/branches/{branch_id}/ai/rewrite")
def start_rewrite(branch_id: str, body: RewriteIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    b, doc, acc = require_branch(db, user, branch_id, "ai_rewrite")
    if b.protected:
        raise HTTPException(403, "This branch is protected; AI suggestions can only be applied on a working branch.")
    if body.scenario not in SCENARIOS:
        raise HTTPException(422, "Unknown scenario")
    if body.provider not in PROVIDERS:
        raise HTTPException(422, "Unknown AI provider")
    if body.provider not in (acc.matter.ai_allowed_providers or []):
        audit(db, user, "ai.request", outcome="denied", matter_id=doc.matter_id, provider=body.provider)
        db.commit()
        raise HTTPException(403, f"This case does not allow sending text to the '{body.provider}' AI service.")
    live = working_blocks(b.id)
    blk = dm.block_map(live).get(body.block_id)
    if blk is None or service.find_selection(dm.block_text(blk), body.selection, body.offset) is None:
        raise HTTPException(409, "The selected text is not in the current draft")
    snap, h = service.context_fingerprint(service.context_items(db, doc.matter_id))
    r = AIRequest(matter_id=doc.matter_id, document_id=doc.id, branch_id=b.id, requester_id=user.id,
                  input_revision_id=b.head_revision_id, block_id=body.block_id, selection_text=body.selection,
                  selection_offset=service.find_selection(dm.block_text(blk), body.selection, body.offset),
                  block_text=dm.block_text(blk), instruction=body.instruction, context_snapshot=snap, context_hash=h,
                  provider=body.provider, scenario=body.scenario, status="queued", current_attempt_no=1)
    db.add(r)
    db.flush()
    db.add(AIAttempt(request_id=r.id, attempt_no=1, status="running"))
    audit(db, user, "ai.request", matter_id=doc.matter_id, document_id=doc.id, branch_id=b.id,
          revision_id=b.head_revision_id, ai_request=r.id, scenario=body.scenario, provider=body.provider)
    db.commit()
    service.schedule(r.id, 1)
    return request_json(db, r)


@router.get("/branches/{branch_id}/ai/requests")
def list_requests(branch_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    b, _, _ = require_branch(db, user, branch_id)
    return [request_json(db, r) for r in db.scalars(select(AIRequest).where(AIRequest.branch_id == b.id)
                                                    .order_by(AIRequest.created_at.desc()).limit(30))]


def _load(db: Session, user: User, request_id: str, cap: str = "read") -> tuple[AIRequest, Branch, Document]:
    r = db.get(AIRequest, request_id)
    if r is None:
        raise HTTPException(404, "Not found")
    b, doc, _ = require_branch(db, user, r.branch_id, cap)
    return r, b, doc


@router.get("/ai/requests/{request_id}")
def get_request(request_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    r, _, _ = _load(db, user, request_id)
    return request_json(db, r)


@router.post("/ai/requests/{request_id}/cancel")
def cancel(request_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    r, b, doc = _load(db, user, request_id, "ai_rewrite")
    r = db.scalar(select(AIRequest).where(AIRequest.id == r.id).with_for_update())
    if r.status not in ("queued", "running", "waiting_for_review"):
        raise HTTPException(409, f"Cannot cancel a request that is {r.status}")
    r.status, r.status_reason, r.updated_at = "cancelled", f"Cancelled by {user.name}", _now()
    for a in db.scalars(select(AIAttempt).where(AIAttempt.request_id == r.id, AIAttempt.status == "running")):
        a.status, a.finished_at = "cancelled", _now()
    audit(db, user, "ai.cancel", matter_id=doc.matter_id, document_id=doc.id, branch_id=b.id, ai_request=r.id)
    db.commit()
    return request_json(db, r)


class RetryIn(BaseModel):
    refresh_input: bool = False  # take the paragraph's current text / current context as the new input


@router.post("/ai/requests/{request_id}/retry")
def retry(request_id: str, body: RetryIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Start a new attempt with a new attempt number; replies of earlier attempts are ignored."""
    r, b, doc = _load(db, user, request_id, "ai_rewrite")
    r = db.scalar(select(AIRequest).where(AIRequest.id == r.id).with_for_update())
    if r.status == "completed" or r.outcome == "accepted":
        raise HTTPException(409, "This request is finished; start a new one")
    if r.status == "failed" and r.outcome == "blocked":
        raise HTTPException(403, "Access was removed for this request")
    if r.outcome in ("stale", "context_changed") or body.refresh_input:
        live = working_blocks(b.id)
        blk = dm.block_map(live).get(r.block_id)
        if blk is None:
            raise HTTPException(409, "The paragraph was deleted; select new text and start again")
        text = dm.block_text(blk)
        off = service.find_selection(text, r.selection_text, r.selection_offset)
        if off is None:  # selection itself changed → the whole current paragraph becomes the input
            r.selection_text, off = text, 0
        r.selection_offset, r.block_text, r.input_revision_id = off, text, b.head_revision_id
        r.context_snapshot, r.context_hash = service.context_fingerprint(service.context_items(db, doc.matter_id))
    for a in db.scalars(select(AIAttempt).where(AIAttempt.request_id == r.id, AIAttempt.status == "running")):
        a.status, a.finished_at = "superseded", _now()
    r.current_attempt_no += 1
    r.status, r.outcome, r.proposal_text, r.proposal_attempt_no, r.progress = "queued", None, None, None, 0
    r.status_reason, r.updated_at = f"Retry (attempt {r.current_attempt_no})", _now()
    db.add(AIAttempt(request_id=r.id, attempt_no=r.current_attempt_no, status="running"))
    audit(db, user, "ai.retry", matter_id=doc.matter_id, document_id=doc.id, branch_id=b.id, ai_request=r.id,
          attempt=r.current_attempt_no)
    db.commit()
    service.schedule(r.id, r.current_attempt_no)
    return request_json(db, r)


@router.post("/ai/requests/{request_id}/demo/deliver")
def demo_deliver(request_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Demo control: release replies that the demo provider is holding back (late replies)."""
    r, _, _ = _load(db, user, request_id)
    if r.provider != "demo":
        raise HTTPException(409, "Only demo replies can be released manually")
    return {"released": service.release(r.id)}


class AcceptIn(BaseModel):
    idempotency_key: str | None = Field(default=None, max_length=80)


@router.post("/ai/requests/{request_id}/accept")
def accept(request_id: str, body: AcceptIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    r, b, doc = _load(db, user, request_id, "ai_rewrite")  # fresh permission check for the accepting user
    if r.outcome == "accepted" and r.result_revision_id:
        return {"already_applied": True, "request": request_json(db, r)}  # repeated accept: no second effect
    if r.status != "waiting_for_review":
        raise HTTPException(409, f"Nothing to accept (request is {r.status})")
    if r.outcome in ("stale", "context_changed"):
        raise HTTPException(409, r.status_reason)
    if b.protected:
        raise HTTPException(403, "Protected branch")
    _, h = service.context_fingerprint(service.context_items(db, doc.matter_id))
    if h != r.context_hash:
        r.outcome = "context_changed"
        r.status_reason = "Case instructions changed since this proposal was made. Regenerate before applying."
        db.commit()
        raise HTTPException(409, r.status_reason)
    live = working_blocks(b.id)
    head = db.get(Revision, b.head_revision_id)
    lb, hb = dm.block_map(live).get(r.block_id), dm.block_map(head.content).get(r.block_id)
    off = service.find_selection(dm.block_text(lb), r.selection_text, r.selection_offset) if lb else None
    if off is None:
        r.outcome = "stale"
        r.status_reason = "The selected text changed after this proposal was made; it will not overwrite newer text."
        db.commit()
        raise HTTPException(409, r.status_reason)
    if hb is None or dm.block_signature(hb) != dm.block_signature(lb):
        raise HTTPException(409, "This paragraph has unsaved edits. Save a version first, then accept the proposal.")
    new_runs = dm.replace_in_runs(lb["runs"], off, r.selection_text, r.proposal_text)
    new_content = {"blocks": [({**x, "runs": new_runs} if x["id"] == r.block_id else x) for x in head.content["blocks"]]}
    head_id = head.id

    def extra(tx):
        rr = tx.scalar(select(AIRequest).where(AIRequest.id == r.id).with_for_update())
        if rr.outcome == "accepted":
            raise HTTPException(409, "Already accepted")
        br = tx.get(Branch, b.id)
        rev = vcs.create_revision(tx, doc=tx.get(Document, doc.id), branch=br, author=user, content=new_content,
                                  message=f"Accept AI rewrite (request {rr.id[:8]}, attempt {rr.proposal_attempt_no})",
                                  kind="ai", parents=[head_id], idempotency_key=body.idempotency_key)
        vcs.advance_head(tx, br, head_id, rev.id)
        rr.status, rr.outcome, rr.result_revision_id, rr.updated_at = "completed", "accepted", rev.id, _now()
        rr.status_reason = f"Accepted by {user.name} as r{rev.seq}"
        audit(tx, user, "ai.accept", matter_id=doc.matter_id, document_id=doc.id, branch_id=b.id, revision_id=rev.id,
              ai_request=rr.id)
        return rev.id

    rev_id = edit_block_tx(branch_id=b.id, block_id=r.block_id, runs=new_runs, actor_id=user.id, persist_extra=extra)
    db.expire_all()
    notify_head(b.id, db.get(Revision, rev_id))
    return {"already_applied": False, "request": request_json(db, db.get(AIRequest, r.id)),
            "revision": revision_json(db, db.get(Revision, rev_id))}


@router.post("/ai/requests/{request_id}/reject")
def reject(request_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    r, b, doc = _load(db, user, request_id, "ai_rewrite")
    if r.status != "waiting_for_review":
        raise HTTPException(409, f"Nothing to reject (request is {r.status})")
    r.status, r.outcome, r.status_reason, r.updated_at = "completed", "rejected", f"Rejected by {user.name}", _now()
    audit(db, user, "ai.reject", matter_id=doc.matter_id, document_id=doc.id, branch_id=b.id, ai_request=r.id)
    db.commit()
    return request_json(db, r)


@router.post("/ai/requests/{request_id}/undo")
def undo(request_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Undo an accepted proposal with a NEW revision restoring the original sentence."""
    r, b, doc = _load(db, user, request_id, "ai_rewrite")
    if r.outcome == "undone":
        return {"already_undone": True, "request": request_json(db, r)}
    if r.outcome != "accepted":
        raise HTTPException(409, "Only an accepted proposal can be undone")
    live = working_blocks(b.id)
    head = db.get(Revision, b.head_revision_id)
    lb, hb = dm.block_map(live).get(r.block_id), dm.block_map(head.content).get(r.block_id)
    if lb is None or hb is None or dm.block_signature(lb) != dm.block_signature(hb):
        raise HTTPException(409, "The paragraph changed (or has unsaved edits) since the proposal was accepted. "
                                 "Undo it manually or restore an earlier version.")
    off = service.find_selection(dm.block_text(lb), r.proposal_text or "", r.selection_offset)
    if off is None:
        raise HTTPException(409, "The accepted wording is no longer in the paragraph. Undo it manually.")
    runs = dm.replace_in_runs(lb["runs"], off, r.proposal_text, r.selection_text)
    new_content = {"blocks": [({**x, "runs": runs} if x["id"] == r.block_id else x) for x in head.content["blocks"]]}
    head_id = head.id

    def extra(tx):
        br = tx.get(Branch, b.id)
        rr = tx.get(AIRequest, r.id)
        rev = vcs.create_revision(tx, doc=tx.get(Document, doc.id), branch=br, author=user, content=new_content,
                                  message=f"Undo AI rewrite (request {r.id[:8]})", kind="ai", parents=[head_id])
        vcs.advance_head(tx, br, head_id, rev.id)
        rr.outcome, rr.undo_revision_id, rr.status_reason, rr.updated_at = "undone", rev.id, f"Undone by {user.name}", _now()
        audit(tx, user, "ai.undo", matter_id=doc.matter_id, document_id=doc.id, branch_id=b.id, revision_id=rev.id,
              ai_request=r.id)
        return rev.id

    rev_id = edit_block_tx(branch_id=b.id, block_id=r.block_id, runs=runs, actor_id=user.id, persist_extra=extra)
    db.expire_all()
    notify_head(b.id, db.get(Revision, rev_id))
    return {"already_undone": False, "request": request_json(db, db.get(AIRequest, r.id))}


class FeedbackIn(BaseModel):
    rating: str = Field(pattern=r"^(up|down)$")
    note: str = Field(default="", max_length=2000)


@router.post("/ai/requests/{request_id}/feedback")
def feedback(request_id: str, body: FeedbackIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    r, b, doc = _load(db, user, request_id, "ai_rewrite")
    r.feedback_rating, r.feedback_note = body.rating, body.note
    audit(db, user, "ai.feedback", matter_id=doc.matter_id, document_id=doc.id, ai_request=r.id, rating=body.rating)
    db.commit()
    return request_json(db, r)


# ------------------------------------------------------------------ case context
def ctx_json(db: Session, c: AIContextItem) -> dict:
    return {"id": c.id, "title": c.title, "body": c.body, "source_label": c.source_label,
            "source_document_id": c.source_document_id, "version": c.version, "deleted": c.deleted_at is not None,
            "created_by": user_brief(db, c.created_by), "updated_at": iso(c.updated_at)}


@router.get("/matters/{matter_id}/ai-context")
def list_context(matter_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    acc = require_matter(db, user, matter_id)
    items = db.scalars(select(AIContextItem).where(AIContextItem.matter_id == matter_id).order_by(AIContextItem.created_at))
    return {"items": [ctx_json(db, c) for c in items], "allowed_providers": acc.matter.ai_allowed_providers}


class ContextIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=5000)
    source_label: str = Field(default="", max_length=300)
    source_document_id: str | None = None


@router.post("/matters/{matter_id}/ai-context")
def add_context(matter_id: str, body: ContextIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    require_matter(db, user, matter_id, "manage_ai_context")
    if body.source_document_id:
        d = db.get(Document, body.source_document_id)
        if d is None or d.matter_id != matter_id:  # context sources must come from the same case
            raise HTTPException(404, "Source document not found in this case")
    c = AIContextItem(matter_id=matter_id, title=body.title, body=body.body, source_label=body.source_label,
                      source_document_id=body.source_document_id, created_by=user.id)
    db.add(c)
    db.flush()
    audit(db, user, "ai_context.create", matter_id=matter_id, context_id=c.id)
    db.commit()
    return ctx_json(db, c)


class ContextPatch(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    body: str | None = Field(default=None, max_length=5000)


@router.patch("/ai-context/{item_id}")
def correct_context(item_id: str, body: ContextPatch, user: User = Depends(current_user), db: Session = Depends(get_db)):
    c = db.get(AIContextItem, item_id)
    if c is None or c.deleted_at is not None:
        raise HTTPException(404, "Not found")
    require_matter(db, user, c.matter_id, "manage_ai_context")
    if body.title:
        c.title = body.title
    if body.body:
        c.body = body.body
    c.version += 1
    c.updated_at = _now()
    audit(db, user, "ai_context.correct", matter_id=c.matter_id, context_id=c.id, version=c.version)
    db.commit()
    return ctx_json(db, c)


@router.delete("/ai-context/{item_id}")
def delete_context(item_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    c = db.get(AIContextItem, item_id)
    if c is None or c.deleted_at is not None:
        raise HTTPException(404, "Not found")
    require_matter(db, user, c.matter_id, "manage_ai_context")
    c.deleted_at = _now()
    audit(db, user, "ai_context.delete", matter_id=c.matter_id, context_id=c.id)
    db.commit()
    return {"ok": True}
